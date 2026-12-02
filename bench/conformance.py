"""Stage 1 Icechunk S3 conformance gate (hard pass/fail preflight)."""

from __future__ import annotations

import contextlib
import hashlib
import os
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from typing import Any

import icechunk
import zarr
from botocore.exceptions import ClientError

from bench.models import ConformanceResult, TargetConfig
from bench.safety import CleanupRegistry, build_boto3_s3_client, build_icechunk_storage

DEFAULT_CONFORMANCE_TIMEOUT_S = 60.0
MULTIPART_PART1_BYTES = 5 * 1024 * 1024  # 5 MiB S3/R2 minimum non-final part size
MULTIPART_PART2_BYTES = 1024  # 1 KiB final part


def _http_status(exc: ClientError) -> int | None:
    return exc.response.get("ResponseMetadata", {}).get("HTTPStatusCode")


def _check_if_none_match(client: Any, bucket: str, prefix: str) -> tuple[bool, str | None]:
    key = f"{prefix}/if_none_match.bin"
    try:
        client.put_object(Bucket=bucket, Key=key, Body=b"first-write", IfNoneMatch="*")
    except Exception as exc:  # noqa: BLE001
        return False, f"If-None-Match initial PUT failed: {exc}"

    try:
        client.put_object(Bucket=bucket, Key=key, Body=b"second-write", IfNoneMatch="*")
        return False, "If-None-Match: * second PUT unexpectedly succeeded (expected HTTP 412)."
    except ClientError as exc:
        status = _http_status(exc)
        if status == 412:
            return True, None
        return False, f"If-None-Match: * second PUT returned HTTP {status} (expected 412): {exc}"
    except Exception as exc:  # noqa: BLE001
        return False, f"If-None-Match: * second PUT raised unexpected error: {exc}"


def _check_if_match(client: Any, bucket: str, prefix: str) -> tuple[bool, str | None]:
    key = f"{prefix}/if_match.bin"
    try:
        first = client.put_object(Bucket=bucket, Key=key, Body=b"version-1")
        etag1 = first.get("ETag")
        if not etag1:
            return False, "If-Match initial PUT did not return an ETag."
        client.put_object(Bucket=bucket, Key=key, Body=b"version-2", IfMatch=etag1)
    except Exception as exc:  # noqa: BLE001
        return False, f"If-Match valid CAS PUT failed: {exc}"

    try:
        client.put_object(Bucket=bucket, Key=key, Body=b"version-3-stale", IfMatch=etag1)
        return False, "If-Match stale ETag PUT unexpectedly succeeded (expected HTTP 412)."
    except ClientError as exc:
        status = _http_status(exc)
        if status == 412:
            return True, None
        return False, f"If-Match stale ETag PUT returned HTTP {status} (expected 412): {exc}"
    except Exception as exc:  # noqa: BLE001
        return False, f"If-Match stale ETag PUT raised unexpected error: {exc}"


def _check_byte_range(client: Any, bucket: str, prefix: str) -> tuple[bool, str | None]:
    key = f"{prefix}/byte_range.bin"
    payload = os.urandom(64 * 1024)
    start, end = 1024, 2047
    expected = payload[start : end + 1]
    try:
        client.put_object(Bucket=bucket, Key=key, Body=payload)
        resp = client.get_object(Bucket=bucket, Key=key, Range=f"bytes={start}-{end}")
        status = resp.get("ResponseMetadata", {}).get("HTTPStatusCode")
        body = resp["Body"].read()
    except Exception as exc:  # noqa: BLE001
        return False, f"Byte-range GetObject failed: {exc}"

    if status != 206:
        return False, f"Byte-range GetObject returned HTTP {status} (expected 206)."
    if len(body) != len(expected) or body != expected:
        return (
            False,
            f"Byte-range GetObject payload mismatch (got {len(body)} bytes, "
            f"expected {len(expected)} bytes).",
        )
    return True, None


def _check_multipart_etag(
    client: Any,
    bucket: str,
    prefix: str,
    *,
    part1_bytes: int = MULTIPART_PART1_BYTES,
    part2_bytes: int = MULTIPART_PART2_BYTES,
) -> tuple[bool, str | None]:
    key = f"{prefix}/multipart.bin"
    part1 = os.urandom(part1_bytes)
    part2 = os.urandom(part2_bytes)
    expected_sha256 = hashlib.sha256(part1 + part2).hexdigest()

    upload_id: str | None = None
    try:
        created = client.create_multipart_upload(Bucket=bucket, Key=key)
        upload_id = created["UploadId"]
        r1 = client.upload_part(
            Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=1, Body=part1
        )
        r2 = client.upload_part(
            Bucket=bucket, Key=key, UploadId=upload_id, PartNumber=2, Body=part2
        )
        completed = client.complete_multipart_upload(
            Bucket=bucket,
            Key=key,
            UploadId=upload_id,
            MultipartUpload={
                "Parts": [
                    {"ETag": r1["ETag"], "PartNumber": 1},
                    {"ETag": r2["ETag"], "PartNumber": 2},
                ]
            },
        )
        etag = completed.get("ETag")
        if not etag:
            return False, "Multipart completion did not return an ETag."

        readback = client.get_object(Bucket=bucket, Key=key)["Body"].read()
        actual_sha256 = hashlib.sha256(readback).hexdigest()
        if actual_sha256 != expected_sha256:
            return (
                False,
                f"Multipart readback SHA-256 mismatch ({actual_sha256} != {expected_sha256}).",
            )
        return True, None
    except Exception as exc:  # noqa: BLE001
        if upload_id is not None:
            with contextlib.suppress(Exception):
                client.abort_multipart_upload(Bucket=bucket, Key=key, UploadId=upload_id)
        return False, f"Multipart upload check failed: {exc}"


def _check_icechunk_conflict(
    storage_factory: Callable[[], icechunk.Storage],
) -> tuple[bool, str | None]:
    try:
        storage = storage_factory()
        repo = icechunk.Repository.create(storage)
        session_a = repo.writable_session("main")
        session_b = repo.writable_session("main")

        group_a = zarr.open_group(session_a.store, mode="a")
        group_a.attrs["conformance_writer"] = "session_a"
        session_a.commit("conformance session A")

        group_b = zarr.open_group(session_b.store, mode="a")
        group_b.attrs["conformance_writer"] = "session_b"
        try:
            session_b.commit("conformance session B")
        except icechunk.ConflictError:
            return True, None
        return (
            False,
            "Concurrent icechunk session B committed without raising icechunk.ConflictError "
            "(silent overwrite risk).",
        )
    except Exception as exc:  # noqa: BLE001
        return False, f"Icechunk conflict check failed: {exc}"


def _run_all_checks(
    client: Any,
    bucket: str,
    prefix: str,
    storage_factory: Callable[[], icechunk.Storage],
    deadline: float,
    *,
    part1_bytes: int = MULTIPART_PART1_BYTES,
    part2_bytes: int = MULTIPART_PART2_BYTES,
) -> ConformanceResult:
    errors: list[str] = []
    results = {
        "if_none_match": False,
        "if_match": False,
        "byte_range": False,
        "multipart_etag": False,
        "icechunk_conflict": False,
    }

    checks: list[tuple[str, Callable[[], tuple[bool, str | None]]]] = [
        ("if_none_match", lambda: _check_if_none_match(client, bucket, prefix)),
        ("if_match", lambda: _check_if_match(client, bucket, prefix)),
        ("byte_range", lambda: _check_byte_range(client, bucket, prefix)),
        (
            "multipart_etag",
            lambda: _check_multipart_etag(
                client, bucket, prefix, part1_bytes=part1_bytes, part2_bytes=part2_bytes
            ),
        ),
        ("icechunk_conflict", lambda: _check_icechunk_conflict(storage_factory)),
    ]

    for name, fn in checks:
        if time.monotonic() > deadline:
            errors.append(f"Conformance gate timed out before check {name!r}.")
            break
        ok, err = fn()
        results[name] = ok
        if err:
            errors.append(err)

    passed = all(results.values()) and not errors
    return ConformanceResult(
        passed=passed,
        if_none_match=results["if_none_match"],
        if_match=results["if_match"],
        byte_range=results["byte_range"],
        multipart_etag=results["multipart_etag"],
        icechunk_conflict=results["icechunk_conflict"],
        errors=errors,
    )


def run_conformance(
    target_cfg: TargetConfig,
    run_id: str,
    cleanup: CleanupRegistry,
    *,
    timeout_s: float = DEFAULT_CONFORMANCE_TIMEOUT_S,
    s3_client: Any | None = None,
    icechunk_storage_factory: Callable[[], icechunk.Storage] | None = None,
    part1_bytes: int = MULTIPART_PART1_BYTES,
    part2_bytes: int = MULTIPART_PART2_BYTES,
) -> ConformanceResult:
    """Execute Stage 1 Icechunk S3 conformance checks under bench/<run_id>/conformance/."""
    client = s3_client if s3_client is not None else build_boto3_s3_client(target_cfg)
    prefix = f"bench/{run_id}/conformance"
    cleanup.register_s3_prefix(client, target_cfg.bucket, f"{prefix}/")

    storage_factory = (
        icechunk_storage_factory
        if icechunk_storage_factory is not None
        else (lambda: build_icechunk_storage(target_cfg, f"{prefix}/icechunk"))
    )

    deadline = time.monotonic() + timeout_s
    executor = ThreadPoolExecutor(max_workers=1)
    future = executor.submit(
        _run_all_checks,
        client,
        target_cfg.bucket,
        prefix,
        storage_factory,
        deadline,
        part1_bytes=part1_bytes,
        part2_bytes=part2_bytes,
    )
    try:
        return future.result(timeout=timeout_s)
    except FuturesTimeoutError:
        return ConformanceResult(
            passed=False,
            if_none_match=False,
            if_match=False,
            byte_range=False,
            multipart_etag=False,
            icechunk_conflict=False,
            errors=[f"Conformance gate timed out after {timeout_s:.1f}s."],
        )
    finally:
        executor.shutdown(wait=False, cancel_futures=True)
