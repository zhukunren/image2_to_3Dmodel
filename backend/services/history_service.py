"""Generation history and usage orchestration."""

from __future__ import annotations

from typing import Any, Mapping

from ..context import AppContext
from ..db.repositories.history import HistoryRepository


class HistoryService:
    def __init__(self, context: AppContext):
        self.context = context
        self.history = HistoryRepository(context.require_database())

    def list(self, user_id: str, *, status: str | None = None, history_type: str | None = None, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        items = self.history.list(user_id=user_id, status=status, history_type=history_type, limit=limit, offset=offset)
        total = self.history.count(user_id=user_id, status=status, history_type=history_type)
        return items, total

    def upsert(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        return self.history.upsert(payload, user_id=user_id)

    def delete(self, history_id: str, user_id: str) -> dict[str, Any] | None:
        return self.history.delete(history_id, user_id=user_id)

    def usage(self, user_id: str) -> dict[str, Any]:
        return self.history.usage(user_id)


__all__ = ["HistoryService"]
