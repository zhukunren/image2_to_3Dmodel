"""Small object-storage abstraction used by the HTTP asset API.

Local storage is deliberately the default for development and single-node
deployments.  Production can use any S3-compatible service (AWS S3, MinIO,
Cloudflare R2, etc.) by setting ``IMAGE2_STORAGE_BACKEND=s3`` and the S3
environment variables documented in README.md.  Database rows contain only a
stable storage key; image and model bytes never go into JSON or SQL columns.
"""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any, BinaryIO


class ObjectNotFound(FileNotFoundError):
    """Raised when an object key does not exist."""


class ObjectStorage:
    def __init__(
        self,
        *,
        backend: str | None = None,
        root: str | os.PathLike[str] | None = None,
        endpoint: str | None = None,
        bucket: str | None = None,
        region: str | None = None,
        access_key: str | None = None,
        secret_key: str | None = None,
    ) -> None:
        self.backend = (backend or os.getenv("IMAGE2_STORAGE_BACKEND", "local")).strip().lower() or "local"
        if self.backend not in {"local", "s3"}:
            raise ValueError("IMAGE2_STORAGE_BACKEND must be local or s3")
        self.root = Path(root or os.getenv("IMAGE2_STORAGE_DIR", ".image2-data/objects")).resolve()
        if self.backend == "local":
            self.root.mkdir(parents=True, exist_ok=True)
        self._client = None
        self.bucket = bucket or os.getenv("IMAGE2_S3_BUCKET", "").strip()
        if self.backend == "s3":
            try:
                import boto3
            except ImportError as exc:  # pragma: no cover - exercised only in minimal installs
                raise RuntimeError("boto3 is required for IMAGE2_STORAGE_BACKEND=s3") from exc
            if not self.bucket:
                raise RuntimeError("IMAGE2_S3_BUCKET is required for S3 object storage")
            client_options: dict[str, Any] = {
                "endpoint_url": endpoint or os.getenv("IMAGE2_S3_ENDPOINT") or None,
                "region_name": region or os.getenv("IMAGE2_S3_REGION") or None,
                "aws_access_key_id": access_key or os.getenv("IMAGE2_S3_ACCESS_KEY") or None,
                "aws_secret_access_key": secret_key or os.getenv("IMAGE2_S3_SECRET_KEY") or None,
            }
            try:
                from botocore.config import Config

                client_options["config"] = Config(connect_timeout=5, read_timeout=5, retries={"max_attempts": 1})
            except ImportError:  # pragma: no cover - boto3 normally bundles botocore
                pass
            self._client = boto3.client("s3", **client_options)

    def health_check(self, *, timeout_seconds: float = 5.0) -> dict[str, Any]:
        """Return a bounded, non-sensitive dependency health snapshot."""

        timeout = max(0.1, min(float(timeout_seconds), 30.0))
        if self.backend == "local":
            healthy = self.root.is_dir() and os.access(self.root, os.W_OK)
            return {"healthy": healthy, "backend": "local", **({} if healthy else {"error": "storage_unavailable"})}
        client = self._client
        if client is None:
            return {"healthy": False, "backend": "s3", "error": "storage_unavailable"}
        try:
            # boto3's client timeout is configured at construction; the
            # parameter remains part of this API so fakes/tests can enforce
            # the same bounded contract.
            client.head_bucket(Bucket=self.bucket)
            return {"healthy": True, "backend": "s3"}
        except Exception:
            return {"healthy": False, "backend": "s3", "error": "storage_unavailable", "timeout_seconds": timeout}

    def _key(self, key: str) -> str:
        value = str(key or "").strip().replace("\\", "/").lstrip("/")
        if (
            not value
            or ".." in value.split("/")
            or ":" in value
            or value.startswith("/")
            or value.startswith("//")
        ):
            raise ValueError("invalid object key")
        if self.backend == "local":
            root = self.root.resolve()
            target = (root / value).resolve()
            try:
                target.relative_to(root)
            except ValueError:
                raise ValueError("object key escapes storage root") from None
        return value

    def put(self, key: str, data: bytes | BinaryIO, *, content_type: str = "application/octet-stream") -> None:
        safe_key = self._key(key)
        if hasattr(data, "read"):
            payload = data.read()
        else:
            payload = data
        if not isinstance(payload, (bytes, bytearray, memoryview)):
            raise TypeError("object data must be bytes or a binary stream")
        raw = bytes(payload)
        if self.backend == "s3":
            assert self._client is not None
            self._client.put_object(Bucket=self.bucket, Key=safe_key, Body=raw, ContentType=content_type)
            return
        target = self.root / safe_key
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(raw)
        temporary.replace(target)

    def get(self, key: str, *, max_bytes: int | None = None) -> tuple[bytes, str | None]:
        safe_key = self._key(key)
        if self.backend == "s3":
            assert self._client is not None
            try:
                result = self._client.get_object(Bucket=self.bucket, Key=safe_key)
            except Exception as exc:  # boto exceptions vary between providers
                response = getattr(exc, "response", {})
                error = response.get("Error", {}) if isinstance(response, dict) else {}
                code = str(error.get("Code", ""))
                if code in {"NoSuchKey", "404", "NotFound"}:
                    raise ObjectNotFound(safe_key) from exc
                raise
            stream = result["Body"]
            try:
                body = stream.read() if max_bytes is None else stream.read(max_bytes + 1)
            finally:
                stream.close()
            if max_bytes is not None and len(body) > max_bytes:
                raise ValueError("object exceeds configured size limit")
            return body, result.get("ContentType")
        target = self.root / safe_key
        try:
            with target.open("rb") as stream:
                body = stream.read((max_bytes + 1) if max_bytes is not None else -1)
            if max_bytes is not None and len(body) > max_bytes:
                raise ValueError("object exceeds configured size limit")
            return body, None
        except FileNotFoundError:
            raise ObjectNotFound(safe_key) from None

    def delete(self, key: str) -> None:
        safe_key = self._key(key)
        if self.backend == "s3":
            assert self._client is not None
            self._client.delete_object(Bucket=self.bucket, Key=safe_key)
            return
        target = self.root / safe_key
        try:
            target.unlink()
        except FileNotFoundError:
            return

    def list_keys(self, prefix: str = "") -> list[str]:
        """List object keys below a prefix for conservative orphan checks."""
        raw_prefix = str(prefix or "").strip().replace("\\", "/").lstrip("/")
        if ".." in raw_prefix.split("/") or ":" in raw_prefix:
            raise ValueError("invalid object prefix")
        if self.backend == "s3":
            assert self._client is not None
            keys: list[str] = []
            paginator = self._client.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket, Prefix=raw_prefix):
                for item in page.get("Contents", []):
                    key = item.get("Key") if isinstance(item, dict) else None
                    if isinstance(key, str) and key:
                        keys.append(key)
            return keys
        root = self.root.resolve()
        base = (root / raw_prefix).resolve() if raw_prefix else root
        try:
            base.relative_to(root)
        except ValueError:
            raise ValueError("object prefix escapes storage root") from None
        if not base.exists():
            return []
        return [path.relative_to(root).as_posix() for path in base.rglob("*") if path.is_file()]

    def exists(self, key: str) -> bool:
        try:
            self.get(key)
            return True
        except ObjectNotFound:
            return False


__all__ = ["ObjectNotFound", "ObjectStorage"]
