"""Tier 0 network wire ceiling (iperf3), RTT (ICMP/TCP fallback), and SFTP baseline."""

from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse

import numpy as np

from bench.models import BenchmarkConfig, TargetConfig, Tier0Result
from bench.safety import CleanupRegistry

PING_SAMPLES = 20
PING_TIME_RE = re.compile(r"time[=<]\s*([0-9]+(?:\.[0-9]+)?)\s*ms")
PING_LOSS_RE = re.compile(r"([0-9]+(?:\.[0-9]+)?)%\s+packet loss")


def _parse_endpoint_host_port(endpoint_url: str) -> tuple[str, int]:
    parsed = urlparse(endpoint_url)
    host = parsed.hostname or endpoint_url
    if parsed.port is not None:
        return host, parsed.port
    return host, 443 if parsed.scheme == "https" else 80


def _run_iperf3_direction(
    *,
    host: str,
    port: int,
    duration_s: int,
    streams: int,
    reverse: bool,
    rate_limit_mbps: float | None,
    timeout_s: float,
) -> float | None:
    cmd = [
        "iperf3",
        "-J",
        "-c",
        host,
        "-p",
        str(port),
        "-t",
        str(duration_s),
        "-P",
        str(streams),
    ]
    if reverse:
        cmd.append("-R")
    if rate_limit_mbps is not None and rate_limit_mbps > 0:
        cmd.extend(["-b", f"{rate_limit_mbps:.2f}M"])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s)
    except (OSError, subprocess.SubprocessError) as exc:
        print(
            f"Tier 0 iperf3 warning ({'download' if reverse else 'upload'}): {exc}", file=sys.stderr
        )
        return None

    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout).strip().splitlines()[:1]
        print(
            f"Tier 0 iperf3 skipped ({'download' if reverse else 'upload'}): "
            f"{msg[0] if msg else f'exit {proc.returncode}'}",
            file=sys.stderr,
        )
        return None

    try:
        data = json.loads(proc.stdout)
        end = data["end"]
        bps = (
            end["sum_received"]["bits_per_second"]
            if reverse
            else end["sum_sent"]["bits_per_second"]
        )
        return float(bps) / 1_000_000.0
    except (KeyError, ValueError, TypeError) as exc:
        print(f"Tier 0 iperf3 parse warning: {exc}", file=sys.stderr)
        return None


def _probe_icmp_rtt(host: str, samples: int = PING_SAMPLES) -> tuple[float, float, float] | None:
    cmd = ["ping", "-c", str(samples), "-i", "0.2", "-W", "2", host]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=max(15, samples * 2))
    except (OSError, subprocess.SubprocessError):
        return None

    times = [float(m.group(1)) for m in PING_TIME_RE.finditer(proc.stdout)]
    if not times:
        return None
    loss_match = PING_LOSS_RE.search(proc.stdout)
    loss_pct = (
        float(loss_match.group(1))
        if loss_match is not None
        else (100.0 * (samples - len(times)) / samples)
    )
    arr = np.array(times, dtype=np.float64)
    return float(np.percentile(arr, 50)), float(np.percentile(arr, 95)), loss_pct


def _probe_tcp_rtt(
    host: str, port: int, samples: int = PING_SAMPLES
) -> tuple[float | None, float | None, float]:
    times: list[float] = []
    failures = 0
    for _ in range(samples):
        start = time.perf_counter()
        try:
            with socket.create_connection((host, port), timeout=2.0):
                elapsed_ms = (time.perf_counter() - start) * 1000.0
                times.append(elapsed_ms)
        except OSError:
            failures += 1
        time.sleep(0.05)

    loss_pct = 100.0 * failures / samples
    if not times:
        return None, None, loss_pct
    arr = np.array(times, dtype=np.float64)
    return float(np.percentile(arr, 50)), float(np.percentile(arr, 95)), loss_pct


def _run_sftp_baseline(
    target_cfg: TargetConfig,
    bench_cfg: BenchmarkConfig,
    run_id: str,
    cleanup: CleanupRegistry,
    *,
    timeout_s: float,
) -> tuple[str, float | None, float | None, int | None]:
    if (
        target_cfg.gateway_name == "cloudflare-r2"
        or not target_cfg.sftp_host
        or not target_cfg.sftp_user_env
        or not target_cfg.sftp_temp_dir
    ):
        return "skipped", None, None, None

    user = os.environ.get(target_cfg.sftp_user_env, "").strip()
    if not user:
        return "skipped", None, None, None
    identity_file = (
        os.environ.get(target_cfg.sftp_identity_env, "").strip() or None
        if target_cfg.sftp_identity_env
        else None
    )

    scratch_dir = Path("results/scratch") / run_id / "sftp"
    scratch_dir.mkdir(parents=True, exist_ok=True)
    cleanup.register_local_path(scratch_dir)

    file_bytes = bench_cfg.sftp_file_mib * 1024 * 1024
    local_upload = scratch_dir / "upload.bin"
    local_download = scratch_dir / "download.bin"

    # Generate random bytes in 4 MiB chunks to keep peak memory small.
    remaining = file_bytes
    with local_upload.open("wb") as fh:
        while remaining > 0:
            chunk = min(4 * 1024 * 1024, remaining)
            fh.write(os.urandom(chunk))
            remaining -= chunk

    remote_path = f"{target_cfg.sftp_temp_dir.rstrip('/')}/bench_{run_id}.bin"
    cleanup.register_sftp_file(
        host=target_cfg.sftp_host,
        port=target_cfg.sftp_port,
        user=user,
        identity_file=identity_file,
        remote_path=remote_path,
    )

    base_cmd = [
        "sftp",
        "-P",
        str(target_cfg.sftp_port),
        "-o",
        "BatchMode=yes",
        "-o",
        "ConnectTimeout=10",
    ]
    if identity_file:
        base_cmd.extend(["-i", identity_file])
    dest = f"{user}@{target_cfg.sftp_host}"

    def _run_batch(batch_text: str) -> float | None:
        with tempfile.NamedTemporaryFile("w", suffix=".sftp", delete=False, encoding="utf-8") as bf:
            bf.write(batch_text)
            batch_path = Path(bf.name)
        try:
            start = time.perf_counter()
            proc = subprocess.run(
                [*base_cmd, "-b", str(batch_path), dest],
                capture_output=True,
                text=True,
                timeout=timeout_s,
            )
            elapsed = time.perf_counter() - start
            if proc.returncode != 0 or elapsed <= 0:
                print(
                    f"Tier 0 SFTP skipped: {proc.stderr.strip() or f'exit {proc.returncode}'}",
                    file=sys.stderr,
                )
                return None
            return (file_bytes * 8.0) / elapsed / 1_000_000.0
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"Tier 0 SFTP skipped: {exc}", file=sys.stderr)
            return None
        finally:
            batch_path.unlink(missing_ok=True)

    up_mbps = _run_batch(f"put {local_upload} {remote_path}\n")
    if up_mbps is None:
        return "skipped", None, None, None

    down_mbps = _run_batch(f"get {remote_path} {local_download}\n")
    if down_mbps is None:
        return "skipped", None, None, None

    return "ok", up_mbps, down_mbps, file_bytes


def run_tier0(
    target_cfg: TargetConfig,
    bench_cfg: BenchmarkConfig,
    run_id: str,
    cleanup: CleanupRegistry,
    *,
    rate_limit_mbps: float | None = None,
    timeout_s: float = 180.0,
) -> Tier0Result:
    """Execute Tier 0 wire ceiling, RTT/packet-loss, and optional SFTP baseline."""
    iperf_up: float | None = None
    iperf_down: float | None = None
    if target_cfg.iperf3_host:
        per_dir_timeout = max(30.0, bench_cfg.iperf3_duration_s + 20.0)
        iperf_up = _run_iperf3_direction(
            host=target_cfg.iperf3_host,
            port=target_cfg.iperf3_port,
            duration_s=bench_cfg.iperf3_duration_s,
            streams=bench_cfg.iperf3_streams,
            reverse=False,
            rate_limit_mbps=rate_limit_mbps,
            timeout_s=min(timeout_s, per_dir_timeout),
        )
        iperf_down = _run_iperf3_direction(
            host=target_cfg.iperf3_host,
            port=target_cfg.iperf3_port,
            duration_s=bench_cfg.iperf3_duration_s,
            streams=bench_cfg.iperf3_streams,
            reverse=True,
            rate_limit_mbps=rate_limit_mbps,
            timeout_s=min(timeout_s, per_dir_timeout),
        )

    endpoint_host, endpoint_port = _parse_endpoint_host_port(target_cfg.endpoint_url)
    icmp = _probe_icmp_rtt(endpoint_host)
    if icmp is not None:
        rtt_method = "icmp"
        rtt_p50, rtt_p95, loss_pct = icmp
    else:
        rtt_method = "tcp"
        rtt_p50, rtt_p95, loss_pct = _probe_tcp_rtt(endpoint_host, endpoint_port)

    sftp_status, sftp_up, sftp_down, sftp_bytes = _run_sftp_baseline(
        target_cfg, bench_cfg, run_id, cleanup, timeout_s=timeout_s
    )

    return Tier0Result(
        iperf3_upload_mbps=iperf_up,
        iperf3_download_mbps=iperf_down,
        rtt_probe_method=rtt_method,
        rtt_p50_ms=rtt_p50,
        rtt_p95_ms=rtt_p95,
        packet_loss_pct=loss_pct,
        sftp_status=sftp_status,  # type: ignore[arg-type]
        sftp_upload_mbps=sftp_up,
        sftp_download_mbps=sftp_down,
        sftp_file_bytes=sftp_bytes,
    )
