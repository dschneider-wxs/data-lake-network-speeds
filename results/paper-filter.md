# Stage 0 Paper Filter: 3-Year Capacity, Cost & Network Feasibility

Units: decimal TB/GB/MB (1 TB = 1000 GB). Side-by-side comparison only (no hard disqualification thresholds).

## Dataset Growth Projection

- **Baseline usable:** 20.10 TB
- **Daily growth:** 30.0 GB/day (+32.85 TB over 3 years)
- **Year-3 usable (base):** 52.95 TB
- **Year-3 usable (+10% Icechunk snapshot overhead):** 58.25 TB
- **Empirical chunk size / compression:** 8.0 MB / 1.00x

## 3-Year Storage Capacity & TCO Comparison

| Target | Required Upfront Raw TB | Capacity Status | 3-Year Storage / Hardware | 3-Year Recurring / Ops / Requests | 3-Year Total TCO | Notes |
| :--- | ---: | :--- | ---: | ---: | ---: | :--- |
| `cloudflare-r2` | N/A (managed) | Elastic | $21,431.33 | $21.78 | $21,453.11 | Month 1: $331.65, Month 36: $858.98; Class A: 4.12M ($18.54), Class B: 9.00M ($3.24) |
| `onprem-nas-seaweedfs` | 96.83 TB | Current raw TB unknown (need >= 96.83 TB raw) | $0.00 | $0.00 | $0.00 | Placeholder $0 quotes — fill config/costs.yaml |
| `hosted-nas-seaweedfs` | 96.83 TB | UPGRADE REQUIRED: 15.6 TB current < 96.83 TB required (shortfall 81.23 TB) | $0.00 | $0.00 | $0.00 | Placeholder $0 quotes — fill config/costs.yaml |

> **R2 Rate-Limit Note:** Cloudflare R2 limits writes to 1 write/sec per key (pace Icechunk branch-ref commits >=1.2s apart to avoid throttling).

## Network Transfer Feasibility (Wire-Speed Lower Bounds)

- **Office ISP nominal / measured:** 1000 Mbps nominal (900 Mbps up / 900 Mbps down), monthly cap: unmetered / none known

| Link / Host Port | Bandwidth (Mbps) | Daily Growth (30 GB) | Monthly ML Staging (2.0 TB) |
| :--- | ---: | ---: | ---: |
| `office_upload (marvin -> remote)` | 900 | 4.44 min | 4.94 hr |
| `office_download (remote -> marvin)` | 900 | 4.44 min | 4.94 hr |
| `altair_port` | 2000 | 2.00 min | 2.22 hr |
| `l2_port` | 500 | 8.00 min | 8.89 hr |
| `sylvester_port` | TBD | TBD | TBD |

## Existing Compute Cost Reference (Excluded from Storage TCO)

- `altair` (GTHost, includes current 2 × 7.8 TB attached NAS): $350.00/mo
- `l2` (GTHost testbed): $200.00/mo
- `sylvester` (Bluehost GPU): TBD
