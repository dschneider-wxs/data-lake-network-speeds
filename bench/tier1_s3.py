"""Tier 1 raw S3 primitives benchmark via MinIO warp Docker image (v1.8.2)."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from bench.models import (
    BenchmarkConfig,
    CacheState,
    LatencySource,
    TargetConfig,
    Tier1Result,
    WarpOpMetrics,
    WarpProfileMetrics,
)
from bench.safety import (
    WARP_DOCKER_IMAGE,
    CleanupRegistry,
    build_boto3_s3_client,
    resolve_s3_credentials,
)

# Bounded pre-populated object counts for warp get/mixed so runs stay within ~4-8 GB.
WARP_CHUNK_OBJECTS = 64  # 64 x 8 MiB = 512 MiB
WARP_META_OBJECTS = 256  # 256 x 32 KiB = 8 MiB


def decompress_zst_bytes(raw_zst: bytes) -> bytes:
    """Decompress Zstandard bytes using Python 3.14 stdlib or numcodecs fallback."""
    try:
        from compression import zstd as stdlib_zstd  # type: ignore[import-not-found]

        return stdlib_zstd.decompress(raw_zst)
    except ImportError:
        from numcodecs import Zstd

        return bytes(Zstd().decode(raw_zst))


def _extract_section_latency_samples(
    section: dict[str, Any],
) -> list[tuple[int, float, float, float]]:
    """Return list of (weight, p50_ms, p95_ms, p99_ms) tuples from single_sized_requests."""
    req_by_client = section.get("requests_by_client") or {}
    samples: list[tuple[int, float, float, float]] = []

    for entries in req_by_client.values():
        if not isinstance(entries, list):
            continue
        for entry in entries:
            ssr = entry.get("single_sized_requests") or {}
            if not ssr or "dur_median_millis" not in ssr:
                continue
            weight = max(1, int(ssr.get("requests") or 1))
            p50 = float(ssr["dur_median_millis"])
            p95 = float(ssr.get("dur_95_millis", ssr.get("dur_90_millis", p50)))
            p99 = float(ssr.get("dur_99_millis", p95))
            samples.append((weight, p50, p95, p99))
    return samples


def _extract_latency_ms(
    section: dict[str, Any], data: dict[str, Any] | None = None
) -> tuple[float, float, float, LatencySource]:
    """Extract (p50_ms, p95_ms, p99_ms, latency_source) from a warp v2 section.

    Note: warp v1.8.2 aggregated JSON reports dur_median_millis, dur_90_millis, and
    dur_99_millis (without dur_95_millis). When dur_95_millis is absent, p95_ms falls
    back to dur_90_millis. For `warp mixed`, `total` uses `multi_sized_requests` without
    `single_sized_requests`, so we aggregate request-weighted durations across `by_op_type`.
    Warp JSON does not expose raw per-request latencies in benchdata, so any merged sample
    set (multiple clients or by-op fallback) is marked as an estimated percentile source.
    """
    samples = _extract_section_latency_samples(section)
    used_fallback = False
    if not samples and data is not None:
        by_op = data.get("by_op_type") or {}
        if isinstance(by_op, dict):
            for op_section in by_op.values():
                if isinstance(op_section, dict):
                    samples.extend(_extract_section_latency_samples(op_section))
        used_fallback = bool(samples)

    if not samples:
        return 0.0, 0.0, 0.0, "none"
    total_w = sum(w for w, _, _, _ in samples)
    latency_source: LatencySource = (
        "exact" if len(samples) == 1 and not used_fallback else "estimated"
    )
    return (
        sum(w * p50 for w, p50, _, _ in samples) / total_w,
        sum(w * p95 for w, _, p95, _ in samples) / total_w,
        sum(w * p99 for w, _, _, p99 in samples) / total_w,
        latency_source,
    )


def parse_warp_json(data: dict[str, Any], *, op_name: str | None = None) -> WarpOpMetrics:
    """Parse a decoded warp v2 benchdata JSON object into WarpOpMetrics (MB/s, ops/s, ms)."""
    section: dict[str, Any] | None = None
    if op_name is not None:
        by_op = data.get("by_op_type") or {}
        section = by_op.get(op_name.upper())
    if section is None:
        section = data.get("total")
    if not isinstance(section, dict):
        raise ValueError("Invalid warp JSON: missing 'total' or requested 'by_op_type' section.")

    throughput = section.get("throughput") or {}
    dur_ms = float(throughput.get("measure_duration_millis") or 0.0)
    if dur_ms > 0:
        dur_s = dur_ms / 1000.0
        total_bytes = float(throughput.get("bytes") or 0.0)
        total_ops = float(throughput.get("ops") or 0.0)
        mbps = (total_bytes / dur_s) / 1_000_000.0
        ops_per_sec = total_ops / dur_s
    else:
        segmented = throughput.get("segmented") or {}
        mbps = float(segmented.get("median_bps") or 0.0) / 1_000_000.0
        ops_per_sec = float(segmented.get("median_ops") or 0.0)

    p50_ms, p95_ms, p99_ms, latency_source = _extract_latency_ms(section, data=data)
    return WarpOpMetrics(
        mbps=mbps,
        ops_per_sec=ops_per_sec,
        p50_ms=p50_ms,
        p95_ms=p95_ms,
        p99_ms=p99_ms,
        latency_source=latency_source,
    )


def _endpoint_host_and_tls(endpoint_url: str) -> tuple[str, bool]:
    parsed = urlparse(endpoint_url)
    host = parsed.netloc or parsed.path
    return host, parsed.scheme.lower() == "https"


def _run_warp_op(
    *,
    target_cfg: TargetConfig,
    op: str,
    obj_size: str,
    objects: int | None,
    duration_s: int,
    concurrency: int,
    prefix: str,
    raw_dir: Path,
    bench_name: str,
    access_key: str,
    secret_key: str,
    timeout_s: float,
) -> WarpOpMetrics:
    host_port, use_tls = _endpoint_host_and_tls(target_cfg.endpoint_url)
    raw_dir.mkdir(parents=True, exist_ok=True)
    uid_gid = f"{os.getuid()}:{os.getgid()}"

    cmd = [
        "docker",
        "run",
        "--rm",
        "--network",
        "host",
        "-u",
        uid_gid,
        "-v",
        f"{raw_dir.resolve()}:/out",
        "-e",
        "WARP_ACCESS_KEY",
        "-e",
        "WARP_SECRET_KEY",
        WARP_DOCKER_IMAGE,
        op,
        f"--host={host_port}",
        f"--bucket={target_cfg.bucket}",
        f"--prefix={prefix}",
        f"--region={target_cfg.region}",
        f"--obj.size={obj_size}",
        f"--concurrent={concurrency}",
        f"--duration={duration_s}s",
        f"--benchdata=/out/{bench_name}",
        "--no-color",
    ]
    if use_tls:
        cmd.append("--tls")
    if target_cfg.force_path_style:
        cmd.append("--lookup=path")
    if objects is not None and op in ("get", "mixed"):
        cmd.append(f"--objects={objects}")

    env = os.environ.copy()
    env["WARP_ACCESS_KEY"] = access_key
    env["WARP_SECRET_KEY"] = secret_key

    proc = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout_s)
    if proc.returncode != 0:
        raise RuntimeError(
            f"warp {op} ({obj_size}) failed with exit {proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[:400]}"
        )

    out_file = raw_dir / f"{bench_name}.json.zst"
    if not out_file.exists():
        raise RuntimeError(
            f"warp {op} ({obj_size}) did not produce expected benchdata file {out_file}"
        )

    decoded = json.loads(decompress_zst_bytes(out_file.read_bytes()))
    op_key = op.upper() if op in ("put", "get") else None
    return parse_warp_json(decoded, op_name=op_key)


def run_tier1(
    target_cfg: TargetConfig,
    bench_cfg: BenchmarkConfig,
    run_id: str,
    cleanup: CleanupRegistry,
    *,
    cache_state_override: CacheState | None = None,
    cache_evidence_override: str | None = None,
    timeout_s: float = 300.0,
) -> Tier1Result:
    """Execute Tier 1 raw S3 benchmarks (chunk 8MiB + metadata 32KiB) via warp Docker image."""
    access_key, secret_key = resolve_s3_credentials(target_cfg)
    s3_client = build_boto3_s3_client(target_cfg)
    tier1_prefix = f"bench/{run_id}/tier1"
    cleanup.register_s3_prefix(s3_client, target_cfg.bucket, f"{tier1_prefix}/")

    raw_dir = Path("results/raw") / run_id
    tier1_deadline = time.monotonic() + timeout_s

    def _run_profile(profile_name: str, obj_size: str, objects: int) -> WarpProfileMetrics:
        metrics: dict[str, WarpOpMetrics] = {}
        for op in ("put", "get", "mixed"):
            remaining = tier1_deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Tier 1 exceeded time budget before {profile_name}_{op}.")
            metrics[op] = _run_warp_op(
                target_cfg=target_cfg,
                op=op,
                obj_size=obj_size,
                objects=objects,
                duration_s=bench_cfg.warp_duration_s,
                concurrency=bench_cfg.warp_concurrency,
                prefix=f"{tier1_prefix}/{profile_name}_{op}",
                raw_dir=raw_dir,
                bench_name=f"warp_{profile_name}_{op}",
                access_key=access_key,
                secret_key=secret_key,
                timeout_s=remaining,
            )
        return WarpProfileMetrics(put=metrics["put"], get=metrics["get"], mixed=metrics["mixed"])

    chunk_metrics = _run_profile("chunk", bench_cfg.warp_chunk_size, WARP_CHUNK_OBJECTS)
    meta_metrics = _run_profile("metadata", bench_cfg.warp_meta_size, WARP_META_OBJECTS)

    if cache_state_override is not None and cache_evidence_override is not None:
        cache_state = cache_state_override
        cache_evidence = cache_evidence_override
    else:
        cache_state = "warm"
        cache_evidence = "read immediately after write in same run (warp get/mixed setup)"

    return Tier1Result(
        chunk=chunk_metrics,
        metadata=meta_metrics,
        cache_state=cache_state,
        cache_evidence=cache_evidence,
    )
