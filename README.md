# Data Lake Storage Benchmark

Reproducible benchmark harness and 3-year capacity/TCO analyzer for evaluating unified S3-compatible storage targets (`onprem-nas-seaweedfs`, `hosted-nas-seaweedfs`, and `cloudflare-r2`) across `marvin`, `altair`, `sylvester`, and `l2`.

See [docs/designs/data-lake-storage-benchmark.md](./docs/designs/data-lake-storage-benchmark.md) for the full design and [setup-seaweedfs-wireguard.md](./setup-seaweedfs-wireguard.md) for SeaweedFS + WireGuard provisioning.

## Prerequisites

- **Python** `>=3.12` and [`uv`](https://docs.astral.sh/uv/)
- **Stage 2 host tools** (needed when running live benchmarks):
  - `docker` (used to run `quay.io/minio/aistor/warp:v1.8.2` with `--network host`)
  - `iperf3`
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

1. **On-prem / Hosted NAS (SeaweedFS):** Follow [setup-seaweedfs-wireguard.md](./setup-seaweedfs-wireguard.md) to stand up `chrislusf/seaweedfs:4.56` over `wg-s3`, create the dedicated `bench-storage` bucket with least-privilege credentials, enforce the volume cap (`-volume.max=10`), and verify the 48-hour lifecycle TTL + 1-day `AbortIncompleteMultipartUpload` rule. For Tier 0 `iperf3` benchmarks, ensure `iperf3 -s` is running on the storage host and TCP `5201` is allowed on `wg-s3` (`sudo ufw allow in on wg-s3 to <HOST_WG_IP> port 5201 proto tcp`)—if port `5201` is blocked, remote clients time out on Tier 0 `iperf3` even though S3 (`8333`) succeeds.
2. **Cloudflare R2:** Provision a dedicated benchmark bucket with a 24–48 hour lifecycle expiration rule (including aborting incomplete multipart uploads) and a bucket-scoped R2 API token.
3. **Maintenance Window:** Run only one compute host at a time against a given target.

## CLI Usage

### Stage 0 & Decision Report (`bench-report`)

Compute 3-year usable/raw storage projections, side-by-side R2 vs. NAS TCO, and network transfer feasibility from [config/costs.yaml](./config/costs.yaml), or generate the full side-by-side benchmark comparison across `results/runs/*.json`:

```bash
# Stage 0 offline paper filter only (no network or credentials required)
uv run bench-report --paper-filter

# Full benchmark & 3-year TCO decision report across results/runs/
uv run bench-report

# Write report to a file
uv run bench-report --output report.md
```

**Flags for `bench-report`:**

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--paper-filter` | `false` | Run Stage 0 offline capacity, 3-year TCO, and network feasibility report only |
| `--costs-config` | `config/costs.yaml` | Path to 3-year cost and capacity inputs YAML |
| `--targets-config` | `config/targets.yaml` | Path to targets YAML |
| `--runs-dir` | `results/runs` | Directory of immutable per-run JSON summaries |
| `--output` | stdout | Optional file path to write the generated Markdown report |

### Stage 1 & Stage 2: Conformance Gate & Layered Benchmarks (`bench-run`)

`bench-run` orchestrates Stage 1 conformance checks and Stage 2 Tier 0/1/2 benchmarks:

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

**Flags for `bench-run`:**

| Flag | Default | Description |
| :--- | :--- | :--- |
| `--target` | *(required)* | Target ID from `config/targets.yaml` (`onprem-nas-seaweedfs`, `hosted-nas-seaweedfs`, `cloudflare-r2`) |
| `--targets-config` | `config/targets.yaml` | Path to targets YAML configuration |
| `--host` | `socket.gethostname()` | Compute host label recorded in run provenance |
| `--conformance-only` | `false` | Run Stage 1 Icechunk S3 conformance gate only (<=60s) and exit |
| `--dry-run` | `false` | Validate config and print planned stages/bounds without credentials or network access |
| `--max-duration` | `benchmark.max_duration_s` (`600`) | Override maximum overall run duration in seconds |
| `--max-bytes` | `benchmark.max_bytes_gb` (`10.0`) | Override maximum transfer bound in GB |
| `--skip-tier0` | `false` | Skip Tier 0 (`iperf3`, RTT ping/TCP, and SFTP baseline) checks |
| `--allow-dirty` | `false` | Allow running with uncommitted changes in the git working tree (still records `git_dirty: true`) |
| `--cache-state` | auto (`warm`) | Explicit `cache_state` override (`warm`, `cold`, or `unknown`) for controlled tests; requires `--cache-evidence` |
| `--cache-evidence` | `None` | Evidence string explaining how `--cache-state` was verified (required when `--cache-state` is set) |
| `--office-rtt-note` | `None` | Operator-recorded office-side RTT observation saved in provenance and Section 3 of `bench-report` |
| `--safe-rate-mbps` | `None` | Highest safe office-link throughput in Mbps: caps Tier 0 `iperf3 -b` and records the ceiling in provenance and `bench-report` |
| `--results-dir` | `results/runs` | Directory to write immutable, secret-scrubbed per-run JSON summaries |

**Exit codes for `bench-run`:** `0` success, `1` config/git/CLI validation error, `2` Stage 1 conformance gate failed, `3` Stage 2 error or timeout.

After a run writes its secret-free summary to `results/runs/<timestamp>_<host>_<target>_<sha>_<rand4>.json`, commit and push manually using repo-scoped credentials:

```bash
git add results/runs/
git commit -m "Add benchmark run for <host> -> <target>"
git push
```

## Interpreting Report Metrics

`bench-report` separates the stack into layers so you can tell whether a bottleneck is the network path (Tier 0), the S3 gateway / storage backend (Tier 1), or Icechunk/Zarr + client local disk (Tier 2):

| Section / Metric | Unit | What It Measures | How to Interpret |
| :--- | :--- | :--- | :--- |
| **Stage 1 Conformance** | `PASS` / `FAIL` | `If-None-Match: *`, `If-Match: <etag>`, byte-range `206`, `5 MiB + 1 KiB` multipart ETag + SHA-256, and concurrent `icechunk.ConflictError` | Hard technical gate. Any `FAIL` means the target is unsafe for concurrent Icechunk writes. |
| **T0 `iperf3` Up/Down** | Mbps | Raw TCP wire ceiling over the network/WireGuard path | Upper bound on network throughput. Large drop from T0 to T1 points to S3 gateway or disk overhead rather than the link. |
| **T0 RTT p50 / p95** | ms | Round-trip latency (`icmp` ping or `tcp` connect fallback) | High RTT disproportionately slows small metadata/commit calls (`32 KiB`, Icechunk commits) compared to bulk chunk transfers. |
| **T0 SFTP Up/Down** | Mbps | Single-stream SSH-encrypted file copy (`256 MiB` random file) | Non-S3 reference on reachable NAS paths (not an upper bound for parallel S3). `skipped` on R2 or when SFTP env vars are unset. |
| **T1 `8MiB` Put/Get** | MB/s | Raw S3 throughput for Zarr chunk-sized objects (`warp`, reads into RAM) | Isolates S3 gateway + storage throughput from client local disk. Compare `Get` against `Cache State` — `warm` NAS reads can reflect RAM page cache rather than disk. |
| **T1 `32KiB` p95 Put/Get** | ms | 95th-percentile latency for Icechunk manifest/snapshot-sized objects | Lower is better for metadata-heavy workloads and frequent commits; over WAN this tracks `RTT + gateway overhead`. |
| **T2 Async / Fork-Merge / Stage** | MB/s | Icechunk/Zarr single-session parallel write (`512 MiB`), 4-worker `fork`/`merge` archive write (`512 MiB`), and local ML batch staging (`512 MiB` read to local NVMe) | Real end-to-end workload speeds. Comparing **Stage** against **T1 `8MiB` Get** shows whether client local disk or Icechunk/Zarr overhead is the bottleneck. |
| **T2 Commit p95** | ms | 95th-percentile Icechunk snapshot commit latency (paced at `1.2s` to avoid R2's 1 write/sec per-key limit) | Measures snapshot/manifest commit overhead independently of bulk data movement. |
| **Cache State** | `warm` / `cold` / `unknown` | Whether reads occurred immediately after writes in the same run (`warm`) or under unknown/cold cache conditions | Avoid comparing a `warm` RAM-cached NAS read directly against a `cold`/`unknown` target; `bench-report` emits a warning when mismatched states appear. |
| **Office-Link Safe Rate & RTT Note** | Mbps / text | Operator-recorded highest transfer rate that kept office external RTT acceptable | Quantifies how fast cross-office transfers can run without degrading office internet responsiveness. |
| **Stage 0 Required Upfront Raw TB** | TB (decimal) | Year-3 usable capacity (baseline + daily growth + snapshot overhead) scaled by RAID parity and free-space headroom | Upfront raw NAS capacity needed without running out of space over the horizon; flags shortfalls against `current_raw_tb`. |
| **Stage 0 3-Year Total TCO** | USD | 36-month R2 storage + analytical Class A/B request fees vs. NAS hardware + hosting/power + backup + ops | Side-by-side 3-year cost comparison (fill placeholder `$0` NAS quotes in `config/costs.yaml` for a full comparison). |
| **Stage 0 Network Transfer Feasibility** | min / hr | Wire-speed lower bounds for daily growth and monthly ML staging at each link's nominal port speed | Best-case transfer times at 100% link utilization; scale by observed T2 throughput for realistic transfer durations. |

`bench-run` records Tier 1 latency confidence in run JSON (`latency_source`): `exact` when warp provides a single direct summary, and `estimated` when values are merged (for example `mixed` totals reconstructed from `by_op_type`).

### Key Comparisons to Watch

- **T0 `iperf3` (Mbps ÷ 8) vs. T1 `8MiB Put/Get` (MB/s):** Shows whether the S3 gateway (SeaweedFS/R2), NAS storage backend, or WireGuard/tunnel overhead is leaving network bandwidth on the table.
- **T1 `8MiB Get` vs. T2 `Stage`:** Shows how much raw S3 read throughput translates into real local ML batch staging on GPU/compute hosts (`marvin`, `sylvester`), isolating client local NVMe or Zarr/Icechunk overhead.
- **T1 `8MiB Put` vs. T2 `Async` / `Fork-Merge`:** Shows Icechunk/Zarr write overhead and whether multi-process `fork`/`merge` outperforms single-session async writes on that target.
- **T0 `RTT p95` vs. T1 `32KiB p95` vs. T2 `Commit p95`:** Separates unavoidable WAN round-trip latency from S3 gateway and Icechunk manifest/commit overhead.
- **T0 `SFTP` vs. T1 `8MiB Put/Get` (NAS targets):** Sanity-checks SeaweedFS S3 throughput against plain single-stream encrypted file transfer over the same network path.
- **Cross-target reads vs. `Cache State`:** Always check `Cache State` before comparing read speeds across targets—a `warm` NAS read can reflect RAM page cache rather than uncached disk or R2.
- **Measured `T2` throughput + `Office-Link Safe Rate` vs. Stage 0 TCO:** Weighs realistic transfer times (and office-link impact) directly against 3-year storage TCO and upfront raw NAS capacity requirements.

## Emergency Cleanup (`SIGKILL` Recovery)

If a run is killed abruptly (`SIGKILL`/OOM) before its cleanup trap runs, purge leftover objects under `bench/` manually (replace endpoint/bucket/env vars for your target):

```bash
AWS_ACCESS_KEY_ID="$HOSTED_S3_ACCESS_KEY" \
AWS_SECRET_ACCESS_KEY="$HOSTED_S3_SECRET_KEY" \
aws --endpoint-url http://10.100.0.1:8333 s3 rm s3://bench-storage/bench/ --recursive
```

## Development & Tests

```bash
# Run unit tests
uv run pytest tests/ -v

# Lint and format check
uv run ruff check bench tests
uv run ruff format --check bench tests
```
