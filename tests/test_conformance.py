"""Phase 1 unit tests for Stage 1 Icechunk S3 conformance gate."""

from __future__ import annotations

import hashlib
import io
from typing import Any

import icechunk
from botocore.exceptions import ClientError

from bench.conformance import MULTIPART_PART1_BYTES, MULTIPART_PART2_BYTES, run_conformance
from bench.models import TargetConfig
from bench.safety import CleanupRegistry


def _make_target() -> TargetConfig:
    return TargetConfig(
        target_id="hosted-nas-seaweedfs",
        endpoint_url="http://10.100.0.1:8333",
        bucket="bench-storage",
        region="us-east-1",
        force_path_style=True,
        access_key_env="HOSTED_S3_ACCESS_KEY",
        secret_key_env="HOSTED_S3_SECRET_KEY",
        gateway_name="seaweedfs",
        gateway_version="4.56",
    )


def _client_error(status: int, code: str = "PreconditionFailed") -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "PutObject",
    )


class InMemoryS3Client:
    """Minimal S3 mock supporting conditional PUTs, range GETs, and multipart uploads."""

    def __init__(
        self,
        *,
        ignore_if_none_match: bool = False,
        ignore_if_match: bool = False,
        corrupt_range_response: bool = False,
        corrupt_multipart_readback: bool = False,
    ) -> None:
        self.ignore_if_none_match = ignore_if_none_match
        self.ignore_if_match = ignore_if_match
        self.corrupt_range_response = corrupt_range_response
        self.corrupt_multipart_readback = corrupt_multipart_readback
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.uploads: dict[str, tuple[str, dict[int, tuple[bytes, str]]]] = {}
        self.multipart_sizes: list[int] = []

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        body = kwargs["Body"]
        if isinstance(body, str):
            body = body.encode("utf-8")

        if (
            kwargs.get("IfNoneMatch") == "*"
            and key in self.objects
            and not self.ignore_if_none_match
        ):
            raise _client_error(412)

        if "IfMatch" in kwargs and not self.ignore_if_match:
            current = self.objects.get(key)
            if current is None or current[1] != kwargs["IfMatch"]:
                raise _client_error(412)

        etag = f'"{hashlib.md5(body).hexdigest()}"'
        self.objects[key] = (body, etag)
        return {"ETag": etag, "ResponseMetadata": {"HTTPStatusCode": 200}}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        body, etag = self.objects[key]
        if "Range" in kwargs:
            range_val = kwargs["Range"].removeprefix("bytes=")
            start_s, end_s = range_val.split("-")
            start, end = int(start_s), int(end_s)
            sliced = body[start : end + 1]
            if self.corrupt_range_response:
                return {
                    "Body": io.BytesIO(sliced[:-1] + b"\x00"),
                    "ETag": etag,
                    "ResponseMetadata": {"HTTPStatusCode": 200},
                }
            return {
                "Body": io.BytesIO(sliced),
                "ETag": etag,
                "ResponseMetadata": {"HTTPStatusCode": 206},
            }
        return {
            "Body": io.BytesIO(body),
            "ETag": etag,
            "ResponseMetadata": {"HTTPStatusCode": 200},
        }

    def create_multipart_upload(self, **kwargs: Any) -> dict[str, Any]:
        upload_id = f"upload-{len(self.uploads) + 1}"
        self.uploads[upload_id] = (kwargs["Key"], {})
        return {"UploadId": upload_id}

    def upload_part(self, **kwargs: Any) -> dict[str, Any]:
        upload_id = kwargs["UploadId"]
        part_num = kwargs["PartNumber"]
        body = kwargs["Body"]
        self.multipart_sizes.append(len(body))
        etag = f'"{hashlib.md5(body).hexdigest()}"'
        self.uploads[upload_id][1][part_num] = (body, etag)
        return {"ETag": etag}

    def complete_multipart_upload(self, **kwargs: Any) -> dict[str, Any]:
        upload_id = kwargs["UploadId"]
        key, parts = self.uploads.pop(upload_id)
        combined = b"".join(parts[p["PartNumber"]][0] for p in kwargs["MultipartUpload"]["Parts"])
        if self.corrupt_multipart_readback:
            combined = b"\x00" * len(combined)
        etag = f'"{hashlib.md5(combined).hexdigest()}-2"'
        self.objects[key] = (combined, etag)
        return {"ETag": etag}

    def abort_multipart_upload(self, **kwargs: Any) -> dict[str, Any]:
        self.uploads.pop(kwargs["UploadId"], None)
        return {}

    def list_objects_v2(self, **kwargs: Any) -> dict[str, Any]:
        prefix = kwargs.get("Prefix", "")
        contents = [{"Key": k} for k in self.objects if k.startswith(prefix)]
        return {"Contents": contents, "IsTruncated": False}

    def delete_objects(self, **kwargs: Any) -> dict[str, Any]:
        for obj in kwargs["Delete"]["Objects"]:
            self.objects.pop(obj["Key"], None)
        return {}

    def list_multipart_uploads(self, **kwargs: Any) -> dict[str, Any]:
        return {"Uploads": [], "IsTruncated": False}


def test_conformance_all_checks_pass() -> None:
    s3 = InMemoryS3Client()
    cleanup = CleanupRegistry()
    res = run_conformance(
        _make_target(),
        "run-pass",
        cleanup,
        s3_client=s3,
        icechunk_storage_factory=icechunk.in_memory_storage,
    )
    assert res.passed is True
    assert res.if_none_match is True
    assert res.if_match is True
    assert res.byte_range is True
    assert res.multipart_etag is True
    assert res.icechunk_conflict is True
    assert res.errors == []
    # Verify 5 MiB + 1 KiB multipart part sizes were used
    assert s3.multipart_sizes == [MULTIPART_PART1_BYTES, MULTIPART_PART2_BYTES]
    # Verify cleanup clears all conformance objects
    assert cleanup.cleanup() == []
    assert s3.objects == {}


def test_conformance_fails_when_if_none_match_returns_200() -> None:
    s3 = InMemoryS3Client(ignore_if_none_match=True)
    res = run_conformance(
        _make_target(),
        "run-inm-fail",
        CleanupRegistry(),
        s3_client=s3,
        icechunk_storage_factory=icechunk.in_memory_storage,
        part1_bytes=1024,
        part2_bytes=512,
    )
    assert res.passed is False
    assert res.if_none_match is False
    assert res.if_match is True
    assert any("If-None-Match" in e for e in res.errors)


def test_conformance_fails_when_if_match_accepts_stale_etag() -> None:
    s3 = InMemoryS3Client(ignore_if_match=True)
    res = run_conformance(
        _make_target(),
        "run-im-fail",
        CleanupRegistry(),
        s3_client=s3,
        icechunk_storage_factory=icechunk.in_memory_storage,
        part1_bytes=1024,
        part2_bytes=512,
    )
    assert res.passed is False
    assert res.if_match is False
    assert any("If-Match" in e for e in res.errors)


def test_conformance_fails_on_byte_range_and_multipart_mismatch() -> None:
    s3 = InMemoryS3Client(corrupt_range_response=True, corrupt_multipart_readback=True)
    res = run_conformance(
        _make_target(),
        "run-range-mp-fail",
        CleanupRegistry(),
        s3_client=s3,
        icechunk_storage_factory=icechunk.in_memory_storage,
        part1_bytes=1024,
        part2_bytes=512,
    )
    assert res.passed is False
    assert res.byte_range is False
    assert res.multipart_etag is False
    assert any("206" in e for e in res.errors)
    assert any("SHA-256" in e for e in res.errors)


def test_conformance_fails_when_icechunk_silently_overwrites(monkeypatch: Any) -> None:
    class FakeSession:
        def __init__(self) -> None:
            self.store = {}

        def commit(self, _msg: str) -> str:
            return "fake-snapshot"

    class FakeGroup:
        def __init__(self) -> None:
            self.attrs: dict[str, Any] = {}

    class FakeRepo:
        def writable_session(self, _branch: str) -> FakeSession:
            return FakeSession()

    monkeypatch.setattr(icechunk.Repository, "create", classmethod(lambda cls, _s: FakeRepo()))
    monkeypatch.setattr("bench.conformance.zarr.open_group", lambda _store, mode="a": FakeGroup())

    s3 = InMemoryS3Client()
    res = run_conformance(
        _make_target(),
        "run-icechunk-fail",
        CleanupRegistry(),
        s3_client=s3,
        icechunk_storage_factory=lambda: None,  # type: ignore[return-value]
        part1_bytes=1024,
        part2_bytes=512,
    )
    assert res.passed is False
    assert res.icechunk_conflict is False
    assert any("silent overwrite" in e for e in res.errors)
