"""Top-level CLI runner for Stage 1 conformance gate and Stage 2 layered benchmarks."""

from __future__ import annotations

import argparse
import os
import secrets
import socket
import sys
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv

from bench.conformance import run_conformance
from bench.models import Provenance, RunSummary, load_targets_config
from bench.safety import (
    CleanupRegistry,
    check_git_state,
    collect_tool_versions,
    scrub_and_write_json,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bench-run",
        description="Run Stage 1 Icechunk conformance gate and Stage 2 storage benchmarks.",
    )
    parser.add_argument(
        "--target",
        required=True,
        help="Target ID from config/targets.yaml (e.g., hosted-nas-seaweedfs).",
    )
    parser.add_argument(
        "--targets-config",
        type=Path,
        default=Path("config/targets.yaml"),
        help="Path to targets YAML configuration (default: config/targets.yaml).",
    )
    parser.add_argument(
        "--host",
        default=socket.gethostname(),
        help="Compute host label recorded in provenance (default: socket.gethostname()).",
    )
    parser.add_argument(
        "--conformance-only",
        action="store_true",
        help="Run Stage 1 Icechunk S3 conformance gate only (<=60s).",
    )
    parser.add_argument(
        "--max-duration",
        type=int,
        default=None,
        help="Override maximum run duration in seconds.",
    )
    parser.add_argument(
        "--max-bytes",
        type=float,
        default=None,
        help="Override maximum transfer bound in GB.",
    )
    parser.add_argument(
        "--skip-tier0",
        action="store_true",
        help="Skip Tier 0 network/SFTP checks (Phase 2).",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="Allow running with uncommitted changes in the git working tree.",
    )
    parser.add_argument(
        "--cache-state",
        choices=("warm", "cold", "unknown"),
        default=None,
        help="Explicit cache_state override for controlled tests (Phase 2).",
    )
    parser.add_argument(
        "--cache-evidence",
        default=None,
        help="Required evidence string when overriding --cache-state (Phase 2).",
    )
    parser.add_argument(
        "--office-rtt-note",
        default=None,
        help="Operator-recorded office-side RTT observation.",
    )
    parser.add_argument(
        "--safe-rate-mbps",
        type=float,
        default=None,
        help="Operator-recorded highest safe office-link throughput in Mbps.",
    )
    parser.add_argument(
        "--results-dir",
        type=Path,
        default=Path("results/runs"),
        help="Directory to write immutable per-run JSON summaries (default: results/runs).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate config and print planned stages/bounds without credentials or network.",
    )
    return parser


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _active_secrets_for_target(target_access_env: str, target_secret_env: str) -> list[str]:
    return [
        val
        for env_name in (target_access_env, target_secret_env)
        if (val := os.environ.get(env_name, "").strip())
    ]


def main(argv: list[str] | None = None) -> int:
    load_dotenv(".env.local", override=False)
    args = build_parser().parse_args(argv)

    cfg = load_targets_config(args.targets_config)
    if args.target not in cfg.targets:
        valid = ", ".join(sorted(cfg.targets))
        print(f"Unknown target {args.target!r}. Valid targets: {valid}", file=sys.stderr)
        return 1

    target_cfg = cfg.targets[args.target]
    max_duration = (
        args.max_duration if args.max_duration is not None else cfg.benchmark.max_duration_s
    )
    max_bytes = args.max_bytes if args.max_bytes is not None else cfg.benchmark.max_bytes_gb

    if args.dry_run:
        print(f"Dry run for host={args.host} target={target_cfg.target_id}")
        print(f"  Endpoint:   {target_cfg.endpoint_url} (bucket={target_cfg.bucket})")
        print(f"  Gateway:    {target_cfg.gateway_name} {target_cfg.gateway_version}")
        print(f"  Crosses office link: {target_cfg.crosses_office_link(args.host)}")
        print(f"  Bounds:     max_duration={max_duration}s, max_bytes={max_bytes} GB")
        print("  Stages:")
        print("    1. Stage 1 Icechunk S3 conformance gate (<=60s)")
        if not args.conformance_only:
            print("    2. Stage 2 Tier 0/1/2 benchmarks (implemented in Phase 2)")
        return 0

    try:
        git_sha, git_dirty = check_git_state(allow_dirty=args.allow_dirty)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    started_at = _utc_now_iso()
    run_id = f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}_{secrets.token_hex(3)}"
    cleanup = CleanupRegistry()
    cleanup.install_handlers()

    try:
        conformance = run_conformance(target_cfg, run_id, cleanup)
    finally:
        cleanup_errors = cleanup.cleanup()
        for err in cleanup_errors:
            print(f"Cleanup warning: {err}", file=sys.stderr)

    ended_at = _utc_now_iso()
    provenance = Provenance(
        run_id=run_id,
        started_at_utc=started_at,
        ended_at_utc=ended_at,
        host=args.host,
        target_id=target_cfg.target_id,
        gateway_name=target_cfg.gateway_name,
        gateway_version=target_cfg.gateway_version,
        git_sha=git_sha,
        git_dirty=git_dirty,
        tool_versions=collect_tool_versions(),
        office_rtt_note=args.office_rtt_note,
        safe_rate_mbps=args.safe_rate_mbps,
    )
    summary = RunSummary(provenance=provenance, conformance=conformance)

    secrets_to_scrub = _active_secrets_for_target(
        target_cfg.access_key_env, target_cfg.secret_key_env
    )
    written_path = scrub_and_write_json(summary, args.results_dir, secrets_to_scrub)

    status_label = "PASS" if conformance.passed else "FAIL"
    print(f"Stage 1 conformance [{target_cfg.target_id}]: {status_label}")
    print(
        f"  if_none_match={conformance.if_none_match} "
        f"if_match={conformance.if_match} "
        f"byte_range={conformance.byte_range} "
        f"multipart_etag={conformance.multipart_etag} "
        f"icechunk_conflict={conformance.icechunk_conflict}"
    )
    for err in conformance.errors:
        print(f"  error: {err}", file=sys.stderr)
    print(f"Wrote run summary: {written_path}")

    if not conformance.passed:
        return 2
    if args.conformance_only:
        return 0

    print(
        "Stage 2 layered benchmarks are not yet implemented (Phase 2). "
        "Re-run with --conformance-only for Stage 1 preflight.",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
