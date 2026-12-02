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
from bench.report import main as report_main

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
