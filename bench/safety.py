"""S3/Icechunk client builders, git-state checks, cleanup traps, and secret scrubbing."""

from __future__ import annotations

import atexit
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import boto3
import icechunk
import zarr
from botocore.config import Config as BotocoreConfig

from bench.models import RunSummary, TargetConfig

SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)(secret|token|password)\s*[:=]"),
)
MIN_SECRET_SCRUB_LEN = 8
WARP_DOCKER_IMAGE = "quay.io/minio/aistor/warp:v1.8.2"


def resolve_s3_credentials(target_cfg: TargetConfig) -> tuple[str, str]:
    """Read S3 access/secret keys from environment variables named in TargetConfig."""
    access_key = os.environ.get(target_cfg.access_key_env, "").strip()
    secret_key = os.environ.get(target_cfg.secret_key_env, "").strip()
    missing: list[str] = []
    if not access_key:
        missing.append(target_cfg.access_key_env)
    if not secret_key:
        missing.append(target_cfg.secret_key_env)
    if missing:
        raise ValueError(
            f"Missing required S3 credential environment variable(s) for "
            f"target {target_cfg.target_id!r}: {', '.join(missing)}"
        )
    return access_key, secret_key


def build_boto3_s3_client(target_cfg: TargetConfig) -> Any:
    """Build a boto3 S3 client compatible with boto3>=1.36, SeaweedFS, and Cloudflare R2."""
    access_key, secret_key = resolve_s3_credentials(target_cfg)
    addressing_style = "path" if target_cfg.force_path_style else "auto"
    cfg = BotocoreConfig(
        request_checksum_calculation="when_required",
        response_checksum_validation="when_required",
        s3={"addressing_style": addressing_style},
    )
    return boto3.client(
        "s3",
        endpoint_url=target_cfg.endpoint_url,
        region_name=target_cfg.region,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        config=cfg,
    )


def build_icechunk_storage(target_cfg: TargetConfig, prefix: str) -> icechunk.Storage:
    """Build the shared Icechunk Storage instance used by both Stage 1 and Tier 2."""
    access_key, secret_key = resolve_s3_credentials(target_cfg)
    allow_http = target_cfg.endpoint_url.lower().startswith("http://")
    clean_prefix = prefix.strip("/")

    if target_cfg.gateway_name == "cloudflare-r2":
        return icechunk.r2_storage(
            bucket=target_cfg.bucket,
            prefix=clean_prefix,
            endpoint_url=target_cfg.endpoint_url,
            region=target_cfg.region,
            allow_http=allow_http,
            access_key_id=access_key,
            secret_access_key=secret_key,
        )

    return icechunk.s3_storage(
        bucket=target_cfg.bucket,
        prefix=clean_prefix,
        region=target_cfg.region,
        endpoint_url=target_cfg.endpoint_url,
        allow_http=allow_http,
        access_key_id=access_key,
        secret_access_key=secret_key,
        force_path_style=target_cfg.force_path_style,
    )


def check_git_state(allow_dirty: bool, repo_dir: Path | None = None) -> tuple[str, bool]:
    """Return (short_sha, is_dirty). Raises RuntimeError if dirty and allow_dirty is False."""
    cwd = str(repo_dir) if repo_dir is not None else None
    sha_proc = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    short_sha = sha_proc.stdout.strip()

    status_proc = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
    )
    is_dirty = bool(status_proc.stdout.strip())
    if is_dirty and not allow_dirty:
        raise RuntimeError(
            "Git working tree is dirty. Commit or stash changes, or pass --allow-dirty."
        )
    return short_sha, is_dirty


def _probe_cmd_version(cmd: list[str], *, use_stderr: bool = False) -> str | None:
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    raw = proc.stderr if use_stderr else (proc.stdout or proc.stderr)
    first_line = raw.strip().splitlines()[0] if raw.strip() else ""
    return first_line or None


def collect_tool_versions() -> dict[str, str | None]:
    """Collect versions of external CLI tools and Python libraries for run provenance."""
    return {
        "iperf3": _probe_cmd_version(["iperf3", "--version"]),
        "warp": _probe_cmd_version(["docker", "run", "--rm", WARP_DOCKER_IMAGE, "--version"]),
        "ssh": _probe_cmd_version(["ssh", "-V"], use_stderr=True),
        "python": sys.version.split()[0],
        "icechunk": getattr(icechunk, "__version__", None),
        "zarr": getattr(zarr, "__version__", None),
    }


@dataclass(frozen=True)
class _S3PrefixEntry:
    client: Any
    bucket: str
    prefix: str


@dataclass(frozen=True)
class _SftpFileEntry:
    host: str
    port: int
    user: str
    identity_file: str | None
    remote_path: str


class CleanupRegistry:
    """Best-effort cleanup trap for S3 objects, incomplete multipart uploads, and temp files."""

    def __init__(self) -> None:
        self._s3_prefixes: list[_S3PrefixEntry] = []
        self._local_paths: list[Path] = []
        self._sftp_files: list[_SftpFileEntry] = []
        self._handlers_installed = False

    def register_s3_prefix(self, client: Any, bucket: str, prefix: str) -> None:
        self._s3_prefixes.append(_S3PrefixEntry(client=client, bucket=bucket, prefix=prefix))

    def register_local_path(self, path: str | Path) -> None:
        self._local_paths.append(Path(path))

    def register_sftp_file(
        self,
        *,
        host: str,
        port: int,
        user: str,
        identity_file: str | None,
        remote_path: str,
    ) -> None:
        self._sftp_files.append(
            _SftpFileEntry(
                host=host,
                port=port,
                user=user,
                identity_file=identity_file,
                remote_path=remote_path,
            )
        )

    def install_handlers(self) -> None:
        """Install atexit, SIGINT, and SIGTERM handlers for best-effort cleanup."""
        if self._handlers_installed:
            return
        atexit.register(self.cleanup)

        def _handle_signal(signum: int, _frame: Any) -> None:
            self.cleanup()
            raise SystemExit(128 + signum)

        signal.signal(signal.SIGINT, _handle_signal)
        signal.signal(signal.SIGTERM, _handle_signal)
        self._handlers_installed = True

    def cleanup(self) -> list[str]:
        """Execute all registered cleanups; returns a list of non-fatal error messages."""
        errors: list[str] = []

        while self._s3_prefixes:
            entry = self._s3_prefixes.pop()
            errors.extend(self._cleanup_s3_prefix(entry))

        while self._local_paths:
            path = self._local_paths.pop()
            try:
                if path.is_dir():
                    shutil.rmtree(path, ignore_errors=False)
                elif path.exists():
                    path.unlink()
            except OSError as exc:
                errors.append(f"local cleanup failed for {path}: {exc}")

        while self._sftp_files:
            sftp_entry = self._sftp_files.pop()
            errors.extend(self._cleanup_sftp_file(sftp_entry))

        return errors

    def _cleanup_s3_prefix(self, entry: _S3PrefixEntry) -> list[str]:
        errors: list[str] = []
        client = entry.client

        # 1. Paginated object deletion in batches of 1,000 keys.
        try:
            continuation: str | None = None
            while True:
                kwargs: dict[str, Any] = {"Bucket": entry.bucket, "Prefix": entry.prefix}
                if continuation is not None:
                    kwargs["ContinuationToken"] = continuation
                resp = client.list_objects_v2(**kwargs)
                keys = [obj["Key"] for obj in resp.get("Contents", [])]
                for i in range(0, len(keys), 1000):
                    batch = [{"Key": k} for k in keys[i : i + 1000]]
                    client.delete_objects(Bucket=entry.bucket, Delete={"Objects": batch})
                if not resp.get("IsTruncated"):
                    break
                continuation = resp.get("NextContinuationToken")
                if not continuation:
                    break
        except Exception as exc:  # noqa: BLE001
            errors.append(f"S3 object cleanup failed for s3://{entry.bucket}/{entry.prefix}: {exc}")

        # 2. Paginated abort of incomplete multipart uploads.
        try:
            key_marker: str | None = None
            upload_id_marker: str | None = None
            while True:
                kwargs = {"Bucket": entry.bucket, "Prefix": entry.prefix}
                if key_marker is not None:
                    kwargs["KeyMarker"] = key_marker
                if upload_id_marker is not None:
                    kwargs["UploadIdMarker"] = upload_id_marker
                resp = client.list_multipart_uploads(**kwargs)
                for upload in resp.get("Uploads", []):
                    client.abort_multipart_upload(
                        Bucket=entry.bucket,
                        Key=upload["Key"],
                        UploadId=upload["UploadId"],
                    )
                if not resp.get("IsTruncated"):
                    break
                key_marker = resp.get("NextKeyMarker")
                upload_id_marker = resp.get("NextUploadIdMarker")
                if not key_marker and not upload_id_marker:
                    break
        except Exception as exc:  # noqa: BLE001
            errors.append(
                f"S3 multipart abort failed for s3://{entry.bucket}/{entry.prefix}: {exc}"
            )

        return errors

    def _cleanup_sftp_file(self, entry: _SftpFileEntry) -> list[str]:
        cmd = ["sftp", "-P", str(entry.port), "-o", "BatchMode=yes", "-b", "-"]
        if entry.identity_file:
            cmd.extend(["-i", entry.identity_file])
        cmd.append(f"{entry.user}@{entry.host}")
        try:
            proc = subprocess.run(
                cmd,
                input=f"-rm {entry.remote_path}\n",
                capture_output=True,
                text=True,
                timeout=30,
            )
            if proc.returncode != 0:
                return [f"SFTP cleanup failed for {entry.remote_path}: {proc.stderr.strip()}"]
        except (OSError, subprocess.SubprocessError) as exc:
            return [f"SFTP cleanup failed for {entry.remote_path}: {exc}"]
        return []


def _sanitize_filename_token(token: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", token).strip("-") or "unknown"


def generate_run_filename(
    started_at_utc: str,
    host: str,
    target_id: str,
    git_sha: str,
    rand4: str | None = None,
) -> str:
    """Build immutable filename: <YYYYMMDDTHHMMSSZ>_<host>_<target_id>_<shortsha>_<rand4>.json."""
    dt = datetime.fromisoformat(started_at_utc.replace("Z", "+00:00"))
    ts = dt.strftime("%Y%m%dT%H%M%SZ")
    suffix = rand4 if rand4 is not None else secrets.token_hex(2)
    safe_host = _sanitize_filename_token(host)
    safe_target = _sanitize_filename_token(target_id)
    safe_sha = _sanitize_filename_token(git_sha)
    return f"{ts}_{safe_host}_{safe_target}_{safe_sha}_{suffix}.json"


def _assert_no_secrets(payload: str, secret_values: Iterable[str | None]) -> None:
    for secret in secret_values:
        if secret is None:
            continue
        cleaned = secret.strip()
        if len(cleaned) < MIN_SECRET_SCRUB_LEN:
            continue
        if cleaned in payload:
            raise RuntimeError("Refusing to write run JSON: active credential value detected.")

    for pattern in SECRET_PATTERNS:
        if pattern.search(payload):
            raise RuntimeError(
                f"Refusing to write run JSON: credential pattern {pattern.pattern!r} matched."
            )


def scrub_and_write_json(
    summary: RunSummary,
    output_dir: str | Path,
    secret_values: Iterable[str | None],
    *,
    filename: str | None = None,
) -> Path:
    """Scrub serialized RunSummary for secrets and write atomically into output_dir."""
    payload = summary.to_json()
    _assert_no_secrets(payload, secret_values)

    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    name = filename or generate_run_filename(
        started_at_utc=summary.provenance.started_at_utc,
        host=summary.provenance.host,
        target_id=summary.provenance.target_id,
        git_sha=summary.provenance.git_sha,
    )
    dest = out_dir / name

    fd, tmp_path = tempfile.mkstemp(prefix=".tmp_run_", suffix=".json", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.replace(tmp_path, dest)
    except Exception:
        Path(tmp_path).unlink(missing_ok=True)
        raise
    return dest
