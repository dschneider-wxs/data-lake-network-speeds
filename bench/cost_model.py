"""Stage 0 paper filter and 3-year capacity/TCO model (decimal TB/GB/MB units)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DAYS_PER_YEAR = 365.0
DAYS_PER_MONTH = 30.4375
MONTHS_PER_YEAR = 12
GB_PER_TB = 1000.0
MB_PER_GB = 1000.0
MB_PER_TB = 1_000_000.0
# Approximate Icechunk metadata writes per commit (manifest + snapshot + branch ref update).
CLASS_A_OPS_PER_COMMIT = 3.0


@dataclass(frozen=True)
class DatasetConfig:
    baseline_tb: float
    daily_growth_gb: float
    horizon_years: int
    snapshot_retention_overhead_pct: float
    empirical_chunk_mb: float
    empirical_compression_ratio: float
    monthly_ml_staging_reads_tb: float
    daily_commits: float


@dataclass(frozen=True)
class R2Config:
    storage_usd_per_gb_month: float
    class_a_usd_per_million: float
    class_b_usd_per_million: float
    max_writes_per_sec_per_key: int


@dataclass(frozen=True)
class NasConfig:
    name: str
    raid_multiplier: float
    min_free_headroom_fraction: float
    current_raw_tb: float | None
    hardware_3yr_usd: float
    hosting_power_monthly_usd: float
    backup_monthly_usd: float
    ops_monthly_usd: float
    storage_block_tb: float | None = None
    storage_block_monthly_usd: float | None = None
    scale_blocks_with_growth: bool = False


@dataclass(frozen=True)
class NetworkCapsConfig:
    office_nominal_mbps: float
    office_upload_mbps: float
    office_download_mbps: float
    office_monthly_cap_tb: float | None
    host_ports_mbps: dict[str, float | None]


@dataclass(frozen=True)
class ExistingComputeReference:
    altair_monthly_usd: float | None
    l2_monthly_usd: float | None
    sylvester_monthly_usd: float | None


@dataclass(frozen=True)
class CostsConfig:
    dataset: DatasetConfig
    r2: R2Config
    nas_onprem: NasConfig
    nas_hosted: NasConfig
    network_caps: NetworkCapsConfig
    existing_compute_reference: ExistingComputeReference


@dataclass(frozen=True)
class CapacityProjection:
    horizon_years: int
    horizon_months: int
    baseline_tb: float
    growth_tb: float
    usable_end_base_tb: float
    usable_end_with_snapshots_tb: float


@dataclass(frozen=True)
class NasAnalysis:
    name: str
    required_raw_tb: float
    current_raw_tb: float | None
    capacity_shortfall_tb: float | None
    requires_upgrade: bool | None
    hardware_usd: float
    storage_rental_total_usd: float
    hosting_power_total_usd: float
    backup_total_usd: float
    ops_total_usd: float
    total_tco_usd: float
    has_placeholder_costs: bool
    month0_monthly_usd: float | None = None
    final_month_monthly_usd: float | None = None


@dataclass(frozen=True)
class R2Analysis:
    month0_storage_usd: float
    final_month_storage_usd: float
    storage_total_usd: float
    class_a_ops_total: float
    class_b_ops_total: float
    class_a_total_usd: float
    class_b_total_usd: float
    total_tco_usd: float
    max_writes_per_sec_per_key: int
    per_key_write_limit_note: str


@dataclass(frozen=True)
class LinkTransferEstimate:
    link_name: str
    bandwidth_mbps: float | None
    daily_growth_minutes: float | None
    monthly_staging_hours: float | None


@dataclass(frozen=True)
class PaperFilterReport:
    config: CostsConfig
    capacity: CapacityProjection
    r2: R2Analysis
    nas_onprem: NasAnalysis
    nas_hosted: NasAnalysis
    network_estimates: list[LinkTransferEstimate]


def _validate_config(cfg: CostsConfig) -> None:
    ds = cfg.dataset
    if ds.baseline_tb < 0 or ds.daily_growth_gb < 0:
        raise ValueError("Dataset baseline_tb and daily_growth_gb must be non-negative.")
    if ds.horizon_years <= 0:
        raise ValueError("Dataset horizon_years must be positive.")
    if ds.snapshot_retention_overhead_pct < 0:
        raise ValueError("Dataset snapshot_retention_overhead_pct must be non-negative.")
    if ds.empirical_chunk_mb <= 0:
        raise ValueError("Dataset empirical_chunk_mb must be positive.")
    if ds.empirical_compression_ratio <= 0:
        raise ValueError("Dataset empirical_compression_ratio must be positive.")

    for nas in (cfg.nas_onprem, cfg.nas_hosted):
        if nas.raid_multiplier < 1.0:
            raise ValueError(f"{nas.name}.raid_multiplier must be >= 1.0.")
        if not (0.0 <= nas.min_free_headroom_fraction < 1.0):
            raise ValueError(f"{nas.name}.min_free_headroom_fraction must be in [0, 1).")
        if nas.storage_block_tb is not None and nas.storage_block_tb <= 0:
            raise ValueError(f"{nas.name}.storage_block_tb must be positive.")
        if nas.storage_block_monthly_usd is not None and nas.storage_block_monthly_usd < 0:
            raise ValueError(f"{nas.name}.storage_block_monthly_usd must be non-negative.")


def _parse_nas(name: str, raw: dict[str, Any]) -> NasConfig:
    current = raw.get("current_raw_tb")
    block_tb = raw.get("storage_block_tb")
    block_usd = raw.get("storage_block_monthly_usd")
    return NasConfig(
        name=name,
        raid_multiplier=float(raw["raid_multiplier"]),
        min_free_headroom_fraction=float(raw["min_free_headroom_fraction"]),
        current_raw_tb=None if current is None else float(current),
        hardware_3yr_usd=float(raw["hardware_3yr_usd"]),
        hosting_power_monthly_usd=float(raw["hosting_power_monthly_usd"]),
        backup_monthly_usd=float(raw["backup_monthly_usd"]),
        ops_monthly_usd=float(raw["ops_monthly_usd"]),
        storage_block_tb=None if block_tb is None else float(block_tb),
        storage_block_monthly_usd=None if block_usd is None else float(block_usd),
        scale_blocks_with_growth=bool(raw.get("scale_blocks_with_growth", False)),
    )


def load_costs_config(path: str | Path) -> CostsConfig:
    """Load and validate config/costs.yaml."""
    raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    ds = raw["dataset"]
    r2 = raw["r2"]
    net = raw["network_caps"]
    ref = raw["existing_compute_reference"]

    cfg = CostsConfig(
        dataset=DatasetConfig(
            baseline_tb=float(ds["baseline_tb"]),
            daily_growth_gb=float(ds["daily_growth_gb"]),
            horizon_years=int(ds["horizon_years"]),
            snapshot_retention_overhead_pct=float(ds["snapshot_retention_overhead_pct"]),
            empirical_chunk_mb=float(ds["empirical_chunk_mb"]),
            empirical_compression_ratio=float(ds["empirical_compression_ratio"]),
            monthly_ml_staging_reads_tb=float(ds["monthly_ml_staging_reads_tb"]),
            daily_commits=float(ds["daily_commits"]),
        ),
        r2=R2Config(
            storage_usd_per_gb_month=float(r2["storage_usd_per_gb_month"]),
            class_a_usd_per_million=float(r2["class_a_usd_per_million"]),
            class_b_usd_per_million=float(r2["class_b_usd_per_million"]),
            max_writes_per_sec_per_key=int(r2["max_writes_per_sec_per_key"]),
        ),
        nas_onprem=_parse_nas("nas_onprem", raw["nas_onprem"]),
        nas_hosted=_parse_nas("nas_hosted", raw["nas_hosted"]),
        network_caps=NetworkCapsConfig(
            office_nominal_mbps=float(net["office_nominal_mbps"]),
            office_upload_mbps=float(net["office_upload_mbps"]),
            office_download_mbps=float(net["office_download_mbps"]),
            office_monthly_cap_tb=(
                None
                if net.get("office_monthly_cap_tb") is None
                else float(net["office_monthly_cap_tb"])
            ),
            host_ports_mbps={
                host: None if speed is None else float(speed)
                for host, speed in net["host_ports_mbps"].items()
            },
        ),
        existing_compute_reference=ExistingComputeReference(
            altair_monthly_usd=(
                None if ref.get("altair_monthly_usd") is None else float(ref["altair_monthly_usd"])
            ),
            l2_monthly_usd=(
                None if ref.get("l2_monthly_usd") is None else float(ref["l2_monthly_usd"])
            ),
            sylvester_monthly_usd=(
                None
                if ref.get("sylvester_monthly_usd") is None
                else float(ref["sylvester_monthly_usd"])
            ),
        ),
    )
    _validate_config(cfg)
    return cfg


def _analyze_nas(nas: NasConfig, ds: DatasetConfig, capacity: CapacityProjection) -> NasAnalysis:
    required_raw_tb = (
        capacity.usable_end_with_snapshots_tb
        * nas.raid_multiplier
        / (1.0 - nas.min_free_headroom_fraction)
    )
    if nas.current_raw_tb is None:
        shortfall_tb = None
        requires_upgrade = None
    else:
        shortfall_tb = max(0.0, required_raw_tb - nas.current_raw_tb)
        requires_upgrade = nas.current_raw_tb < required_raw_tb

    months = capacity.horizon_months
    hosting_power_total = months * nas.hosting_power_monthly_usd
    backup_total = months * nas.backup_monthly_usd
    ops_total = months * nas.ops_monthly_usd

    fixed_monthly = nas.hosting_power_monthly_usd + nas.backup_monthly_usd + nas.ops_monthly_usd
    storage_rental_total = 0.0
    month0_monthly: float | None = None
    final_month_monthly: float | None = None

    if nas.storage_block_tb is not None and nas.storage_block_monthly_usd is not None:
        if nas.scale_blocks_with_growth:
            baseline_gb = ds.baseline_tb * GB_PER_TB
            snapshot_factor = 1.0 + ds.snapshot_retention_overhead_pct / 100.0
            monthly_rentals = []
            for m in range(months):
                usable_tb = (
                    (baseline_gb + m * DAYS_PER_MONTH * ds.daily_growth_gb)
                    * snapshot_factor
                    / GB_PER_TB
                )
                needed_tb = usable_tb * nas.raid_multiplier / (1.0 - nas.min_free_headroom_fraction)
                blocks = math.ceil(needed_tb / nas.storage_block_tb)
                monthly_rentals.append(blocks * nas.storage_block_monthly_usd)
            storage_rental_total = sum(monthly_rentals)
            month0_monthly = fixed_monthly + monthly_rentals[0]
            final_month_monthly = fixed_monthly + monthly_rentals[-1]
        else:
            blocks = math.ceil(required_raw_tb / nas.storage_block_tb)
            monthly_rental = blocks * nas.storage_block_monthly_usd
            storage_rental_total = months * monthly_rental
            month0_monthly = fixed_monthly + monthly_rental
            final_month_monthly = month0_monthly

    total_tco = (
        nas.hardware_3yr_usd + storage_rental_total + hosting_power_total + backup_total + ops_total
    )
    has_placeholder = total_tco == 0.0

    return NasAnalysis(
        name=nas.name,
        required_raw_tb=required_raw_tb,
        current_raw_tb=nas.current_raw_tb,
        capacity_shortfall_tb=shortfall_tb,
        requires_upgrade=requires_upgrade,
        hardware_usd=nas.hardware_3yr_usd,
        storage_rental_total_usd=storage_rental_total,
        hosting_power_total_usd=hosting_power_total,
        backup_total_usd=backup_total,
        ops_total_usd=ops_total,
        total_tco_usd=total_tco,
        has_placeholder_costs=has_placeholder,
        month0_monthly_usd=month0_monthly,
        final_month_monthly_usd=final_month_monthly,
    )


def _analyze_r2(ds: DatasetConfig, r2: R2Config, capacity: CapacityProjection) -> R2Analysis:
    baseline_gb = ds.baseline_tb * GB_PER_TB
    snapshot_factor = 1.0 + ds.snapshot_retention_overhead_pct / 100.0
    monthly_costs = [
        (baseline_gb + m * DAYS_PER_MONTH * ds.daily_growth_gb)
        * snapshot_factor
        * r2.storage_usd_per_gb_month
        for m in range(capacity.horizon_months)
    ]
    storage_total = sum(monthly_costs)

    total_days = DAYS_PER_YEAR * ds.horizon_years
    daily_chunks_written = (ds.daily_growth_gb * MB_PER_GB) / ds.empirical_chunk_mb
    class_a_ops_total = total_days * (
        daily_chunks_written + ds.daily_commits * CLASS_A_OPS_PER_COMMIT
    )

    monthly_chunks_read = (ds.monthly_ml_staging_reads_tb * MB_PER_TB) / ds.empirical_chunk_mb
    monthly_commit_reads = ds.daily_commits * DAYS_PER_MONTH
    class_b_ops_total = capacity.horizon_months * (monthly_chunks_read + monthly_commit_reads)

    class_a_total = (class_a_ops_total / 1_000_000.0) * r2.class_a_usd_per_million
    class_b_total = (class_b_ops_total / 1_000_000.0) * r2.class_b_usd_per_million
    total_tco = storage_total + class_a_total + class_b_total

    return R2Analysis(
        month0_storage_usd=monthly_costs[0],
        final_month_storage_usd=monthly_costs[-1],
        storage_total_usd=storage_total,
        class_a_ops_total=class_a_ops_total,
        class_b_ops_total=class_b_ops_total,
        class_a_total_usd=class_a_total,
        class_b_total_usd=class_b_total,
        total_tco_usd=total_tco,
        max_writes_per_sec_per_key=r2.max_writes_per_sec_per_key,
        per_key_write_limit_note=(
            f"Cloudflare R2 limits writes to {r2.max_writes_per_sec_per_key} write/sec per key "
            "(pace Icechunk branch-ref commits >=1.2s apart to avoid throttling)."
        ),
    )


def _estimate_link(
    link_name: str, bandwidth_mbps: float | None, ds: DatasetConfig
) -> LinkTransferEstimate:
    if bandwidth_mbps is None or bandwidth_mbps <= 0:
        return LinkTransferEstimate(
            link_name=link_name,
            bandwidth_mbps=bandwidth_mbps,
            daily_growth_minutes=None,
            monthly_staging_hours=None,
        )
    # Decimal units: 1 GB = 8,000 Mb; 1 TB = 8,000,000 Mb.
    daily_growth_seconds = (ds.daily_growth_gb * 8000.0) / bandwidth_mbps
    monthly_staging_seconds = (ds.monthly_ml_staging_reads_tb * 8_000_000.0) / bandwidth_mbps
    return LinkTransferEstimate(
        link_name=link_name,
        bandwidth_mbps=bandwidth_mbps,
        daily_growth_minutes=daily_growth_seconds / 60.0,
        monthly_staging_hours=monthly_staging_seconds / 3600.0,
    )


def evaluate_paper_filter(cfg: CostsConfig) -> PaperFilterReport:
    """Compute Stage 0 capacity, 3-year TCO, and network transfer feasibility."""
    ds = cfg.dataset
    horizon_months = ds.horizon_years * MONTHS_PER_YEAR
    growth_tb = (ds.daily_growth_gb * DAYS_PER_YEAR * ds.horizon_years) / GB_PER_TB
    usable_end_base_tb = ds.baseline_tb + growth_tb
    usable_end_with_snapshots_tb = usable_end_base_tb * (
        1.0 + ds.snapshot_retention_overhead_pct / 100.0
    )
    capacity = CapacityProjection(
        horizon_years=ds.horizon_years,
        horizon_months=horizon_months,
        baseline_tb=ds.baseline_tb,
        growth_tb=growth_tb,
        usable_end_base_tb=usable_end_base_tb,
        usable_end_with_snapshots_tb=usable_end_with_snapshots_tb,
    )

    r2 = _analyze_r2(ds, cfg.r2, capacity)
    nas_onprem = _analyze_nas(cfg.nas_onprem, ds, capacity)
    nas_hosted = _analyze_nas(cfg.nas_hosted, ds, capacity)

    net = cfg.network_caps
    estimates = [
        _estimate_link("office_upload (marvin -> remote)", net.office_upload_mbps, ds),
        _estimate_link("office_download (remote -> marvin)", net.office_download_mbps, ds),
    ]
    for host, speed in net.host_ports_mbps.items():
        estimates.append(_estimate_link(f"{host}_port", speed, ds))

    return PaperFilterReport(
        config=cfg,
        capacity=capacity,
        r2=r2,
        nas_onprem=nas_onprem,
        nas_hosted=nas_hosted,
        network_estimates=estimates,
    )


def _fmt_usd(val: float) -> str:
    return f"${val:,.2f}"


def _fmt_nas_capacity_status(nas: NasAnalysis) -> str:
    if nas.current_raw_tb is None:
        return f"Current raw TB unknown (need >= {nas.required_raw_tb:.2f} TB raw)"
    if nas.requires_upgrade:
        return (
            f"UPGRADE REQUIRED: {nas.current_raw_tb:.1f} TB current < "
            f"{nas.required_raw_tb:.2f} TB required (shortfall {nas.capacity_shortfall_tb:.2f} TB)"
        )
    return f"Sufficient ({nas.current_raw_tb:.1f} TB >= {nas.required_raw_tb:.2f} TB)"


def _fmt_nas_row(target_id: str, nas: NasAnalysis) -> str:
    storage_or_hw = nas.hardware_usd + nas.storage_rental_total_usd
    recurring = nas.hosting_power_total_usd + nas.backup_total_usd + nas.ops_total_usd
    if nas.has_placeholder_costs:
        note = "Placeholder $0 quotes — fill config/costs.yaml"
    elif nas.month0_monthly_usd is not None and nas.final_month_monthly_usd is not None:
        note = (
            f"Month 1: {_fmt_usd(nas.month0_monthly_usd)}/mo, "
            f"Final month: {_fmt_usd(nas.final_month_monthly_usd)}/mo "
            f"(server + stepped NAS blocks; excludes off-site backup/ops if $0)"
        )
    else:
        note = "Includes hosting/power, backup, ops"
    return (
        f"| `{target_id}` | {nas.required_raw_tb:.2f} TB | "
        f"{_fmt_nas_capacity_status(nas)} | "
        f"{_fmt_usd(storage_or_hw)} | "
        f"{_fmt_usd(recurring)} | "
        f"{_fmt_usd(nas.total_tco_usd)} | "
        f"{note} |"
    )


def format_paper_filter_markdown(report: PaperFilterReport) -> str:
    """Render Stage 0 paper-filter results as a Markdown report."""
    cap = report.capacity
    ds = report.config.dataset
    r2 = report.r2
    onprem = report.nas_onprem
    hosted = report.nas_hosted
    net = report.config.network_caps
    ref = report.config.existing_compute_reference
    monthly_cap_str = (
        "unmetered / none known"
        if net.office_monthly_cap_tb is None
        else f"{net.office_monthly_cap_tb:.1f} TB"
    )

    lines: list[str] = [
        f"# Stage 0 Paper Filter: {cap.horizon_years}-Year Capacity, Cost & Network Feasibility",
        "",
        "Units: decimal TB/GB/MB (1 TB = 1000 GB). Side-by-side comparison only (no hard "
        "disqualification thresholds).",
        "",
        "## Dataset Growth Projection",
        "",
        f"- **Baseline usable:** {cap.baseline_tb:.2f} TB",
        f"- **Daily growth:** {ds.daily_growth_gb:.1f} GB/day "
        f"(+{cap.growth_tb:.2f} TB over {cap.horizon_years} years)",
        f"- **Year-{cap.horizon_years} usable (base):** {cap.usable_end_base_tb:.2f} TB",
        f"- **Year-{cap.horizon_years} usable (+{ds.snapshot_retention_overhead_pct:.0f}% "
        f"Icechunk snapshot overhead):** {cap.usable_end_with_snapshots_tb:.2f} TB",
        f"- **Empirical chunk size / compression:** {ds.empirical_chunk_mb:.1f} MB / "
        f"{ds.empirical_compression_ratio:.2f}x",
        "",
        f"## {cap.horizon_years}-Year Storage Capacity & TCO Comparison",
        "",
        "| Target | Required Upfront Raw TB | Capacity Status | "
        f"{cap.horizon_years}-Year Storage / Hardware | "
        f"{cap.horizon_years}-Year Recurring / Ops / Requests | "
        f"{cap.horizon_years}-Year Total TCO | Notes |",
        "| :--- | ---: | :--- | ---: | ---: | ---: | :--- |",
        (
            f"| `cloudflare-r2` | N/A (managed) | Elastic | "
            f"{_fmt_usd(r2.storage_total_usd)} | "
            f"{_fmt_usd(r2.class_a_total_usd + r2.class_b_total_usd)} | "
            f"{_fmt_usd(r2.total_tco_usd)} | "
            f"Month 1: {_fmt_usd(r2.month0_storage_usd)}, "
            f"Month {cap.horizon_months}: {_fmt_usd(r2.final_month_storage_usd)}; "
            f"Class A: {r2.class_a_ops_total / 1e6:.2f}M ({_fmt_usd(r2.class_a_total_usd)}), "
            f"Class B: {r2.class_b_ops_total / 1e6:.2f}M ({_fmt_usd(r2.class_b_total_usd)}) |"
        ),
        _fmt_nas_row("onprem-nas-seaweedfs", onprem),
        _fmt_nas_row("hosted-nas-seaweedfs", hosted),
        "",
        f"> **R2 Rate-Limit Note:** {r2.per_key_write_limit_note}",
        "",
        "## Network Transfer Feasibility (Wire-Speed Lower Bounds)",
        "",
        f"- **Office ISP nominal / measured:** {net.office_nominal_mbps:.0f} Mbps nominal "
        f"({net.office_upload_mbps:.0f} Mbps up / {net.office_download_mbps:.0f} Mbps down), "
        f"monthly cap: {monthly_cap_str}",
        "",
        "| Link / Host Port | Bandwidth (Mbps) | "
        f"Daily Growth ({ds.daily_growth_gb:.0f} GB) | "
        f"Monthly ML Staging ({ds.monthly_ml_staging_reads_tb:.1f} TB) |",
        "| :--- | ---: | ---: | ---: |",
    ]

    for est in report.network_estimates:
        if est.bandwidth_mbps is None:
            lines.append(f"| `{est.link_name}` | TBD | TBD | TBD |")
        else:
            lines.append(
                f"| `{est.link_name}` | {est.bandwidth_mbps:.0f} | "
                f"{est.daily_growth_minutes:.2f} min | {est.monthly_staging_hours:.2f} hr |"
            )

    def _fmt_opt_monthly(val: float | None) -> str:
        return "TBD" if val is None else f"{_fmt_usd(val)}/mo"

    lines.extend(
        [
            "",
            "## Existing Compute Cost Reference (Excluded from Storage TCO)",
            "",
            f"- `altair` (GTHost, includes current 2 × 7.8 TB attached NAS): "
            f"{_fmt_opt_monthly(ref.altair_monthly_usd)}",
            f"- `l2` (GTHost testbed): {_fmt_opt_monthly(ref.l2_monthly_usd)}",
            f"- `sylvester` (Bluehost GPU): {_fmt_opt_monthly(ref.sylvester_monthly_usd)}",
            "",
        ]
    )
    return "\n".join(lines)
