"""Account metadata service."""

from __future__ import annotations

from typing import Any, Iterable, Mapping

from ..context import AppContext
from ..db.repositories.accounts import AccountRepository


class AccountService:
    def __init__(self, context: AppContext):
        self.context = context
        self.accounts = AccountRepository(context.require_database())

    def list(self, user_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        return self.accounts.list(user_id=user_id, limit=limit, offset=offset)

    def get(self, account_id: str, user_id: str) -> dict[str, Any] | None:
        return self.accounts.get(account_id, user_id=user_id)

    def upsert(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        # Database.upsert_account encrypts credentials and only returns public
        # metadata.  No secret is copied into a response or log by this layer.
        return self.accounts.upsert(payload, user_id=user_id)

    def upsert_many(self, payloads: Iterable[Mapping[str, Any]], user_id: str) -> list[dict[str, Any]]:
        return [self.upsert(item, user_id) for item in payloads]

    def delete(self, account_id: str, user_id: str) -> dict[str, Any] | None:
        return self.accounts.delete(account_id, user_id=user_id)

    def delete_many(self, account_ids: Iterable[str], user_id: str) -> list[dict[str, Any]]:
        return [result for account_id in account_ids if (result := self.delete(str(account_id), user_id)) is not None]

    def secret(self, account_id: str, user_id: str, *, kind: str = "access") -> str | None:
        return self.accounts.secret(account_id, kind=kind, user_id=user_id)

    def find_by_secret(self, secret: str, user_id: str) -> dict[str, Any] | None:
        return self.accounts.find_by_secret(secret, user_id=user_id)


__all__ = ["AccountService"]
