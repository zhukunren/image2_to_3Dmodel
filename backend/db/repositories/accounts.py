"""Tenant-scoped account repository.

Account credentials are encrypted before they enter the database and are
never included in the public serializer.  This repository owns the SQLAlchemy
queries for account metadata; the injected ``Database.cipher`` is used only
for the narrowly-scoped credential operations.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping
from uuid import uuid4

from sqlalchemy import select

try:
    from ...storage import Database, sanitize_json
    from ..models import Account
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database, sanitize_json  # type: ignore[no-redef]
    from db.models import Account  # type: ignore[no-redef]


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


def _ensure_datetime(value: Any, default: datetime | None = None) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return default


def _metadata(value: Any, default: Any = None) -> Any:
    cleaned = sanitize_json(value)
    return default if cleaned is None else cleaned


class AccountRepository:
    """SQLAlchemy-backed account metadata and encrypted credential queries."""

    def __init__(self, database: Database):
        self.database = database

    @staticmethod
    def _user_id(value: Any) -> str | None:
        return _optional_text(value, MAX_ID_LENGTH)

    @staticmethod
    def _public(item: Account, *, include_secret_presence: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": item.id,
            "user_id": item.user_id,
            "email": item.email,
            "type": item.account_type,
            "status": item.status,
            "quota": item.quota,
            "imageQuotaUnknown": item.image_quota_unknown,
            "restoreAt": item.restore_at.isoformat() if item.restore_at else None,
            "success": item.success_count,
            "fail": item.fail_count,
            "lastUsedAt": item.last_used_at.isoformat() if item.last_used_at else None,
            "metadata": item.metadata_json or {},
        }
        if include_secret_presence:
            result["has_access_token"] = bool(item.access_token_encrypted)
            result["has_refresh_token"] = bool(item.refresh_token_encrypted)
        return result

    @staticmethod
    def _assert_owner(item: Account | None, user_id: str | None) -> None:
        if item is not None and user_id is not None and item.user_id not in (None, user_id):
            raise PermissionError("account belongs to another user")

    def list(self, *, user_id: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(Account).order_by(Account.updated_at.desc()).offset(offset).limit(limit)
            if user_id:
                statement = statement.where(Account.user_id == resolved_user)
            return [self._public(item) for item in session.scalars(statement)]

    def get(self, account_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Account, _text(account_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            return self._public(item)

    def upsert(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("account_id")), "acc")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        access_token = data.get("access_token", data.get("accessToken"))
        refresh_token = data.get("refresh_token", data.get("refreshToken"))
        with self.database.session() as session:
            item = session.get(Account, resolved_id)
            self._assert_owner(item, resolved_user)
            if item is None:
                item = Account(
                    id=resolved_id,
                    user_id=resolved_user if owner_supplied else None,
                    email=None,
                    account_type="Free",
                    status="正常",
                    quota=0,
                    image_quota_unknown=False,
                    success_count=0,
                    fail_count=0,
                    metadata_json={},
                )
                session.add(item)
            elif owner_supplied:
                item.user_id = resolved_user

            if "email" in data:
                item.email = _optional_text(data.get("email"), 320)
            if "type" in data or "account_type" in data:
                item.account_type = _text(data.get("type", data.get("account_type")), 40, "Free")
            if "status" in data:
                item.status = _text(data.get("status"), 40, "正常")
            if "quota" in data:
                item.quota = _non_negative_int(data.get("quota"))
            if "imageQuotaUnknown" in data or "image_quota_unknown" in data:
                item.image_quota_unknown = _bool(data.get("imageQuotaUnknown", data.get("image_quota_unknown")))
            if "restoreAt" in data or "restore_at" in data:
                restore_at = data.get("restoreAt", data.get("restore_at"))
                item.restore_at = _ensure_datetime(restore_at, None) if restore_at else None
            if "success" in data or "success_count" in data:
                item.success_count = _non_negative_int(data.get("success", data.get("success_count")))
            if "fail" in data or "fail_count" in data:
                item.fail_count = _non_negative_int(data.get("fail", data.get("fail_count")))
            if "lastUsedAt" in data or "last_used_at" in data:
                last_used = data.get("lastUsedAt", data.get("last_used_at"))
                item.last_used_at = _ensure_datetime(last_used, None) if last_used else None
            if access_token is not None:
                item.access_token_encrypted = self.database.cipher.encrypt(access_token)
            if refresh_token is not None:
                item.refresh_token_encrypted = self.database.cipher.encrypt(refresh_token)
            if "metadata" in data:
                item.metadata_json = _metadata(data.get("metadata"), {})
            session.flush()
            return self._public(item)

    def delete(self, account_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        """Delete one account without returning its encrypted credentials."""

        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Account, _text(account_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            result = self._public(item)
            session.delete(item)
            return result

    def secret(self, account_id: str, *, kind: str = "access", user_id: str | None = None) -> str | None:
        if kind not in {"access", "refresh"}:
            raise ValueError("kind must be 'access' or 'refresh'")
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            item = session.get(Account, _text(account_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != resolved_user):
                return None
            value = item.access_token_encrypted if kind == "access" else item.refresh_token_encrypted
            return self.database.cipher.decrypt(value)

    def find_by_secret(self, secret: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        """Find an account by a credential without exposing stored ciphertext."""

        candidate = _text(secret, MAX_TEXT_LENGTH)
        if not candidate:
            return None
        resolved_user = self._user_id(user_id)
        with self.database.session() as session:
            statement = select(Account).order_by(Account.updated_at.desc()).limit(1000)
            if user_id:
                statement = statement.where(Account.user_id == resolved_user)
            for item in session.scalars(statement):
                decrypted = self.database.cipher.decrypt(item.access_token_encrypted)
                if decrypted == candidate:
                    return self._public(item)
        return None


__all__ = ["AccountRepository"]
