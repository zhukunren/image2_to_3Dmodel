"""Generation history and usage repositories."""

from __future__ import annotations

from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import func, select

try:
    from ...storage import Database, sanitize_json
    from ..models import Asset, GenerationHistory, UsageEvent, Work
    from ..tenant import assert_reference_owner
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database, sanitize_json  # type: ignore[no-redef]
    from db.models import Asset, GenerationHistory, UsageEvent, Work  # type: ignore[no-redef]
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


class HistoryRepository:
    """SQLAlchemy-backed generation history and usage ledger queries."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _user_id(value: Any) -> str | None:
        return _optional_text(value, MAX_ID_LENGTH)

    @staticmethod
    def _history_dict(item: GenerationHistory) -> dict[str, Any]:
        return {
            "id": item.id,
            "user_id": item.user_id,
            "work_id": item.work_id,
            "source_asset_id": item.source_asset_id,
            "type": item.type,
            "operation": item.operation,
            "status": item.status,
            "prompt": item.prompt,
            "model": item.model,
            "size": item.size,
            "duration_ms": item.duration_ms,
            "count": item.count,
            "error": item.error_json,
            "result": item.result_json,
            "metadata": item.metadata_json or {},
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }

    @staticmethod
    def _usage_event_dict(item: UsageEvent) -> dict[str, Any]:
        return {
            "id": item.id,
            "user_id": item.user_id,
            "operation": item.operation,
            "status": item.status,
            "units": item.units,
            "outputs": item.outputs,
            "bytes": item.bytes,
            "error_code": item.error_code,
            "metadata": item.metadata_json or {},
            "created_at": item.created_at.isoformat() if item.created_at else None,
        }

    @staticmethod
    def _assert_owner(item: GenerationHistory | None, user_id: str | None) -> None:
        if item is not None and user_id is not None and item.user_id not in (None, user_id):
            raise PermissionError("generation history belongs to another user")

    def list(
        self,
        *,
        user_id: str | None = None,
        status: str | None = None,
        history_type: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(GenerationHistory).order_by(GenerationHistory.created_at.desc()).offset(offset).limit(limit)
            if user_id:
                statement = statement.where(GenerationHistory.user_id == resolved_user)
            if status:
                statement = statement.where(GenerationHistory.status == _text(status, 40))
            if history_type:
                statement = statement.where(GenerationHistory.type == _text(history_type, 80))
            return [self._history_dict(item) for item in session.scalars(statement)]

    def count(self, *, user_id: str | None = None, status: str | None = None, history_type: str | None = None) -> int:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(func.count(GenerationHistory.id))
            if user_id:
                statement = statement.where(GenerationHistory.user_id == resolved_user)
            if status:
                statement = statement.where(GenerationHistory.status == _text(status, 40))
            if history_type:
                statement = statement.where(GenerationHistory.type == _text(history_type, 80))
            return int(session.scalar(statement) or 0)

    def get(self, history_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(GenerationHistory, _text(history_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            return self._history_dict(item)

    def upsert(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("history_id", data.get("historyId"))), "history")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        with self.database.session() as session:
            item = session.get(GenerationHistory, resolved_id)
            self._assert_owner(item, resolved_user)
            if item is None:
                item = GenerationHistory(id=resolved_id)
                session.add(item)
            if owner_supplied:
                item.user_id = resolved_user
            item.work_id = _optional_text(data.get("work_id", data.get("workId")), MAX_ID_LENGTH)
            item.source_asset_id = _optional_text(data.get("source_asset_id", data.get("sourceAssetId")), MAX_ID_LENGTH)
            assert_reference_owner(session, Work, item.work_id, resolved_user, resource="work")
            assert_reference_owner(session, Asset, item.source_asset_id, resolved_user, resource="asset")
            item.type = _text(data.get("type", data.get("kind", data.get("operation"))), 80, "image")
            item.operation = _text(data.get("operation"), 80, item.type)
            item.status = _text(data.get("status"), 40, "completed")
            item.prompt = _text(data.get("prompt"), MAX_TEXT_LENGTH)
            item.model = _text(data.get("model"), 160)
            item.size = _text(data.get("size"), 80)
            item.duration_ms = _non_negative_int(data.get("duration_ms")) if data.get("duration_ms") is not None else None
            item.count = _non_negative_int(data.get("count"))
            item.error_json = _metadata(data.get("error"))
            item.result_json = _metadata(data.get("result"))
            item.metadata_json = _metadata(data.get("metadata"), {})
            session.flush()
            return self._history_dict(item)

    def delete(self, history_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(GenerationHistory, _text(history_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            result = self._history_dict(item)
            session.delete(item)
            return result

    def record_usage(
        self,
        user_id: str,
        *,
        operation: str = "image",
        status: str = "succeeded",
        units: int = 1,
        outputs: int = 0,
        bytes: int = 0,
        error_code: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        resolved_user = self._user_id(user_id)
        if not resolved_user:
            raise ValueError("user_id is required to record usage")
        normalized_status = _text(status, 40, "succeeded").lower()
        if normalized_status in {"success", "succeeded", "completed", "complete", "ok"}:
            normalized_status = "succeeded"
        elif normalized_status in {"error", "failure", "failed", "cancelled", "canceled"}:
            normalized_status = "failed"
        else:
            normalized_status = "failed"
        with self.database.session() as session:
            item = UsageEvent(
                id=f"usage_{uuid4().hex}",
                user_id=resolved_user,
                operation=_text(operation, 80, "image"),
                status=normalized_status,
                units=_non_negative_int(units, 1),
                outputs=_non_negative_int(outputs),
                bytes=_non_negative_int(bytes),
                error_code=_optional_text(error_code, 160),
                metadata_json=_metadata(metadata, {}),
            )
            session.add(item)
            session.flush()
            return self._usage_event_dict(item)

    def usage(self, user_id: str) -> dict[str, Any]:
        resolved_user = self._user_id(user_id)
        if not resolved_user:
            return {
                "user_id": "",
                "requests": 0,
                "succeeded": 0,
                "failed": 0,
                "outputs": 0,
                "bytes": 0,
                "operations": {},
                "last_request_at": None,
            }
        with self.database.session() as session:
            rows = session.execute(
                select(
                    UsageEvent.operation,
                    UsageEvent.status,
                    func.coalesce(func.sum(UsageEvent.units), 0),
                    func.coalesce(func.sum(UsageEvent.outputs), 0),
                    func.coalesce(func.sum(UsageEvent.bytes), 0),
                )
                .where(UsageEvent.user_id == resolved_user)
                .group_by(UsageEvent.operation, UsageEvent.status)
            ).all()
            operations: dict[str, dict[str, int]] = {}
            requests = succeeded = failed = outputs = byte_size = 0
            for operation, status, op_units, op_outputs, op_bytes in rows:
                key = _text(operation, 80, "image")
                bucket = operations.setdefault(key, {"requests": 0, "succeeded": 0, "failed": 0, "outputs": 0, "bytes": 0})
                units_value = int(op_units or 0)
                outputs_value = int(op_outputs or 0)
                bytes_value = int(op_bytes or 0)
                bucket["requests"] += units_value
                bucket["outputs"] += outputs_value
                bucket["bytes"] += bytes_value
                requests += units_value
                outputs += outputs_value
                byte_size += bytes_value
                if str(status).lower() == "succeeded":
                    bucket["succeeded"] += units_value
                    succeeded += units_value
                elif str(status).lower() == "failed":
                    bucket["failed"] += units_value
                    failed += units_value
            latest = session.scalar(
                select(UsageEvent.created_at)
                .where(UsageEvent.user_id == resolved_user)
                .order_by(UsageEvent.created_at.desc())
                .limit(1)
            )
            return {
                "user_id": resolved_user,
                "requests": requests,
                "succeeded": succeeded,
                "failed": failed,
                "outputs": outputs,
                "bytes": byte_size,
                "operations": operations,
                "last_request_at": latest.isoformat() if latest else None,
            }


__all__ = ["HistoryRepository"]
