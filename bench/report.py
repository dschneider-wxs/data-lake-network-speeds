"""CLI report generator for Stage 0 paper filter and Stage 2 benchmark comparisons."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from bench.cost_model import (
    evaluate_paper_filter,
    format_paper_filter_markdown,
    load_costs_config,
)
from bench.models import TargetConfig, load_targets_config


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bench-report",
        description="Generate Stage 0 paper-filter or full storage benchmark comparison report.",
    )
    parser.add_argument(
        "--runs-dir",
        type=Path,
        default=Path("results/runs"),
        help="Directory containing immutable per-run JSON summaries (default: results/runs).",
    )
    parser.add_argument(
        "--targets-config",
        type=Path,
        default=Path("config/targets.yaml"),
        help="Path to targets YAML configuration (default: config/targets.yaml).",
    )
    parser.add_argument(
        "--costs-config",
        type=Path,
        default=Path("config/costs.yaml"),
        help="Path to costs YAML configuration (default: config/costs.yaml).",
    )
    parser.add_argument(
        "--paper-filter",
        action="store_true",
        help="Run Stage 0 offline capacity, 3-year TCO, and network feasibility report only.",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Optional file path to write the Markdown report (prints to stdout if omitted).",
    )
    return parser


def load_latest_runs(runs_dir: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Load run JSONs and keep the latest run by started_at_utc per (host, target_id)."""
    latest: dict[tuple[str, str], dict[str, Any]] = {}
    if not runs_dir.exists():
        return latest

    for path in sorted(runs_dir.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        prov = data.get("provenance") or {}
        host = prov.get("host")
        target_id = prov.get("target_id")
        started = prov.get("started_at_utc", "")
        if not host or not target_id:
            continue
        key = (str(host), str(target_id))
        prev = latest.get(key)
        if prev is None or str(started) > str(prev["provenance"].get("started_at_utc", "")):
            latest[key] = data
    return latest


def _fmt_num(val: float | None, fmt: str = ".1f", suffix: str = "") -> str:
    if val is None:
        return "N/A"
    return f"{val:{fmt}}{suffix}"


def _detect_cache_state_mismatch(runs: dict[tuple[str, str], dict[str, Any]]) -> list[str]:
    warnings: list[str] = []
    for tier_key, label in (("tier1", "Tier 1"), ("tier2", "Tier 2")):
        states = {
            run[tier_key]["cache_state"]
            for run in runs.values()
            if isinstance(run.get(tier_key), dict) and run[tier_key].get("cache_state")
        }
        if "warm" in states and ({"cold", "unknown"} & states):
            state_list = ", ".join(sorted(states))
            warnings.append(
                f"WARNING ({label}): Comparing mismatched cache states ({state_list})"
                " — warm NAS/object-store reads may reflect RAM cache rather than disk."
            )
    return warnings


def format_full_report(
    *,
    targets: dict[str, TargetConfig],
    latest_runs: dict[tuple[str, str], dict[str, Any]],
    costs_markdown: str,
) -> str:
    """Render side-by-side conformance, layered performance, office-link, and TCO report."""
    hosts = sorted({host for host, _ in latest_runs})
    target_ids = list(targets.keys())
    for _, tid in latest_runs:
        if tid not in target_ids:
            target_ids.append(tid)

    lines: list[str] = [
        "# Data Lake Storage Benchmark & Decision Report",
        "",
        "## 1. Stage 1 Icechunk Conformance Gate",
        "",
        "| Target | Gateway | Status | Latest Host | Details |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    for tid in target_ids:
        tcfg = targets.get(tid)
        gateway = f"{tcfg.gateway_name} {tcfg.gateway_version}" if tcfg else "unknown"
        matching = [run for (_, rtid), run in latest_runs.items() if rtid == tid]
        if not matching:
            lines.append(f"| `{tid}` | {gateway} | N/A | N/A | No runs recorded |")
            continue
        newest = max(matching, key=lambda r: r["provenance"].get("started_at_utc", ""))
        conf = newest.get("conformance") or {}
        status = "PASS" if conf.get("passed") else "FAIL"
        host = newest["provenance"].get("host", "unknown")
        errs = conf.get("errors") or []
        detail = "All 5 checks passed" if status == "PASS" else "; ".join(errs[:2])
        lines.append(f"| `{tid}` | {gateway} | **{status}** | `{host}` | {detail} |")

    warnings = _detect_cache_state_mismatch(latest_runs)
    if warnings:
        lines.append("")
        for w in warnings:
            lines.append(f"> **{w}**")

    lines.extend(
        [
            "",
            "## 2. Layered Performance Comparison (Latest Run per Host × Target)",
            "",
            "| Host | Target | T0 iperf3 Up/Down (Mbps) | T0 RTT p50/p95 (ms) | "
            "T0 SFTP Up/Down (Mbps) | T1 8MiB Put/Get (MB/s) | T1 32KiB p95 Put/Get (ms) | "
            "T2 Async / Fork-Merge / Stage (MB/s) | T2 Commit p95 (ms) | Cache State |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: | :--- |",
        ]
    )

    if not hosts:
        lines.append("| N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |")
    else:
        for host in hosts:
            for tid in target_ids:
                run = latest_runs.get((host, tid))
                if run is None:
                    lines.append(
                        f"| `{host}` | `{tid}` | N/A | N/A | N/A | N/A | N/A | N/A | N/A | N/A |"
                    )
                    continue
                t0 = run.get("tier0") or {}
                t1 = run.get("tier1") or {}
                t2 = run.get("tier2") or {}

                iperf = (
                    f"{_fmt_num(t0.get('iperf3_upload_mbps'))} / "
                    f"{_fmt_num(t0.get('iperf3_download_mbps'))}"
                    if t0
                    else "N/A"
                )
                rtt = (
                    f"{_fmt_num(t0.get('rtt_p50_ms'))} / {_fmt_num(t0.get('rtt_p95_ms'))} "
                    f"({t0.get('rtt_probe_method', '?')})"
                    if t0
                    else "N/A"
                )
                sftp = (
                    f"{_fmt_num(t0.get('sftp_upload_mbps'))} / "
                    f"{_fmt_num(t0.get('sftp_download_mbps'))}"
                    if t0 and t0.get("sftp_status") == "ok"
                    else ("skipped" if t0 else "N/A")
                )

                t1_chunk = (
                    f"{_fmt_num(t1['chunk']['put']['mbps'])} / "
                    f"{_fmt_num(t1['chunk']['get']['mbps'])}"
                    if t1
                    else "N/A"
                )
                t1_meta = (
                    f"{_fmt_num(t1['metadata']['put']['p95_ms'])} / "
                    f"{_fmt_num(t1['metadata']['get']['p95_ms'])}"
                    if t1
                    else "N/A"
                )
                t2_speed = (
                    f"{_fmt_num(t2.get('async_parallel_write_mbps'))} / "
                    f"{_fmt_num(t2.get('fork_merge_write_mbps'))} / "
                    f"{_fmt_num(t2.get('local_stage_mbps'))}"
                    if t2
                    else "N/A"
                )
                t2_commit = _fmt_num(t2.get("commit_latency_p95_ms")) if t2 else "N/A"
                cache = (
                    f"T1:{t1.get('cache_state', 'N/A')} / T2:{t2.get('cache_state', 'N/A')}"
                    if (t1 or t2)
                    else "N/A"
                )
                lines.append(
                    f"| `{host}` | `{tid}` | {iperf} | {rtt} | {sftp} | "
                    f"{t1_chunk} | {t1_meta} | {t2_speed} | {t2_commit} | {cache} |"
                )

    lines.extend(
        [
            "",
            "## 3. Office-Link Safe Ceiling & RTT Notes",
            "",
            "| Host | Target | Safe Rate (Mbps) | Office RTT Note | Timestamp (UTC) |",
            "| :--- | :--- | ---: | :--- | :--- |",
        ]
    )

    if not latest_runs:
        lines.append("| N/A | N/A | N/A | N/A | N/A |")
    else:
        for (host, tid), run in sorted(latest_runs.items()):
            prov = run["provenance"]
            lines.append(
                f"| `{host}` | `{tid}` | {_fmt_num(prov.get('safe_rate_mbps'))} | "
                f"{prov.get('office_rtt_note') or 'N/A'} | {prov.get('started_at_utc', 'N/A')} |"
            )

    lines.extend(["", "---", "", costs_markdown])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    costs_cfg = load_costs_config(args.costs_config)
    costs_report = evaluate_paper_filter(costs_cfg)
    costs_md = format_paper_filter_markdown(costs_report)

    if args.paper_filter:
        markdown = costs_md
    else:
        targets_cfg = load_targets_config(args.targets_config)
        latest_runs = load_latest_runs(args.runs_dir)
        markdown = format_full_report(
            targets=targets_cfg.targets,
            latest_runs=latest_runs,
            costs_markdown=costs_md,
        )

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(markdown, encoding="utf-8")
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
