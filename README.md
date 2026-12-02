# Data Lake Storage Benchmark

Reproducible benchmark harness and 3-year capacity/TCO analyzer for evaluating unified S3-compatible storage targets (`onprem-nas-seaweedfs`, `hosted-nas-seaweedfs`, and `cloudflare-r2`) across `marvin`, `altair`, `sylvester`, and `l2`.

See [docs/designs/data-lake-storage-benchmark.md](./docs/designs/data-lake-storage-benchmark.md) for the full design and [setup-seaweedfs-wireguard.md](./setup-seaweedfs-wireguard.md) for SeaweedFS + WireGuard provisioning.

## Prerequisites

- **Python** `>=3.12` and [`uv`](https://docs.astral.sh/uv/)
- **Stage 2 host tools** (needed when running live benchmarks):
  - `iperf3`
  - MinIO [`warp`](https://github.com/minio/warp)
  - OpenSSH `sftp` (optional, for Tier 0 SFTP baseline on reachable NAS pathways)

## Setup

`uv run` automatically creates `.venv` and syncs dependencies from [pyproject.toml](./pyproject.toml) on first use (or pre-sync explicitly with `uv sync`).

## Credentials Setup (`.env.local`)

Copy [.env.example](./.env.example) to `.env.local` (gitignored) and populate least-privilege bucket-scoped credentials for the targets you are testing:

```bash
cp .env.example .env.local
```

Variables in `.env.local`:

- `ONPREM_S3_ACCESS_KEY`, `ONPREM_S3_SECRET_KEY`
- `HOSTED_S3_ACCESS_KEY`, `HOSTED_S3_SECRET_KEY`
- `R2_ACCESS_KEY`, `R2_SECRET_KEY`
- `ONPREM_SFTP_USER`, `ONPREM_SFTP_IDENTITY_FILE` *(optional)*
- `HOSTED_SFTP_USER`, `HOSTED_SFTP_IDENTITY_FILE` *(optional)*

Never commit `.env.local` or real secrets.

## Operator Pre-Stage Checklist

Before running live benchmarks against a storage target:

1. **On-prem / Hosted NAS (SeaweedFS):** Follow [setup-seaweedfs-wireguard.md](./setup-seaweedfs-wireguard.md) to stand up `chrislusf/seaweedfs:4.56` over `wg-s3`, create the dedicated `bench-storage` bucket with least-privilege credentials, enforce the volume cap (`-volume.max=10`), and verify the 48-hour lifecycle TTL + 1-day `AbortIncompleteMultipartUpload` rule.
2. **Cloudflare R2:** Provision a dedicated benchmark bucket with a 24–48 hour lifecycle expiration rule (including aborting incomplete multipart uploads) and a bucket-scoped R2 API token.
3. **Maintenance Window:** Run only one compute host at a time against a given target.

## CLI Usage

### Stage 0: Offline Paper Filter (`bench-report`) — *Available Now*

Compute 3-year usable/raw storage projections, side-by-side R2 vs. NAS TCO, and network transfer feasibility from [config/costs.yaml](./config/costs.yaml) without network access or credentials:

```bash
# Print Markdown feasibility report to stdout
uv run bench-report --paper-filter

# Use a custom costs config or write the report to a file
uv run bench-report --paper-filter --costs-config config/costs.yaml --output report.md
```

**Flags for `bench-report`:**

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--paper-filter` | `false` | Run Stage 0 offline capacity, 3-year TCO, and network feasibility report only |
| `--costs-config` | `config/costs.yaml` | Path to 3-year cost and capacity inputs YAML |
| `--targets-config` | `config/targets.yaml` | Path to targets YAML *(used by full comparison report in Phase 2)* |
| `--runs-dir` | `results/runs` | Directory of immutable per-run JSON summaries *(Phase 2)* |
| `--output` | stdout | Optional file path to write the generated Markdown report |

### Stage 1 & Stage 2: Conformance Gate & Layered Benchmarks (`bench-run`) — *Phase 1 & 2*

Once Phases 1–2 are implemented, `bench-run` orchestrates conformance checks and layered Tier 0/1/2 benchmarks:

```bash
# Dry-run config and bounds check (no credentials or network required)
uv run bench-run --target cloudflare-r2 --dry-run

# Stage 1 hard pass/fail Icechunk conformance preflight (<=60s)
uv run bench-run --conformance-only --target hosted-nas-seaweedfs

# Stage 2 full layered benchmark run (during a coordinated maintenance window)
uv run bench-run --target hosted-nas-seaweedfs \
  --office-rtt-note "baseline 12ms, peak 18ms" \
  --safe-rate-mbps 450
```

When running across the office ISP link, monitor office-side external RTT in a second terminal on `marvin` (or an office workstation) with `ping` or `mtr` and press `Ctrl+C` if RTT exceeds `baseline + 20 ms`.

After a run writes its secret-free summary to `results/runs/<timestamp>_<host>_<target>_<sha>_<rand4>.json`, commit and push manually using repo-scoped credentials:

```bash
git add results/runs/
git commit -m "Add benchmark run for <host> -> <target>"
git push
```

## Emergency Cleanup (`SIGKILL` Recovery)

If a run is killed abruptly (`SIGKILL`/OOM) before its cleanup trap runs, purge leftover objects under `bench/` manually (replace endpoint/bucket/env vars for your target):

```bash
AWS_ACCESS_KEY_ID="$HOSTED_S3_ACCESS_KEY" \
AWS_SECRET_ACCESS_KEY="$HOSTED_S3_SECRET_KEY" \
aws --endpoint-url http://10.100.0.2:8333 s3 rm s3://bench-storage/bench/ --recursive
```

## Development & Tests

```bash
# Run Stage 0 cost model tests
uv run pytest tests/test_warp_and_cost_model.py -k cost -v

# Lint and format check
uv run ruff check bench tests
uv run ruff format --check bench tests
```
