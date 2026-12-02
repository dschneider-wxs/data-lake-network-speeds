# Data Lake Storage Location Benchmark & Decision Experiment

*   **Author:** dschneider-wxs
*   **Status:** Proposed
*   **Date:** 2026-12-01

--------------------------------------------------------------------------------

## Overview

We need to choose one unified S3-compatible storage target for a ~20.1 TB data lake—20 TB of IMERG (Integrated Multi-satellitE Retrievals for GPM) and SatWeave machine-learning (ML) datasets currently stored on `marvin`, plus ~100 GB of weather forecast data on `altair`—growing at roughly 10 GB/day (~3.65 TB/year). Four compute servers will read and write this store across two network locations:

*   `marvin`: on-prem GPU server (same office network as the on-prem NAS; office ISP is symmetrical 1 Gbps, ~900/900 Mbps measured over Ethernet, no known data caps)
*   `sylvester`: hosted GPU server on Bluehost (network speed and cost TBD)
*   `altair`: hosted general compute server on GTHost ($350/month, 2 Gbit/s unmetered), with the hosted NAS attached directly (currently 2 × 7.8 TB drives included in `altair`'s monthly cost)
*   `l2`: hosted testbed server on GTHost for public-facing applications and data ($200/month, 500 Mbit/s unmetered)

The data lake primarily uses Zarr/Icechunk for regular incremental writes, batch archive parallel writes, and local batch staging before ML training loops. GeoParquet (cloud-native columnar geospatial vector format), Mapbox Vector Tiles (MVT), and public data serving are future workloads under consideration.

Three S3-compatible storage targets are under evaluation:

1.  On-prem NAS fronted by a self-hosted [SeaweedFS](https://github.com/seaweedfs/seaweedfs) S3 gateway
2.  Hosted NAS fronted by a self-hosted SeaweedFS S3 gateway
3.  Cloudflare R2 bucket

This document designs a lightweight, reproducible, git-backed benchmark runner and 3-year capacity and total cost of ownership (TCO) analysis workflow stored in this repository. It runs one compute server at a time against each storage target during coordinated maintenance windows, stores compact secret-free run summaries in git, and produces a comparison of storage space, 3-year cost, Icechunk correctness, workload speed, and office-link impact.

## The Problem

Currently, the 20.1 TB dataset is split across `marvin` and `altair`, and compute is split across an office LAN (`marvin`), two GTHost servers (`altair`, `l2`), and one Bluehost server (`sylvester`). Choosing a unified storage location by guesswork or by a single ad-hoc file copy carries four specific risks:

1.  **Icechunk commit incompatibility:** Icechunk relies on S3 conditional `PutObject` headers (`If-None-Match: *` and `If-Match: <etag>`) for atomic commits. If a self-hosted S3 gateway ignores or mishandles those headers, multi-writer Icechunk can corrupt metadata or fail silently regardless of raw throughput.
2.  **Office-link saturation:** Moving terabytes between GTHost compute servers and an on-prem NAS hits fixed office ISP upload limits and WAN latency, potentially degrading interactive office network traffic.
3.  **Confounded or misleading measurements:** A small transfer to a NAS can be served from NAS RAM cache rather than disk, zero-filled payloads can compress away, and end-to-end Zarr timings mix five separate bottlenecks (network path, S3 gateway overhead, NAS disk vs. RAM cache, client local disk, and client library settings).
4.  **Hidden 3-year cost and capacity cliffs:** Cloudflare R2 has $0 egress, but 20.1 TB costs ~$302/month at the 20.1 TB baseline (+~$55/month per year) plus per-request Class A (write/list, $4.50/M) and Class B (read, $0.36/M) fees that scale with chunk count, along with a 1 write/sec per-key limit. A NAS requires ~40–50 TB of raw capacity upfront (20.1 TB baseline + 3-year growth + RAID parity + 20% headroom) plus separate backups, hosting/power, hardware replacement, and ongoing S3 gateway and TLS maintenance.

The proposed solution applies a fast offline paper filter for ISP limits and 3-year costs first, runs a mandatory pass/fail Icechunk conformance gate on each target, measures layered performance (wire ceiling, raw S3 primitives, and Zarr/Icechunk + local ML staging) one server at a time with upfront payload/duration caps and office-side latency monitoring, and feeds empirical dataset parameters into a 3-year cost and decision report.

## Goals

*   **Gate on Icechunk S3 conformance:** Verify `If-None-Match: *`, `If-Match: <etag>`, byte-range `GetObject`, multipart ETag consistency, and concurrent `icechunk` conflict detection as a hard pass/fail check on each candidate target before running throughput benchmarks.
*   **Measure layered performance without confounding variables:** Separate network wire ceiling, raw S3 primitives, and Zarr/Icechunk plus local ML batch staging across `marvin`, `altair`, `sylvester`, and `l2`, while explicitly recording cache state (`warm`, `cold`, or `unknown`) with supporting evidence.
*   **Quantify office-link impact safely:** Measure cross-WAN throughput using stepped rate/concurrency caps paired with office-side RTT/packet-loss monitoring (`ping`/`mtr`) so transfers stop before office connectivity degrades past a configured ceiling.
*   **Model 3-year storage capacity and total cost:** Combine offline-sampled dataset chunk sizes and compression ratios with analytical S3 Class A/B request scaling (spot-checked against post-hoc object counts) and 20.1 TB baseline + 10 GB/day growth to compare R2 against on-prem and hosted NAS (raw capacity, RAID headroom, backups, hosting, and ops overhead).
*   **Keep results reproducible, compact, and secret-free in git:** Store immutable per-run JSON summaries with provenance metadata (git SHA, dirty check, tool and gateway versions, cache state, time window) while excluding raw traces and credentials from git tracking, and generate a repeatable side-by-side comparison report.
*   **Protect live systems and existing data:** Isolate all benchmark traffic from the production 20 TB IMERG/SatWeave dataset and live workloads using dedicated benchmark buckets, least-privilege keys, NAS quotas, upfront duration/byte caps, best-effort trap-based cleanup (including aborting incomplete multipart uploads), and 24–48 hour bucket lifecycle expiration.

## Non-Goals

*   Building a full AWS/S3 cloud-native compute and storage stack.
*   Streaming ML training mini-batches directly from remote storage over WAN (training loops stage batches to local disk first).
*   Running full-scale 20 TB test transfers or building continuous long-term benchmark monitoring infrastructure.
*   Running coordinated 4-server simultaneous throughput contention tests in Phase 1 (a brief multi-host contention smoke check on the finalist is deferred until after a winner is chosen, prior to migration).
*   Benchmarking GeoParquet range reads, MVT tile workloads, or public CDN serving layers (noted as future considerations rather than active Phase 1 tests).
*   Automating SeaweedFS S3 gateway deployment, TLS/tunnel setup, or NAS/R2 bucket provisioning (these are manual operator pre-stage prerequisites).
*   Executing the 20 TB production data migration itself.

## Open Questions

The following operational inputs remain unresolved and should be filled in as available (there are no pre-agreed hard thresholds for disqualifying a target; Stage 1 Icechunk conformance is the only technical pass/fail gate, and the report presents side-by-side tradeoffs for team decision-making):

*   **Question 1 (Remaining cost & hardware baselines):** `altair`'s attached NAS (2 × 7.8 TB drives, 15.6 TB raw, included in `altair`'s $350/month) is sufficient for benchmarking the hosted-NAS pathway, but smaller than the 20.1 TB baseline dataset. Remaining unknowns: `sylvester`'s Bluehost network speed/cost, GTHost custom-build / drive-upgrade pricing for >=40–50 TB raw on `altair` (or a dedicated GTHost storage server), and rough 3-year on-prem NAS hardware/backup costs.
*   **Question 2 (Remaining WireGuard / SeaweedFS provisioning):** WireGuard (`wg-s3`) and SeaweedFS (`chrislusf/seaweedfs:4.56`, `/mnt/b/dominik/seaweedfs`, endpoint `http://10.100.0.2:8333`) are live on `altair` with confirmed connectivity from `marvin`, `sylvester`, and `l2` (documented in [setup-seaweedfs-wireguard.md](../../setup-seaweedfs-wireguard.md)). Remaining setup: standing up the on-prem NAS SeaweedFS endpoint over WireGuard.

## Critical User Journeys (CUJs)

### CUJ 1: Preflight Icechunk Conformance Gate

*   **Given**: A candidate S3 target is provisioned with a dedicated benchmark bucket, least-privilege credentials in local environment variables, and a 24–48 hour lifecycle expiration rule.
*   **When**: The operator runs the conformance preflight (`bench-run --conformance-only`) from a compute host.
*   **Then**: Within a 60-second timeout, the runner tests `If-None-Match: *`, `If-Match: <etag>`, byte-range `GetObject`, multipart ETag consistency, and concurrent `icechunk` conflict detection, writes a secret-free pass/fail JSON summary, and exits non-zero (blocking Stage 2) if any check fails.

### CUJ 2: Safe Layered Benchmark Run from a Compute Host

*   **Given**: The candidate target passed CUJ 1, a coordinated maintenance window is active, and no other compute host is running benchmarks against that target.
*   **When**: The operator runs the uniform benchmark suite against the target.
*   **Then**: The runner executes Tier 0 (wire ceiling, RTT, and 1 SFTP baseline test per reachable NAS pathway), Tier 1 (raw S3 primitives via MinIO `warp`), and Tier 2 (Zarr/Icechunk writes/reads and local ML batch staging) within upfront payload/duration caps; tags `cache_state` (`warm`, `cold`, or `unknown`) with evidence; performs best-effort cleanup of temporary objects, SFTP files, and incomplete multipart uploads on exit or interrupt; and writes an immutable per-run JSON summary locally to `results/runs/`.

### CUJ 3: Office-Link Saturation Safety Probe

*   **Given**: A remote host (`altair`, `l2`, or `sylvester`) is transferring data to/from the on-prem NAS (or `marvin` is transferring to/from a remote target) during a maintenance window, and an operator is watching office-side external RTT (`ping`/`mtr` from `marvin` or an office workstation).
*   **When**: The operator steps transfer rate/concurrency caps (`iperf3 -b`, MinIO `warp --concurrent`) upward across maintenance-window runs (for example, 25%, 50%, 75% of office ISP capacity).
*   **Then**: If office-side external RTT or packet loss degrades past an acceptable interactive level (for example, `+20 ms` over baseline as an operator reference), the operator halts the transfer (`Ctrl+C`, triggering cleanup), records the observed RTT delta and highest safe throughput ceiling in the run summary (`--office-rtt-note` / `--safe-rate-mbps`), and leaves office connectivity usable.

### CUJ 4: 3-Year Cost & Decision Comparison Report

*   **Given**: Immutable per-run JSON summaries from `marvin`, `altair`, `sylvester`, and `l2` are committed in the repository alongside paper-filter network and hardware/hosting cost inputs in `config/costs.yaml`.
*   **When**: The operator runs `bench-report` (or `bench-report --paper-filter` offline before running benchmarks).
*   **Then**: The tool outputs a side-by-side comparison of Icechunk conformance (`PASS`/`FAIL`), per-host layered throughput/latency (flagging any mismatched `cache_state` comparisons), office-link headroom, and 3-year total cost and raw capacity requirements for team review.

## Technical Plan (Architecture)

### System Overview & Target Matrix

The benchmark harness is a thin Python orchestration wrapper around off-the-shelf network and S3 measurement tools (`iperf3`, `sftp`, and [MinIO `warp`](https://github.com/minio/warp)) plus a focused `icechunk`/`zarr` workload script. It evaluates single-location storage targets only—no hybrid read-through cache is included in Phase 1. NAS targets are scoped to SeaweedFS only (with [RustFS](https://github.com/rustfs/rustfs) deferred as a fallback only if SeaweedFS fails Stage 1 conformance), with the exact SeaweedFS version pinned in run provenance:

| Target ID | Storage Backend | S3 Gateway | Network Location / Endpoint | SFTP Pathway Test |
| :--- | :--- | :--- | :--- | :--- |
| `onprem-nas-seaweedfs` | On-prem NAS | SeaweedFS (`4.56` pinned) | Office LAN (WireGuard `wg-s3`) | Yes if SSH reachable (1 upload + download per host) |
| `hosted-nas-seaweedfs` | Hosted NAS attached to `altair` (2 × 7.8 TB currently; upgrade required for 20.1 TB prod) | SeaweedFS (`4.56` pinned, `/mnt/b/dominik/seaweedfs`) | GTHost (`altair`, WireGuard `http://10.100.0.2:8333`) | Yes if SSH reachable (1 upload + download per host) |
| `cloudflare-r2` | Cloudflare R2 | Managed S3 API | Cloudflare Edge | No (S3 API only) |

One compute host (`marvin`, `altair`, `sylvester`, or `l2`) runs at a time during a coordinated maintenance window. Because none of the hosts have monthly byte caps, all four hosts run the same **single uniform benchmark profile**—sized to transfer enough data for TCP slow-start and S3 connection pools to stabilize (~4–6 minutes, ~4–8 GB total per run) while staying fast and repeatable.

```text
Compute Hosts (one active per maintenance window)
+----------+  +----------+  +-----------+  +------+
|  marvin  |  |  altair  |  | sylvester |  |  l2  |
| (office) |  | (GTHost) |  | (Bluehost)|  |(GT.) |
+----+-----+  +----+-----+  +-----+-----+  +--+---+
     |             |              |           |
     +-------------+------+-------+-----------+
                          |
                          v
          +-------------------------------+
          |  bench/run.py (Thin Runner)   |
          |  - Clean git & env checks     |
          |  - Upfront caps & timeouts    |
          |  - Exit/signal cleanup trap   |
          +---------------+---------------+
                          |
            +-------------+-------------+
            |                           |
            v                           v
+-----------------------+   +-----------------------+
| Stage 1:              |   | Stage 2: Layered      |
| Icechunk Conformance  |-->| T0: iperf3+RTT+1xSFTP |
| (PASS/FAIL, <=60s)    |   | T1: MinIO warp (S3)   |
|                       |   | T2: icechunk/zarr     |
+-----------------------+   +-----------+-----------+
                                        |
                                        v
        +-------------------------------------------+
        | Target Storage (isolated, least-privilege,|
        | NAS quota, 24-48h TTL)                    |
        | onprem / hosted (SeaweedFS + SFTP) or R2  |
        +---------------------+---------------------+
                              |
                              v
        +-------------------------------------------+
        | results/runs/<ts>_<host>_<target>_        |
        |   <shortsha>_<rand4>.json                 |
        | (local secret-free JSON -> operator       |
        |  manual git commit & push)                |
        +---------------------+---------------------+
                              |
                              v
        +-------------------------------------------+
        | bench/report.py + cost_model.py           |
        | (3-year total cost + decision matrix)     |
        +-------------------------------------------+
```

### Operator Pre-Stage Prerequisites (Manual Setup)

Provisioning and operating SeaweedFS and the target buckets are manual operator pre-stage steps performed before running the harness; `bench/run.py` does not deploy or configure storage services. Before running Stage 1 against a target:

*   **On-prem NAS & Hosted NAS (SeaweedFS):**
    *   Follow [setup-seaweedfs-wireguard.md](../../setup-seaweedfs-wireguard.md) to deploy SeaweedFS (`chrislusf/seaweedfs:4.56`) over the dedicated WireGuard tunnel (`wg-s3`, UDP `51821`) with a 300 GiB hard volume cap (`-volume.max=10`), dedicated `bench-storage` bucket, least-privilege `bench` key, and 48-hour lifecycle TTL + 1-day `AbortIncompleteMultipartUpload` rule.
    *   `hosted-nas-seaweedfs` on `altair` (`/mnt/b/dominik/seaweedfs`, `http://10.100.0.1:8333`) is already provisioned with verified WireGuard handshakes from `marvin`, `sylvester`, and `l2`.
    *   If SSH/SFTP is reachable on the pathway, create a dedicated temporary SFTP directory with per-target least-privilege SSH/SFTP credentials for the Tier 0 SFTP baseline, and optionally start `iperf3 -s -B <HOST_WG_IP> -p 5201` during the maintenance window.
*   **Cloudflare R2:**
    *   Create a dedicated benchmark bucket with a 24–48 hour lifecycle expiration rule (including aborting incomplete multipart uploads) and a bucket-scoped R2 API token.
*   **Compute Hosts (`marvin`, `altair`, `sylvester`, `l2`):**
    *   Install `iperf3`, MinIO `warp`, OpenSSH `sftp`, and Python `>=3.12`, and populate gitignored `.env.local` from `.env.example`.
    *   Use repo-scoped SSH deploy keys or GitHub personal access tokens (PATs) for operator-initiated manual `git push` from each host (`marvin`, `altair`, `sylvester`, `l2`).

### Stage 0: Paper Filter (Offline)

Before provisioning gateways or running live tests, `bench-report --paper-filter` (invoking `bench/cost_model.py`) reads `config/costs.yaml` and `config/targets.yaml` to check physical and budget feasibility in standardized decimal TB/GB units ($1\text{ TB} = 1000\text{ GB}$):

*   Computes 3-year usable storage growth: 20.1 TB baseline + 10 GB/day (~3.65 TB/year) = ~31.05 TB usable at Year 3, plus a configurable Icechunk snapshot-retention overhead factor (default 10%).
*   Computes required raw NAS capacity upfront: `raw_tb = usable_tb_with_snapshots * raid_multiplier / (1 - headroom_fraction)` (at least 20% free-space headroom, ~40–50 TB raw) alongside separate backup storage, hosting/power, hardware replacement, and gateway/TLS maintenance overhead.
*   Computes Cloudflare R2 3-year storage cost by summing monthly capacity across 36 months at $0.015/GB-month (starting at ~$302/month at the 20.1 TB baseline and growing by ~$55/month per year), adds analytical Class A (write/list, $4.50/M) and Class B (read, $0.36/M) request costs derived from empirical chunk sizes and commit/read cadences, and flags R2's 1 write/sec per-key limit.
*   Checks office ISP upload/download caps and GTHost port limits against expected daily ingestion (10 GB/day) and batch staging sizes.

### Stage 1: Icechunk Conformance Preflight (Hard Pass/Fail Gate)

`bench/conformance.py` (invoked standalone via `bench-run --conformance-only --target <id>`) runs first against every storage target with an enforced 60-second timeout. All `boto3` clients use `botocore.config.Config(request_checksum_calculation="when_required", response_checksum_validation="when_required")` so `boto3>=1.36` default CRC32 checksums do not break SeaweedFS or Cloudflare R2. If any check fails, the runner records `conformance.passed = false`, writes the JSON summary, and exits with code `2` (blocking Stage 2). Checks:

1.  **`If-None-Match: *` create-if-absent:** First `PutObject` succeeds; second `PutObject` to the same key with `If-None-Match: *` must fail with HTTP `412 Precondition Failed` (not `200 OK`).
2.  **`If-Match: <etag>` compare-and-swap:** `PutObject` with the current ETag succeeds; `PutObject` with a stale ETag must fail with `412 Precondition Failed`.
3.  **Byte-range `GetObject`:** Range read (`bytes=start-end`) returns HTTP `206 Partial Content` with exact byte slice and length.
4.  **Multipart ETag consistency:** A 2-part multipart upload (`5 MiB + 1 KiB`, respecting S3/R2's 5 MiB minimum non-final part size) completes, returns a valid ETag, and reads back with matching SHA-256.
5.  **Real `icechunk` conflict test:** Using the exact shared `build_icechunk_storage(target_cfg)` helper used by Tier 2, open two concurrent `icechunk` sessions against the same test prefix; commit session A, then attempt to commit session B and confirm `icechunk.ConflictError` is raised rather than silently overwriting the snapshot.

### Stage 2: Layered Performance Benchmarks

Each tier isolates a different layer of the stack so network, S3 gateway, NAS cache/disk, and client NVMe bottlenecks stay separated:

1.  **Tier 0 — Wire Ceiling, RTT & SFTP Pathway Baseline (`bench/tier0_net.py`):**
    *   Runs `iperf3 -J -t <sec> -P <streams>` (upload, and `-R` for download; capped with `-b` on office-crossing paths) against the NAS host where reachable, plus a 20-sample ICMP `ping` RTT/packet-loss probe with automatic TCP-443 connect-time fallback when ICMP is blocked (common on Cloudflare R2).
    *   Runs **1 SFTP baseline transfer per reachable NAS pathway** (upload and download of one fixed-size 256 MiB random file into a dedicated temporary benchmark directory on the NAS, deleted on exit). This isolates SeaweedFS S3 gateway overhead from plain encrypted file transfer over the same network path. Skipped with `status: skipped` for `cloudflare-r2` or if SSH/SFTP is unreachable. Because SFTP is single-stream SSH-encrypted, it is recorded as a non-S3 reference rather than an upper bound for parallel S3 transfers.
2.  **Tier 1 — Raw S3 Primitives via MinIO `warp` (`bench/tier1_s3.py`):**
    *   Runs MinIO `warp put`, `warp get` (reads into memory and discards, isolating S3 from client local disk), and `warp mixed` against the target bucket, passing credentials via `WARP_ACCESS_KEY`/`WARP_SECRET_KEY` environment variables (never CLI flags) and omitting `--noclear` so `warp` deletes test objects after each run.
    *   Tests two fixed object-size profiles using random data so NAS compression cannot inflate numbers:
        *   *Chunk profile* (8 MiB objects) representing Zarr/Icechunk data chunks.
        *   *Metadata profile* (32 KiB objects) representing Icechunk manifests and snapshots.
    *   Parses `warp --json` stdout into compact throughput (`mbps`), `ops_per_sec`, and latency fields (`p50_ms`, `p95_ms`, `p99_ms`) plus a `latency_source` marker (`exact` or `estimated`); writes raw `warp` output to gitignored `results/raw/`.
3.  **Tier 2 — Zarr/Icechunk & Local ML Staging (`bench/tier2_icechunk.py`):**
    *   Uses Python `icechunk>=2.0.4` and `zarr>=3.0` with `zarr.config.set({"async.concurrency": 128})` (per-array async concurrency) and explicit `icechunk.RepositoryConfig(max_concurrent_requests=...)` (per-repository HTTP cap, default 256) recorded in provenance. All synthetic arrays use random `float32` data with `compressors=None` so default Zarr codecs do not burn client CPU compressing random bytes (actual IMERG/SatWeave/weather compression ratios are sampled once offline into `config/costs.yaml`):
        *   *Incremental write:* Appends a bounded batch of 8 MiB chunks and commits an Icechunk snapshot.
        *   *Single-session async parallel write:* Writes a multi-chunk array asynchronously inside one `icechunk` session (`async.concurrency = 128`) and commits, recording aggregate MB/s and commit latency.
        *   *Multi-process fork/merge parallel archive write:* Opens a dedicated `Repository` with `max_concurrent_requests = max_total // workers`, forks across `spawn` worker processes (`Session.fork()`), writes disjoint chunk regions in parallel, merges remote sessions back (`Session.merge()`), and commits, recording aggregate MB/s, merge/commit latency, worker count, and concurrency settings.
        *   *Metadata/commit scaling probe:* Executes repeated small/sparse commits with a configurable inter-commit interval (default `1.2s` so Cloudflare R2's 1 write/sec per-key limit does not confound manifest latency; optional burst mode) to measure snapshot and manifest overhead without moving terabytes.
        *   *Local ML batch staging:* Pulls a fixed set of chunks asynchronously (`async.concurrency = 128`) from the target store onto local client disk (NVMe), measuring end-to-end staging wall time and comparing against Tier 1 disk-free `warp get` speed.
    *   Because `icechunk` executes S3 HTTP calls inside its Rust Tokio runtime without exposing Python per-session request counters, Tier 2 records a single post-hoc `ListObjectsV2` object count under `bench/<run_id>/tier2/` before cleanup; 3-year R2 Class A/B request costs are modeled analytically in `bench/cost_model.py`.
    *   Note on cold buckets: the Icechunk guide documents cold-bucket resharding throttling (`5xx SlowDown` on AWS S3, `429` on GCS; Cloudflare R2 behavior is unverified), mitigated by Icechunk's `StorageRetriesSettings` exponential backoff.

### Office-Link Saturation Monitoring (CUJ 3)

Automated in-runner probing from a GTHost compute host to a public resolver would traverse only GTHost's uplink and miss the office ISP link entirely. Instead, whenever a test crosses the office ISP link (`crosses_office_link: true` for `marvin` <-> remote target or GTHost <-> `onprem-nas-seaweedfs`):

*   An operator monitors office-side external RTT and packet loss in a second terminal on `marvin` (or an office workstation) using `ping` or `mtr` while running stepped transfer rates (`iperf3 -b`, MinIO `warp --concurrent`, and bounded `max_concurrent_requests` in Tier 2).
*   If external RTT exceeds `baseline + 20 ms` (operator reference, not a hard disqualification threshold) or packet loss spikes, the operator interrupts the run (`Ctrl+C`, triggering `CleanupRegistry`) and records the observed peak RTT and highest safe throughput ceiling in the run JSON via `--office-rtt-note` / `--safe-rate-mbps`.

### Cache-State & Provenance Discipline

*   Every Tier 1 and Tier 2 measurement populates `cache_state` (`warm | cold | unknown`) and `cache_evidence` deterministically:
    *   Reads executed immediately after writes in the same run are tagged `warm` (`"read immediately after write in same run"`).
    *   All other reads are tagged `unknown` (`"NAS/object-store cache state not verifiable without controlled cold test"`), unless an operator passes `--cache-state` and `--cache-evidence` explicitly for a separately controlled cold-disk test.
*   The runner never drops OS/NAS page caches on live systems and never assumes a new filename or first client read proves an uncached NAS disk read.
*   Every run JSON captures provenance: UTC start/end timestamps, hostname, target ID, profile, S3 gateway name and exact version, tool versions (`iperf3`, `warp`, `ssh` via `ssh -V` stderr, `python`, `icechunk`, `zarr`), git commit SHA, and `git_dirty` flag.

### Safety, Cleanup & Git Workflow

*   **Isolation:** Every target uses a dedicated benchmark bucket (never a prefix in a production bucket), least-privilege S3 credentials loaded from local environment variables or gitignored `.env.local`, and hard NAS filesystem quotas.
*   **Upfront Caps & Best-Effort Cleanup Trap:** `bench/run.py` enforces `--max-duration` via per-stage subprocess timeouts and translates `--max-bytes` upfront into per-tool bounds (`iperf3 -n`/`-t`, fixed SFTP file size, `warp --objects`/`--duration`, fixed Icechunk array geometry). It installs `SIGINT`/`SIGTERM`/`atexit` handlers (`CleanupRegistry`) that perform best-effort paginated deletion of all objects under `bench/<run_id>/` (in 1,000-key batches), abort incomplete multipart uploads, and remove temporary local and remote SFTP files. Each bucket carries a 24–48 hour lifecycle expiration rule as a server-side backstop (and `README.md` documents a one-line manual wipe command for `SIGKILL` recovery).
*   **Local JSON Output & Manual Git Commit Workflow:**
    *   `bench/run.py` never runs `git commit` or `git push`—all git commits and pushes are performed manually by the operator only. Before running, it checks `git status --porcelain` to record `git_dirty` (blocking by default unless `--allow-dirty` is passed) and writes one immutable, secret-free JSON file locally to `results/runs/<YYYYMMDDTHHMMSSZ>_<host>_<target_id>_<shortsha>_<rand4>.json`.
    *   A secret scrubber verifies that no non-empty active credential values or key patterns appear in the serialized JSON before writing.
    *   After a run completes on any compute host (`marvin`, `altair`, `sylvester`, `l2`), the operator manually runs `git add`, `git commit`, and `git push` using repo-scoped credentials.

### Report & Decision Matrix (`bench/report.py`)

`bench/report.py` loads `config/targets.yaml`, `config/costs.yaml`, and all `results/runs/*.json` files (selecting the latest run by `started_at_utc` per `(host, target_id)` and rendering `N/A` for missing entries), runs `bench/cost_model.py`, and generates a Markdown report comparing:

1.  Icechunk conformance gate (`PASS` / `FAIL`) per storage target.
2.  Per-host Tier 0 (including SFTP baseline) / Tier 1 / Tier 2 throughput and p95 latency (tagged with `cache_state`, emitting a prominent warning whenever a `warm` NAS read is compared against a `cold`/`unknown` target).
3.  Recorded office-link safe throughput ceiling and RTT notes.
4.  3-year total cost and raw capacity footprint (side-by-side comparison with no hard disqualification thresholds).

## Alternatives Considered

### Alternative A: Full AWS/S3 Cloud-Native Stack (Compute + Storage in Same Region)

*   **Pros**: Eliminates cross-WAN latency between compute and storage; mature S3 conditional-PUT support and managed durability without operating a NAS or S3 gateway.
*   **Cons**: Requires migrating or replicating GPU and general compute workloads onto cloud instances, raising recurring compute and storage costs well above existing hardware.
*   **Reason for Rejection**: Recurring cloud GPU and storage costs significantly exceed operating existing on-prem (`marvin`), GTHost (`altair`, `l2`), and Bluehost (`sylvester`) servers.

### Alternative B: Direct NFS/SMB Mount of NAS from All Four Compute Servers

*   **Pros**: Avoids operating an S3 gateway layer (SeaweedFS) on the NAS and uses standard POSIX file semantics.
*   **Cons**: Poor fit for parallel Icechunk writes and cross-WAN access across the office/GTHost split; exposes different storage APIs between NAS candidates and Cloudflare R2.
*   **Reason for Rejection**: POSIX mounts degrade over WAN and prevent comparing NAS candidates and Cloudflare R2 through a uniform S3 API.

### Alternative C: Streaming ML Training Mini-Batches Directly from the Data Lake

*   **Pros**: Avoids local staging disk space and pre-training copy steps on GPU hosts.
*   **Cons**: Makes GPU utilization sensitive to WAN latency, jitter, and per-request S3 costs; forces the data lake to behave like a hot local I/O tier.
*   **Reason for Rejection**: Local batch staging decouples GPU training loops from WAN jitter and per-request S3 fees, allowing the data lake to operate as a repository rather than a hot GPU I/O tier.

### Alternative D: Coordinated 4-Server Simultaneous Load Tests in Phase 1

*   **Pros**: Directly measures multi-host NAS IOPS contention and Icechunk concurrent-commit retry behavior during the initial sweep.
*   **Cons**: Requires coordinating simultaneous load across four live hosts, increases blast radius on the office network, and complicates debugging single-path bottlenecks.
*   **Reason for Rejection**: Limiting Phase 1 to one compute server at a time reduces blast radius on live systems and isolates single-path bottlenecks; multi-host contention is deferred to a brief finalist check before the 20 TB migration.

### Alternative E: Building a Custom Python Benchmark Framework from Scratch

*   **Pros**: Single-language codebase with full control over request generation, metrics, and output format.
*   **Cons**: Reinvents load generation, concurrency management, and latency histograms already solved by `iperf3` and MinIO `warp`, adding maintenance burden and measurement bug risk.
*   **Reason for Rejection**: Adopting existing tools (`iperf3`, `sftp`, MinIO `warp`) wrapped by a thin Python runner and a small `icechunk`/`zarr` workload script covers the required layers with less code and lower bug risk.

### Alternative F: Hybrid Architecture (Remote Canonical Store + Local Read-Through Cache on `marvin`)

*   **Pros**: Could mitigate office-link bottlenecks if all pure single-location options fail speed or RTT gates.
*   **Cons**: Adds cache sizing, eviction, cold-miss behavior, and freshness/invalidation complexity for mutable Icechunk references before baseline single-location performance is measured.
*   **Reason for Rejection**: Premature cache-invalidation and operational complexity before single-location baselines establish whether a hybrid cache is necessary; retained as a future fallback if single-location targets fail gates.

### Alternative G: Benchmarking Both RustFS and SeaweedFS in Phase 1

*   **Pros**: Tests two self-hosted S3 gateways side by side in case one fails Icechunk conditional-PUT conformance or underperforms.
*   **Cons**: Doubles NAS gateway setup, configuration, and maintenance-window hours.
*   **Reason for Rejection**: Testing one gateway (SeaweedFS) first halves manual NAS provisioning and maintenance-window time; RustFS remains a documented fallback if SeaweedFS fails Stage 1 conformance.

### Alternative H: Using `s5cmd` Instead of MinIO `warp` for Tier 1 Raw S3 Primitives

*   **Pros**: Single binary that closely mirrors bulk copy workflows.
*   **Cons**: Lacks built-in steady-state timed load generation and per-request p50/p95/p99 latency histograms, making small-object tail latency harder to observe.
*   **Reason for Rejection**: MinIO `warp` provides built-in latency percentiles and disk-free in-memory reads that isolate S3 gateway and network behavior from client disk speed.

### Alternative I: Automated `git push` from All Four Compute Hosts Inside `bench/run.py`

*   **Pros**: Eliminates a manual `git commit && git push` step after each maintenance window.
*   **Cons**: Adds git auth and rebase failure modes inside the benchmark runner, breaks on protected `main`, and conflicts with `--allow-dirty` during `git pull --rebase`.
*   **Reason for Rejection**: Keeping `bench/run.py` local-only and having the operator run `git commit && git push` manually from each host avoids rebase conflicts and git error-handling complexity for ~12 total runs.

### Alternative J: Including GeoParquet and MVT Workloads in Phase 1

*   **Pros**: Measures columnar byte-range read latency (GeoParquet) and tiny-object request-count scaling (MVT) during the initial benchmark sweep.
*   **Cons**: Expands harness scope and test duration beyond the primary Zarr/Icechunk storage decision.
*   **Reason for Rejection**: Primary storage volume (20.1 TB) is Zarr/Icechunk; deferring GeoParquet and MVT keeps Phase 1 focused and short while documenting them as future workloads.

## Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **`SIGKILL`, OOM, or network drop bypasses cleanup trap** | Orphaned objects, incomplete multipart uploads, or SFTP temp files exhaust NAS quotas or accrue R2 storage fees. | Dedicated benchmark buckets with hard NAS quotas, 24–48h lifecycle expiration rules (verified on SeaweedFS in pre-stage), and a documented one-line manual cleanup command in `README.md`. |
| **Office ISP link saturation during cross-WAN tests** | Degrades interactive office connectivity during maintenance windows. | Upfront per-tool rate/concurrency caps (`iperf3 -b`, `warp --concurrent`, bounded `max_concurrent_requests`), stepped maintenance-window runs, and live office-side `ping`/`mtr` monitoring with immediate `Ctrl+C` abort. |
| **Public-facing testbed (`l2`) credential exposure** | Because `l2` hosts public-facing testbed applications, overly broad credentials on `l2` would widen blast radius if compromised. | Scope `l2` S3 keys to the dedicated benchmark bucket only, use repo-scoped deploy keys/PATs (not personal SSH credentials) for operator-initiated `git push`, and never commit `.env.local`. |
| **NAS RAM cache skews read comparisons (`warm` vs. `unknown`)** | Makes NAS read speeds look artificially faster than uncached disk or R2. | Deterministic `cache_state` tagging (`warm` vs. `unknown`), optional `nas_ram_gb` metadata, and a prominent mismatch warning in `bench/report.py` whenever mismatched cache states are compared. |
| **Single-host Phase 1 misses multi-host contention** | Icechunk commit retries or NAS IOPS collapse may appear only under concurrent hosts. | Accepted Phase 1 scope limit; mitigated by scheduling a brief multi-host contention smoke test on the winning target prior to the 20 TB migration. |
| **Cloudflare R2 1 write/sec per-key limit** | Back-to-back Icechunk commits to the same branch ref throttle and distort manifest latency. | Default `1.2s` paced commit interval in Tier 2 metadata probe (separating manifest latency from per-key rate limiting), plus explicit flagging in Stage 0 cost/limit output. |
| **SeaweedFS conditional-PUT or checksum incompatibility** | Silent snapshot corruption in Icechunk or `boto3>=1.36` CRC32 request failures. | Hard Stage 1 conformance gate (`If-None-Match`, `If-Match`, `icechunk.ConflictError`) run before any Stage 2 tests, plus explicit `botocore.config.Config` checksum settings and RustFS fallback. |

## Non-Functional Requirements

*   **Security & Credentials:** S3 access keys and tokens stay in local environment variables or gitignored `.env.local` and are scrubbed before writing `results/runs/*.json`. Hosts use repo-scoped deploy keys or PATs (not personal credentials) for operator-initiated `git push`.
*   **Operational Safety:** Single-host maintenance-window execution, dedicated benchmark buckets, NAS quotas, upfront duration/byte caps, best-effort trap-based object/multipart/SFTP cleanup, and 24–48 hour bucket expiration protect live workloads and the production 20 TB IMERG/SatWeave dataset.
*   **Reproducibility:** Immutable per-run JSON summaries include git SHA, dirty status, gateway version, tool versions, cache state, and UTC time window so results can be audited and compared across runs.

## Future Improvements

*   **Icechunk manifest splitting (`ManifestSplittingConfig`):** If the 20 TB IMERG/SatWeave arrays exceed ~1M chunks per array, benchmark split manifests (e.g., along `time`) so incremental appends do not rewrite one large manifest file per commit.
*   **RustFS S3 gateway fallback:** If the deployed SeaweedFS S3 gateway fails Stage 1 Icechunk conditional-PUT conformance (`If-None-Match` / `If-Match`), evaluate RustFS on the on-prem and hosted NAS targets.
*   **Parallel `rsync` transfer benchmarks:** Test parallel `rsync` streams (for example, sharded directory trees with `--bwlimit`) to evaluate multi-stream non-S3 transfer speed and small-file traversal overhead for bulk sync or the 20 TB migration.
*   **GeoParquet & MVT workload benchmarks:** Add columnar byte-range read tests for GeoParquet and tiny-object (KB-scale) tests for MVT tiles, updating the R2 Class A/B request cost model accordingly.
*   **Finalist multi-host contention check:** Before migrating the 20 TB dataset, run a short simultaneous multi-host read/write smoke test against the winning target to surface Icechunk commit retries and NAS IOPS contention.
*   **Hybrid local cache on `marvin`:** If single-location WAN limits make both on-prem NAS and remote targets unacceptable, design a local read-through cache or scheduled sync tier on `marvin` with explicit freshness handling for Icechunk references.
*   **20 TB migration plan:** Once a winner is chosen, draft a migration plan covering transfer duration, office throttling or physical transport, +10 GB/day cutover, checksum verification, and a read-only soak period.

## Additional Resources

*   [Icechunk Performance Tuning Guide (v2.0.4)](https://icechunk.io/en/v2.0.4/guides/performance/) (`zarr.config.set({"async.concurrency": 128})`, `RepositoryConfig(max_concurrent_requests=...)`, cold-bucket resharding, and `ManifestSplittingConfig`)
*   [MinIO `warp` S3 Benchmarking Tool](https://github.com/minio/warp)
*   [SeaweedFS S3 Gateway](https://github.com/seaweedfs/seaweedfs)

--------------------------------------------------------------------------------

## Detailed Implementation Plan

Work is partitioned into three incremental phases so Stage 0 (paper filter) and Stage 1 (conformance gate) can narrow candidates before Stage 2 benchmark code is built. Each phase leaves the repository buildable and testable.

### Phase 0: Repository Setup & Offline Paper Filter

#### 1. `.gitignore` (Modify)

*   **Type / Scope**: Git ignore configuration
*   **Proposed Changes**: Append `.env.*`, `!.env.example`, `results/raw/`, and `results/scratch/` so credentials, `warp` raw traces, and local ML staging temporary files are excluded from default git tracking.

#### 2. `pyproject.toml` (Create)

*   **Type / Scope**: Python packaging and tool configuration
*   **Proposed Changes**:
    *   Declare `[build-system]` using `hatchling`.
    *   Require Python `>=3.12` with pinned minimum runtime dependencies: `boto3>=1.36`, `icechunk>=2.0.4`, `zarr>=3.0`, `numpy>=1.26`, `pyyaml>=6.0`, `python-dotenv>=1.0`. (No `pydantic`; schemas use Python stdlib `dataclasses` + `json`.)
    *   Declare dev dependencies (`pytest>=8.0`, `ruff>=0.8`), Ruff lint/format rules, and CLI entry points: `bench-run = bench.run:main`, `bench-report = bench.report:main`.

#### 3. `.env.example` (Create)

*   **Type / Scope**: Credential template documentation
*   **Proposed Changes**: Document placeholder environment variables loaded via `python-dotenv` from `.env.local`: `ONPREM_S3_ACCESS_KEY`, `ONPREM_S3_SECRET_KEY`, `HOSTED_S3_ACCESS_KEY`, `HOSTED_S3_SECRET_KEY`, `R2_ACCESS_KEY`, `R2_SECRET_KEY`, `ONPREM_SFTP_USER`, `ONPREM_SFTP_IDENTITY_FILE`, `HOSTED_SFTP_USER`, `HOSTED_SFTP_IDENTITY_FILE`.

#### 4. `config/costs.yaml` (Create)

*   **Type / Scope**: 3-year capacity and cost configuration (decimal TB/GB units, $1\text{ TB} = 1000\text{ GB}$)
*   **Proposed Changes**: Define concrete YAML keys and placeholder defaults:
    *   `dataset`: `baseline_tb: 20.1`, `daily_growth_gb: 10.0`, `horizon_years: 3`, `snapshot_retention_overhead_pct: 10.0`, `empirical_chunk_mb: 8.0`, `empirical_compression_ratio: 1.0`, `monthly_ml_staging_reads_tb: 2.0`, `daily_commits: 4`.
    *   `r2`: `storage_usd_per_gb_month: 0.015`, `class_a_usd_per_million: 4.50`, `class_b_usd_per_million: 0.36`, `max_writes_per_sec_per_key: 1`.
    *   `nas_onprem` & `nas_hosted`: `raid_multiplier: 1.33`, `min_free_headroom_fraction: 0.20`, `current_raw_tb` (`15.6` for `nas_hosted` on `altair` 2 × 7.8 TB, flagging that a drive upgrade or custom GTHost build is required for the 20.1 TB baseline), `hardware_3yr_usd: 0.0`, `hosting_power_monthly_usd: 0.0`, `backup_monthly_usd: 0.0`, `ops_monthly_usd: 0.0` (placeholders to fill as quotes arrive).
    *   `network_caps`: `office_nominal_mbps: 1000`, `office_upload_mbps: 900`, `office_download_mbps: 900`, `office_monthly_cap_tb: null`, `host_ports_mbps: {altair: 2000, l2: 500, sylvester: null}` (`altair` and `l2` unmetered on GTHost; `sylvester` on Bluehost TBD).
    *   `existing_compute_reference`: `altair_monthly_usd: 350` (includes current 2 × 7.8 TB attached NAS), `l2_monthly_usd: 200`, `sylvester_monthly_usd: null` (context only, excluded from incremental storage TCO).

#### 5. `bench/__init__.py` (Create)

*   **Type / Scope**: Python package marker
*   **Proposed Changes**: Expose `__version__ = "0.1.0"`.

#### 6. `bench/cost_model.py` (Create)

*   **Type / Scope**: Stage 0 paper filter and 3-year total cost/capacity calculator
*   **Proposed Changes**: Load `config/costs.yaml` and compute in decimal TB/GB:
    *   Usable Year-3 TB: `usable_y3_tb = (baseline_tb + daily_growth_gb * 365 * horizon_years / 1000) * (1 + snapshot_retention_overhead_pct / 100)`.
    *   Upfront NAS raw TB: `raw_tb = usable_y3_tb * raid_multiplier / (1 - min_free_headroom_fraction)` (flagging whether `current_raw_tb < raw_tb`, e.g., `altair`'s current 15.6 TB raw requires a drive upgrade).
    *   3-year R2 storage cost: sum over months `m = 0..35` of `(baseline_gb + m * 30.4375 * daily_growth_gb) * (1 + snapshot_retention_overhead_pct / 100) * storage_usd_per_gb_month`.
    *   3-year R2 Class A/B request costs derived analytically from `daily_growth_gb / empirical_chunk_mb`, `daily_commits`, and `monthly_ml_staging_reads_tb / empirical_chunk_mb`, plus flagging `max_writes_per_sec_per_key: 1`.
    *   3-year NAS TCO (`hardware_3yr_usd + 36 * (hosting_power_monthly_usd + backup_monthly_usd + ops_monthly_usd)`) presented side by side with R2 (no hard disqualification thresholds).

*   **Phase 0 Checkpoint:** `pytest tests/test_warp_and_cost_model.py -k cost` and `bench-report --paper-filter` run offline with zero credentials and output the Stage 0 feasibility table.

### Phase 1: Core Schemas, Safety & Stage 1 Conformance Gate

#### 7. `config/targets.yaml` (Create)

*   **Type / Scope**: Non-secret storage target and uniform benchmark configuration
*   **Proposed Changes**: Define structured YAML keys:
    *   `targets.<target_id>` (`onprem-nas-seaweedfs`, `hosted-nas-seaweedfs` at `http://10.100.0.2:8333`, `cloudflare-r2`): `endpoint_url`, `bucket` (`bench-storage`), `region`, `force_path_style`, `access_key_env`, `secret_key_env`, `gateway_name`, `gateway_version` (`4.56`), `nas_ram_gb` (optional, default `null`), `iperf3_host` (nullable), `iperf3_port` (default `5201`), `sftp_host` (nullable), `sftp_port` (default `22`), `sftp_user_env` (nullable), `sftp_identity_env` (nullable), `sftp_temp_dir` (nullable), `crosses_office_link_hosts` (list of hostnames).
    *   `benchmark` (single uniform profile across all four hosts, ~4–6 min / ~4–8 GB per run): `iperf3_duration_s: 15`, `iperf3_streams: 4`, `sftp_file_mib: 256`, `warp_chunk_size: "8MiB"`, `warp_meta_size: "32KiB"`, `warp_duration_s: 20`, `warp_concurrency: 16`, `zarr_async_concurrency: 128`, `icechunk_max_concurrent_requests: 256`, `incremental_chunks: 8`, `async_parallel_chunks: 64`, `fork_merge_workers: 4`, `fork_merge_chunks: 64`, `metadata_commits: 10`, `metadata_commit_interval_s: 1.2`, `max_duration_s: 600`, `max_bytes_gb: 10.0`.

#### 8. `bench/models.py` (Create)

*   **Type / Scope**: Stdlib `dataclasses` schemas and JSON serialization
*   **Proposed Changes**: Define typed dataclasses with explicit `Optional` fields and standardized `*_p50_ms` / `*_p95_ms` / `*_p99_ms` latency names:
    *   `Provenance`: `run_id`, `started_at_utc`, `ended_at_utc`, `host`, `target_id`, `gateway_name`, `gateway_version`, `git_sha`, `git_dirty`, `tool_versions` (`iperf3`, `warp`, `ssh`, `python`, `icechunk`, `zarr`), `office_rtt_note` (`Optional[str]`), `safe_rate_mbps` (`Optional[float]`).
    *   `ConformanceResult`: `passed`, `if_none_match`, `if_match`, `byte_range`, `multipart_etag`, `icechunk_conflict`, `errors` (`list[str]`).
    *   `Tier0Result`: `iperf3_upload_mbps` (`Optional[float]`), `iperf3_download_mbps` (`Optional[float]`), `rtt_probe_method` (`"icmp" | "tcp"`), `rtt_p50_ms`, `rtt_p95_ms`, `packet_loss_pct`, `sftp_status` (`"ok" | "skipped"`), `sftp_upload_mbps` (`Optional[float]`), `sftp_download_mbps` (`Optional[float]`), `sftp_file_bytes` (`Optional[int]`).
    *   `Tier1Result`: per-profile (`chunk`, `metadata`) `put`, `get`, `mixed` metrics (`mbps`, `ops_per_sec`, `p50_ms`, `p95_ms`, `p99_ms`), `cache_state` (`"warm" | "cold" | "unknown"`), `cache_evidence` (non-empty `str`).
    *   `Tier2Result`: `zarr_async_concurrency`, `icechunk_max_concurrent_requests`, `fork_merge_workers`, `incremental_write_mbps`, `async_parallel_write_mbps`, `fork_merge_write_mbps`, `fork_merge_commit_latency_ms`, `commit_latency_p95_ms`, `metadata_commits_per_sec`, `metadata_commit_interval_s`, `local_stage_mbps`, `post_hoc_object_count`, `cache_state`, `cache_evidence`.
    *   `RunSummary`: `provenance`, `conformance`, `tier0` (`Optional[Tier0Result]`), `tier1` (`Optional[Tier1Result]`), `tier2` (`Optional[Tier2Result]`).

#### 9. `bench/safety.py` (Create)

*   **Type / Scope**: S3 client builder, Icechunk storage builder, cleanup, and secret-scrubbing module
*   **Proposed Changes**: Implement:
    *   `build_boto3_s3_client(target_cfg)`: configures `botocore.config.Config(request_checksum_calculation="when_required", response_checksum_validation="when_required", s3={"addressing_style": "path" if target_cfg.force_path_style else "auto"})` so `boto3>=1.36` works against SeaweedFS and R2.
    *   `build_icechunk_storage(target_cfg, prefix)`: shared helper constructing `icechunk.s3_storage(...)` (or `icechunk.r2_storage(...)`) with `endpoint_url`, `force_path_style`, `region`, and explicit env credentials for both Stage 1 and Tier 2.
    *   `check_git_state(allow_dirty)`: runs `git rev-parse --short HEAD` and `git status --porcelain`; blocks run if dirty unless `--allow-dirty` is passed.
    *   `CleanupRegistry`: registers `SIGINT`, `SIGTERM`, and `atexit` handlers to run paginated `list_objects_v2` + 1,000-key batched `delete_objects` under `bench/<run_id>/`, paginated `list_multipart_uploads` + `abort_multipart_upload`, and deletion of temporary local/remote SFTP files.
    *   `scrub_and_write_json(summary, path, secret_values)`: serializes `RunSummary`, checks that no non-empty secret value (`len >= 8`) or credential regex (`AKIA[0-9A-Z]{16}`, `(?i)(secret|token|password)\s*[:=]`) appears in the payload (raising `RuntimeError` and refusing to write on match), and writes atomically to `results/runs/<YYYYMMDDTHHMMSSZ>_<host>_<target_id>_<shortsha>_<rand4>.json`.

#### 10. `bench/conformance.py` (Create)

*   **Type / Scope**: Stage 1 Icechunk S3 conformance gate
*   **Proposed Changes**:
    *   Run five isolated checks under `bench/<run_id>/conformance/` using `build_boto3_s3_client` and `build_icechunk_storage`:
        1.  `If-None-Match: *` create-if-absent (second PUT must return HTTP `412`).
        2.  `If-Match: <etag>` compare-and-swap (stale ETag PUT must return HTTP `412`).
        3.  Byte-range `GetObject` (`bytes=start-end` must return HTTP `206` and exact byte slice).
        4.  2-part multipart upload (`5 MiB + 1 KiB`), verifying completion, ETag presence, and SHA-256 readback match.
        5.  Two concurrent `icechunk` sessions committing to the same repository prefix, asserting `icechunk.ConflictError` on the second commit.
    *   Enforce a 60-second overall timeout, register all test objects with `CleanupRegistry`, and return `ConformanceResult`.

#### 11. `tests/test_models_and_safety.py` & `tests/test_conformance.py` (Create)

*   **Type / Scope**: Phase 1 unit tests
*   **Proposed Changes**: Test `RunSummary` dataclass serialization and required `cache_evidence`, secret scrubber rejection (and empty/short secret handling), timestamped+`rand4` filenames, paginated `CleanupRegistry` deletion/multipart abort, and Stage 1 conformance pass/fail responses (`412` vs. `200`, `206` mismatch, `5 MiB + 1 KiB` multipart, `icechunk.ConflictError` vs. silent overwrite).

*   **Phase 1 Checkpoint:** `pytest tests/test_models_and_safety.py tests/test_conformance.py`, `ruff check bench tests`, and live `bench-run --conformance-only --target <id>` against each provisioned target (confirming zero leftover objects/multipart uploads).

### Phase 2: Layered Stage 2 Runners, Report Generator & Runbook

#### 12. `bench/tier0_net.py` (Create)

*   **Type / Scope**: Tier 0 wire ceiling, RTT, and SFTP baseline module
*   **Proposed Changes**:
    *   `iperf3 -J -t <sec> -P <streams>` (upload, plus `-R` for download; optional `-b` cap on office-crossing paths), skipped with `None` fields when `iperf3_host` is null.
    *   20-sample ICMP `ping` RTT/packet-loss probe against target host, falling back automatically to 20 TCP-443 connect timings (`rtt_probe_method = "tcp"`) when ICMP fails.
    *   One batch-mode SFTP upload and download (`sftp -i <key> -P <port> -o BatchMode=yes -b <batchfile>`) of a locally generated 256 MiB `os.urandom` file using per-target SFTP env vars; records `sftp_status = "skipped"` for `cloudflare-r2` or when `sftp_host` is unreachable/null; deletes local and remote temp files via `CleanupRegistry`.

#### 13. `bench/tier1_s3.py` (Create)

*   **Type / Scope**: Tier 1 MinIO `warp` raw S3 benchmark wrapper
*   **Proposed Changes**:
    *   Invoke MinIO `warp put`, `warp get` (disk-free in-memory reads), and `warp mixed` with `--host=<host:port>`, `--tls` (when HTTPS), `--bucket`, `--prefix=bench/<run_id>/tier1/`, `--obj.size` (`8MiB` for chunk, `32KiB` for metadata), `--concurrent`, `--duration`, and `--json`, passing credentials solely via `WARP_ACCESS_KEY`/`WARP_SECRET_KEY` env vars and omitting `--noclear`.
    *   Save raw output to gitignored `results/raw/`, parse `--json` summary metrics (`mbps`, `ops_per_sec`, `p50_ms`, `p95_ms`, `p99_ms`), and populate `Tier1Result` with deterministic `cache_state` (`warm` for read-after-write, `unknown` otherwise) and `cache_evidence`.

#### 14. `bench/tier2_icechunk.py` (Create)

*   **Type / Scope**: Tier 2 Zarr/Icechunk and local ML staging benchmark
*   **Proposed Changes**:
    *   Configure `zarr.config.set({"async.concurrency": 128})` and `icechunk.RepositoryConfig(max_concurrent_requests=...)` using `build_icechunk_storage` and random `float32` NumPy arrays (8 MiB chunks, `compressors=None`) under `bench/<run_id>/tier2/`:
        *   Incremental append write + commit (8 chunks = 64 MiB).
        *   Single-session async parallel write + commit (64 chunks = 512 MiB, `async.concurrency = 128`).
        *   Multi-process `icechunk` fork/merge archive write: open a dedicated `Repository` with `max_concurrent_requests = max_total // workers`, fork across 4 `spawn` workers via `Session.fork()`, write 64 disjoint chunks (512 MiB), merge via `Session.merge()`, and commit.
        *   Metadata/commit scaling probe: 10 small commits paced at `metadata_commit_interval_s = 1.2` (configurable).
        *   Local ML batch staging: read the 64-chunk (512 MiB) array asynchronously (`async.concurrency = 128`) into `results/scratch/<run_id>/batch.npy` on client NVMe disk and measure end-to-end staging MB/s.
    *   Run one post-hoc `ListObjectsV2` object count under `bench/<run_id>/tier2/` before cleanup, populate `Tier2Result` with concurrency settings, `post_hoc_object_count`, `cache_state`, and `cache_evidence`, and register remote/local scratch paths with `CleanupRegistry`.

#### 15. `bench/run.py` (Create)

*   **Type / Scope**: Top-level benchmark runner CLI
*   **Proposed Changes**:
    *   Load `.env.local` (if present) via `python-dotenv`, parse CLI flags (`--target`, `--host` defaulting to `socket.gethostname()`, `--conformance-only`, `--max-duration`, `--max-bytes`, `--skip-tier0`, `--allow-dirty`, `--cache-state`, `--cache-evidence`, `--office-rtt-note`, `--safe-rate-mbps`, `--dry-run`).
    *   In `--dry-run`, validate configs and print planned stage commands and upfront byte/duration bounds without requiring S3 credentials or network access (exit `0`).
    *   Orchestrate in order: (1) config/env validation, (2) `check_git_state`, (3) Stage 1 conformance gate (write JSON and exit `2` on failure, or exit `0` if `--conformance-only` passes), (4) Stage 2 Tier 0 / Tier 1 / Tier 2 with per-stage wall-clock timeouts (exit `3` on timeout/error), (5) best-effort cleanup via `CleanupRegistry`, (6) secret-scrubbed local JSON write to `results/runs/`. Does not run `git commit` or `git push`.

#### 16. `bench/report.py` (Create)

*   **Type / Scope**: Comparison report generator CLI
*   **Proposed Changes**: Parse `--runs-dir` (default `results/runs`), `--targets-config` (default `config/targets.yaml`), `--costs-config` (default `config/costs.yaml`), `--paper-filter` (runs Stage 0 cost/capacity output standalone without requiring run JSONs), and `--output`. Deduplicate multiple runs per `(host, target_id)` by selecting the latest `started_at_utc`, render `N/A` for missing entries, emit a warning when comparing mismatched `cache_state` values, and output the conformance, layered performance, office-link ceiling, and 3-year cost decision tables.

#### 17. `results/runs/.gitkeep` (Create)

*   **Type / Scope**: Repository directory marker
*   **Proposed Changes**: Ensure `results/runs/` exists in git before the first run summary is committed.

#### 18. `README.md` (Create)

*   **Type / Scope**: Operator runbook and repository documentation
*   **Proposed Changes**: Organize into focused sections:
    *   Host tool prerequisites (`iperf3`, MinIO `warp`, OpenSSH `sftp`, Python `>=3.12`).
    *   Manual **Operator Pre-Stage Checklist** for SeaweedFS S3 gateway deployment (version pinning, TLS/routing, dedicated bucket, least-privilege keys, NAS quota, lifecycle TTL verification, optional SFTP dir) and Cloudflare R2 setup.
    *   `.env.local` setup and operator-initiated `git commit && git push` workflow across all four hosts (`marvin`, `altair`, `sylvester`, `l2`).
    *   Running Stage 0 (`bench-report --paper-filter`), Stage 1 (`bench-run --conformance-only`), and Stage 2 maintenance-window runs with office-side `ping`/`mtr` monitoring.
    *   One-line manual bucket/prefix wipe recovery command for `SIGKILL` crashes.

#### 19. `tests/test_warp_and_cost_model.py` (Create)

*   **Type / Scope**: Phase 2 unit tests
*   **Proposed Changes**: Test MinIO `warp --json` summary parsing and `bench/cost_model.py` 3-year decimal-TB capacity/cost math (20.1 TB + 10 GB/day growth, snapshot overhead, NAS raw capacity headroom and current-capacity shortfall flag, and 36-month R2 storage + analytical Class A/B scaling).

### Verification Plan

*   **Unit Tests**: `pytest` covering `tests/test_models_and_safety.py`, `tests/test_conformance.py`, and `tests/test_warp_and_cost_model.py` (all mocked, no live network or credentials required).
*   **Static Analysis & Linting**: `ruff check bench tests` and `ruff format --check bench tests`.
*   **Dry-Run & Stage 0 CLI Checks**: `bench-report --paper-filter` and `bench-run --target cloudflare-r2 --dry-run` to confirm config parsing, CLI flags, and Stage 0 cost model execution without credentials or remote bucket access.
*   **Live Preflight Verification (Operator-Run)**: Run `bench-run --conformance-only --target <id>` against each provisioned benchmark bucket before scheduling Stage 2 maintenance-window runs, confirming cleanup leaves zero objects and zero incomplete multipart uploads under `bench/<run_id>/`.

--------------------------------------------------------------------------------

*Drafted with EGM*
