# Data Lake Storage Comparison & Decision Summary

We tested two candidate storage locations—**Cloudflare R2** (managed cloud storage) and a **Hosted Storage Server running SeaweedFS** (currently prototyped on `altair` at GTHost)—from **all four** of our compute servers (`Marvin`, `altair`, `l2dev`, and `sylvester`). Both options passed every data-safety and compatibility check required by our Icechunk/Zarr data lake ([Table 1](#table-1-data-safety--compatibility-checks)).

## Executive Summary

### Distilled Test Results
- **Both candidates are safe for our data lake:** Both **Cloudflare R2** and **Hosted SeaweedFS (GTHost)** passed all 5 data-safety and simultaneous-update checks across all four servers (`Marvin`, `altair`, `l2dev`, and `sylvester`; [Table 1](#table-1-data-safety--compatibility-checks)).
- **Bulk transfer speeds are close over the internet, with a big local win at GTHost:**
  - From the office (`Marvin`), upload speeds are nearly tied (`90–93 MB/s` to GTHost vs. `94–102 MB/s` to R2), while training-data downloads were faster from R2 (`110 MB/s` vs. `67 MB/s`; [Table 2](#table-2-measured-transfer-speeds--response-times)).
  - From `l2dev`, both options saturate its `500 Mbps` port at `~51–55 MB/s`.
  - From `sylvester`, both options hit its `~100 Mbps` network port ceiling at **`~11 MB/s`** (`11.1 MB/s` download to disk from Hosted SeaweedFS vs. `7.9 MB/s` from R2) — meaning `sylvester`'s own network connection is the bottleneck regardless of storage choice.
  - From `altair` (colocated with the hosted prototype), SeaweedFS is **3–4× faster** (`467–680 MB/s` vs. `150–168 MB/s` on R2).
- **Dataset saves and small-file lookups are ~10× faster on SeaweedFS:** Saving an Icechunk update took **`0.03–0.16 seconds`** on Hosted SeaweedFS versus **`1.4–1.9 seconds`** on Cloudflare R2 across all four hosts, and small metadata operations were 3–15× faster ([Table 2](#table-2-measured-transfer-speeds--response-times)).
- **Uncapped office transfers disrupt office internet:** Full-speed `Marvin` → R2 transfers saturated the office fiber line, causing **`11–12%` dropped packets** and spikes up to `93 ms`; Hosted SeaweedFS was milder (`1.6%` packet loss, `2.1 ms` average; [Table 3](#table-3-office-internet-impact-during-transfers)).
- **3-year cost & capacity (`20.1 TB` today + `30 GB/day` growth → `58.25 TB` usable by Year 3):**
  - **Cloudflare R2** scales automatically and costs **`$21,453`** over 3 years (`$332/mo` growing to `$859/mo`), with 99.9% of that cost coming from storage space and only `$22` from read/write API fees ([Table 4](#table-4-3-year-cloudflare-r2-cost-breakdown)).
  - **Hosted SeaweedFS on GTHost (list pricing):** A dedicated small GTHost server (`$150/mo`) plus colocated NAS (`$75/mo per 10 TB`) costs **`$20,250`** over 3 years if we add `10 TB` blocks as we grow (`30 TB` at `$375/mo` in Month 1 → `80 TB` at `$750/mo` in Month 36, keeping 20% free headroom; **$27,000** if renting all `80 TB` upfront). Custom GTHost pricing could lower this further, though off-site backups and ongoing server maintenance are not yet included ([Table 5](#table-5-3-year-storage-capacity--cost-comparison)).
  - **Office NAS (`onprem-nas`):** Needs **`~97 TB` raw upfront** (including drive-failure protection and 20% headroom), leaving our existing `44 TB` office NAS **`53 TB` short** ([Table 5](#table-5-3-year-storage-capacity--cost-comparison)).

### Decisions & Next Steps
- **Cloudflare R2 is the strongest practical choice unless GPU compute can be colocated at GTHost:** The biggest reason to pursue GTHost NAS + SeaweedFS would be colocating storage with `altair` and our GPU training (`sylvester`) in the same data center—but GTHost currently has no GPU servers available in Dallas. With both `sylvester` and `Marvin` offsite from GTHost and R2 alike, saving only **`~$1,200` over 3 years** (`$20,250` vs. `$21,453`) does not justify self-hosting SeaweedFS when Cloudflare R2 provides a fully managed service with high durability.
- **Alternative GTHost cost-saving option (`l2` relocation):** Relocating `l2` from Chicago to Dallas and using it for both the public testbed and the SeaweedFS data lake would eliminate the `$150/mo` dedicated storage server (saving **`$5,400` over 3 years**), bringing 3-year NAS rental to `$14,850`—but it still does not solve the ongoing self-hosting maintenance burden or the durability/backup gap compared to Cloudflare R2.
- **Set aside the office NAS (`onprem-nas`):** Testing is not warranted right now due to office internet bandwidth limits and its `53 TB` raw capacity shortfall.
- **Enable office router QoS for whichever remote storage we choose:** Cap storage transfer bandwidth on the office router so `Marvin`'s data jobs never degrade office calls or browsing.
- **Plan around `sylvester`'s `100 Mbps` network ceiling:** All four compute servers are now benchmarked. Because `sylvester` is capped at `~11 MB/s` on both storage options, downloading a `2 TB` training set takes **`~2–3 days`** (compared to `5–8 hours` on `Marvin`); if heavy dataset staging on `sylvester` is important, check whether Bluehost offers a faster port tier.
- **Investigate hybrid caching system:** Mixing cloud storage and onprem/hosted will still have some friction and this hybrid caching system might be worth investigating https://github.com/aws-samples/sample-s3-hybrid-cache

---

## Discussion by Storage Location

### 1. Cloudflare R2 (Managed Cloud Storage)

- **Strengths:** Passed all data-safety checks ([Table 1](#table-1-data-safety--compatibility-checks)). Zero hardware to buy, expand, or maintain, and storage grows automatically as our dataset grows from `20.1 TB` today to `58.25 TB` usable over 3 years. Zero download fees. Delivered the fastest data download speed to `Marvin` in the office (`110 MB/s`, filling the office line; [Table 2](#table-2-measured-transfer-speeds--response-times)).
- **Trade-offs:**
  - **Slower dataset saves and small-file operations:** Saving a dataset update (an Icechunk commit) took **`1.4–1.9 seconds`** on R2 compared to **`0.03–0.16 seconds`** on SeaweedFS—about **10× slower**—and small metadata reads/writes were 5–15× slower ([Table 2](#table-2-measured-transfer-speeds--response-times)). R2 also enforces a limit of 1 write per second to the same file/reference, so rapid back-to-back saves must be paced slightly apart.
  - **Steady monthly bill that grows every month:** Starts at `$332/month` today and grows to `$859/month` by Month 36 as we add `30 GB/day`.
- **How We Computed the 3-Year R2 Cost (`$21,453.11` Total):**
  Using decimal units (`1 TB = 1,000 GB`, `1 GB = 1,000 MB`), a starting size of `20.1 TB`, daily growth of `30 GB/day`, a `10%` buffer for Icechunk version history (snapshots), an average data chunk size of `8 MB`, `4` dataset saves per day, and `2 TB/month` of machine-learning training downloads ([Table 4](#table-4-3-year-cloudflare-r2-cost-breakdown)):
  1. **Storage (`$21,431.33` — 99.90% of total cost):** Cloudflare charges `$0.015 per GB-month`. We sum the bill month by month for 36 months as the dataset grows from `22,110 GB` in Month 1 (`$331.65/mo`) to `57,265 GB` in Month 36 (`$858.98/mo`).
  2. **Class A Operations — Writes & Saves (`$18.54` — 0.09% of total cost):** Cloudflare charges `$4.50 per million` write/list calls. Adding `30 GB/day` in `8 MB` chunks equals `3,750` chunk writes/day, plus `12` metadata updates/day (`4 saves × 3 updates`). Over 3 years (`1,095 days`), that is **`4.12 million` write operations** (`4.12 × $4.50 = $18.54`).
  3. **Class B Operations — Reads (`$3.24` — 0.01% of total cost):** Cloudflare charges `$0.36 per million` read calls. Downloading `2 TB/month` in `8 MB` chunks equals `250,000` chunk reads/month, plus ~`122` metadata reads/month. Over 36 months, that is **`9.00 million` read operations** (`9.00 × $0.36 = $3.24`).
  - **Bottom line on R2 pricing:** Almost **100% of the cost is raw storage space**—API read/write fees are negligible (~$22 over 3 years) and bandwidth downloads are free.

### 2. Hosted Storage Server with SeaweedFS (GTHost)

- **Strengths:** Passed all data-safety checks ([Table 1](#table-1-data-safety--compatibility-checks)). Dataset saves are **~10× faster** than R2 (`0.03–0.16 seconds` vs. `1.4–1.9 seconds`), and small metadata operations are 5–15× faster ([Table 2](#table-2-measured-transfer-speeds--response-times)). Because the storage sits at GTHost, `altair` gets **3–4× higher throughput** (`467–680 MB/s`) than it gets from R2.
- **Pricing & Capacity (Starting List Quote):**
  - GTHost offers a dedicated small server for **`$150/month`** plus colocated NAS storage at **`$75/month per 10 TB`** (`$7.50/TB-month`—half of R2's `$15/TB-month` storage rate, billed in 10 TB steps). Custom pricing may improve this further.
  - Assuming GTHost's colocated NAS is provider-protected usable space and we keep 20% free headroom (`72.8 TB` needed by Month 36 → `80 TB` in 10 TB blocks):
    - **Scaling in 10 TB blocks as we grow:** Starts at `30 TB` (`$150 + $225 = $375/mo` in Month 1) and grows to `80 TB` (`$150 + $600 = $750/mo` by Month 36) → **`$20,250`** over 3 years (`$5,400` server + `$14,850` NAS), which is **`$1,203` less than Cloudflare R2** (`$21,453`) before any custom discount ([Table 5](#table-5-3-year-storage-capacity--cost-comparison)).
    - **If rented upfront from Month 1 (`80 TB` fixed):** `$750/mo` → **`$27,000`** over 3 years (`$32,400` if we also had to pay for our own RAID overhead at `100 TB`).
  - **What is not yet in that `$20,250` figure:** Off-site backups and our team's time to maintain SeaweedFS and the dedicated server.
- **Strategic Assessment & Trade-offs:**
  - **Colocation is the only strong case for GTHost—and Dallas lacks GPUs right now:** The biggest reason to pursue a GTHost NAS + SeaweedFS server would be colocating storage with `altair` and possibly `sylvester` in the same data center. However, GTHost has no GPU servers available in Dallas right now. With both `sylvester` and `Marvin` offsite from GTHost and Cloudflare R2 alike, there is not a strong argument for self-hosting SeaweedFS on GTHost: the list-price delta is only **`~$1,200` over 3 years** (`$20,250` vs. `$21,453`), while Cloudflare R2 provides a fully managed service with excellent durability and zero server maintenance.
  - **Alternative — relocate `l2` from Chicago to Dallas:** Moving `l2` into the Dallas data center and sharing it as both the testbed and SeaweedFS storage server would avoid the `$150/mo` dedicated server fee, saving **`$5,400` over 3 years** (`$150 × 36`, bringing the 3-year NAS rental to `$14,850`). However, this still leaves our team with the self-hosting maintenance burden and the durability/backup gap compared to Cloudflare R2.
  - **Do not host production storage on `altair` itself:** `altair`'s current attached drives (`15.6 TB` raw) are too small even for today's `20.1 TB` dataset, and we routinely saturate `altair` with heavy multiprocessing compute jobs. Adding SeaweedFS request processing, disk I/O, and chunk decompression on top of `altair` is an unnecessary burden that would contend for CPU/memory and negatively affect other workloads.
  - **If GTHost is still explored further:** Confirm custom volume pricing, whether `10 TB` blocks can be added incrementally with provider-managed drive-failure protection, and what off-site backup costs would add.
  - **Note on local read speed:** In the prototype test, `altair`'s extremely fast raw read speed (`7,793 MB/s`) came from server memory (RAM cache) rather than disk because reads immediately followed writes. Real cold-disk reads will be slower, though still well above WAN speeds.

### 3. Office NAS with SeaweedFS (On-Premises — Deferred)

- **Decision:** **Not worth testing at this time.**
- **Why:**
  1. **Office internet bottleneck:** Serving our hosted compute servers (`altair`, `l2dev`, and `sylvester`) from the office NAS would push terabytes of traffic through the office internet connection, risking disruption to day-to-day office internet use.
  2. **Capacity shortfall:** The existing office NAS has `44.0 TB` of raw space—enough for today's `20.1 TB` dataset, but **`52.83 TB` short** of the `96.83 TB` raw space needed to last 3 years at `30 GB/day` ([Table 5](#table-5-3-year-storage-capacity--cost-comparison)).

---

## Discussion by Compute Location

### `Marvin` (Office GPU Server — 900 Mbps Office Fiber)

- **Upload / write speed:** Essentially tied between both options—`90–93 MB/s` to Hosted SeaweedFS vs. `94–102 MB/s` to Cloudflare R2 ([Table 2](#table-2-measured-transfer-speeds--response-times)).
- **Download speed for training data:** Faster from Cloudflare R2 (`110 MB/s`, saturating the full office fiber line) than from Hosted SeaweedFS (`67 MB/s`). At `67–110 MB/s`, downloading a `2 TB` monthly training set takes roughly `5–8 hours`.
- **Dataset save responsiveness:** Much faster on Hosted SeaweedFS (`0.14 s`) than Cloudflare R2 (`1.43 s`).
- **Office network impact & QoS requirement:** Because Cloudflare's network is only `2 ms` away from the office, `Marvin` immediately maxed out the office fiber line during R2 transfers, causing **`11–12%` packet loss** and latency spikes up to `93 ms` ([Table 3](#table-3-office-internet-impact-during-transfers)). Hosted SeaweedFS was gentler (`1.6%` packet loss, `2.1 ms` average latency). **Action item:** Regardless of whether we choose R2 or GTHost, configure **QoS on the office router** to cap storage transfer bandwidth so `Marvin`'s data jobs never interfere with office internet.

### `altair` (GTHost General Compute — 2 Gbps Port)

- **To Hosted SeaweedFS (colocated):** Very fast across the board—`467–630 MB/s` writes, `680 MB/s` training-data downloads, and `0.03 s` saves ([Table 2](#table-2-measured-transfer-speeds--response-times)). Because `altair` is frequently maxed out by multiprocessing jobs, production SeaweedFS should live on a **separate colocated GTHost storage server** rather than on `altair` itself—preserving fast local-network access without burdening `altair` with storage serving and chunk decompression overhead.
- **To Cloudflare R2:** Solid bulk speeds (`150–168 MB/s` for Icechunk workflows; `229–238 MB/s` raw, which nearly fills `altair`'s 2 Gbps uplink), but saves take `1.50 s`—about 50× slower than local SeaweedFS.

### `l2dev` (GTHost Public Testbed — 500 Mbps Port)

- **Bulk speed:** Virtually identical on both targets (`53–55 MB/s` on Hosted SeaweedFS vs. `50–52 MB/s` on Cloudflare R2; [Table 2](#table-2-measured-transfer-speeds--response-times)). Both options already saturate ~85% of `l2dev`'s `500 Mbps` (`62.5 MB/s`) network port.
- **Responsiveness:** Small metadata reads are ~7× faster on Hosted SeaweedFS (`25 ms` vs. `179 ms` on R2), which directly helps public-facing testbed apps doing frequent small lookups; dataset saves are also much faster (`0.16 s` vs. `1.93 s` on R2) ([Table 2](#table-2-measured-transfer-speeds--response-times)).

### `sylvester` (Bluehost GPU Server — ~100 Mbps Port)

- **Network ceiling is the bottleneck:** `sylvester` measured **`88–90 Mbps`** on the network speed test and **`~10.9–11.7 MB/s`** on raw bulk transfers to **both** Hosted SeaweedFS and Cloudflare R2—confirming a **`100 Mbps` (`12.5 MB/s`) port limit** on `sylvester` ([Table 2](#table-2-measured-transfer-speeds--response-times)).
- **Writes & training-data downloads:** Icechunk writes are tied at **`~10.9–11.4 MB/s`** on both targets. Downloading training data to disk was slightly faster from Hosted SeaweedFS (**`11.1 MB/s`**, filling the port) than from Cloudflare R2 (**`7.9 MB/s`**). At these speeds, downloading a `2 TB` monthly training batch takes roughly **`50–70 hours` (2–3 days)** ([Table 6](#table-6-network-transfer-time-estimates-best-case-wire-speed)).
- **Responsiveness:** Dataset saves are ~11× faster on Hosted SeaweedFS (`0.13 s` vs. `1.43 s` on R2), and small metadata reads/writes are 2.5–6× faster (`55 / 63 ms` vs. `354 / 164 ms` on R2).

---

## Reference Tables

### Table 1: Data Safety & Compatibility Checks

Every candidate storage system must safely handle simultaneous updates without overwriting data (Stage 1 Icechunk conformance checks).

| Storage Option | Software / Service | Status | Latest Tested From | Details |
| :--- | :--- | :--- | :--- | :--- |
| Hosted Storage (`hosted-nas-seaweedfs`) | SeaweedFS 4.56 | **PASS** | `sylvester` | All 5 safety checks passed (all 4 hosts) |
| Cloudflare R2 (`cloudflare-r2`) | Cloudflare R2 (managed) | **PASS** | `sylvester` | All 5 safety checks passed (all 4 hosts) |
| Office NAS (`onprem-nas-seaweedfs`) | SeaweedFS 4.56 | Deferred | N/A | Testing not warranted (office-link & capacity limits) |

### Table 2: Measured Transfer Speeds & Response Times

Latest completed benchmark run for each compute server and storage option. Higher MB/s is faster; lower ms (milliseconds) is faster.

| Compute Server | Storage Option | Network Speed Test Up/Down (Mbps) | Network Ping Typical/Peak (ms) | Raw S3 Bulk Write/Read (MB/s) | Small Metadata Write/Read (ms) | Icechunk Single / Multi-Worker Write / Download to Disk (MB/s) | Dataset Save Time (ms) | Cache State |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- | ---: | :--- |
| `Marvin` | Hosted SeaweedFS | 131.8 / 530.1 | 17.1 / 17.9 | 54.4 / 75.5 | 39.7 / 20.9 | 90.0 / 92.9 / 67.4 | 136.4 | Warm |
| `Marvin` | Cloudflare R2 | N/A | 2.1 / 2.3 | 106.3 / 48.9 | 315.8 / 109.1 | 94.2 / 101.8 / 110.3 | 1425.5 | Warm |
| `altair` | Hosted SeaweedFS | 92748.3 / 98335.2 | 0.0 / 0.1 | 689.2 / 7793.2 | 6.9 / 3.0 | 466.9 / 630.1 / 679.6 | 29.5 | Warm |
| `altair` | Cloudflare R2 | N/A | 1.0 / 1.1 | 237.9 / 229.2 | 403.7 / 143.2 | 150.1 / 167.7 / 163.2 | 1501.9 | Warm |
| `l2dev` | Hosted SeaweedFS | 450.8 / 333.7 | 21.4 / 21.5 | 56.8 / 57.3 | 28.5 / 24.8 | 53.8 / 54.5 / 53.0 | 162.3 | Warm |
| `l2dev` | Cloudflare R2 | N/A | 1.3 / 1.4 | 59.6 / 59.5 | 469.0 / 178.6 | 50.1 / 51.9 / 50.7 | 1931.0 | Warm |
| `sylvester` | Hosted SeaweedFS | 87.9 / 89.7 | 14.9 / 15.1 | 10.9 / 11.5 | 55.2 / 63.1 | 10.9 / 10.9 / 11.1 | 125.2 | Warm |
| `sylvester` | Cloudflare R2 | N/A | 1.2 / 1.4 | 11.7 / 11.4 | 353.6 / 163.5 | 11.3 / 11.4 / 7.9 | 1428.6 | Warm |

*Notes: Network speed tests (`iperf3`) are only possible against servers we control (not managed Cloudflare R2). "Warm" cache state means reads ran immediately after writes in the same test, so `altair`'s `7,793 MB/s` local read reflects server memory cache rather than disk.*

### Table 3: Office Internet Impact During Transfers

External office internet responsiveness measured from `Marvin` to `1.1.1.1` (idle baseline: `2.4 ms`, `0%` packet loss).

| Compute Server | Storage Option | Tested Rate Cap (Mbps) | Observed Office Internet Impact | Timestamp (UTC) |
| :--- | :--- | ---: | :--- | :--- |
| `Marvin` | Cloudflare R2 | 450.0 *(applies to speed test only)* | Peak response time `92.9 ms` (`4.9 ms` avg), **`11.3–12%` packet loss** during bulk transfers | 2026-12-03T00:31:37Z |
| `Marvin` | Hosted SeaweedFS | 450.0 *(applies to speed test only)* | Peak response time `70.3 ms` (`2.1 ms` avg), **`1.6%` packet loss** (1,336 packets) | 2026-12-03T00:22:27Z |

### Table 4: 3-Year Cloudflare R2 Cost Breakdown

Assumes `20.1 TB` starting data, `30 GB/day` growth, `10%` snapshot history overhead, `8 MB` average chunk size, `4` saves/day, and `2 TB/month` of training-data downloads.

| Cost Category | Pricing Rate | 3-Year Volume / Operations | 3-Year Cost | Share of Total |
| :--- | :--- | :--- | ---: | ---: |
| **Storage Space** | `$0.015 / GB-month` | `22.1 TB` (Mo 1, `$331.65`) → `57.3 TB` (Mo 36, `$858.98`) | **$21,431.33** | 99.90% |
| **Class A (Writes & Saves)** | `$4.50 / million` | `4.12 million` operations (`3,762/day × 1,095 days`) | **$18.54** | 0.09% |
| **Class B (Reads)** | `$0.36 / million` | `9.00 million` operations (`250,122/month × 36 months`) | **$3.24** | 0.01% |
| **Data Downloads (Egress)** | `$0.00 / GB` | Unmetered | **$0.00** | 0.00% |
| **Total 3-Year R2 Cost** | | | **$21,453.11** | **100%** |

### Table 5: 3-Year Storage Capacity & Cost Comparison

Dataset growth projection: `20.10 TB` baseline + `32.85 TB` over 3 years (`30 GB/day`) = `52.95 TB` base, or **`58.25 TB` usable** with `10%` Icechunk version history. With `20%` free-space headroom, that requires **`72.81 TB`** of provider-protected NAS space (rounding to `80 TB` in `10 TB` blocks) or **`96.83 TB` raw** if managing `1.33×` drive-failure protection ourselves.

| Storage Option | 3-Year Space Needed | Current Capacity Status | 3-Year Storage / Hardware | 3-Year Server / Ops / Requests | 3-Year Total Cost | Notes |
| :--- | ---: | :--- | ---: | ---: | ---: | :--- |
| Cloudflare R2 | 58.25 TB usable | Grows automatically | $21,431.33 | $21.78 | **$21,453.11** | `$332/mo` → `$859/mo`; no hardware to manage; 1 write/sec per-key limit |
| Hosted SeaweedFS (GTHost — scaling 10 TB blocks) | 72.81 TB usable (`80 TB` billed) | Dedicated server + colocated NAS (replaces `altair`'s `15.6 TB`) | $14,850.00 | $5,400.00 | **$20,250.00** | `$375/mo` (30 TB) → `$750/mo` (80 TB); list price before custom discount; excludes off-site backups & ops |
| Hosted SeaweedFS (GTHost — 80 TB fixed upfront) | 72.81 TB usable (`80 TB` billed) | Same as above, rented upfront from Month 1 | $21,600.00 | $5,400.00 | **$27,000.00** | `$750/mo` flat (`$32,400` if `100 TB` raw needed); excludes off-site backups & ops |
| Office NAS (SeaweedFS) | 96.83 TB raw | **Upgrade required:** `44.0 TB` current (`52.83 TB` short) | TBD | TBD | **TBD** | Deferred due to office-link restrictions |

*Context (excluded from storage cost above): existing compute servers cost `$350/mo` (`altair`, includes current `15.6 TB` drives), `$200/mo` (`l2dev`), and TBD (`sylvester`).*

### Table 6: Network Transfer Time Estimates (Best-Case Wire Speed)

Minimum theoretical transfer times at 100% of each server's network speed (real-world times will be slightly longer when QoS or protocol overhead applies).

| Network Link / Server Port | Port Speed (Mbps) | Daily New Data (`30 GB`) | Monthly Training Download (`2.0 TB`) |
| :--- | ---: | ---: | ---: |
| Office Upload (`Marvin` → remote) | 900 | 4.4 min | 4.9 hr |
| Office Download (remote → `Marvin`) | 900 | 4.4 min | 4.9 hr |
| `altair` (GTHost) | 2,000 | 2.0 min | 2.2 hr |
| `l2dev` (GTHost) | 500 | 8.0 min | 8.9 hr |
| `sylvester` (Bluehost — observed port cap) | 100 | 40.0 min | 44.4 hr |


