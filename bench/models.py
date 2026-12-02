"""Typed stdlib dataclass schemas for benchmark configuration and run summaries."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

CacheState = Literal["warm", "cold", "unknown"]
RttProbeMethod = Literal["icmp", "tcp"]
SftpStatus = Literal["ok", "skipped"]
LatencySource = Literal["exact", "estimated", "none"]

VALID_CACHE_STATES: frozenset[str] = frozenset({"warm", "cold", "unknown"})


@dataclass(frozen=True)
class TargetConfig:
    target_id: str
    endpoint_url: str
    bucket: str
    region: str
    force_path_style: bool
    access_key_env: str
    secret_key_env: str
    gateway_name: str
    gateway_version: str
    nas_ram_gb: float | None = None
    iperf3_host: str | None = None
    iperf3_port: int = 5201
    sftp_host: str | None = None
    sftp_port: int = 22
    sftp_user_env: str | None = None
    sftp_identity_env: str | None = None
    sftp_temp_dir: str | None = None
    crosses_office_link_hosts: tuple[str, ...] = ()

    def crosses_office_link(self, host: str) -> bool:
        return host in self.crosses_office_link_hosts


@dataclass(frozen=True)
class BenchmarkConfig:
    iperf3_duration_s: int
    iperf3_streams: int
    sftp_file_mib: int
    warp_chunk_size: str
    warp_meta_size: str
    warp_duration_s: int
    warp_concurrency: int
    zarr_async_concurrency: int
    icechunk_max_concurrent_requests: int
    incremental_chunks: int
    async_parallel_chunks: int
    fork_merge_workers: int
    fork_merge_chunks: int
    metadata_commits: int
    metadata_commit_interval_s: float
    max_duration_s: int
    max_bytes_gb: float


@dataclass(frozen=True)
class TargetsFileConfig:
    targets: dict[str, TargetConfig]
    benchmark: BenchmarkConfig


def load_targets_config(path: str | Path) -> TargetsFileConfig:
    """Load and parse config/targets.yaml."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    targets: dict[str, TargetConfig] = {}
    for target_id, entry in raw["targets"].items():
        nas_ram = entry.get("nas_ram_gb")
        targets[target_id] = TargetConfig(
            target_id=target_id,
            endpoint_url=str(entry["endpoint_url"]),
            bucket=str(entry["bucket"]),
            region=str(entry["region"]),
            force_path_style=bool(entry["force_path_style"]),
            access_key_env=str(entry["access_key_env"]),
            secret_key_env=str(entry["secret_key_env"]),
            gateway_name=str(entry["gateway_name"]),
            gateway_version=str(entry["gateway_version"]),
            nas_ram_gb=None if nas_ram is None else float(nas_ram),
            iperf3_host=entry.get("iperf3_host"),
            iperf3_port=int(entry.get("iperf3_port", 5201)),
            sftp_host=entry.get("sftp_host"),
            sftp_port=int(entry.get("sftp_port", 22)),
            sftp_user_env=entry.get("sftp_user_env"),
            sftp_identity_env=entry.get("sftp_identity_env"),
            sftp_temp_dir=entry.get("sftp_temp_dir"),
            crosses_office_link_hosts=tuple(entry.get("crosses_office_link_hosts") or ()),
        )

    b = raw["benchmark"]
    benchmark = BenchmarkConfig(
        iperf3_duration_s=int(b["iperf3_duration_s"]),
        iperf3_streams=int(b["iperf3_streams"]),
        sftp_file_mib=int(b["sftp_file_mib"]),
        warp_chunk_size=str(b["warp_chunk_size"]),
        warp_meta_size=str(b["warp_meta_size"]),
        warp_duration_s=int(b["warp_duration_s"]),
        warp_concurrency=int(b["warp_concurrency"]),
        zarr_async_concurrency=int(b["zarr_async_concurrency"]),
        icechunk_max_concurrent_requests=int(b["icechunk_max_concurrent_requests"]),
        incremental_chunks=int(b["incremental_chunks"]),
        async_parallel_chunks=int(b["async_parallel_chunks"]),
        fork_merge_workers=int(b["fork_merge_workers"]),
        fork_merge_chunks=int(b["fork_merge_chunks"]),
        metadata_commits=int(b["metadata_commits"]),
        metadata_commit_interval_s=float(b["metadata_commit_interval_s"]),
        max_duration_s=int(b["max_duration_s"]),
        max_bytes_gb=float(b["max_bytes_gb"]),
    )
    return TargetsFileConfig(targets=targets, benchmark=benchmark)


@dataclass(frozen=True)
class Provenance:
    run_id: str
    started_at_utc: str
    ended_at_utc: str
    host: str
    target_id: str
    gateway_name: str
    gateway_version: str
    git_sha: str
    git_dirty: bool
    tool_versions: dict[str, str | None] = field(default_factory=dict)
    office_rtt_note: str | None = None
    safe_rate_mbps: float | None = None


@dataclass(frozen=True)
class ConformanceResult:
    passed: bool
    if_none_match: bool
    if_match: bool
    byte_range: bool
    multipart_etag: bool
    icechunk_conflict: bool
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Tier0Result:
    iperf3_upload_mbps: float | None
    iperf3_download_mbps: float | None
    rtt_probe_method: RttProbeMethod
    rtt_p50_ms: float | None
    rtt_p95_ms: float | None
    packet_loss_pct: float | None
    sftp_status: SftpStatus
    sftp_upload_mbps: float | None = None
    sftp_download_mbps: float | None = None
    sftp_file_bytes: int | None = None


@dataclass(frozen=True)
class WarpOpMetrics:
    mbps: float
    ops_per_sec: float
    p50_ms: float
    p95_ms: float
    p99_ms: float
    latency_source: LatencySource = "exact"


@dataclass(frozen=True)
class WarpProfileMetrics:
    put: WarpOpMetrics
    get: WarpOpMetrics
    mixed: WarpOpMetrics


def _validate_cache_metadata(cache_state: str, cache_evidence: str) -> None:
    if cache_state not in VALID_CACHE_STATES:
        raise ValueError(
            f"Invalid cache_state {cache_state!r}; expected one of {sorted(VALID_CACHE_STATES)}."
        )
    if not cache_evidence or not cache_evidence.strip():
        raise ValueError("cache_evidence must be a non-empty string.")


@dataclass(frozen=True)
class Tier1Result:
    chunk: WarpProfileMetrics
    metadata: WarpProfileMetrics
    cache_state: CacheState
    cache_evidence: str

    def __post_init__(self) -> None:
        _validate_cache_metadata(self.cache_state, self.cache_evidence)


@dataclass(frozen=True)
class Tier2Result:
    zarr_async_concurrency: int
    icechunk_max_concurrent_requests: int
    fork_merge_workers: int
    incremental_write_mbps: float
    async_parallel_write_mbps: float
    fork_merge_write_mbps: float
    fork_merge_commit_latency_ms: float
    commit_latency_p95_ms: float
    metadata_commits_per_sec: float
    metadata_commit_interval_s: float
    local_stage_mbps: float
    post_hoc_object_count: int
    cache_state: CacheState
    cache_evidence: str

    def __post_init__(self) -> None:
        _validate_cache_metadata(self.cache_state, self.cache_evidence)


@dataclass(frozen=True)
class RunSummary:
    provenance: Provenance
    conformance: ConformanceResult
    tier0: Tier0Result | None = None
    tier1: Tier1Result | None = None
    tier2: Tier2Result | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2, sort_keys=False) + "\n"
