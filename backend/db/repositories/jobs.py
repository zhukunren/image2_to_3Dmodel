"""Durable 3D job repository."""

from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import select

try:
    from ...storage import Database
    from ..models import ThreeDJob
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database  # type: ignore[no-redef]
    from db.models import ThreeDJob  # type: ignore[no-redef]


MAX_ID_LENGTH = 160


def _text(value: Any, maximum: int, default: str = "") -> str:
    if value is None:
        return default
    result = str(value).strip()
    return result[:maximum] if result else default


def _non_negative_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return default


class JobRepository:
    """SQLAlchemy-backed 3D job reads with transition compatibility helpers."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _user_id(value: Any) -> str | None:
        candidate = _text(value, MAX_ID_LENGTH)
        return candidate or None

    @staticmethod
    def _job_dict(item: ThreeDJob) -> dict[str, Any]:
        return {
            "id": item.id,
            "user_id": item.user_id,
            "source_asset_id": item.source_asset_id,
            "prompt": item.prompt,
            "provider": item.provider,
            "provider_job_id": item.provider_job_id,
            "status": item.status,
            "progress": item.progress,
            "options": item.options_json or {},
            "result": item.result_json,
            "error": item.error,
            "idempotency_key": item.idempotency_key,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
            "completed_at": item.completed_at.isoformat() if item.completed_at else None,
        }

    def get(self, job_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(ThreeDJob, _text(job_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            return self._job_dict(item)

    def get_by_idempotency(self, key: str, *, user_id: str) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        if not resolved_user:
            return None
        with self.database.session() as session:
            item = session.scalar(
                select(ThreeDJob).where(
                    ThreeDJob.user_id == resolved_user,
                    ThreeDJob.idempotency_key == _text(key, 240),
                )
            )
            return self._job_dict(item) if item is not None else None

    def list(self, *, statuses: set[str] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        limit = max(1, min(5000, _non_negative_int(limit, 1000)))
        with self.database.session() as session:
            statement = select(ThreeDJob).order_by(ThreeDJob.updated_at.desc()).limit(limit)
            if statuses:
                statement = statement.where(ThreeDJob.status.in_(sorted(statuses)))
            return [self._job_dict(item) for item in session.scalars(statement)]

    def upsert(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        """Keep the established facade for bounded job payload application."""

        return self.database.upsert_three_d_job(payload, user_id=user_id)

    def upsert_if_active(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any] | None:
        """Persist a worker transition without overwriting a SQL terminal state."""

        return self.database.upsert_three_d_job_if_active(payload, user_id=user_id)


__all__ = ["JobRepository"]
