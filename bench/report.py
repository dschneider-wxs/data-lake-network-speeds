"""CLI report generator for Stage 0 paper filter and Stage 2 benchmark comparisons."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from bench.cost_model import (
    evaluate_paper_filter,
    format_paper_filter_markdown,
    load_costs_config,
)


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


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.paper_filter:
        print(
            "Full benchmark run-comparison reporting is not yet implemented (Phase 2). "
            "Run with --paper-filter for the Stage 0 offline feasibility report.",
            file=sys.stderr,
        )
        return 2

    cfg = load_costs_config(args.costs_config)
    report = evaluate_paper_filter(cfg)
    markdown = format_paper_filter_markdown(report)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(markdown, encoding="utf-8")
    else:
        print(markdown)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
