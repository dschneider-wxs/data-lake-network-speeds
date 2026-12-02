"""Tier 2 Zarr/Icechunk write/commit workloads and local ML batch staging benchmark."""

from __future__ import annotations

import multiprocessing as mp
import time
from pathlib import Path
from typing import Any

import icechunk
import numpy as np
import zarr

from bench.models import BenchmarkConfig, CacheState, TargetConfig, Tier2Result
from bench.safety import CleanupRegistry, build_boto3_s3_client, build_icechunk_storage

# 1 chunk = (1, 2048, 1024) float32 = 8,388,608 bytes = 8 MiB
CHUNK_H = 2048
CHUNK_W = 1024
CHUNK_BYTES = CHUNK_H * CHUNK_W * 4


def _fork_merge_worker(
    args: tuple[Any, str, int, int, int, int],
) -> Any:
    """Spawn-safe worker that writes disjoint chunks into a forked Icechunk session."""
    fork_session, array_name, start_idx, end_idx, seed, async_concurrency = args
    zarr.config.set({"async.concurrency": async_concurrency})
    group = zarr.open_group(fork_session.store, mode="a")
    arr = group[array_name]
    rng = np.random.default_rng(seed)
    count = end_idx - start_idx
    data = rng.random((count, CHUNK_H, CHUNK_W), dtype=np.float32)
    arr[start_idx:end_idx, :, :] = data
    return fork_session


def _count_s3_objects(client: Any, bucket: str, prefix: str) -> int:
    total = 0
    continuation: str | None = None
    while True:
        kwargs: dict[str, Any] = {"Bucket": bucket, "Prefix": prefix}
        if continuation is not None:
            kwargs["ContinuationToken"] = continuation
        resp = client.list_objects_v2(**kwargs)
        total += len(resp.get("Contents", []))
        if not resp.get("IsTruncated"):
            break
        continuation = resp.get("NextContinuationToken")
        if not continuation:
            break
    return total


def run_tier2(
    target_cfg: TargetConfig,
    bench_cfg: BenchmarkConfig,
    run_id: str,
    cleanup: CleanupRegistry,
    *,
    cache_state_override: CacheState | None = None,
    cache_evidence_override: str | None = None,
) -> Tier2Result:
    """Execute Tier 2 Zarr/Icechunk and local ML staging benchmarks."""
    zarr.config.set({"async.concurrency": bench_cfg.zarr_async_concurrency})

    s3_client = build_boto3_s3_client(target_cfg)
    tier2_prefix = f"bench/{run_id}/tier2"
    cleanup.register_s3_prefix(s3_client, target_cfg.bucket, f"{tier2_prefix}/")

    scratch_dir = Path("results/scratch") / run_id
    scratch_dir.mkdir(parents=True, exist_ok=True)
    cleanup.register_local_path(scratch_dir)

    repo_cfg = icechunk.RepositoryConfig(
        max_concurrent_requests=bench_cfg.icechunk_max_concurrent_requests
    )
    main_storage = build_icechunk_storage(target_cfg, f"{tier2_prefix}/main")
    repo = icechunk.Repository.create(main_storage, config=repo_cfg)

    rng = np.random.default_rng(12345)

    # 1. Incremental write: 8 chunks (64 MiB) + commit
    inc_chunks = bench_cfg.incremental_chunks
    inc_data = rng.random((inc_chunks, CHUNK_H, CHUNK_W), dtype=np.float32)
    t0 = time.perf_counter()
    s_inc = repo.writable_session("main")
    g_inc = zarr.open_group(s_inc.store, mode="a")
    arr_inc = g_inc.create_array(
        "incremental",
        shape=(inc_chunks, CHUNK_H, CHUNK_W),
        chunks=(1, CHUNK_H, CHUNK_W),
        dtype="float32",
        compressors=None,
    )
    arr_inc[:] = inc_data
    s_inc.commit("tier2 incremental write")
    inc_elapsed = max(1e-6, time.perf_counter() - t0)
    incremental_write_mbps = (inc_chunks * CHUNK_BYTES / inc_elapsed) / 1_000_000.0
    del inc_data

    # 2. Single-session async parallel write: 64 chunks (512 MiB) + commit
    par_chunks = bench_cfg.async_parallel_chunks
    par_data = rng.random((par_chunks, CHUNK_H, CHUNK_W), dtype=np.float32)
    t0 = time.perf_counter()
    s_par = repo.writable_session("main")
    g_par = zarr.open_group(s_par.store, mode="a")
    arr_par = g_par.create_array(
        "async_parallel",
        shape=(par_chunks, CHUNK_H, CHUNK_W),
        chunks=(1, CHUNK_H, CHUNK_W),
        dtype="float32",
        compressors=None,
    )
    arr_par[:] = par_data
    s_par.commit("tier2 async parallel write")
    par_elapsed = max(1e-6, time.perf_counter() - t0)
    async_parallel_write_mbps = (par_chunks * CHUNK_BYTES / par_elapsed) / 1_000_000.0
    del par_data

    # 3. Multi-process fork/merge parallel archive write (dedicated repo with per-worker cap)
    workers = max(1, bench_cfg.fork_merge_workers)
    fm_chunks = bench_cfg.fork_merge_chunks
    per_worker_reqs = max(1, bench_cfg.icechunk_max_concurrent_requests // workers)
    fm_repo_cfg = icechunk.RepositoryConfig(max_concurrent_requests=per_worker_reqs)
    fm_storage = build_icechunk_storage(target_cfg, f"{tier2_prefix}/fork_merge")
    fm_repo = icechunk.Repository.create(fm_storage, config=fm_repo_cfg)

    s_init = fm_repo.writable_session("main")
    g_init = zarr.open_group(s_init.store, mode="a")
    g_init.create_array(
        "archive",
        shape=(fm_chunks, CHUNK_H, CHUNK_W),
        chunks=(1, CHUNK_H, CHUNK_W),
        dtype="float32",
        compressors=None,
    )
    s_init.commit("init archive array")

    t_fm_start = time.perf_counter()
    s_parent = fm_repo.writable_session("main")
    # Split chunks evenly across workers.
    bounds: list[tuple[int, int]] = []
    base = fm_chunks // workers
    rem = fm_chunks % workers
    cursor = 0
    for idx in range(workers):
        span = base + (1 if idx < rem else 0)
        if span > 0:
            bounds.append((cursor, cursor + span))
            cursor += span

    worker_args = [
        (
            s_parent.fork(),
            "archive",
            start_idx,
            end_idx,
            1000 + idx,
            max(1, bench_cfg.zarr_async_concurrency // len(bounds)),
        )
        for idx, (start_idx, end_idx) in enumerate(bounds)
    ]
    ctx = mp.get_context("spawn")
    with ctx.Pool(processes=len(bounds)) as pool:
        merged_forks = pool.map(_fork_merge_worker, worker_args)

    t_commit_start = time.perf_counter()
    s_parent.merge(*merged_forks)
    s_parent.commit("tier2 fork/merge archive write")
    fork_merge_commit_latency_ms = (time.perf_counter() - t_commit_start) * 1000.0
    fm_elapsed = max(1e-6, time.perf_counter() - t_fm_start)
    fork_merge_write_mbps = (fm_chunks * CHUNK_BYTES / fm_elapsed) / 1_000_000.0

    # 4. Metadata / commit scaling probe (paced at metadata_commit_interval_s)
    meta_commits = max(1, bench_cfg.metadata_commits)
    interval_s = max(0.0, bench_cfg.metadata_commit_interval_s)
    commit_latencies_ms: list[float] = []
    t_meta_start = time.perf_counter()
    for i in range(meta_commits):
        iter_start = time.perf_counter()
        s_meta = repo.writable_session("main")
        g_meta = zarr.open_group(s_meta.store, mode="a")
        g_meta.attrs["probe_step"] = i
        t_c0 = time.perf_counter()
        s_meta.commit(f"metadata probe {i}")
        commit_latencies_ms.append((time.perf_counter() - t_c0) * 1000.0)
        if i + 1 < meta_commits and interval_s > 0:
            sleep_for = interval_s - (time.perf_counter() - iter_start)
            if sleep_for > 0:
                time.sleep(sleep_for)
    meta_elapsed = max(1e-6, time.perf_counter() - t_meta_start)
    commit_latency_p95_ms = float(np.percentile(np.array(commit_latencies_ms), 95))
    metadata_commits_per_sec = meta_commits / meta_elapsed

    # 5. Local ML batch staging: pull 64-chunk array asynchronously to client NVMe disk
    stage_path = scratch_dir / "batch.npy"
    t_stage_start = time.perf_counter()
    s_read = repo.readonly_session("main")
    g_read = zarr.open_group(s_read.store, mode="r")
    staged = np.asarray(g_read["async_parallel"][:])
    np.save(stage_path, staged)
    stage_elapsed = max(1e-6, time.perf_counter() - t_stage_start)
    local_stage_mbps = (par_chunks * CHUNK_BYTES / stage_elapsed) / 1_000_000.0
    del staged

    post_hoc_object_count = _count_s3_objects(s3_client, target_cfg.bucket, f"{tier2_prefix}/")

    if cache_state_override is not None and cache_evidence_override is not None:
        cache_state = cache_state_override
        cache_evidence = cache_evidence_override
    else:
        cache_state = "warm"
        cache_evidence = "read immediately after write in same run (local ML batch staging)"

    return Tier2Result(
        zarr_async_concurrency=bench_cfg.zarr_async_concurrency,
        icechunk_max_concurrent_requests=bench_cfg.icechunk_max_concurrent_requests,
        fork_merge_workers=workers,
        incremental_write_mbps=incremental_write_mbps,
        async_parallel_write_mbps=async_parallel_write_mbps,
        fork_merge_write_mbps=fork_merge_write_mbps,
        fork_merge_commit_latency_ms=fork_merge_commit_latency_ms,
        commit_latency_p95_ms=commit_latency_p95_ms,
        metadata_commits_per_sec=metadata_commits_per_sec,
        metadata_commit_interval_s=interval_s,
        local_stage_mbps=local_stage_mbps,
        post_hoc_object_count=post_hoc_object_count,
        cache_state=cache_state,
        cache_evidence=cache_evidence,
    )
