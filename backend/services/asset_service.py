"""Asset metadata and object-byte service."""

from __future__ import annotations

import hashlib
import mimetypes
from typing import Any, Mapping
from uuid import uuid4

from ..context import AppContext
from ..db.repositories.assets import AssetRepository
from ..object_storage import ObjectNotFound


class AssetService:
    def __init__(self, context: AppContext):
        self.context = context
        self.assets = AssetRepository(context.require_database())
        self.storage = context.require_object_storage()

    def list(self, user_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        return self.assets.list(user_id=user_id, limit=limit, offset=offset)

    def count(self, user_id: str) -> int:
        return self.assets.count(user_id=user_id)

    def get(self, asset_id: str, user_id: str) -> dict[str, Any] | None:
        return self.assets.get(asset_id, user_id=user_id)

    def _key(self, user_id: str, asset_id: str, mime_type: str | None, kind: str) -> str:
        extension = mimetypes.guess_extension(mime_type or "") or (".glb" if kind == "model" else ".bin")
        extension = extension.lower()[:12]
        return f"{user_id}/{asset_id}{extension}"

    def put_bytes(
        self,
        data: bytes,
        *,
        user_id: str,
        asset_id: str | None = None,
        kind: str = "image",
        mime_type: str = "application/octet-stream",
        metadata: Mapping[str, Any] | None = None,
        work_id: str | None = None,
    ) -> dict[str, Any]:
        raw = bytes(data)
        maximum = int(self.context.settings.max_asset_bytes)
        if len(raw) > maximum:
            raise ValueError("asset exceeds configured size limit")
        resolved_id = str(asset_id or f"asset_{uuid4().hex}")
        key = self._key(user_id, resolved_id, mime_type, kind)
        self.storage.put(key, raw, content_type=mime_type)
        try:
            return self.assets.upsert(
                {
                    "id": resolved_id,
                    "kind": kind,
                    "mime_type": mime_type,
                    "byte_size": len(raw),
                    "bytes": len(raw),
                    "content_sha256": hashlib.sha256(raw).hexdigest(),
                    "storage_key": key,
                    "storage_backend": self.storage.backend,
                    "metadata": dict(metadata or {}),
                    "work_id": work_id,
                },
                user_id=user_id,
            )
        except Exception:
            # Metadata writes are authoritative; remove an object if the row
            # cannot be committed so retries do not create untracked bytes.
            self.storage.delete(key)
            raise

    def upsert_metadata(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        return self.assets.upsert(payload, user_id=user_id)

    def content(self, asset_id: str, user_id: str, *, max_bytes: int | None = None) -> tuple[bytes, str | None]:
        key = self.assets.storage_key(asset_id, user_id=user_id)
        if not key:
            raise ObjectNotFound(asset_id)
        return self.storage.get(key, max_bytes=max_bytes or self.context.settings.max_asset_bytes)

    def delete(self, asset_id: str, user_id: str) -> dict[str, Any] | None:
        key = self.assets.storage_key(asset_id, user_id=user_id)
        if key is None:
            return None
        references = self.assets.references(asset_id, user_id=user_id)
        if any(references.values()):
            current = self.assets.get(asset_id, user_id=user_id)
            return {"deleted": False, "asset": current, "references": references}
        self.storage.delete(key)
        return self.assets.delete(asset_id, user_id=user_id)

    def orphan_keys(self, user_id: str | None = None) -> list[str]:
        prefix = f"{user_id}/" if user_id else ""
        live = self.assets.live_storage_keys(user_id=user_id)
        return [key for key in self.storage.list_keys(prefix) if key not in live]


__all__ = ["AssetService"]
