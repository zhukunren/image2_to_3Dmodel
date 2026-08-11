"""Tenant-scoped Sub2API server and import-job repositories."""

from __future__ import annotations

from typing import Any, Mapping

from sqlalchemy import select

try:
    from ...storage import Database
    from ..models import Sub2APIImportJob, Sub2APIServer
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database  # type: ignore[no-redef]
    from db.models import Sub2APIImportJob, Sub2APIServer  # type: ignore[no-redef]


MAX_ID_LENGTH = 160


def _text(value: Any, maximum: int, default: str = "") -> str:
    if value is None:
        return default
    result = str(value).strip()
    return result[:maximum] if result else default


def _optional_text(value: Any, maximum: int) -> str | None:
    result = _text(value, maximum)
    return result or None


def _non_negative_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return default


class Sub2APIRepository:
    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _server_dict(item: Sub2APIServer) -> dict[str, Any]:
        return {
            "id": item.id,
            "user_id": item.user_id,
            "name": item.name,
            "base_url": item.base_url,
            "email": item.email or "",
            "group_id": item.group_id or "",
            "has_api_key": bool(item.has_api_key),
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
            "metadata": item.metadata_json or {},
        }

    @staticmethod
    def _import_dict(item: Sub2APIImportJob) -> dict[str, Any]:
        return {
            "job_id": item.id,
            "id": item.id,
            "user_id": item.user_id,
            "server_id": item.server_id,
            "status": item.status,
            "account_ids": list(item.account_ids_json or []),
            "result": item.result_json,
            "error": item.error,
            "idempotency_key": item.idempotency_key,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
            "completed_at": item.completed_at.isoformat() if item.completed_at else None,
        }

    def list_servers(self, user_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(500, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        resolved_user = _text(user_id, MAX_ID_LENGTH)
        with self.database.session() as session:
            statement = (
                select(Sub2APIServer)
                .where(Sub2APIServer.user_id == resolved_user)
                .order_by(Sub2APIServer.updated_at.desc())
                .offset(offset)
                .limit(limit)
            )
            return [self._server_dict(item) for item in session.scalars(statement)]

    def get_server(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        resolved_user = _text(user_id, MAX_ID_LENGTH)
        with self.database.session() as session:
            item = session.get(Sub2APIServer, _text(server_id, MAX_ID_LENGTH))
            if item is None or item.user_id != resolved_user:
                return None
            return self._server_dict(item)

    def upsert_server(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        return self.database.upsert_sub2api_server(payload, user_id=user_id)

    def delete_server(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        return self.database.delete_sub2api_server(server_id, user_id=user_id)

    def secret(self, server_id: str, user_id: str, *, kind: str = "api_key") -> str | None:
        return self.database.get_sub2api_server_secret(server_id, user_id=user_id, kind=kind)

    def active_import(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        resolved_user = _text(user_id, MAX_ID_LENGTH)
        with self.database.session() as session:
            item = session.scalar(
                select(Sub2APIImportJob)
                .where(
                    Sub2APIImportJob.server_id == _text(server_id, MAX_ID_LENGTH),
                    Sub2APIImportJob.user_id == resolved_user,
                    Sub2APIImportJob.status.in_(["pending", "running"]),
                )
                .order_by(Sub2APIImportJob.updated_at.desc())
                .limit(1)
            )
            return self._import_dict(item) if item is not None else None

    def latest_import(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        resolved_user = _text(user_id, MAX_ID_LENGTH)
        with self.database.session() as session:
            item = session.scalar(
                select(Sub2APIImportJob)
                .where(
                    Sub2APIImportJob.server_id == _text(server_id, MAX_ID_LENGTH),
                    Sub2APIImportJob.user_id == resolved_user,
                )
                .order_by(Sub2APIImportJob.updated_at.desc())
                .limit(1)
            )
            return self._import_dict(item) if item is not None else None

    def list_imports(self, *, statuses: set[str] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        """Keep the unrestricted operator/recovery helper on Database."""

        return self.database.list_sub2api_import_jobs(statuses=statuses, limit=limit)

    def get_import(self, job_id: str, user_id: str) -> dict[str, Any] | None:
        resolved_user = _text(user_id, MAX_ID_LENGTH)
        with self.database.session() as session:
            item = session.get(Sub2APIImportJob, _text(job_id, MAX_ID_LENGTH))
            if item is None or item.user_id != resolved_user:
                return None
            return self._import_dict(item)

    def get_import_by_idempotency(self, key: str, user_id: str) -> dict[str, Any] | None:
        normalized = _optional_text(key, 240)
        if not normalized:
            return None
        resolved_user = _text(user_id, MAX_ID_LENGTH)
        with self.database.session() as session:
            item = session.scalar(
                select(Sub2APIImportJob).where(
                    Sub2APIImportJob.user_id == resolved_user,
                    Sub2APIImportJob.idempotency_key == normalized,
                )
            )
            return self._import_dict(item) if item is not None else None

    def upsert_import(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        return self.database.upsert_sub2api_import_job(payload, user_id=user_id)


__all__ = ["Sub2APIRepository"]
