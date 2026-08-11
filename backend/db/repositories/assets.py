"""Tenant-scoped asset metadata repository.

Asset bytes remain in object storage.  This module owns the SQLAlchemy
metadata reads and writes while the compatibility ``Database.delete_asset``
helper remains responsible for the final reference-protected delete
transaction used by the object-storage service.
"""

from __future__ import annotations

from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import func, select

try:
    from ...storage import Database, sanitize_json
    from ..models import Asset, GenerationHistory, ThreeDJob, Work
    from ..tenant import assert_reference_owner
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database, sanitize_json  # type: ignore[no-redef]
    from db.models import Asset, GenerationHistory, ThreeDJob, Work  # type: ignore[no-redef]
    from db.tenant import assert_reference_owner  # type: ignore[no-redef]


MAX_ID_LENGTH = 160
MAX_TEXT_LENGTH = 4000


def _text(value: Any, maximum: int, default: str = "") -> str:
    if value is None:
        return default
    result = str(value).strip()
    return result[:maximum] if result else default


def _optional_text(value: Any, maximum: int) -> str | None:
    result = _text(value, maximum)
    return result or None


def _record_id(value: Any, prefix: str) -> str:
    candidate = _text(value, MAX_ID_LENGTH)
    if candidate and all(char.isalnum() or char in "._-" for char in candidate):
        return candidate
    return f"{prefix}_{uuid4().hex}"


def _non_negative_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def _metadata(value: Any, default: Any = None) -> Any:
    cleaned = sanitize_json(value)
    return default if cleaned is None else cleaned


class AssetRepository:
    """SQLAlchemy-backed asset metadata queries with explicit tenant scope."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _user_id(value: Any) -> str | None:
        return _optional_text(value, MAX_ID_LENGTH)

    @staticmethod
    def _public(item: Asset, *, include_storage_key: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": item.id,
            "user_id": item.user_id,
            "work_id": item.work_id,
            "kind": item.kind,
            "mime_type": item.mime_type,
            "title": item.title,
            "label": item.label,
            "prompt": item.prompt,
            "source": item.source,
            "src": item.src_url,
            "storage_backend": item.storage_backend,
            "sha256": item.content_sha256,
            "width": item.width,
            "height": item.height,
            "bytes": item.byte_size,
            "size": item.size,
            "metadata": item.metadata_json or {},
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }
        if include_storage_key:
            result["storage_key"] = item.storage_key
        return result

    @staticmethod
    def _assert_owner(item: Asset | None, user_id: str | None) -> None:
        if item is not None and user_id is not None and item.user_id not in (None, user_id):
            raise PermissionError("asset belongs to another user")

    def list(self, *, user_id: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(Asset).order_by(Asset.updated_at.desc()).offset(offset).limit(limit)
            if user_id:
                statement = statement.where(Asset.user_id == resolved_user)
            return [self._public(item) for item in session.scalars(statement)]

    def count(self, *, user_id: str | None = None) -> int:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(func.count(Asset.id))
            if user_id:
                statement = statement.where(Asset.user_id == resolved_user)
            return int(session.scalar(statement) or 0)

    def get(self, asset_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Asset, _text(asset_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            return self._public(item)

    def storage_key(self, asset_id: str, *, user_id: str | None = None) -> str | None:
        """Read an object key only after applying the ownership predicate."""

        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Asset, _text(asset_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            return item.storage_key

    def references(self, asset_id: str, *, user_id: str | None = None) -> dict[str, list[str]]:
        """Return owned rows that still reference an asset."""

        resolved_id = _text(asset_id, MAX_ID_LENGTH)
        resolved_user = self._user_id(user_id) if user_id is not None else None
        with self.database.session() as session:
            work_statement = select(Work.id).where(Work.asset_id == resolved_id)
            history_statement = select(GenerationHistory.id).where(GenerationHistory.source_asset_id == resolved_id)
            job_statement = select(ThreeDJob.id).where(ThreeDJob.source_asset_id == resolved_id)
            if resolved_user is not None:
                work_statement = work_statement.where(Work.user_id == resolved_user)
                history_statement = history_statement.where(GenerationHistory.user_id == resolved_user)
                job_statement = job_statement.where(ThreeDJob.user_id == resolved_user)
            return {
                "works": [str(value) for value in session.scalars(work_statement)],
                "history": [str(value) for value in session.scalars(history_statement)],
                "three_d_jobs": [str(value) for value in session.scalars(job_statement)],
            }

    def upsert(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        """Create or update metadata without accepting arbitrary storage paths."""

        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("asset_id", data.get("assetId"))), "asset")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        with self.database.session() as session:
            item = session.get(Asset, resolved_id)
            self._assert_owner(item, resolved_user)
            if item is None:
                item = Asset(id=resolved_id)
                session.add(item)
            if owner_supplied:
                item.user_id = resolved_user
            item.work_id = _optional_text(data.get("work_id", data.get("workId")), MAX_ID_LENGTH)
            assert_reference_owner(session, Work, item.work_id, resolved_user, resource="work")
            item.kind = _text(data.get("kind", data.get("type")), 80, "image")
            item.mime_type = _optional_text(data.get("mime_type", data.get("mimeType")), 120)
            item.title = _optional_text(data.get("title"), 240)
            item.label = _optional_text(data.get("label"), 240)
            item.prompt = _optional_text(data.get("prompt"), MAX_TEXT_LENGTH)
            item.source = _optional_text(data.get("source"), 80)
            source = data.get("src", data.get("url", data.get("image_url", data.get("imageUrl"))))
            item.src_url = _optional_text(source, 2048) if isinstance(source, str) and not source.lower().startswith("data:") else None
            supplied_storage_key = _optional_text(data.get("storage_key", data.get("storageKey")), 1024)
            # Object keys are server-generated as ``<user>/<asset>.<ext>``.
            # Ignore client paths that could escape the tenant namespace.
            expected_prefix = f"{resolved_user}/{resolved_id}" if resolved_user else ""
            if (
                supplied_storage_key
                and expected_prefix
                and supplied_storage_key.startswith(expected_prefix)
                and "/" not in supplied_storage_key[len(expected_prefix) :]
            ):
                item.storage_key = supplied_storage_key
            item.storage_backend = (
                _text(data.get("storage_backend", data.get("storageBackend")), 40, "object")
                if "storage_backend" in data or "storageBackend" in data
                else (item.storage_backend or "object")
            )
            item.content_sha256 = _optional_text(data.get("content_sha256", data.get("sha256")), 64)
            item.width = _non_negative_int(data.get("width")) if data.get("width") is not None else None
            item.height = _non_negative_int(data.get("height")) if data.get("height") is not None else None
            byte_value = data.get("bytes", data.get("byte_size"))
            item.byte_size = _non_negative_int(byte_value) if byte_value is not None else None
            item.size = _non_negative_int(data.get("size")) if isinstance(data.get("size"), (int, float)) else None
            item.metadata_json = _metadata(data.get("metadata"), {})
            session.flush()
            return self._public(item)

    def delete(self, asset_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        """Delegate final deletion to the reference-protected compatibility helper.

        Object storage deletion is orchestrated by ``AssetService`` before
        this call, and the facade performs the metadata reference check in the
        same SQL transaction.  Keeping this narrow delegation avoids changing
        the byte/metadata rollback behavior while read/write queries migrate.
        """

        return self.database.delete_asset(asset_id, user_id=user_id)

    def usage(self, user_id: str, *, exclude_asset_id: str | None = None) -> tuple[int, int]:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(func.count(Asset.id), func.coalesce(func.sum(Asset.byte_size), 0)).where(
                Asset.user_id == resolved_user
            )
            if exclude_asset_id:
                statement = statement.where(Asset.id != _text(exclude_asset_id, MAX_ID_LENGTH))
            count, byte_size = session.execute(statement).one()
            return int(count or 0), int(byte_size or 0)

    def live_storage_keys(self, *, user_id: str | None = None) -> set[str]:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(Asset.storage_key).where(Asset.storage_key.is_not(None))
            if user_id is not None:
                statement = statement.where(Asset.user_id == resolved_user)
            return {str(value) for value in session.scalars(statement) if value}


__all__ = ["AssetRepository"]
