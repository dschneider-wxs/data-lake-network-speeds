# Data Lake Storage Location Benchmark & Decision Experiment

* **Author:** dschneider-wxs
* **Date:** 2026-12-01

## Overview

We need to choose a unified storage architecture for a ~20.1 TB data lake (20 TB of IMERG and SatWeave ML datasets currently on `marvin` plus ~100 GB of weather forecast data on `altair`), growing at roughly 10 GB/day (~3.65 TB/year). Four compute servers will use this store:

- `marvin`: on-prem GPU server (same office network as the on-prem NAS)
- `sylvester`: hosted GPU server (gthost)
- `altair`: hosted general compute server (gthost)
- `l2`: hosted sandbox server (gthost)

The data uses cloud-native chunked and columnar formats—primarily Zarr/Icechunk, plus GeoParquet and MVT—with regular incremental writes as new data arrives, batch archive parallel writes, local batch staging before ML training loops, and future data serving.

Three S3-compatible storage targets are under consideration:
1. On-prem NAS fronted by a self-hosted S3 gateway (RustFS or SeaweedFS)
2. Hosted NAS fronted by a self-hosted S3 gateway (RustFS or SeaweedFS)
3. Cloudflare R2 bucket

The proposed deliverable is a lightweight, reproducible, git-backed benchmark runner and cost/capacity analysis workflow stored in this repository. It runs one compute server at a time against each storage target (during coordinated maintenance windows), stores compact, secret-free run summaries in git, and produces a comparison of storage space, cost, Icechunk correctness, workload speed, and office-link impact.

## Analysis

Seven independent review passes (Design, Zoom-Out/YAGNI, Codebase Details, Comprehension/UX, Implementation Readiness, Structural Rigor, and Inventive Catalyst) converged on the following core risks, contradictions, and resolutions.

### 1. Core Contradictions & Inventive Resolutions

**Contradiction A: Single unified cheap storage vs. fast access across split networks (`marvin` on-prem vs. three gthost hosts) without saturating the office link.**
- *Why this breaks:* Office ISP upload bandwidth and WAN latency are fixed physical limits. Reading or writing terabytes across the office link will saturate it regardless of S3 gateway choice.
- *Possible resolution (local staging and traffic shaping):* The planned local ML batch staging already avoids repeated WAN reads during training. An automatic read-through cache is a separate, unapproved extension. Ordinary Zarr chunks can be overwritten; even with immutable Icechunk objects, mutable references and external data need freshness handling. Do not assume zero cache-invalidation complexity or that R2 is close to gthost.
- *Secondary trade-offs:* Adds cache sizing, eviction, and cold-miss latency (first pull is WAN-bound; repeat reads are local-speed) plus a small local caching or scheduled sync component to operate.

**Contradiction B: Realistic 20 TB testing vs. fast, cheap, non-disruptive experiments on live systems.**
- *Why this matters:* A NAS may retain recently written or read data in RAM. A small test can therefore measure delivery from RAM rather than from disks. For example, a 10 GB test might fit in a NAS's 64 GB RAM cache; actual hardware and cache behavior are not yet known. This is useful for measuring network performance, but does not establish the speed of reading uncached archive data. Zero-filled payloads can also compress away and inflate throughput numbers.
- *Resolution pattern (Decoupled Probes + Closed-Loop Saturation Ramp):*
  1. Start with bounded, representative transfers and record cache state as `warm`, `cold`, or `unknown`, supported by evidence. A new filename or first client read does not prove that NAS data is uncached. Do not clear caches on live systems or require huge test datasets by default. If disk performance remains decision-critical, arrange a separate controlled test; exceeding RAM alone is not proof of cold reads.
  2. Probe metadata/commit scaling using small/sparse chunks rather than moving terabytes.
  3. Run office-link saturation as a stepped rate ramp (e.g., 25%, 50%, 75%) paired with a continuous external RTT/packet-loss probe, aborting automatically if office latency degrades past a threshold (e.g., +20 ms).
  4. Feed measured chunk sizes, compression ratios, and S3 request counts into a 3-year capacity and cost model.
- *Secondary trade-offs:* Extrapolating from smaller working sets can miss filesystem fullness cliffs (>80% disk utilization) unless accounted for in capacity headroom.

**Contradiction C: High Zarr/Icechunk workload fidelity vs. minimal harness build effort.**
- *Scope clarification:* The author's intended harness already means adopting existing measurement tools, not building a custom benchmarking engine. Network tests and large-file copies answer useful baseline questions; a small real-format test adds evidence about Icechunk behavior and chunk access.
- *Resolution pattern (Gate-First Thin Composition):* Do a 30-minute paper TCO and ISP-cap filter first to eliminate non-starters. Then compose off-the-shelf tools (`iperf3` for wire ceiling, `warp` or `s5cmd` for raw S3 primitives and bulk ML staging) with a small (~100–200 line) Python script using the real `icechunk` and `zarr` libraries only where format semantics matter.

**Ideal Final Result:** A small, disposable repo that validates Icechunk commit correctness in under a minute, safely measures cold-cache I/O and office-link headroom in under an hour per target without disrupting live work or leaking secrets, and outputs a clear 3-year performance-and-cost decision across both single-location and locally cached hybrid options.

### 2. Major Technical & Operational Risks Identified

1. **Icechunk conditional-write compatibility is a Pass/Fail gate, not a speed metric.** Icechunk requires S3 conditional `PutObject` (`If-None-Match: *` and `If-Match: <etag>`) for atomic commits. Cloudflare R2 supports these, whereas SeaweedFS's S3 gateway has historically lagged or risked silently ignoring conditional headers, and RustFS is young and must be verified at the exact deployed version. A 30-second conformance preflight must run first; any backend that fails conditional PUT atomicity is disqualified for multi-writer Icechunk regardless of throughput.
2. **Confounding network, gateway, NAS disk, and client disk.** Running end-to-end Zarr tests alone mixes five variables (WAN/LAN path, RustFS/SeaweedFS CPU and TLS overhead, NAS disk vs. RAM cache, client local NVMe speed, and Python/Rust client settings like connection-pool limits and HTTP/1.1 vs. HTTP/2). Layer tests as Tier 0 (`iperf3` + RTT), Tier 1 (raw S3 primitives into `/dev/null`), and Tier 2 (Zarr/Icechunk + GeoParquet range reads + local ML staging). Also lock one S3 gateway per matrix cell rather than treating RustFS and SeaweedFS as interchangeable.
3. **Do not assume shared hosting means shared network paths.** The locations of `sylvester`, `altair`, and `l2` within gthost are unknown. The author is open to detailed testing centered on `altair`, with lighter tests on `sylvester` and `l2`. Keep measurements from every host against each candidate target; do not substitute `altair` results for the others. Retain `marvin` for the office-side comparison. Expand a lighter test only if its results warrant investigation.
4. **Hidden cost cliffs on both R2 and NAS.**
   - *R2:* 20.1 TB is ~$302/month today (+~$55/month per year), with $0 egress—but Class A writes ($4.50/M) and Class B reads ($0.36/M) scale with *chunk count*. Unsharded Zarr or individual `.mvt` tiles can generate tens of millions of paid operations, and R2 enforces a 1 write/sec per-key limit that can throttle shared metadata pointers.
   - *NAS:* 20.1 TB + 3.65 TB/yr + RAID parity + 20% headroom needs ~40–50 TB raw capacity immediately, plus backups (RAID is not a backup), hosting/power/hardware replacement, and ongoing maintenance of RustFS/SeaweedFS and TLS certs.
5. **Blast radius on live systems (especially Brad's 20 TB dataset).** Never use prefixes inside a production bucket. Use dedicated benchmark buckets with least-privilege keys, hard filesystem quotas on both NASes, `--max-duration`/`--max-bytes` kill switches, trap-based cleanup (including aborting incomplete multipart uploads), and 24–48 hour bucket lifecycle expiration rules.
6. **Git workflow and reproducibility footguns.** Pushing from 4 compute servers requires git credentials on every box and risks merge conflicts on shared CSVs. Prefer immutable per-run JSON summaries (`results/runs/<timestamp>_<host>_<target>_<shortsha>.json`) with full provenance (git SHA, dirty check, tool/gateway versions, cache state, time window), keeping raw traces gitignored. Pulling results from the 4 hosts to a laptop via `rsync`/`scp` for one clean commit avoids putting git push keys on compute nodes.
7. **Single-host scope vs. production contention and 20 TB migration.** Limiting Phase 1 to one host at a time gives clean baselines, but before migrating 20 TB, a brief multi-host contention smoke test on the finalist is needed to catch Icechunk commit retries and NAS IOPS collapse. The 20 TB migration itself (transfer duration, office throttling or sneakernet, cutover for ongoing +10 GB/day, checksum verification, and read-only soak period) also needs a concrete plan once a winner is chosen.

## Goals vs. Non-Goals

* **In-Scope Goals:**
  - Verify Icechunk S3 protocol conformance (`If-None-Match`, `If-Match`, byte-range `GetObject`, multipart ETag behavior) as a hard pass/fail gate on each candidate target.
  - Establish layered performance baselines (wire ceiling, raw S3 primitives, and realistic Zarr/Icechunk + GeoParquet/MVT + local ML batch staging) across `marvin` and gthost compute hosts.
  - Quantify office-link saturation safely using stepped bandwidth ramps and an out-of-band RTT/loss canary.
  - Build a data-driven 3-year storage capacity and total cost model for 20.1 TB baseline + 10 GB/day growth (covering R2 storage + Class A/B ops vs. NAS raw capacity, hosting, backups, and ops overhead).
  - Store compact, immutable, secret-free run summaries in git and generate a repeatable comparison report with explicit decision criteria.
* **Out-of-Scope Non-Goals:**
  - Building a full AWS/S3 cloud-native compute + storage stack.
  - Streaming ML training mini-batches directly from remote storage over WAN (batches are staged to local disk before training).
  - Full-scale 20 TB test transfers or long-running continuous regression monitoring infrastructure.
  - Coordinated heavy multi-server throughput contention tests in Phase 1 (deferred to a brief finalist check before migration).
  - Benchmarking future public data-serving CDN layers beyond basic small-object/byte-range read latency.

## Alternatives Weighed

- **Full AWS/S3 cloud-native stack (compute + storage in same region):** Rejected by author: too expensive relative to existing on-prem (`marvin`) and gthost servers.
- **Direct NFS/SMB mount of NAS from all 4 compute servers:** Rejected by author: poor fit for parallel Icechunk writes and cross-WAN access; author prefers uniform S3 API via RustFS or SeaweedFS on the NAS targets.
- **Streaming ML training loops directly from the data lake:** Rejected by author: ML training loops will stage/pull a batch locally before training so the data lake acts as a repository rather than a hot GPU I/O tier.
- **Coordinated 4-server simultaneous load tests in the initial harness:** Rejected by author for initial scope: limit initial experiment to 1 server accessing storage at a time to keep execution manageable on live systems. (Goldfish reviewers flagged that a brief multi-host contention check on the finalist is still advisable before migrating 20 TB.)
- **Building a large custom Python benchmark framework from scratch:** Rejected during Goldfish review: off-the-shelf tools (`iperf3`, `warp`/`s5cmd`) plus a small `icechunk`/`zarr` correctness and workload script cover the same ground with far less maintenance and lower bug risk.

## Key Decisions & Staging for Next Steps

Open decisions to resolve before moving to formal design (`/egm-draft`) or implementation:

1. **Paper filter first:** Confirm office ISP upload/download speeds and caps, gthost port speeds/caps, whether the hosted NAS is in the same gthost datacenter as `sylvester`/`altair`/`l2`, and rough 3-year NAS hosting/hardware costs before standing up test infrastructure.
2. **S3 gateway selection:** Decide whether to test one self-hosted S3 gateway (RustFS *or* SeaweedFS) or both, and confirm how gthost hosts will route to the on-prem NAS (e.g., WireGuard/Tailscale + TLS).
3. **Hybrid option in scope:** Decide whether to explicitly evaluate a hybrid architecture (canonical remote store such as R2 or hosted NAS + local read-through cache / rate-limited staging on `marvin`) alongside single-location options.
4. **Harness shape agreed; collection still open:** Adopt existing measurement tools with a thin runner and durable results, rather than a custom benchmark engine. Exact tools remain to be selected. Decide between pushing git commits from all 4 servers vs. pulling immutable run JSONs back to the laptop via `rsync`/`scp` for one commit.
5. **Host matrix direction:** Center detailed hosted testing on `altair`, with lighter tests on `sylvester` and `l2`; retain `marvin` for office-side measurements. This is a proposed smaller subset the author is willing to consider, not evidence that the hosted servers share a location. Final profiles and test durations remain open.
6. **Pre-agreed decision criteria:** Define hard gates (Icechunk conditional-PUT pass, office-link RTT ceiling, 3-year budget cap) and primary workload priority before running tests.
