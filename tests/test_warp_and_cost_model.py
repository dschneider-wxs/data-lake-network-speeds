"""Unit tests for Stage 0 cost/capacity model (and Phase 2 warp parsing)."""

from __future__ import annotations

from pathlib import Path

import pytest

from bench.cost_model import (
    CLASS_A_OPS_PER_COMMIT,
    DAYS_PER_MONTH,
    CostsConfig,
    DatasetConfig,
    ExistingComputeReference,
    NasConfig,
    NetworkCapsConfig,
    R2Config,
    evaluate_paper_filter,
    format_paper_filter_markdown,
    load_costs_config,
)
from bench.report import format_full_report, load_latest_runs
from bench.report import main as report_main
from bench.tier1_s3 import parse_warp_json

REPO_SAMPLE_COSTS_YAML = """\
dataset:
  baseline_tb: 20.1
  daily_growth_gb: 10.0
  horizon_years: 3
  snapshot_retention_overhead_pct: 10.0
  empirical_chunk_mb: 8.0
  empirical_compression_ratio: 1.0
  monthly_ml_staging_reads_tb: 2.0
  daily_commits: 4

r2:
  storage_usd_per_gb_month: 0.015
  class_a_usd_per_million: 4.50
  class_b_usd_per_million: 0.36
  max_writes_per_sec_per_key: 1

nas_onprem:
  raid_multiplier: 1.33
  min_free_headroom_fraction: 0.20
  current_raw_tb: null
  hardware_3yr_usd: 0.0
  hosting_power_monthly_usd: 0.0
  backup_monthly_usd: 0.0
  ops_monthly_usd: 0.0

nas_hosted:
  raid_multiplier: 1.33
  min_free_headroom_fraction: 0.20
  current_raw_tb: 15.6
  hardware_3yr_usd: 0.0
  hosting_power_monthly_usd: 0.0
  backup_monthly_usd: 0.0
  ops_monthly_usd: 0.0

network_caps:
  office_nominal_mbps: 1000
  office_upload_mbps: 900
  office_download_mbps: 900
  office_monthly_cap_tb: null
  host_ports_mbps:
    altair: 2000
    l2: 500
    sylvester: null

existing_compute_reference:
  altair_monthly_usd: 350
  l2_monthly_usd: 200
  sylvester_monthly_usd: null
"""


def _sample_config(
    *,
    hosted_current_raw_tb: float | None = 15.6,
    onprem_hardware_3yr_usd: float = 0.0,
) -> CostsConfig:
    return CostsConfig(
        dataset=DatasetConfig(
            baseline_tb=20.1,
            daily_growth_gb=10.0,
            horizon_years=3,
            snapshot_retention_overhead_pct=10.0,
            empirical_chunk_mb=8.0,
            empirical_compression_ratio=1.0,
            monthly_ml_staging_reads_tb=2.0,
            daily_commits=4.0,
        ),
        r2=R2Config(
            storage_usd_per_gb_month=0.015,
            class_a_usd_per_million=4.50,
            class_b_usd_per_million=0.36,
            max_writes_per_sec_per_key=1,
        ),
        nas_onprem=NasConfig(
            name="nas_onprem",
            raid_multiplier=1.33,
            min_free_headroom_fraction=0.20,
            current_raw_tb=None,
            hardware_3yr_usd=onprem_hardware_3yr_usd,
            hosting_power_monthly_usd=0.0,
            backup_monthly_usd=0.0,
            ops_monthly_usd=0.0,
        ),
        nas_hosted=NasConfig(
            name="nas_hosted",
            raid_multiplier=1.33,
            min_free_headroom_fraction=0.20,
            current_raw_tb=hosted_current_raw_tb,
            hardware_3yr_usd=0.0,
            hosting_power_monthly_usd=0.0,
            backup_monthly_usd=0.0,
            ops_monthly_usd=0.0,
        ),
        network_caps=NetworkCapsConfig(
            office_nominal_mbps=1000.0,
            office_upload_mbps=900.0,
            office_download_mbps=900.0,
            office_monthly_cap_tb=None,
            host_ports_mbps={"altair": 2000.0, "l2": 500.0, "sylvester": None},
        ),
        existing_compute_reference=ExistingComputeReference(
            altair_monthly_usd=350.0,
            l2_monthly_usd=200.0,
            sylvester_monthly_usd=None,
        ),
    )


def test_cost_model_decimal_tb_growth_and_nas_shortfall() -> None:
    report = evaluate_paper_filter(_sample_config())

    # 20.1 TB + 10 GB/day * 365 * 3 / 1000 = 31.05 TB base; +10% snapshot overhead = 34.155 TB
    assert report.capacity.growth_tb == pytest.approx(10.95)
    assert report.capacity.usable_end_base_tb == pytest.approx(31.05)
    assert report.capacity.usable_end_with_snapshots_tb == pytest.approx(34.155)

    # Required raw TB = 34.155 * 1.33 / (1 - 0.20) = 56.7826875 TB
    expected_raw_tb = 34.155 * 1.33 / 0.80
    assert report.nas_hosted.required_raw_tb == pytest.approx(expected_raw_tb)
    assert report.nas_hosted.current_raw_tb == pytest.approx(15.6)
    assert report.nas_hosted.requires_upgrade is True
    assert report.nas_hosted.capacity_shortfall_tb == pytest.approx(expected_raw_tb - 15.6)
    assert report.nas_hosted.has_placeholder_costs is True

    assert report.nas_onprem.required_raw_tb == pytest.approx(expected_raw_tb)
    assert report.nas_onprem.current_raw_tb is None
    assert report.nas_onprem.requires_upgrade is None
    assert report.nas_onprem.capacity_shortfall_tb is None


def test_cost_model_r2_36_month_storage_and_request_scaling() -> None:
    report = evaluate_paper_filter(_sample_config())

    expected_storage = sum((20100.0 + m * DAYS_PER_MONTH * 10.0) * 1.10 * 0.015 for m in range(36))
    assert report.r2.storage_total_usd == pytest.approx(expected_storage)
    assert report.r2.month0_storage_usd == pytest.approx(20100.0 * 1.10 * 0.015)

    # Class A: 365 * 3 * (10_000 / 8 + 4 * CLASS_A_OPS_PER_COMMIT)
    expected_class_a_ops = 365.0 * 3 * (1250.0 + 4.0 * CLASS_A_OPS_PER_COMMIT)
    assert report.r2.class_a_ops_total == pytest.approx(expected_class_a_ops)
    assert report.r2.class_a_total_usd == pytest.approx((expected_class_a_ops / 1e6) * 4.50)

    # Class B: 36 * (2_000_000 / 8 + 4 * 30.4375)
    expected_class_b_ops = 36 * (250_000.0 + 4.0 * DAYS_PER_MONTH)
    assert report.r2.class_b_ops_total == pytest.approx(expected_class_b_ops)
    assert report.r2.class_b_total_usd == pytest.approx((expected_class_b_ops / 1e6) * 0.36)

    assert report.r2.total_tco_usd == pytest.approx(
        report.r2.storage_total_usd + report.r2.class_a_total_usd + report.r2.class_b_total_usd
    )
    assert report.r2.max_writes_per_sec_per_key == 1
    assert "1 write/sec per key" in report.r2.per_key_write_limit_note


def test_cost_model_nas_tco_and_sufficient_capacity() -> None:
    report = evaluate_paper_filter(
        _sample_config(hosted_current_raw_tb=64.0, onprem_hardware_3yr_usd=4000.0)
    )
    assert report.nas_hosted.requires_upgrade is False
    assert report.nas_hosted.capacity_shortfall_tb == pytest.approx(0.0)
    assert report.nas_onprem.total_tco_usd == pytest.approx(4000.0)
    assert report.nas_onprem.has_placeholder_costs is False


def test_cost_model_nas_stepped_block_rental_scaling(tmp_path: Path) -> None:
    yaml_text = REPO_SAMPLE_COSTS_YAML.replace("daily_growth_gb: 10.0", "daily_growth_gb: 30.0")
    yaml_text = yaml_text.replace(
        "nas_hosted:\n  raid_multiplier: 1.33",
        "nas_hosted:\n  raid_multiplier: 1.0",
    ).replace(
        "  hosting_power_monthly_usd: 0.0\n"
        "  backup_monthly_usd: 0.0\n"
        "  ops_monthly_usd: 0.0\n\n"
        "network_caps:",
        "  hosting_power_monthly_usd: 150.0\n"
        "  storage_block_tb: 10.0\n"
        "  storage_block_monthly_usd: 75.0\n"
        "  scale_blocks_with_growth: true\n"
        "  backup_monthly_usd: 0.0\n"
        "  ops_monthly_usd: 0.0\n\n"
        "network_caps:",
    )
    cfg_path = tmp_path / "costs.yaml"
    cfg_path.write_text(yaml_text, encoding="utf-8")

    report = evaluate_paper_filter(load_costs_config(cfg_path))
    # Year-3 usable (+10% snapshots) = 58.245 TB; with 20% headroom = 72.80625 TB
    assert report.nas_hosted.required_raw_tb == pytest.approx(72.80625)
    # Month 1: 30 TB (3 blocks -> $150 + $225 = $375/mo); Month 36: 80 TB ($150 + $600 = $750/mo)
    assert report.nas_hosted.month0_monthly_usd == pytest.approx(375.0)
    assert report.nas_hosted.final_month_monthly_usd == pytest.approx(750.0)
    assert report.nas_hosted.hosting_power_total_usd == pytest.approx(5400.0)
    assert report.nas_hosted.storage_rental_total_usd == pytest.approx(14850.0)
    assert report.nas_hosted.total_tco_usd == pytest.approx(20250.0)
    assert report.nas_hosted.has_placeholder_costs is False


def test_cost_model_paper_filter_cli_and_markdown(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    costs_path = tmp_path / "costs.yaml"
    costs_path.write_text(REPO_SAMPLE_COSTS_YAML, encoding="utf-8")

    rc = report_main(["--paper-filter", "--costs-config", str(costs_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Stage 0 Paper Filter" in out
    assert "cloudflare-r2" in out
    assert "onprem-nas-seaweedfs" in out
    assert "hosted-nas-seaweedfs" in out
    assert "UPGRADE REQUIRED" in out
    assert "sylvester_port" in out
    assert "TBD" in out

    # Also verify direct formatting matches
    rendered = format_paper_filter_markdown(evaluate_paper_filter(load_costs_config(costs_path)))
    assert rendered.strip() == out.strip()


def test_parse_warp_json_extracts_throughput_and_latencies() -> None:
    sample_warp = {
        "v": 2,
        "total": {
            "throughput": {
                "measure_duration_millis": 2000,
                "bytes": 100_000_000.0,
                "ops": 200,
            },
            "requests_by_client": {
                "c1": [
                    {
                        "single_sized_requests": {
                            "dur_median_millis": 5.5,
                            "dur_90_millis": 8.2,
                            "dur_99_millis": 12.4,
                        }
                    }
                ]
            },
        },
        "by_op_type": {
            "PUT": {
                "throughput": {
                    "measure_duration_millis": 4000,
                    "bytes": 320_000_000.0,
                    "ops": 40,
                },
                "requests_by_client": {
                    "c1": [
                        {
                            "single_sized_requests": {
                                "dur_median_millis": 10.0,
                                "dur_95_millis": 14.5,
                                "dur_99_millis": 19.0,
                            }
                        }
                    ]
                },
            }
        },
    }

    put_metrics = parse_warp_json(sample_warp, op_name="put")
    assert put_metrics.mbps == pytest.approx(80.0)
    assert put_metrics.ops_per_sec == pytest.approx(10.0)
    assert put_metrics.p50_ms == pytest.approx(10.0)
    assert put_metrics.p95_ms == pytest.approx(14.5)
    assert put_metrics.p99_ms == pytest.approx(19.0)
    assert put_metrics.latency_source == "exact"

    # Mixed / total falls back to dur_90_millis when dur_95_millis is absent
    total_metrics = parse_warp_json(sample_warp)
    assert total_metrics.mbps == pytest.approx(50.0)
    assert total_metrics.ops_per_sec == pytest.approx(100.0)
    assert total_metrics.p50_ms == pytest.approx(5.5)
    assert total_metrics.p95_ms == pytest.approx(8.2)
    assert total_metrics.p99_ms == pytest.approx(12.4)
    assert total_metrics.latency_source == "exact"

    # Mixed workload with multi_sized_requests in total falls back to weighted by_op_type
    mixed_warp = {
        "v": 2,
        "total": {
            "throughput": {"measure_duration_millis": 1000, "bytes": 50_000_000.0, "ops": 100},
            "requests_by_client": {"c1": [{"multi_sized_requests": {"requests": 100}}]},
        },
        "by_op_type": {
            "GET": {
                "requests_by_client": {
                    "c1": [
                        {
                            "single_sized_requests": {
                                "requests": 75,
                                "dur_median_millis": 10.0,
                                "dur_90_millis": 20.0,
                                "dur_99_millis": 30.0,
                            }
                        }
                    ]
                }
            },
            "PUT": {
                "requests_by_client": {
                    "c1": [
                        {
                            "single_sized_requests": {
                                "requests": 25,
                                "dur_median_millis": 50.0,
                                "dur_90_millis": 60.0,
                                "dur_99_millis": 70.0,
                            }
                        }
                    ]
                }
            },
        },
    }
    mixed_metrics = parse_warp_json(mixed_warp)
    assert mixed_metrics.p50_ms == pytest.approx(20.0)
    assert mixed_metrics.p95_ms == pytest.approx(30.0)
    assert mixed_metrics.p99_ms == pytest.approx(40.0)
    assert mixed_metrics.latency_source == "estimated"


def test_report_deduplicates_latest_run_and_flags_cache_mismatch(tmp_path: Path) -> None:
    import json

    from bench.models import TargetConfig

    def _write_run(
        filename: str,
        *,
        started: str,
        host: str,
        target_id: str,
        cache_state: str,
        put_mbps: float,
    ) -> None:
        payload = {
            "provenance": {
                "run_id": filename,
                "started_at_utc": started,
                "ended_at_utc": started,
                "host": host,
                "target_id": target_id,
                "gateway_name": "seaweedfs",
                "gateway_version": "4.56",
                "git_sha": "abc1234",
                "git_dirty": False,
                "office_rtt_note": None,
                "safe_rate_mbps": None,
            },
            "conformance": {"passed": True, "errors": []},
            "tier0": None,
            "tier1": {
                "chunk": {
                    "put": {
                        "mbps": put_mbps,
                        "ops_per_sec": 10.0,
                        "p50_ms": 5.0,
                        "p95_ms": 8.0,
                        "p99_ms": 12.0,
                    },
                    "get": {
                        "mbps": put_mbps * 1.5,
                        "ops_per_sec": 15.0,
                        "p50_ms": 4.0,
                        "p95_ms": 7.0,
                        "p99_ms": 10.0,
                    },
                    "mixed": {
                        "mbps": put_mbps,
                        "ops_per_sec": 12.0,
                        "p50_ms": 5.0,
                        "p95_ms": 8.0,
                        "p99_ms": 12.0,
                    },
                },
                "metadata": {
                    "put": {
                        "mbps": 5.0,
                        "ops_per_sec": 150.0,
                        "p50_ms": 2.0,
                        "p95_ms": 4.0,
                        "p99_ms": 6.0,
                    },
                    "get": {
                        "mbps": 6.0,
                        "ops_per_sec": 180.0,
                        "p50_ms": 1.5,
                        "p95_ms": 3.0,
                        "p99_ms": 5.0,
                    },
                    "mixed": {
                        "mbps": 5.5,
                        "ops_per_sec": 160.0,
                        "p50_ms": 2.0,
                        "p95_ms": 4.0,
                        "p99_ms": 6.0,
                    },
                },
                "cache_state": cache_state,
                "cache_evidence": "test evidence",
            },
            "tier2": None,
        }
        (tmp_path / filename).write_text(json.dumps(payload), encoding="utf-8")

    # Two runs for (altair, hosted-nas-seaweedfs): newer one (200.0 MB/s) must win
    _write_run(
        "older.json",
        started="2026-12-01T10:00:00Z",
        host="altair",
        target_id="hosted-nas-seaweedfs",
        cache_state="warm",
        put_mbps=50.0,
    )
    _write_run(
        "newer.json",
        started="2026-12-02T10:00:00Z",
        host="altair",
        target_id="hosted-nas-seaweedfs",
        cache_state="warm",
        put_mbps=200.0,
    )
    _write_run(
        "r2.json",
        started="2026-12-02T11:00:00Z",
        host="altair",
        target_id="cloudflare-r2",
        cache_state="unknown",
        put_mbps=120.0,
    )

    latest = load_latest_runs(tmp_path)
    assert len(latest) == 2
    assert latest[("altair", "hosted-nas-seaweedfs")]["tier1"]["chunk"]["put"]["mbps"] == 200.0

    targets = {
        "hosted-nas-seaweedfs": TargetConfig(
            target_id="hosted-nas-seaweedfs",
            endpoint_url="http://10.100.0.1:8333",
            bucket="bench-storage",
            region="us-east-1",
            force_path_style=True,
            access_key_env="HOSTED_S3_ACCESS_KEY",
            secret_key_env="HOSTED_S3_SECRET_KEY",
            gateway_name="seaweedfs",
            gateway_version="4.56",
        ),
        "cloudflare-r2": TargetConfig(
            target_id="cloudflare-r2",
            endpoint_url="https://example.r2.cloudflarestorage.com",
            bucket="bench-storage",
            region="auto",
            force_path_style=False,
            access_key_env="R2_ACCESS_KEY",
            secret_key_env="R2_SECRET_KEY",
            gateway_name="cloudflare-r2",
            gateway_version="managed",
        ),
        "onprem-nas-seaweedfs": TargetConfig(
            target_id="onprem-nas-seaweedfs",
            endpoint_url="http://10.100.0.2:8333",
            bucket="bench-storage",
            region="us-east-1",
            force_path_style=True,
            access_key_env="ONPREM_S3_ACCESS_KEY",
            secret_key_env="ONPREM_S3_SECRET_KEY",
            gateway_name="seaweedfs",
            gateway_version="4.56",
        ),
    }

    md = format_full_report(targets=targets, latest_runs=latest, costs_markdown="# Costs")
    assert "200.0 / 300.0" in md
    assert "50.0 /" not in md
    assert "WARNING (Tier 1): Comparing mismatched cache states" in md
    assert "| `onprem-nas-seaweedfs` | seaweedfs 4.56 | N/A | N/A | No runs recorded |" in md
