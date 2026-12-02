    # SeaweedFS S3 over WireGuard Setup Guide

End-to-end runbook for standing up a self-hosted **SeaweedFS S3** benchmark endpoint over a dedicated **WireGuard** tunnel (`wg-s3`) on a multi-admin Linux host (e.g., `altair` or `marvin`).

Key design choices:
- **Separate WireGuard interface (`wg-s3`, UDP `51821`)** so existing VPNs (such as `wg0` / SonicWall CSE) are untouched.
- **No public S3 port** — SeaweedFS binds only to `127.0.0.1:8333` and the host's private WireGuard IP.
- **Multi-admin safe** — runs SeaweedFS as your own UID/GID in a user-owned directory, with a hard volume cap, and uses a standalone `seaweedfs-s3.service` systemd unit instead of modifying the shared `docker.service`.

---

## 0. Pre-Flight Checks (Run on Every Host)

Before changing anything, check for existing VPN interfaces, subnet overlaps, disk space, and your UID/GID:

```bash
# 1. Check existing WireGuard interfaces and VPN services
sudo wg show
ip -brief addr
systemctl list-units --type=service --state=running | grep -iE 'wg|wireguard|tailscale|netbird|vpn'

# 2. Check routing tables so your WireGuard subnet does not overlap
ip route

# 3. On the storage host: check free space on the target mount and your UID/GID
df -h /mnt/b          # replace /mnt/b with your target storage mount
id                    # note uid and gid for docker-compose.yml
```

- If `wg0` already exists (e.g., `sonicwall-cse-wgs.service`), **leave `wg0` alone** and use `wg-s3` on UDP `51821`.
- Pick a private `/24` not present in `ip route` on any host (e.g., `10.100.0.0/24` or `10.200.0.0/24`; avoid `10.10.10.0/24` office LAN and Docker's `172.17–172.31.0.0/16`).

---

## 1. Plan the WireGuard Topology

Example addressing on `10.100.0.0/24`:

| Host | WireGuard IP | Network Location |
| :--- | :--- | :--- |
| `altair` | `10.100.0.1` | GTHost (public IP) |
| `marvin` | `10.100.0.2` | Office LAN (behind NAT) |
| `sylvester` | `10.100.0.3` | GTHost (public IP) |
| `l2` | `10.100.0.4` | GTHost (public IP) |

### Handling NAT when `marvin` is the storage host

- **When a public-IP host (`altair`) is the hub:** `altair` listens on UDP `51821`; `marvin`, `sylvester`, and `l2` connect to `altair`'s public IP with `PersistentKeepalive = 25`.
- **When `marvin` (behind office NAT) is the storage host**, you have two options:
  1. **No office router changes (recommended):** Each GTHost client (`altair`, `sylvester`, `l2`) sets `ListenPort = 51821` (and allows UDP `51821` inbound in its firewall). `marvin` has a `[Peer]` entry for each GTHost host with its `Endpoint = <public-ip>:51821` and `PersistentKeepalive = 25`. Once `marvin` initiates the outbound handshake, traffic flows bidirectionally and GTHost hosts can reach `http://10.100.0.2:8333` directly.
  2. **Office router port-forward:** Forward UDP `51821` on the office router to `marvin` and configure `marvin` as a standard hub with `ListenPort = 51821`.

> **Note:** If you already set up `wg-s3` between `altair`, `marvin`, and `sylvester` with `altair` as the hub, you can alternatively keep `wg-s3` as-is and either add direct peer entries between `marvin` and `sylvester`/`l2` (Option 1 above) or use a second interface (e.g., `wg-marvin` on `10.200.0.0/24`, UDP `51822`) if you want complete isolation.

---

## 2. Install WireGuard and Generate Keys (All Hosts)

Install WireGuard on every participating host:

```bash
sudo apt update && sudo apt install -y wireguard
```

Generate a keypair **separately on each host** (never copy private keys between machines):

```bash
umask 077
sudo mkdir -p /etc/wireguard
wg genkey | sudo tee /etc/wireguard/wg-s3.key | wg pubkey | sudo tee /etc/wireguard/wg-s3.pub
```

---

## 3. Configure WireGuard (`/etc/wireguard/wg-s3.conf`)

Create `/etc/wireguard/wg-s3.conf` with `chmod 600` on each host.

### Option A: Storage host has a static public IP (Hub-and-Spoke)

**On the hub (storage host, e.g., `altair` at `10.100.0.1`):**
```ini
[Interface]
Address = 10.100.0.1/24
ListenPort = 51821
PrivateKey = <hub private key>

# marvin
[Peer]
PublicKey = <marvin public key>
AllowedIPs = 10.100.0.2/32

# sylvester
[Peer]
PublicKey = <sylvester public key>
AllowedIPs = 10.100.0.3/32

# l2
[Peer]
PublicKey = <l2 public key>
AllowedIPs = 10.100.0.4/32
```

**On each client (e.g., `marvin` at `10.100.0.2`):**
```ini
[Interface]
Address = 10.100.0.2/24
PrivateKey = <client private key>

[Peer]
PublicKey = <hub public key>
Endpoint = <hub-public-ip>:51821
AllowedIPs = 10.100.0.1/32
PersistentKeepalive = 25
```

### Option B: Storage host is behind office NAT (`marvin` at `10.100.0.2`, no router port-forwarding)

**On `marvin` (storage host — initiates outbound to each GTHost client):**
```ini
[Interface]
Address = 10.100.0.2/24
PrivateKey = <marvin private key>

# altair
[Peer]
PublicKey = <altair public key>
Endpoint = <altair-public-ip>:51821
AllowedIPs = 10.100.0.1/32
PersistentKeepalive = 25

# sylvester
[Peer]
PublicKey = <sylvester public key>
Endpoint = <sylvester-public-ip>:51821
AllowedIPs = 10.100.0.3/32
PersistentKeepalive = 25

# l2
[Peer]
PublicKey = <l2 public key>
Endpoint = <l2-public-ip>:51821
AllowedIPs = 10.100.0.4/32
PersistentKeepalive = 25
```

**On each GTHost client (e.g., `altair` at `10.100.0.1` — listens for `marvin`):**
```ini
[Interface]
Address = 10.100.0.1/24
ListenPort = 51821
PrivateKey = <client private key>

# marvin
[Peer]
PublicKey = <marvin public key>
AllowedIPs = 10.100.0.2/32
```

### Open Firewall Ports

On whichever host(s) have `ListenPort = 51821`, allow UDP `51821` inbound. On the **storage host**, allow S3 (`8333`) and optional `iperf3` (`5201`) **only** on `wg-s3`:

```bash
# On host(s) listening on UDP 51821:
sudo ufw allow 51821/udp

# On the storage host (replace <HOST_WG_IP> with e.g. 10.100.0.1 or 10.100.0.2):
sudo ufw allow in on wg-s3 to <HOST_WG_IP> port 8333 proto tcp
sudo ufw allow in on wg-s3 to <HOST_WG_IP> port 5201 proto tcp
```

### Bring Up and Verify WireGuard

Run on the listening host(s) first, then the connecting host(s):

```bash
sudo chmod 600 /etc/wireguard/wg-s3.conf
sudo wg-quick up wg-s3
sudo systemctl enable wg-quick@wg-s3
```

Verify handshake and connectivity from each client:

```bash
sudo wg show wg-s3          # confirm "latest handshake" is recent
ping -c 4 <HOST_WG_IP>
```

---

## 4. Configure SeaweedFS S3 on the Storage Host

Set your variables for the target host (adjust `STORAGE_DIR`, `HOST_WG_IP`, `UID_GID`, and `VOLUME_MAX` as needed):

```bash
STORAGE_DIR="/mnt/b/dominik/seaweedfs"   # user-owned directory on the target mount
HOST_WG_IP="10.100.0.2"                  # storage host's wg-s3 IP (e.g. 10.100.0.1 for altair, 10.100.0.2 for marvin)
UID_GID="$(id -u):$(id -g)"
BUCKET_NAME="bench-storage"
VOLUME_MAX="10"                          # 10 * 30 GiB = 300 GiB hard cap
```

### 4.1 Create Directories and Generate Least-Privilege Credentials

```bash
mkdir -p "${STORAGE_DIR}/data" "${STORAGE_DIR}/config"
chmod 700 "${STORAGE_DIR}/config"

ADMIN_ACCESS_KEY="swadmin_$(openssl rand -hex 8)"
ADMIN_SECRET_KEY="$(openssl rand -hex 24)"
BENCH_ACCESS_KEY="swbench_$(openssl rand -hex 8)"
BENCH_SECRET_KEY="$(openssl rand -hex 24)"

cat > "${STORAGE_DIR}/config/s3.json" <<EOF
{
  "identities": [
    {
      "name": "admin",
      "credentials": [
        {
          "accessKey": "${ADMIN_ACCESS_KEY}",
          "secretKey": "${ADMIN_SECRET_KEY}"
        }
      ],
      "actions": [
        "Admin",
        "Read",
        "List",
        "Tagging",
        "Write"
      ]
    },
    {
      "name": "bench",
      "credentials": [
        {
          "accessKey": "${BENCH_ACCESS_KEY}",
          "secretKey": "${BENCH_SECRET_KEY}"
        }
      ],
      "actions": [
        "Read:${BUCKET_NAME}",
        "Write:${BUCKET_NAME}",
        "List:${BUCKET_NAME}",
        "Tagging:${BUCKET_NAME}"
      ]
    }
  ]
}
EOF
chmod 600 "${STORAGE_DIR}/config/s3.json"

cat > "${STORAGE_DIR}/.env" <<EOF
SEAWEEDFS_ENDPOINT=http://127.0.0.1:8333
SEAWEEDFS_WG_ENDPOINT=http://${HOST_WG_IP}:8333
SEAWEEDFS_BUCKET=${BUCKET_NAME}
SEAWEEDFS_ADMIN_ACCESS_KEY=${ADMIN_ACCESS_KEY}
SEAWEEDFS_ADMIN_SECRET_KEY=${ADMIN_SECRET_KEY}
SEAWEEDFS_BENCH_ACCESS_KEY=${BENCH_ACCESS_KEY}
SEAWEEDFS_BENCH_SECRET_KEY=${BENCH_SECRET_KEY}
EOF
chmod 600 "${STORAGE_DIR}/.env"
```

### 4.2 Create `docker-compose.yml`

`restart: "no"` is intentional so Docker does not race `wg-quick@wg-s3.service` on boot; systemd handles startup ordering and crash restarts in Step 5.

```bash
cat > "${STORAGE_DIR}/docker-compose.yml" <<EOF
services:
  seaweedfs:
    image: chrislusf/seaweedfs:4.56
    container_name: seaweedfs-s3
    restart: "no"
    user: "${UID_GID}"
    ports:
      - "127.0.0.1:8333:8333"
      - "${HOST_WG_IP}:8333:8333"
    volumes:
      - ${STORAGE_DIR}/data:/data
      - ${STORAGE_DIR}/config/s3.json:/etc/seaweedfs/s3.json:ro
    command:
      - server
      - -dir=/data
      - -ip=127.0.0.1
      - -ip.bind=0.0.0.0
      - -master.volumeSizeLimitMB=30720
      - -volume.max=${VOLUME_MAX}
      - -filer
      - -s3
      - -s3.port=8333
      - -s3.config=/etc/seaweedfs/s3.json
      - -s3.iam=false
      - -s3.port.iceberg=0
      - -s3.port.lance=0
EOF
```

Pull the pinned image beforehand:

```bash
docker pull chrislusf/seaweedfs:4.56
```

---

## 5. Set Up the Dedicated Systemd Service (Multi-Admin Safe)

Because `altair` and `marvin` are shared multi-admin machines, avoid editing `docker.service`. Instead, create an isolated `seaweedfs-s3.service` that waits for Docker, `wg-quick@wg-s3.service`, and the storage mount.

```bash
STORAGE_MOUNT="/mnt/b"   # mountpoint containing STORAGE_DIR

cat > "${STORAGE_DIR}/seaweedfs-s3.service" <<EOF
[Unit]
Description=SeaweedFS S3 Compose Stack
Requires=docker.service
After=docker.service wg-quick@wg-s3.service
Wants=wg-quick@wg-s3.service
RequiresMountsFor=${STORAGE_MOUNT}

[Service]
Type=simple
WorkingDirectory=${STORAGE_DIR}
ExecStart=/usr/bin/docker compose up --remove-orphans
ExecStop=/usr/bin/docker compose down
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF
```

Install, enable, and start the service:

```bash
sudo cp "${STORAGE_DIR}/seaweedfs-s3.service" /etc/systemd/system/seaweedfs-s3.service
sudo systemctl daemon-reload
sudo systemctl enable --now seaweedfs-s3.service
sudo systemctl status seaweedfs-s3.service
```

*(If you previously started the container manually with `docker compose up -d`, run `cd "${STORAGE_DIR}" && docker compose down` before `sudo systemctl enable --now seaweedfs-s3.service`.)*

---

## 6. Provision Bucket, Lifecycle TTL & Verify S3 Conformance

Run the following on the storage host to create `bench-storage`, set a 48-hour expiration rule, and verify auth isolation + Icechunk conditional-PUT conformance:

```bash
set -euo pipefail
source "${STORAGE_DIR}/.env"

# 1. Health & anonymous-access checks
curl -sf -o /dev/null -w "Loopback /status -> HTTP %{http_code}\n" "${SEAWEEDFS_ENDPOINT}/status"
curl -sf -o /dev/null -w "WireGuard /status -> HTTP %{http_code}\n" "${SEAWEEDFS_WG_ENDPOINT}/status"
curl -s  -o /dev/null -w "Anonymous GET / -> HTTP %{http_code} (expect 403)\n" "${SEAWEEDFS_ENDPOINT}/"

# 2. Create bucket and apply 48h TTL + 1-day incomplete-multipart abort
AWS_ACCESS_KEY_ID="${SEAWEEDFS_ADMIN_ACCESS_KEY}" \
AWS_SECRET_ACCESS_KEY="${SEAWEEDFS_ADMIN_SECRET_KEY}" \
AWS_DEFAULT_REGION=us-east-1 \
aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3 mb "s3://${SEAWEEDFS_BUCKET}"

AWS_ACCESS_KEY_ID="${SEAWEEDFS_ADMIN_ACCESS_KEY}" \
AWS_SECRET_ACCESS_KEY="${SEAWEEDFS_ADMIN_SECRET_KEY}" \
AWS_DEFAULT_REGION=us-east-1 \
aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api put-bucket-lifecycle-configuration \
  --bucket "${SEAWEEDFS_BUCKET}" \
  --lifecycle-configuration '{
    "Rules": [
      {
        "ID": "bench-48h-ttl",
        "Filter": {"Prefix": ""},
        "Status": "Enabled",
        "Expiration": {"Days": 2},
        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 1}
      }
    ]
  }'

# 3. Verify least-privilege bench key + Icechunk S3 primitives
export AWS_ACCESS_KEY_ID="${SEAWEEDFS_BENCH_ACCESS_KEY}"
export AWS_SECRET_ACCESS_KEY="${SEAWEEDFS_BENCH_SECRET_KEY}"
export AWS_DEFAULT_REGION=us-east-1
export AWS_REQUEST_CHECKSUM_CALCULATION=when_required
export AWS_RESPONSE_CHECKSUM_VALIDATION=when_required

TMPF=$(mktemp)
OUT=$(mktemp)
printf "payload-v1-0123456789" > "$TMPF"

# If-None-Match: * (create-if-absent)
ETAG=$(aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api put-object \
  --bucket "${SEAWEEDFS_BUCKET}" --key "cond-test.bin" \
  --body "$TMPF" --if-none-match "*" --query ETag --output text)
echo "First PUT succeeded: ETag=${ETAG}"

if aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api put-object \
  --bucket "${SEAWEEDFS_BUCKET}" --key "cond-test.bin" \
  --body "$TMPF" --if-none-match "*" 2>/dev/null; then
  echo "FAIL: duplicate If-None-Match: * should have returned 412" >&2; exit 1
else
  echo "PASS: duplicate If-None-Match: * rejected (412)"
fi

# If-Match: <etag> (CAS)
printf "payload-v2-abcdefghij" > "$TMPF"
if aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api put-object \
  --bucket "${SEAWEEDFS_BUCKET}" --key "cond-test.bin" \
  --body "$TMPF" --if-match '"00000000000000000000000000000000"' 2>/dev/null; then
  echo "FAIL: wrong If-Match should have returned 412" >&2; exit 1
else
  echo "PASS: wrong If-Match rejected (412)"
fi

ETAG2=$(aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api put-object \
  --bucket "${SEAWEEDFS_BUCKET}" --key "cond-test.bin" \
  --body "$TMPF" --if-match "${ETAG}" --query ETag --output text)
echo "PASS: matching If-Match succeeded: ETag=${ETAG2}"

# Byte-range GetObject
aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api get-object \
  --bucket "${SEAWEEDFS_BUCKET}" --key "cond-test.bin" \
  --range "bytes=0-9" "$OUT" >/dev/null
echo "PASS: byte-range GET returned: $(cat "$OUT")"

# Verify bench cannot create other buckets
if aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3 mb "s3://unauthorized-bucket" 2>/dev/null; then
  echo "FAIL: bench should not be able to create buckets" >&2; exit 1
else
  echo "PASS: bench denied CreateBucket"
fi

# Cleanup
aws --endpoint-url "${SEAWEEDFS_ENDPOINT}" s3api delete-object \
  --bucket "${SEAWEEDFS_BUCKET}" --key "cond-test.bin" >/dev/null
rm -f "$TMPF" "$OUT"
```

### Verify from a Remote Client Host

From another host on `wg-s3`:

```bash
curl -i "http://<HOST_WG_IP>:8333/status"    # expect HTTP 200
```

For Tier 0 wire-ceiling benchmarks on the exact same WireGuard path, ensure `iperf3 -s` is running on the storage host (either system `iperf3` service or bound explicitly to the WireGuard IP during the maintenance window):

```bash
iperf3 -s -B <HOST_WG_IP> -p 5201
```

Then verify port `5201` is reachable from the remote client (if this times out while port `8333` succeeds, confirm `sudo ufw allow in on wg-s3 to <HOST_WG_IP> port 5201 proto tcp` is active on the storage host):

```bash
iperf3 -c <HOST_WG_IP> -p 5201 -t 2 --connect-timeout 3000
```

---

## 7. Day-2 Operations & Teardown

```bash
# Service management
sudo systemctl status seaweedfs-s3
sudo systemctl restart seaweedfs-s3
journalctl -u seaweedfs-s3 -f

# WireGuard status
sudo wg show wg-s3

# Full teardown (storage host)
sudo systemctl disable --now seaweedfs-s3
sudo rm -f /etc/systemd/system/seaweedfs-s3.service
sudo systemctl daemon-reload
sudo systemctl disable --now wg-quick@wg-s3
```
