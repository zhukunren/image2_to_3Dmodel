"""Authentication and session service."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from ..context import AppContext
from ..db.repositories.users import UserRepository


class AuthenticationError(ValueError):
    """Raised when credentials or a bearer session are invalid."""


MAX_PASSWORD_LENGTH = 1024


def _password_hash(password: str, *, salt: bytes | None = None, iterations: int = 310_000) -> str:
    raw_salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), raw_salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (
        iterations,
        base64.urlsafe_b64encode(raw_salt).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
    )


def _password_matches(password: str, encoded: str | None) -> bool:
    if not isinstance(password, str) or len(password) > MAX_PASSWORD_LENGTH:
        return False
    if not encoded or not isinstance(encoded, str):
        return False
    try:
        scheme, iterations, salt_text, digest_text = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        count = int(iterations)
        # Refuse malformed or unexpectedly expensive hashes from turning a
        # compromised row into an authentication denial-of-service vector.
        if count < 100_000 or count > 1_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text + "===")
        expected = base64.urlsafe_b64decode(digest_text + "===")
    except (ValueError, TypeError, binascii.Error):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, count)
    return hmac.compare_digest(actual, expected)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class AuthService:
    """Own password hashing, session issuance, and tenant identity lookup."""

    def __init__(self, context: AppContext):
        self.context = context
        self.users = UserRepository(context.require_database())

    @staticmethod
    def public_user(user: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(user.get("id", "")),
            "email": user.get("email"),
            "name": user.get("name") or user.get("email") or "User",
            "role": user.get("role", "user"),
        }

    def register(self, email: str, password: str, *, name: str | None = None) -> dict[str, Any]:
        normalized_email = str(email or "").strip().lower()
        if "@" not in normalized_email or len(normalized_email) > 320:
            raise AuthenticationError("invalid_email")
        if not isinstance(password, str):
            raise AuthenticationError("password_invalid")
        if len(password or "") < 8:
            raise AuthenticationError("password_too_short")
        if len(password or "") > MAX_PASSWORD_LENGTH:
            raise AuthenticationError("password_too_long")
        if self.users.get_by_email(normalized_email):
            raise AuthenticationError("email_already_registered")
        user = self.users.upsert(
            {
                "id": f"user_{uuid4().hex}",
                "email": normalized_email,
                "name": name or normalized_email,
                "role": "user",
                "password_hash": _password_hash(password),
            }
        )
        return self.public_user(user)

    def issue_session(self, user: dict[str, Any]) -> dict[str, Any]:
        token = secrets.token_urlsafe(32)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=self.context.settings.session_ttl_seconds)
        self.users.create_session(_token_hash(token), str(user["id"]), expires_at)
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_at": expires_at.isoformat().replace("+00:00", "Z"),
            "user": self.public_user(user),
        }

    def login(self, email: str, password: str) -> dict[str, Any]:
        user = self.users.get_by_email(str(email or "").strip().lower())
        if not user or not _password_matches(password, user.get("password_hash")):
            raise AuthenticationError("invalid_credentials")
        return self.issue_session(user)

    def authenticate(self, token: str) -> dict[str, Any] | None:
        supplied = str(token or "").strip()
        if not supplied:
            return None
        user_id = self.users.get_session_user_id(_token_hash(supplied))
        return self.users.get(user_id) if user_id else None

    def logout(self, token: str) -> None:
        supplied = str(token or "").strip()
        if supplied:
            self.users.revoke_session(_token_hash(supplied))

    def ensure_identity(self, user_id: str, *, name: str = "User", role: str = "user") -> dict[str, Any]:
        existing = self.users.get(user_id)
        if existing:
            return existing
        return self.users.upsert({"id": user_id, "name": name, "role": role})


__all__ = ["AuthService", "AuthenticationError"]
