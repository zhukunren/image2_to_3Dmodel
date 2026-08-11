"""User and opaque-session repository.

This repository is intentionally implemented against the injected SQLAlchemy
session boundary instead of delegating back to ``Database`` methods.  The
legacy facade still exposes the same methods for compatibility, while new
services can depend on this aggregate without coupling query logic to the
large compatibility module.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import select

try:
    from ...storage import Database, sanitize_json
    from ..models import AuthSession, User
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database, sanitize_json  # type: ignore[no-redef]
    from db.models import AuthSession, User  # type: ignore[no-redef]


MAX_ID_LENGTH = 160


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


def _metadata(value: Any) -> dict[str, Any]:
    cleaned = sanitize_json(value)
    return cleaned if isinstance(cleaned, dict) else {}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class UserRepository:
    """SQLAlchemy-backed user and opaque authentication-session queries."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _public(item: User, *, include_password: bool = False) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": item.id,
            "email": item.email,
            "name": item.name,
            "role": item.role,
            "metadata": item.metadata_json or {},
        }
        if include_password:
            result["password_hash"] = item.password_hash
        return result

    def upsert(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(user_id or data.get("id", data.get("user_id")), "user")
        with self.database.session() as session:
            item = session.get(User, resolved_id)
            if item is None:
                item = User(id=resolved_id)
                session.add(item)
            normalized_email = _optional_text(data.get("email"), 320)
            item.email = normalized_email.lower() if normalized_email else None
            item.name = _optional_text(data.get("name"), 240)
            item.role = _text(data.get("role"), 40, "user")
            item.password_hash = _optional_text(data.get("password_hash"), 512)
            item.metadata_json = _metadata(data.get("metadata"))
            return self._public(item)

    def get(self, user_id: str) -> dict[str, Any] | None:
        with self.database.session() as session:
            item = session.get(User, _text(user_id, MAX_ID_LENGTH))
            return self._public(item) if item is not None else None

    def get_by_email(self, email: str) -> dict[str, Any] | None:
        normalized = _text(email, 320).lower()
        if not normalized:
            return None
        with self.database.session() as session:
            item = session.scalar(select(User).where(User.email == normalized))
            return self._public(item, include_password=True) if item is not None else None

    def create_session(self, token_hash: str, user_id: str, expires_at: datetime) -> None:
        with self.database.session() as session:
            session.add(
                AuthSession(
                    token_hash=_text(token_hash, 128),
                    user_id=_text(user_id, MAX_ID_LENGTH),
                    expires_at=expires_at,
                )
            )

    def get_session_user_id(self, token_hash: str) -> str | None:
        with self.database.session() as session:
            item = session.get(AuthSession, _text(token_hash, 128))
            if item is None or item.revoked:
                return None
            expires_at = item.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= _utc_now():
                return None
            return item.user_id

    def revoke_session(self, token_hash: str) -> None:
        with self.database.session() as session:
            item = session.get(AuthSession, _text(token_hash, 128))
            if item is not None:
                item.revoked = True


__all__ = ["UserRepository"]
