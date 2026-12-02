"""Phase 1 unit tests for schemas, secret scrubbing, filenames, and CleanupRegistry."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from bench.models import (
    ConformanceResult,
    Provenance,
    RunSummary,
    TargetConfig,
    Tier1Result,
    Tier2Result,
    WarpOpMetrics,
    WarpProfileMetrics,
)
from bench.run import main as run_main
from bench.safety import (
    CleanupRegistry,
    build_boto3_s3_client,
    generate_run_filename,
    scrub_and_write_json,
)


def _sample_summary(*, note: str | None = None) -> RunSummary:
    return RunSummary(
        provenance=Provenance(
            run_id="20261202T190000Z_abc123",
            started_at_utc="2026-12-02T19:00:00Z",
            ended_at_utc="2026-12-02T19:00:12Z",
            host="altair",
            target_id="hosted-nas-seaweedfs",
            gateway_name="seaweedfs",
            gateway_version="4.56",
            git_sha="deadbee",
            git_dirty=False,
            tool_versions={"python": "3.12.3", "icechunk": "2.4.1", "zarr": "3.4.2"},
            office_rtt_note=note,
            safe_rate_mbps=None,
        ),
        conformance=ConformanceResult(
            passed=True,
            if_none_match=True,
            if_match=True,
            byte_range=True,
            multipart_etag=True,
            icechunk_conflict=True,
            errors=[],
        ),
    )


def test_run_summary_serialization_and_cache_evidence_validation() -> None:
    summary = _sample_summary()
    parsed = json.loads(summary.to_json())
    assert parsed["provenance"]["host"] == "altair"
    assert parsed["conformance"]["passed"] is True
    assert parsed["tier0"] is None

    op = WarpOpMetrics(mbps=100.0, ops_per_sec=12.5, p50_ms=5.0, p95_ms=10.0, p99_ms=15.0)
    profile = WarpProfileMetrics(put=op, get=op, mixed=op)

    with pytest.raises(ValueError, match="cache_evidence"):
        Tier1Result(chunk=profile, metadata=profile, cache_state="warm", cache_evidence="   ")

    with pytest.raises(ValueError, match="cache_state"):
        Tier2Result(
            zarr_async_concurrency=128,
            icechunk_max_concurrent_requests=256,
            fork_merge_workers=4,
            incremental_write_mbps=10.0,
            async_parallel_write_mbps=50.0,
            fork_merge_write_mbps=80.0,
            fork_merge_commit_latency_ms=120.0,
            commit_latency_p95_ms=150.0,
            metadata_commits_per_sec=0.8,
            metadata_commit_interval_s=1.2,
            local_stage_mbps=90.0,
            post_hoc_object_count=100,
            cache_state="invalid",  # type: ignore[arg-type]
            cache_evidence="controlled test",
        )


def test_generate_run_filename_format() -> None:
    name = generate_run_filename(
        started_at_utc="2026-12-02T19:00:00Z",
        host="altair",
        target_id="hosted-nas-seaweedfs",
        git_sha="abc1234",
    )
    assert re.fullmatch(
        r"20261202T190000Z_altair_hosted-nas-seaweedfs_abc1234_[0-9a-f]{4}\.json", name
    )


def test_secret_scrubber_rejects_secrets_and_ignores_short_or_empty(tmp_path: Path) -> None:
    # Active secret (>=8 chars) leaked into a note must fail and refuse to write.
    leaked = _sample_summary(note="oops supersecretvalue123 leaked")
    with pytest.raises(RuntimeError, match="active credential value"):
        scrub_and_write_json(leaked, tmp_path, ["supersecretvalue123"])
    assert list(tmp_path.iterdir()) == []

    # AWS access key pattern must fail even if not passed in secret_values.
    aws_leak = _sample_summary(note="key AKIAIOSFODNN7EXAMPLE")
    with pytest.raises(RuntimeError, match="credential pattern"):
        scrub_and_write_json(aws_leak, tmp_path, [])
    assert list(tmp_path.iterdir()) == []

    # Key=value secret pattern must fail.
    kv_leak = _sample_summary(note="token=abc123")
    with pytest.raises(RuntimeError, match="credential pattern"):
        scrub_and_write_json(kv_leak, tmp_path, [])
    assert list(tmp_path.iterdir()) == []

    # Empty and short (<8 chars) values must not falsely block a clean summary.
    clean = _sample_summary(note="baseline 12ms, peak 16ms")
    dest = scrub_and_write_json(clean, tmp_path, ["", "   ", "altair", "12ms", None])
    assert dest.exists()
    assert json.loads(dest.read_text(encoding="utf-8"))["conformance"]["passed"] is True


def test_cleanup_registry_paginated_delete_multipart_abort_and_local_paths(
    tmp_path: Path,
) -> None:
    class FakeS3Client:
        def __init__(self) -> None:
            self.deleted_batches: list[list[str]] = []
            self.aborted: list[tuple[str, str]] = []

        def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
            token = kwargs.get("ContinuationToken")
            if token is None:
                return {
                    "Contents": [{"Key": f"bench/run1/k{i}"} for i in range(1200)],
                    "IsTruncated": True,
                    "NextContinuationToken": "page2",
                }
            return {
                "Contents": [{"Key": "bench/run1/last"}],
                "IsTruncated": False,
            }

        def delete_objects(self, **kwargs: Any) -> dict[str, Any]:
            keys = [obj["Key"] for obj in kwargs["Delete"]["Objects"]]
            self.deleted_batches.append(keys)
            return {}

        def list_multipart_uploads(self, **kwargs: Any) -> dict[str, Any]:
            if kwargs.get("KeyMarker") is None:
                return {
                    "Uploads": [{"Key": "bench/run1/mp1", "UploadId": "u1"}],
                    "IsTruncated": True,
                    "NextKeyMarker": "bench/run1/mp1",
                    "NextUploadIdMarker": "u1",
                }
            return {
                "Uploads": [{"Key": "bench/run1/mp2", "UploadId": "u2"}],
                "IsTruncated": False,
            }

        def abort_multipart_upload(self, **kwargs: Any) -> dict[str, Any]:
            self.aborted.append((kwargs["Key"], kwargs["UploadId"]))
            return {}

    fake_s3 = FakeS3Client()
    temp_file = tmp_path / "temp.bin"
    temp_file.write_bytes(b"data")
    temp_dir = tmp_path / "scratch"
    temp_dir.mkdir()
    (temp_dir / "inner.npy").write_bytes(b"arr")

    registry = CleanupRegistry()
    registry.register_s3_prefix(fake_s3, "bench-storage", "bench/run1/")
    registry.register_local_path(temp_file)
    registry.register_local_path(temp_dir)

    errors = registry.cleanup()
    assert errors == []
    # Page 1 (1200 keys) -> batches of 1000 + 200; Page 2 -> batch of 1
    assert [len(b) for b in fake_s3.deleted_batches] == [1000, 200, 1]
    assert fake_s3.aborted == [("bench/run1/mp1", "u1"), ("bench/run1/mp2", "u2")]
    assert not temp_file.exists()
    assert not temp_dir.exists()


def test_build_boto3_s3_client_configures_checksums_and_path_style(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TEST_S3_KEY", "testaccesskey")
    monkeypatch.setenv("TEST_S3_SECRET", "testsecretkey")
    cfg = TargetConfig(
        target_id="hosted-nas-seaweedfs",
        endpoint_url="http://10.100.0.1:8333",
        bucket="bench-storage",
        region="us-east-1",
        force_path_style=True,
        access_key_env="TEST_S3_KEY",
        secret_key_env="TEST_S3_SECRET",
        gateway_name="seaweedfs",
        gateway_version="4.56",
    )
    client = build_boto3_s3_client(cfg)
    client_cfg = client._client_config
    assert client_cfg.request_checksum_calculation == "when_required"
    assert client_cfg.response_checksum_validation == "when_required"
    assert client_cfg.s3 == {"addressing_style": "path"}


def test_bench_run_dry_run_needs_no_credentials(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    targets_yaml = tmp_path / "targets.yaml"
    targets_yaml.write_text(
        """\
targets:
  cloudflare-r2:
    endpoint_url: "https://example.r2.cloudflarestorage.com"
    bucket: "bench-storage"
    region: "auto"
    force_path_style: false
    access_key_env: "UNSET_R2_ACCESS"
    secret_key_env: "UNSET_R2_SECRET"
    gateway_name: "cloudflare-r2"
    gateway_version: "managed"
    crosses_office_link_hosts: ["marvin"]
benchmark:
  iperf3_duration_s: 15
  iperf3_streams: 4
  sftp_file_mib: 256
  warp_chunk_size: "8MiB"
  warp_meta_size: "32KiB"
  warp_duration_s: 20
  warp_concurrency: 16
  zarr_async_concurrency: 128
  icechunk_max_concurrent_requests: 256
  incremental_chunks: 8
  async_parallel_chunks: 64
  fork_merge_workers: 4
  fork_merge_chunks: 64
  metadata_commits: 10
  metadata_commit_interval_s: 1.2
  max_duration_s: 600
  max_bytes_gb: 10.0
""",
        encoding="utf-8",
    )
    rc = run_main(["--target", "cloudflare-r2", "--targets-config", str(targets_yaml), "--dry-run"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Dry run" in out
    assert "cloudflare-r2" in out
