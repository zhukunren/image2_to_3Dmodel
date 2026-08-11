"""Tenant-scoped work/library repository.

The repository owns the SQLAlchemy queries for the work aggregate.  It keeps
the response serializer compatible with the legacy ``Database.work_dict``
shape, but does not delegate reads or writes back into that facade.
"""

from __future__ import annotations

from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import func, select

try:
    from ...storage import Database, sanitize_json
    from ..models import Asset, Work
    from ..tenant import assert_reference_owner
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database, sanitize_json  # type: ignore[no-redef]
    from db.models import Asset, Work  # type: ignore[no-redef]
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


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _metadata(value: Any, default: Any = None) -> Any:
    cleaned = sanitize_json(value)
    return default if cleaned is None else cleaned


class WorkRepository:
    """SQLAlchemy-backed work queries with explicit tenant filtering."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _user_id(value: Any) -> str | None:
        return _optional_text(value, MAX_ID_LENGTH)

    @staticmethod
    def _work_dict(item: Work) -> dict[str, Any]:
        return {
            "id": item.id,
            "user_id": item.user_id,
            "asset_id": item.asset_id,
            "title": item.title,
            "prompt": item.prompt,
            "model": item.model,
            "size": item.size,
            "style": item.style,
            "source": item.source,
            "favorite": item.favorite,
            "is_favorite": item.favorite,
            "src": item.src_url,
            "image_sha256": item.image_sha256,
            "image_mime_type": item.image_mime_type,
            "image_bytes": item.image_bytes,
            "tags": item.tags_json or [],
            "metadata": item.metadata_json or {},
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }

    @staticmethod
    def _assert_owner(item: Work | None, user_id: str | None) -> None:
        if item is not None and user_id is not None and item.user_id not in (None, user_id):
            raise PermissionError("work belongs to another user")

    def list(
        self,
        *,
        user_id: str | None = None,
        favorite: bool | None = None,
        query: str = "",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(Work).order_by(Work.created_at.desc())
            if resolved_user:
                statement = statement.where(Work.user_id == resolved_user)
            if favorite is not None:
                statement = statement.where(Work.favorite.is_(bool(favorite)))
            if query:
                needle = f"%{_text(query, 200)}%"
                statement = statement.where(
                    (Work.title.ilike(needle)) | (Work.prompt.ilike(needle)) | (Work.model.ilike(needle))
                )
            statement = statement.offset(offset).limit(limit)
            return [self._work_dict(item) for item in session.scalars(statement)]

    def count(self, *, user_id: str | None = None, favorite: bool | None = None, query: str = "") -> int:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(func.count(Work.id))
            if resolved_user:
                statement = statement.where(Work.user_id == resolved_user)
            if favorite is not None:
                statement = statement.where(Work.favorite.is_(bool(favorite)))
            if query:
                needle = f"%{_text(query, 200)}%"
                statement = statement.where(
                    (Work.title.ilike(needle)) | (Work.prompt.ilike(needle)) | (Work.model.ilike(needle))
                )
            return int(session.scalar(statement) or 0)

    def get(self, work_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Work, _text(work_id, MAX_ID_LENGTH))
            if item is None or (resolved_user is not None and item.user_id != resolved_user):
                return None
            return self._work_dict(item)

    def upsert(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("work_id")), "work")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        with self.database.session() as session:
            item = session.get(Work, resolved_id)
            self._assert_owner(item, resolved_user)
            if item is None:
                item = Work(
                    id=resolved_id,
                    user_id=resolved_user if owner_supplied else None,
                    title="未命名作品",
                    prompt="",
                    model="",
                    size="",
                    style="",
                    source="remote",
                    favorite=False,
                    tags_json=[],
                    metadata_json={},
                )
                session.add(item)
            elif owner_supplied:
                item.user_id = resolved_user

            if "asset_id" in data or "assetId" in data:
                item.asset_id = _optional_text(data.get("asset_id", data.get("assetId")), MAX_ID_LENGTH)
                assert_reference_owner(session, Asset, item.asset_id, resolved_user, resource="asset")
            if "title" in data or "name" in data:
                item.title = _text(data.get("title", data.get("name")), 240, "未命名作品")
            if "prompt" in data:
                item.prompt = _text(data.get("prompt"), MAX_TEXT_LENGTH)
            if "model" in data:
                item.model = _text(data.get("model"), 160)
            if "size" in data:
                item.size = _text(data.get("size"), 80)
            if "style" in data:
                item.style = _text(data.get("style"), 160)
            if "source" in data:
                item.source = _text(data.get("source"), 80, "remote")
            if "favorite" in data or "is_favorite" in data:
                item.favorite = _bool(data.get("favorite", data.get("is_favorite")))
            if any(key in data for key in ("src", "url", "image_url", "imageUrl")):
                source = data.get("src", data.get("url", data.get("image_url", data.get("imageUrl"))))
                item.src_url = _optional_text(source, 2048) if isinstance(source, str) and not source.lower().startswith("data:") else None
            if "image_sha256" in data or "sha256" in data:
                item.image_sha256 = _optional_text(data.get("image_sha256", data.get("sha256")), 64)
            if "image_mime_type" in data or "mime_type" in data:
                item.image_mime_type = _optional_text(data.get("image_mime_type", data.get("mime_type")), 120)
            if "image_bytes" in data or "bytes" in data:
                value = data.get("image_bytes", data.get("bytes"))
                item.image_bytes = _non_negative_int(value) if value is not None else None
            if "tags" in data:
                tags = data.get("tags")
                item.tags_json = [_text(tag, 80) for tag in tags[:32] if _text(tag, 80)] if isinstance(tags, list) else []
            if "metadata" in data:
                item.metadata_json = _metadata(data.get("metadata"), {})
            session.flush()
            return self._work_dict(item)

    def delete(self, work_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Work, _text(work_id, MAX_ID_LENGTH))
            if item is None or (resolved_user is not None and item.user_id != resolved_user):
                return None
            result = self._work_dict(item)
            session.delete(item)
            return result


__all__ = ["WorkRepository"]
