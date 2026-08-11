"""Tenant-scoped work/library orchestration."""

from __future__ import annotations

from typing import Any, Mapping

from ..context import AppContext
from ..db.repositories.works import WorkRepository


class WorkService:
    def __init__(self, context: AppContext):
        self.context = context
        self.works = WorkRepository(context.require_database())

    def list(self, user_id: str, *, favorite: bool | None = None, query: str = "", limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        items = self.works.list(user_id=user_id, favorite=favorite, query=query, limit=limit, offset=offset)
        total = self.works.count(user_id=user_id, favorite=favorite, query=query)
        return items, total

    def get(self, work_id: str, user_id: str) -> dict[str, Any] | None:
        return self.works.get(work_id, user_id=user_id)

    def upsert(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        return self.works.upsert(payload, user_id=user_id)

    def delete(self, work_id: str, user_id: str) -> dict[str, Any] | None:
        return self.works.delete(work_id, user_id=user_id)


__all__ = ["WorkService"]
