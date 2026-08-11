"""Synchronous SQLAlchemy persistence for IMAGE2 Studio.

This module is the persistence boundary for the multi-user deployment path: it
owns schema initialisation, user-scoped records, and encrypted account
credentials without printing or returning secret values.  The modular ASGI
application and workers use these methods as their SQL source of truth.  The
legacy compatibility app may still read JSON during staged migration, but that
path is deliberately outside production startup.

Set ``DATABASE_URL`` to a SQLAlchemy URL.  SQLite is used by default for local
development; PostgreSQL URLs are accepted when ``psycopg2`` (or another
SQLAlchemy PostgreSQL driver) is installed.  Set ``IMAGE2_DB_ENCRYPTION_KEY``
to a Fernet key before importing account credentials.  A caller may also pass
``encryption_key`` directly to :class:`Database` (useful for tests and secret
managers).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Mapping
from uuid import uuid4

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
    func,
    inspect,
    select,
)
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

try:
    from .db.models import (
        Account,
        Asset,
        AuthSession,
        Base,
        GenerationHistory,
        MODEL_BY_NAME,
        SCHEMA_VERSION,
        SchemaMigration,
        Sub2APIImportJob,
        Sub2APIServer,
        ThreeDJob,
        UsageEvent,
        User,
        Work,
    )
    from .db.tenant import assert_reference_owner
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from db.models import (  # type: ignore[no-redef]
        Account,
        Asset,
        AuthSession,
        Base,
        GenerationHistory,
        MODEL_BY_NAME,
        SCHEMA_VERSION,
        SchemaMigration,
        Sub2APIImportJob,
        Sub2APIServer,
        ThreeDJob,
        UsageEvent,
        User,
        Work,
    )
    from db.tenant import assert_reference_owner  # type: ignore[no-redef]


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATABASE_URL = f"sqlite:///{(Path(os.getenv('IMAGE2_DATA_DIR', str(ROOT / '.image2-data'))) / 'studio.db').as_posix()}"
MAX_TEXT_LENGTH = 4000
MAX_ID_LENGTH = 160
MAX_METADATA_DEPTH = 5
MAX_METADATA_ITEMS = 100
MAX_METADATA_STRING = 4000


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp suitable for all tables."""

    return datetime.now(timezone.utc)


def _ensure_datetime(value: Any, default: datetime | None = None) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str) and value.strip():
        candidate = value.strip().replace("Z", "+00:00")
        try:
            parsed = datetime.fromisoformat(candidate)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return default or utc_now()


def _text(value: Any, maximum: int = MAX_TEXT_LENGTH, default: str = "") -> str:
    if value is None:
        return default
    result = str(value).strip()
    return result[:maximum] if result else default


def _optional_text(value: Any, maximum: int = MAX_TEXT_LENGTH) -> str | None:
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


_SENSITIVE_KEYS = {
    "access_token",
    "accessToken",
    "refresh_token",
    "refreshToken",
    "authorization",
    "api_key",
    "apiKey",
    "password",
    "client_secret",
    "clientSecret",
    "secret",
    "token",
}
_SENSITIVE_COMPACT = {str(key).lower().replace("_", "").replace("-", "") for key in _SENSITIVE_KEYS}


def _is_sensitive_key(key: Any) -> bool:
    compact = str(key).strip().lower().replace("_", "").replace("-", "")
    return compact in _SENSITIVE_COMPACT


def sanitize_json(value: Any, depth: int = 0) -> Any:
    """Bound JSON metadata and drop credential/pixel payloads.

    Legacy state contains full OAuth tokens and, in some responses, base64
    image data.  They are deliberately excluded from JSON columns; credentials
    belong in the encrypted account columns and image bytes belong in object
    storage.  This function is also used for API-facing metadata helpers.
    """

    if depth > MAX_METADATA_DEPTH:
        return None
    if isinstance(value, Mapping):
        cleaned: dict[str, Any] = {}
        for index, (key, item) in enumerate(value.items()):
            if index >= MAX_METADATA_ITEMS or _is_sensitive_key(key):
                continue
            compact = str(key).strip().lower().replace("_", "").replace("-", "")
            if compact in {"b64json", "base64", "imagebytes", "rawimage", "dataurl"}:
                continue
            if compact == "data" and isinstance(item, str) and item.lstrip().lower().startswith("data:"):
                continue
            clean = sanitize_json(item, depth + 1)
            if clean is not None:
                cleaned[_text(key, 120)] = clean
        return cleaned
    if isinstance(value, (list, tuple, set)):
        result = []
        for item in list(value)[:MAX_METADATA_ITEMS]:
            clean = sanitize_json(item, depth + 1)
            if clean is not None:
                result.append(clean)
        return result
    if isinstance(value, str):
        result = value.strip()
        if not result or result.lower().startswith("data:"):
            return None if not result else None
        return result[:MAX_METADATA_STRING]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return None


def resolve_database_url(url: str | None = None) -> str:
    """Resolve and normalise a SQLAlchemy database URL.

    ``postgres://`` is accepted for deployment convenience and rewritten to
    ``postgresql+psycopg2://``.  Empty values use a project-local SQLite file.
    """

    resolved = (url or os.getenv("DATABASE_URL") or DEFAULT_DATABASE_URL).strip()
    if resolved.startswith("postgres://"):
        return "postgresql+psycopg2://" + resolved[len("postgres://") :]
    if resolved.startswith("postgresql://") and "+" not in resolved.split("://", 1)[0]:
        return "postgresql+psycopg2://" + resolved[len("postgresql://") :]
    return resolved


class SecretCipher:
    """Fernet wrapper used for account access and refresh tokens.

    A key is required when encrypting or decrypting.  Keeping that requirement
    explicit avoids silently storing plaintext credentials in a public
    deployment.  The key may be a URL-safe Fernet key or any non-empty secret;
    arbitrary secrets are deterministically expanded to a Fernet key so a
    deployment can source it from a secret manager without a preprocessing
    step.
    """

    def __init__(self, key: str | bytes | None = None):
        raw = key if key is not None else os.getenv("IMAGE2_DB_ENCRYPTION_KEY")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            self._fernet: Fernet | None = None
            return
        if isinstance(raw, str):
            raw_bytes = raw.encode("utf-8")
        else:
            raw_bytes = bytes(raw)
        try:
            self._fernet = Fernet(raw_bytes)
        except (ValueError, TypeError):
            derived = base64.urlsafe_b64encode(hashlib.sha256(raw_bytes).digest())
            self._fernet = Fernet(derived)

    @property
    def configured(self) -> bool:
        return self._fernet is not None

    def encrypt(self, value: Any) -> str | None:
        if value is None:
            return None
        text_value = str(value)
        if not text_value:
            return None
        if self._fernet is None:
            raise RuntimeError("IMAGE2_DB_ENCRYPTION_KEY is required to store account credentials")
        return self._fernet.encrypt(text_value.encode("utf-8")).decode("ascii")

    def decrypt(self, value: str | None) -> str | None:
        if not value:
            return None
        if self._fernet is None:
            raise RuntimeError("IMAGE2_DB_ENCRYPTION_KEY is required to read account credentials")
        try:
            return self._fernet.decrypt(value.encode("ascii")).decode("utf-8")
        except (InvalidToken, UnicodeError, ValueError):
            raise RuntimeError("stored account credential could not be decrypted") from None


@dataclass
class ImportReport:
    """Non-sensitive summary returned by :meth:`Database.import_legacy_state`."""

    users: int = 0
    accounts: int = 0
    works: int = 0
    generation_history: int = 0
    assets: int = 0
    three_d_jobs: int = 0
    sub2api_servers: int = 0
    sub2api_import_jobs: int = 0
    skipped: int = 0
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "users": self.users,
            "accounts": self.accounts,
            "works": self.works,
            "generation_history": self.generation_history,
            "assets": self.assets,
            "three_d_jobs": self.three_d_jobs,
            "sub2api_servers": self.sub2api_servers,
            "sub2api_import_jobs": self.sub2api_import_jobs,
            "skipped": self.skipped,
            "warnings": list(self.warnings),
        }


class Database:
    """Small synchronous persistence facade around SQLAlchemy sessions."""

    def __init__(
        self,
        url: str | None = None,
        *,
        encryption_key: str | bytes | None = None,
        echo: bool = False,
        auto_initialize: bool = True,
    ) -> None:
        self.url = resolve_database_url(url)
        if self.url.startswith("sqlite:///"):
            database_path = self.url[len("sqlite:///") :]
            if database_path and database_path != ":memory:":
                Path(database_path).parent.mkdir(parents=True, exist_ok=True)
        connect_args = {"check_same_thread": False} if self.url.startswith("sqlite") else {}
        self.engine: Engine = create_engine(self.url, echo=echo, future=True, pool_pre_ping=True, connect_args=connect_args)
        if self.url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _enable_sqlite_foreign_keys(dbapi_connection: Any, _: Any) -> None:
                cursor = dbapi_connection.cursor()
                try:
                    cursor.execute("PRAGMA foreign_keys=ON")
                finally:
                    cursor.close()
        self._session_factory = sessionmaker(self.engine, expire_on_commit=False, autoflush=False, future=True)
        self.cipher = SecretCipher(encryption_key)
        if auto_initialize:
            self.initialize()

    def initialize(self) -> None:
        """Create missing tables and record the idempotent initial migration."""

        Base.metadata.create_all(self.engine)
        # Development databases created by an older checkout may already
        # have the table but miss additive columns.  Keep the local
        # ``auto_initialize`` compatibility path usable; production startup
        # uses Alembic with ``auto_initialize=False`` and never takes this
        # shortcut.
        if "three_d_jobs" in inspect(self.engine).get_table_names():
            columns = {column["name"] for column in inspect(self.engine).get_columns("three_d_jobs")}
            if "provider_job_id" not in columns:
                with self.engine.begin() as connection:
                    connection.exec_driver_sql("ALTER TABLE three_d_jobs ADD COLUMN provider_job_id VARCHAR(160)")
                try:
                    with self.engine.begin() as connection:
                        connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_three_d_jobs_provider_job ON three_d_jobs (provider, provider_job_id)")
                except Exception:
                    # Index creation is advisory for the local compatibility
                    # path; the Alembic migration is authoritative.
                    pass
        checksum = hashlib.sha256(f"image2-studio-schema-{SCHEMA_VERSION}".encode()).hexdigest()
        with self.session() as session:
            existing = session.get(SchemaMigration, SCHEMA_VERSION)
            if existing is None:
                session.add(SchemaMigration(version=SCHEMA_VERSION, checksum=checksum))

    @contextmanager
    def session(self) -> Iterator[Session]:
        session = self._session_factory()
        try:
            with session.begin():
                yield session
        finally:
            session.close()

    def close(self) -> None:
        self.engine.dispose()

    def table_names(self) -> list[str]:
        return sorted(inspect(self.engine).get_table_names())

    @staticmethod
    def _user_id(user_id: Any) -> str | None:
        return _optional_text(user_id, MAX_ID_LENGTH)

    @staticmethod
    def _check_owner(item: Any, user_id: str | None, resource: str) -> None:
        """Reject an authenticated write that targets another user's row."""

        if item is None or user_id is None:
            return
        current_owner = getattr(item, "user_id", None)
        if current_owner not in (None, user_id):
            raise PermissionError(f"{resource} belongs to another user")

    @staticmethod
    def _json(value: Any, default: Any = None) -> Any:
        clean = sanitize_json(value)
        return default if clean is None else clean

    @staticmethod
    def _account_public(item: Account, include_secret_presence: bool = True) -> dict[str, Any]:
        result = {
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

    def upsert_user(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(user_id or data.get("id", data.get("user_id")), "user")
        with self.session() as session:
            item = session.get(User, resolved_id)
            if item is None:
                item = User(id=resolved_id)
                session.add(item)
            normalized_email = _optional_text(data.get("email"), 320)
            item.email = normalized_email.lower() if normalized_email else None
            item.name = _optional_text(data.get("name"), 240)
            item.role = _text(data.get("role"), 40, "user")
            item.password_hash = _optional_text(data.get("password_hash"), 512)
            item.metadata_json = self._json(data.get("metadata"), {})
            return {"id": item.id, "email": item.email, "name": item.name, "role": item.role, "metadata": item.metadata_json or {}}

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(User, _text(user_id, MAX_ID_LENGTH))
            if item is None:
                return None
            return {"id": item.id, "email": item.email, "name": item.name, "role": item.role, "metadata": item.metadata_json or {}}

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        normalized = _text(email, 320).lower()
        if not normalized:
            return None
        with self.session() as session:
            item = session.scalar(select(User).where(User.email == normalized))
            if item is None:
                return None
            return {
                "id": item.id,
                "email": item.email,
                "name": item.name,
                "role": item.role,
                "password_hash": item.password_hash,
                "metadata": item.metadata_json or {},
            }

    def create_session(self, token_hash: str, user_id: str, expires_at: datetime) -> None:
        with self.session() as session:
            session.add(AuthSession(token_hash=_text(token_hash, 128), user_id=_text(user_id, MAX_ID_LENGTH), expires_at=expires_at))

    def get_session_user_id(self, token_hash: str) -> str | None:
        with self.session() as session:
            item = session.get(AuthSession, _text(token_hash, 128))
            if item is None or item.revoked:
                return None
            # SQLite drops timezone information for DateTime columns. Treat
            # those values as UTC before comparing against an aware timestamp.
            expires_at = item.expires_at
            if expires_at.tzinfo is None:
                expires_at = expires_at.replace(tzinfo=timezone.utc)
            if expires_at <= utc_now():
                return None
            return item.user_id

    def revoke_session(self, token_hash: str) -> None:
        with self.session() as session:
            item = session.get(AuthSession, _text(token_hash, 128))
            if item is not None:
                item.revoked = True

    def upsert_account(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("account_id")), "acc")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        access_token = data.get("access_token", data.get("accessToken"))
        refresh_token = data.get("refresh_token", data.get("refreshToken"))
        with self.session() as session:
            item = session.get(Account, resolved_id)
            self._check_owner(item, resolved_user, "account")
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
                item.access_token_encrypted = self.cipher.encrypt(access_token)
            if refresh_token is not None:
                item.refresh_token_encrypted = self.cipher.encrypt(refresh_token)
            if "metadata" in data:
                item.metadata_json = self._json(data.get("metadata"), {})
            session.flush()
            return self._account_public(item)

    def delete_account(self, account_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        """Delete one account without returning its encrypted credentials."""

        with self.session() as session:
            item = session.get(Account, _text(account_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            result = self._account_public(item)
            session.delete(item)
            return result

    def find_account_by_secret(self, secret: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        """Find an account by a credential without exposing the credential."""

        candidate = _text(secret, MAX_TEXT_LENGTH)
        if not candidate:
            return None
        for item in self.list_accounts(user_id=user_id, limit=1000, offset=0):
            stored = self.get_account_secret(item["id"], user_id=user_id)
            if stored == candidate:
                return item
        return None

    def get_account_secret(self, account_id: str, *, kind: str = "access", user_id: str | None = None) -> str | None:
        if kind not in {"access", "refresh"}:
            raise ValueError("kind must be 'access' or 'refresh'")
        with self.session() as session:
            item = session.get(Account, _text(account_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            value = item.access_token_encrypted if kind == "access" else item.refresh_token_encrypted
            return self.cipher.decrypt(value)

    def get_account(self, account_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Account, _text(account_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            return self._account_public(item)

    def list_accounts(self, *, user_id: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        with self.session() as session:
            statement = select(Account).order_by(Account.updated_at.desc()).offset(offset).limit(limit)
            if user_id:
                statement = statement.where(Account.user_id == self._user_id(user_id))
            return [self._account_public(item) for item in session.scalars(statement)]

    def upsert_work(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("work_id")), "work")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        with self.session() as session:
            item = session.get(Work, resolved_id)
            self._check_owner(item, resolved_user, "work")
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
                item.metadata_json = self._json(data.get("metadata"), {})
            # Force server-side timestamps/defaults to be visible in the
            # response before the surrounding transaction commits.
            session.flush()
            return self.work_dict(item)

    @staticmethod
    def work_dict(item: Work) -> dict[str, Any]:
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

    def list_works(self, *, user_id: str | None = None, favorite: bool | None = None, query: str = "", limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        with self.session() as session:
            statement = select(Work).order_by(Work.created_at.desc())
            if user_id:
                statement = statement.where(Work.user_id == self._user_id(user_id))
            if favorite is not None:
                statement = statement.where(Work.favorite.is_(bool(favorite)))
            if query:
                needle = f"%{_text(query, 200)}%"
                statement = statement.where((Work.title.ilike(needle)) | (Work.prompt.ilike(needle)) | (Work.model.ilike(needle)))
            statement = statement.offset(offset).limit(limit)
            return [self.work_dict(item) for item in session.scalars(statement)]

    def count_works(self, *, user_id: str | None = None, favorite: bool | None = None, query: str = "") -> int:
        with self.session() as session:
            statement = select(func.count(Work.id))
            if user_id:
                statement = statement.where(Work.user_id == self._user_id(user_id))
            if favorite is not None:
                statement = statement.where(Work.favorite.is_(bool(favorite)))
            if query:
                needle = f"%{_text(query, 200)}%"
                statement = statement.where((Work.title.ilike(needle)) | (Work.prompt.ilike(needle)) | (Work.model.ilike(needle)))
            return int(session.scalar(statement) or 0)

    def get_work(self, work_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Work, _text(work_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            return self.work_dict(item)

    def delete_work(self, work_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Work, _text(work_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            result = self.work_dict(item)
            session.delete(item)
            return result

    def upsert_asset(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("asset_id", data.get("assetId"))), "asset")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        with self.session() as session:
            item = session.get(Asset, resolved_id)
            self._check_owner(item, resolved_user, "asset")
            if item is None:
                item = Asset(id=resolved_id)
                session.add(item)
            if owner_supplied:
                item.user_id = resolved_user
            item.work_id = _optional_text(data.get("work_id", data.get("workId")), MAX_ID_LENGTH)
            assert_reference_owner(session, Work, item.work_id, resolved_user, resource="work")
            item.kind = _text(data.get("kind", data.get("type")), 80, "image")
            item.mime_type = _optional_text(data.get("mime_type", data.get("mimeType")), 120)
            item.title = _optional_text(data.get("title"), 240)
            item.label = _optional_text(data.get("label"), 240)
            item.prompt = _optional_text(data.get("prompt"), MAX_TEXT_LENGTH)
            item.source = _optional_text(data.get("source"), 80)
            source = data.get("src", data.get("url", data.get("image_url", data.get("imageUrl"))))
            item.src_url = _optional_text(source, 2048) if isinstance(source, str) and not source.lower().startswith("data:") else None
            supplied_storage_key = _optional_text(data.get("storage_key", data.get("storageKey")), 1024)
            # Object keys are server-generated as ``<user>/<asset>.<ext>``.
            # Ignore client-supplied paths that could point at another tenant
            # or an arbitrary local file.
            expected_prefix = f"{resolved_user}/{resolved_id}" if resolved_user else ""
            if supplied_storage_key and expected_prefix and supplied_storage_key.startswith(expected_prefix) and "/" not in supplied_storage_key[len(expected_prefix):]:
                item.storage_key = supplied_storage_key
            item.storage_backend = _text(data.get("storage_backend", data.get("storageBackend")), 40, "object") if "storage_backend" in data or "storageBackend" in data else (item.storage_backend or "object")
            item.content_sha256 = _optional_text(data.get("content_sha256", data.get("sha256")), 64)
            item.width = _non_negative_int(data.get("width")) if data.get("width") is not None else None
            item.height = _non_negative_int(data.get("height")) if data.get("height") is not None else None
            item.byte_size = _non_negative_int(data.get("bytes", data.get("byte_size"))) if data.get("bytes", data.get("byte_size")) is not None else None
            item.size = _non_negative_int(data.get("size")) if isinstance(data.get("size"), (int, float)) else None
            item.metadata_json = self._json(data.get("metadata"), {})
            session.flush()
            return self.asset_dict(item)

    @staticmethod
    def asset_dict(item: Asset, *, include_storage_key: bool = False) -> dict[str, Any]:
        result = {
            "id": item.id,
            "user_id": item.user_id,
            "work_id": item.work_id,
            "kind": item.kind,
            "mime_type": item.mime_type,
            "title": item.title,
            "label": item.label,
            "prompt": item.prompt,
            "source": item.source,
            "src": item.src_url,
            "storage_backend": item.storage_backend,
            "sha256": item.content_sha256,
            "width": item.width,
            "height": item.height,
            "bytes": item.byte_size,
            "size": item.size,
            "metadata": item.metadata_json or {},
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }
        if include_storage_key:
            result["storage_key"] = item.storage_key
        return result

    def get_asset(self, asset_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Asset, _text(asset_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            return self.asset_dict(item)

    def get_asset_storage_key(self, asset_id: str, *, user_id: str | None = None) -> str | None:
        """Read an object key for backend streaming/deletion only.

        Storage keys are intentionally not part of public asset serializers;
        callers should use this narrow method only after ownership checks.
        """
        with self.session() as session:
            item = session.get(Asset, _text(asset_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            return item.storage_key

    def asset_references(self, asset_id: str, *, user_id: str | None = None) -> dict[str, list[str]]:
        """Return owned records that still reference an asset."""
        resolved_id = _text(asset_id, MAX_ID_LENGTH)
        resolved_user = self._user_id(user_id) if user_id is not None else None
        with self.session() as session:
            work_statement = select(Work.id).where(Work.asset_id == resolved_id)
            history_statement = select(GenerationHistory.id).where(GenerationHistory.source_asset_id == resolved_id)
            job_statement = select(ThreeDJob.id).where(ThreeDJob.source_asset_id == resolved_id)
            if resolved_user is not None:
                work_statement = work_statement.where(Work.user_id == resolved_user)
                history_statement = history_statement.where(GenerationHistory.user_id == resolved_user)
                job_statement = job_statement.where(ThreeDJob.user_id == resolved_user)
            return {
                "works": [str(value) for value in session.scalars(work_statement)],
                "history": [str(value) for value in session.scalars(history_statement)],
                "three_d_jobs": [str(value) for value in session.scalars(job_statement)],
            }

    def delete_asset(self, asset_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        """Delete an unreferenced asset row after an ownership check.

        Reference checks and the row deletion happen in one transaction. The
        HTTP layer performs the object delete first and calls this method only
        after confirming no references, so a failed object-store operation
        leaves metadata available for retry.
        """
        resolved_id = _text(asset_id, MAX_ID_LENGTH)
        resolved_user = self._user_id(user_id) if user_id is not None else None
        with self.session() as session:
            item = session.get(Asset, resolved_id)
            if item is None or (resolved_user is not None and item.user_id != resolved_user):
                return None
            references = {
                "works": list(session.scalars(select(Work.id).where(Work.asset_id == resolved_id, *( [Work.user_id == resolved_user] if resolved_user else [] )))),
                "history": list(session.scalars(select(GenerationHistory.id).where(GenerationHistory.source_asset_id == resolved_id, *( [GenerationHistory.user_id == resolved_user] if resolved_user else [] )))),
                "three_d_jobs": list(session.scalars(select(ThreeDJob.id).where(ThreeDJob.source_asset_id == resolved_id, *( [ThreeDJob.user_id == resolved_user] if resolved_user else [] )))),
            }
            if any(references.values()):
                return {"deleted": False, "asset": self.asset_dict(item), "references": {key: [str(value) for value in values] for key, values in references.items()}}
            result = self.asset_dict(item)
            session.delete(item)
            return {"deleted": True, "asset": result, "references": {"works": [], "history": [], "three_d_jobs": []}}

    def list_storage_keys(self, *, user_id: str | None = None) -> set[str]:
        """Return live object keys for conservative orphan detection."""
        with self.session() as session:
            statement = select(Asset.storage_key).where(Asset.storage_key.is_not(None))
            if user_id is not None:
                statement = statement.where(Asset.user_id == self._user_id(user_id))
            return {str(value) for value in session.scalars(statement) if value}

    def list_assets(self, *, user_id: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        with self.session() as session:
            statement = select(Asset).order_by(Asset.updated_at.desc()).offset(offset).limit(limit)
            if user_id:
                statement = statement.where(Asset.user_id == self._user_id(user_id))
            return [self.asset_dict(item) for item in session.scalars(statement)]

    def count_assets(self, *, user_id: str | None = None) -> int:
        with self.session() as session:
            statement = select(func.count(Asset.id))
            if user_id:
                statement = statement.where(Asset.user_id == self._user_id(user_id))
            return int(session.scalar(statement) or 0)

    def asset_usage(self, user_id: str, *, exclude_asset_id: str | None = None) -> tuple[int, int]:
        with self.session() as session:
            statement = select(func.count(Asset.id), func.coalesce(func.sum(Asset.byte_size), 0)).where(
                Asset.user_id == self._user_id(user_id)
            )
            if exclude_asset_id:
                statement = statement.where(Asset.id != _text(exclude_asset_id, MAX_ID_LENGTH))
            count, byte_size = session.execute(statement).one()
            return int(count or 0), int(byte_size or 0)

    def upsert_generation_history(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("history_id", data.get("historyId"))), "history")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        owner_supplied = user_id is not None or "user_id" in data
        with self.session() as session:
            item = session.get(GenerationHistory, resolved_id)
            self._check_owner(item, resolved_user, "generation history")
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
            item.error_json = self._json(data.get("error"))
            item.result_json = self._json(data.get("result"))
            item.metadata_json = self._json(data.get("metadata"), {})
            session.flush()
            return self.history_dict(item)

    @staticmethod
    def history_dict(item: GenerationHistory) -> dict[str, Any]:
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

    def list_generation_history(self, *, user_id: str | None = None, status: str | None = None, history_type: str | None = None, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(1000, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        with self.session() as session:
            statement = select(GenerationHistory).order_by(GenerationHistory.created_at.desc()).offset(offset).limit(limit)
            if user_id:
                statement = statement.where(GenerationHistory.user_id == self._user_id(user_id))
            if status:
                statement = statement.where(GenerationHistory.status == _text(status, 40))
            if history_type:
                statement = statement.where(GenerationHistory.type == _text(history_type, 80))
            return [self.history_dict(item) for item in session.scalars(statement)]

    def count_generation_history(self, *, user_id: str | None = None, status: str | None = None, history_type: str | None = None) -> int:
        with self.session() as session:
            statement = select(func.count(GenerationHistory.id))
            if user_id:
                statement = statement.where(GenerationHistory.user_id == self._user_id(user_id))
            if status:
                statement = statement.where(GenerationHistory.status == _text(status, 40))
            if history_type:
                statement = statement.where(GenerationHistory.type == _text(history_type, 80))
            return int(session.scalar(statement) or 0)

    def delete_generation_history(self, history_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(GenerationHistory, _text(history_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            result = self.history_dict(item)
            session.delete(item)
            return result

    @staticmethod
    def usage_event_dict(item: UsageEvent) -> dict[str, Any]:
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
        """Append one usage event in a single transaction.

        ``units`` represents requests attempted (normally one), while
        ``outputs`` and ``bytes`` represent successful generated assets.  The
        method deliberately accepts only redacted metadata and never receives
        account credentials or image payloads.
        """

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
        with self.session() as session:
            item = UsageEvent(
                id=f"usage_{uuid4().hex}",
                user_id=resolved_user,
                operation=_text(operation, 80, "image"),
                status=normalized_status,
                units=_non_negative_int(units, 1),
                outputs=_non_negative_int(outputs),
                bytes=_non_negative_int(bytes),
                error_code=_optional_text(error_code, 160),
                metadata_json=self._json(metadata, {}),
            )
            session.add(item)
            session.flush()
            return self.usage_event_dict(item)

    def get_usage(self, user_id: str) -> dict[str, Any]:
        """Return aggregate usage for one user without exposing event secrets."""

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
        with self.session() as session:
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

    def upsert_three_d_job(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("job_id", data.get("jobId"))), "job")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        with self.session() as session:
            item = session.get(ThreeDJob, resolved_id)
            self._check_owner(item, resolved_user, "3D job")
            if item is None:
                item = ThreeDJob(id=resolved_id)
                session.add(item)
            self._apply_three_d_job_payload(session, item, data, resolved_user)
            session.flush()
            return self.job_dict(item)

    def upsert_three_d_job_if_active(self, payload: Mapping[str, Any], *, user_id: str | None = None) -> dict[str, Any] | None:
        """Apply a provider transition only while the row is non-terminal.

        Provider polling and user cancellation run in independent workers. A
        row lock makes the read/check/write one transaction on PostgreSQL;
        when cancellation wins the lock, a late provider result is returned
        as the already-terminal row and is never written over it. SQLite
        ignores ``FOR UPDATE`` but retains the same transaction boundary for
        local development.
        """

        data = dict(payload or {})
        resolved_id = _record_id(data.get("id", data.get("job_id", data.get("jobId"))), "job")
        resolved_user = self._user_id(user_id or data.get("user_id"))
        terminal = {"succeeded", "failed", "cancelled"}
        with self.session() as session:
            item = session.scalar(
                select(ThreeDJob)
                .where(ThreeDJob.id == resolved_id)
                .with_for_update()
            )
            if item is None:
                return None
            self._check_owner(item, resolved_user, "3D job")
            if item.status in terminal:
                return self.job_dict(item)
            self._apply_three_d_job_payload(session, item, data, resolved_user)
            session.flush()
            return self.job_dict(item)

    def _apply_three_d_job_payload(self, session: Session, item: ThreeDJob, data: Mapping[str, Any], resolved_user: str | None) -> None:
        """Apply a bounded partial update to an already-owned 3D row."""

        if resolved_user is not None or "user_id" in data:
            item.user_id = resolved_user
        if "source_asset_id" in data or "sourceAssetId" in data:
            item.source_asset_id = _optional_text(data.get("source_asset_id", data.get("sourceAssetId")), MAX_ID_LENGTH)
            assert_reference_owner(session, Asset, item.source_asset_id, resolved_user, resource="asset")
        if "prompt" in data:
            item.prompt = _text(data.get("prompt"), MAX_TEXT_LENGTH)
        if "provider" in data:
            item.provider = _text(data.get("provider"), 120, "auto")
        if "provider_job_id" in data or "providerJobId" in data:
            item.provider_job_id = _optional_text(data.get("provider_job_id", data.get("providerJobId")), MAX_ID_LENGTH)
        previous_status = item.status
        if "status" in data:
            item.status = _text(data.get("status"), 40, "queued")
        if "progress" in data:
            item.progress = min(100, _non_negative_int(data.get("progress")))
        if "options" in data:
            item.options_json = self._json(data.get("options"), {})
        if "result" in data:
            item.result_json = self._json(data.get("result"))
        if "error" in data:
            item.error = _optional_text(data.get("error"), MAX_TEXT_LENGTH)
        if "idempotency_key" in data or "idempotencyKey" in data:
            item.idempotency_key = _optional_text(data.get("idempotency_key", data.get("idempotencyKey")), 240)
        if item.status in {"succeeded", "failed", "cancelled"}:
            if previous_status not in {"succeeded", "failed", "cancelled"} or item.completed_at is None:
                item.completed_at = utc_now()
        else:
            item.completed_at = None

    @staticmethod
    def job_dict(item: ThreeDJob) -> dict[str, Any]:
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

    def get_three_d_job(self, job_id: str, *, user_id: str | None = None) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(ThreeDJob, _text(job_id, MAX_ID_LENGTH))
            if item is None or (user_id is not None and item.user_id != self._user_id(user_id)):
                return None
            return self.job_dict(item)

    def list_three_d_jobs(self, *, statuses: set[str] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        limit = max(1, min(5000, _non_negative_int(limit, 1000)))
        with self.session() as session:
            statement = select(ThreeDJob).order_by(ThreeDJob.updated_at.desc()).limit(limit)
            if statuses:
                statement = statement.where(ThreeDJob.status.in_(sorted(statuses)))
            return [self.job_dict(item) for item in session.scalars(statement)]

    def get_three_d_job_by_idempotency(self, key: str, *, user_id: str) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.scalar(
                select(ThreeDJob).where(
                    ThreeDJob.user_id == self._user_id(user_id),
                    ThreeDJob.idempotency_key == _text(key, 240),
                )
            )
            return self.job_dict(item) if item is not None else None

    @staticmethod
    def sub2api_server_dict(item: Sub2APIServer) -> dict[str, Any]:
        """Return server metadata without decrypting or exposing credentials."""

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
    def sub2api_import_job_dict(item: Sub2APIImportJob) -> dict[str, Any]:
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

    def upsert_sub2api_server(self, payload: Mapping[str, Any], *, user_id: str) -> dict[str, Any]:
        """Create or update one tenant-owned Sub2API connection.

        Credentials are encrypted in the same transaction as metadata.  A
        missing encryption key is a hard error whenever a secret is supplied;
        callers must never fall back to process-local dictionaries.
        """

        data = dict(payload or {})
        resolved_user = self._user_id(user_id)
        if not resolved_user:
            raise ValueError("user_id is required for a Sub2API server")
        resolved_id = _record_id(data.get("id", data.get("server_id")), "sub2api")
        api_key = data.get("api_key", data.get("apiKey"))
        password = data.get("password")
        if (api_key not in (None, "") or password not in (None, "")) and not self.cipher.configured:
            raise RuntimeError("IMAGE2_DB_ENCRYPTION_KEY is required to store Sub2API credentials")
        with self.session() as session:
            item = session.get(Sub2APIServer, resolved_id)
            self._check_owner(item, resolved_user, "Sub2API server")
            if item is None:
                item = Sub2APIServer(
                    id=resolved_id,
                    user_id=resolved_user,
                    name=_text(data.get("name"), 240, "Sub2API"),
                    base_url=_text(data.get("base_url", data.get("url")), 2048),
                    email=_optional_text(data.get("email"), 320),
                    group_id=_optional_text(data.get("group_id", data.get("groupId")), 160),
                    has_api_key=False,
                    metadata_json={},
                )
                session.add(item)
            if item.user_id != resolved_user:
                raise PermissionError("Sub2API server belongs to another user")
            if "name" in data:
                item.name = _text(data.get("name"), 240, "Sub2API")
            if "base_url" in data or "url" in data:
                item.base_url = _text(data.get("base_url", data.get("url")), 2048)
            if "email" in data:
                item.email = _optional_text(data.get("email"), 320)
            if "group_id" in data or "groupId" in data:
                item.group_id = _optional_text(data.get("group_id", data.get("groupId")), 160)
            if api_key is not None:
                # An empty credential explicitly clears the previous mode;
                # encrypting ``""`` would otherwise leave a false-looking
                # API-key connection that can never authenticate.
                item.api_key_encrypted = self.cipher.encrypt(api_key) if str(api_key).strip() else None
                item.has_api_key = bool(item.api_key_encrypted)
                if item.has_api_key:
                    item.password_encrypted = None
                    item.email = None
            if password is not None:
                item.password_encrypted = self.cipher.encrypt(password) if str(password) else None
                if item.password_encrypted:
                    item.api_key_encrypted = None
                    item.has_api_key = False
            if "metadata" in data:
                item.metadata_json = self._json(data.get("metadata"), {})
            session.flush()
            return self.sub2api_server_dict(item)

    def get_sub2api_server(self, server_id: str, *, user_id: str) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Sub2APIServer, _text(server_id, MAX_ID_LENGTH))
            if item is None or item.user_id != self._user_id(user_id):
                return None
            return self.sub2api_server_dict(item)

    def list_sub2api_servers(self, *, user_id: str, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        limit = max(1, min(500, _non_negative_int(limit, 100)))
        offset = max(0, _non_negative_int(offset))
        with self.session() as session:
            statement = (
                select(Sub2APIServer)
                .where(Sub2APIServer.user_id == self._user_id(user_id))
                .order_by(Sub2APIServer.updated_at.desc())
                .offset(offset)
                .limit(limit)
            )
            return [self.sub2api_server_dict(item) for item in session.scalars(statement)]

    def get_sub2api_server_secret(self, server_id: str, *, user_id: str, kind: str = "api_key") -> str | None:
        with self.session() as session:
            item = session.get(Sub2APIServer, _text(server_id, MAX_ID_LENGTH))
            if item is None or item.user_id != self._user_id(user_id):
                return None
            encrypted = item.password_encrypted if str(kind).lower() in {"password", "pass"} else item.api_key_encrypted
            return self.cipher.decrypt(encrypted) if encrypted else None

    def delete_sub2api_server(self, server_id: str, *, user_id: str) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Sub2APIServer, _text(server_id, MAX_ID_LENGTH))
            if item is None or item.user_id != self._user_id(user_id):
                return None
            result = self.sub2api_server_dict(item)
            session.delete(item)
            return result

    def upsert_sub2api_import_job(self, payload: Mapping[str, Any], *, user_id: str) -> dict[str, Any]:
        data = dict(payload or {})
        resolved_user = self._user_id(user_id)
        if not resolved_user:
            raise ValueError("user_id is required for a Sub2API import job")
        resolved_id = _record_id(data.get("id", data.get("job_id", data.get("jobId"))), "sub2api_import")
        server_id = _text(data.get("server_id", data.get("serverId")), MAX_ID_LENGTH)
        if not server_id:
            raise ValueError("server_id is required for a Sub2API import job")
        with self.session() as session:
            server = session.get(Sub2APIServer, server_id)
            if server is None or server.user_id != resolved_user:
                raise PermissionError("Sub2API server belongs to another user")
            item = session.get(Sub2APIImportJob, resolved_id)
            if item is None:
                item = Sub2APIImportJob(id=resolved_id, user_id=resolved_user, server_id=server_id)
                session.add(item)
            elif item.user_id != resolved_user or item.server_id != server_id:
                raise PermissionError("Sub2API import job belongs to another user")
            if "status" in data:
                item.status = _text(data.get("status"), 40, "pending")
            if "account_ids" in data or "accountIds" in data:
                values = data.get("account_ids", data.get("accountIds"))
                item.account_ids_json = [str(value)[:160] for value in values] if isinstance(values, list) else []
            if "result" in data:
                item.result_json = self._json(data.get("result"))
            if "error" in data:
                item.error = _optional_text(data.get("error"), 240)
            if "idempotency_key" in data or "idempotencyKey" in data:
                item.idempotency_key = _optional_text(data.get("idempotency_key", data.get("idempotencyKey")), 240)
            if item.status in {"completed", "failed", "cancelled"}:
                if item.completed_at is None:
                    item.completed_at = utc_now()
            else:
                item.completed_at = None
            session.flush()
            return self.sub2api_import_job_dict(item)

    def get_sub2api_import_job(self, job_id: str, *, user_id: str) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.get(Sub2APIImportJob, _text(job_id, MAX_ID_LENGTH))
            if item is None or item.user_id != self._user_id(user_id):
                return None
            return self.sub2api_import_job_dict(item)

    def get_sub2api_import_job_by_idempotency(self, key: str, *, user_id: str) -> dict[str, Any] | None:
        normalized = _optional_text(key, 240)
        if not normalized:
            return None
        with self.session() as session:
            item = session.scalar(
                select(Sub2APIImportJob).where(
                    Sub2APIImportJob.user_id == self._user_id(user_id),
                    Sub2APIImportJob.idempotency_key == normalized,
                )
            )
            return self.sub2api_import_job_dict(item) if item is not None else None

    def get_active_sub2api_import_job(self, server_id: str, *, user_id: str) -> dict[str, Any] | None:
        with self.session() as session:
            item = session.scalar(
                select(Sub2APIImportJob)
                .where(
                    Sub2APIImportJob.server_id == _text(server_id, MAX_ID_LENGTH),
                    Sub2APIImportJob.user_id == self._user_id(user_id),
                    Sub2APIImportJob.status.in_(["pending", "running"]),
                )
                .order_by(Sub2APIImportJob.updated_at.desc())
                .limit(1)
            )
            return self.sub2api_import_job_dict(item) if item is not None else None

    def get_latest_sub2api_import_job(self, server_id: str, *, user_id: str) -> dict[str, Any] | None:
        """Return the newest import row, including terminal jobs, for polling."""

        with self.session() as session:
            item = session.scalar(
                select(Sub2APIImportJob)
                .where(
                    Sub2APIImportJob.server_id == _text(server_id, MAX_ID_LENGTH),
                    Sub2APIImportJob.user_id == self._user_id(user_id),
                )
                .order_by(Sub2APIImportJob.updated_at.desc())
                .limit(1)
            )
            return self.sub2api_import_job_dict(item) if item is not None else None

    def list_sub2api_import_jobs(self, *, statuses: set[str] | None = None, limit: int = 1000) -> list[dict[str, Any]]:
        """List import jobs for startup recovery and operator diagnostics."""

        limit = max(1, min(10_000, _non_negative_int(limit, 1000)))
        with self.session() as session:
            statement = select(Sub2APIImportJob).order_by(Sub2APIImportJob.updated_at.desc()).limit(limit)
            if statuses:
                statement = statement.where(Sub2APIImportJob.status.in_(sorted(statuses)))
            return [self.sub2api_import_job_dict(item) for item in session.scalars(statement)]

    def import_legacy_state(
        self,
        source: Mapping[str, Any] | str | os.PathLike[str],
        *,
        user_id: str | None = None,
        dry_run: bool = False,
    ) -> ImportReport:
        """Import legacy ``state.json`` collections without exposing secrets.

        Account access/refresh tokens are read only long enough to encrypt them
        into dedicated columns.  The report contains counts and generic warning
        categories only; it never includes token values or full account emails.
        Existing IDs are upserted, making a repeated migration safe.
        """

        if isinstance(source, Mapping):
            raw = dict(source)
        else:
            path = Path(source)
            raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("legacy state must be a JSON object")
        report = ImportReport()
        # Do not partially migrate metadata while silently dropping account
        # credentials.  A real migration must either encrypt every supplied
        # secret or fail before writing anything.
        accounts_for_check = raw.get("accounts") if isinstance(raw.get("accounts"), list) else []
        servers_for_check = raw.get("servers") if isinstance(raw.get("servers"), list) else []
        has_legacy_secret = any(
            isinstance(item, Mapping)
            and any(item.get(key) not in (None, "") for key in ("access_token", "accessToken", "refresh_token", "refreshToken"))
            for item in accounts_for_check
        )
        has_legacy_secret = has_legacy_secret or any(
            isinstance(item, Mapping)
            and any(item.get(key) not in (None, "") for key in ("api_key", "apiKey", "password"))
            for item in servers_for_check
        )
        if has_legacy_secret and not dry_run and not self.cipher.configured:
            raise RuntimeError("IMAGE2_DB_ENCRYPTION_KEY is required to migrate account credentials")
        target_user = user_id or "legacy_admin"
        if not dry_run and not self.get_user(target_user):
            self.upsert_user({"id": target_user, "name": "Legacy import", "role": "admin"})
            report.users = 1

        accounts = raw.get("accounts") if isinstance(raw.get("accounts"), list) else []
        for item in accounts:
            if not isinstance(item, Mapping):
                report.skipped += 1
                continue
            if dry_run:
                report.accounts += 1
                continue
            self.upsert_account(item, user_id=target_user)
            report.accounts += 1

        servers_value = raw.get("servers")
        servers: list[Any] = list(servers_value.values()) if isinstance(servers_value, Mapping) else servers_value if isinstance(servers_value, list) else []
        for item in servers:
            if not isinstance(item, Mapping):
                report.skipped += 1
                continue
            nested_job = item.get("import_job")
            if dry_run:
                report.sub2api_servers += 1
                if isinstance(nested_job, Mapping):
                    report.sub2api_import_jobs += 1
                continue
            server = self.upsert_sub2api_server(item, user_id=target_user)
            report.sub2api_servers += 1
            if isinstance(nested_job, Mapping):
                import_payload = dict(nested_job)
                import_payload["server_id"] = server["id"]
                self.upsert_sub2api_import_job(import_payload, user_id=target_user)
                report.sub2api_import_jobs += 1

        # Work and asset rows reference each other (both relationships are
        # nullable).  Import the work rows first with their asset reference
        # temporarily cleared, then import assets with their work reference,
        # and finally restore the work -> asset edge.  This keeps the import
        # valid on PostgreSQL as well as SQLite, where foreign keys are
        # enforced immediately rather than deferred until commit.
        works = raw.get("works") if isinstance(raw.get("works"), list) else []
        work_asset_refs: list[tuple[str, str | None, bool]] = []
        for item in works:
            if not isinstance(item, Mapping):
                report.skipped += 1
                continue
            has_asset_key = "asset_id" in item or "assetId" in item
            asset_ref = _optional_text(item.get("asset_id", item.get("assetId")), MAX_ID_LENGTH)
            if dry_run:
                report.works += 1
                continue
            work_payload = dict(item)
            # Preserve the original mapping for the second pass while
            # preventing a missing asset from violating the FK on insert.
            work_payload.pop("asset_id", None)
            work_payload.pop("assetId", None)
            imported_work = self.upsert_work(work_payload, user_id=target_user)
            work_asset_refs.append((str(imported_work["id"]), asset_ref, has_asset_key))
            report.works += 1

        assets_value = raw.get("assets")
        assets: list[Any] = list(assets_value.values()) if isinstance(assets_value, Mapping) else assets_value if isinstance(assets_value, list) else []
        for item in assets:
            if not isinstance(item, Mapping):
                report.skipped += 1
                continue
            if dry_run:
                report.assets += 1
                continue
            self.upsert_asset(item, user_id=target_user)
            report.assets += 1

        if not dry_run:
            for work_id, asset_ref, has_asset_key in work_asset_refs:
                if not has_asset_key:
                    continue
                # ``upsert_work`` applies the normal tenant and ID rules and
                # now sees the complete asset collection.  A dangling
                # reference still raises explicitly instead of being silently
                # rewritten to a different tenant's row.
                self.upsert_work({"id": work_id, "asset_id": asset_ref}, user_id=target_user)

        history = raw.get("generation_history") if isinstance(raw.get("generation_history"), list) else []
        for item in history:
            if not isinstance(item, Mapping):
                report.skipped += 1
                continue
            if dry_run:
                report.generation_history += 1
                continue
            self.upsert_generation_history(item, user_id=target_user)
            report.generation_history += 1

        jobs_value = raw.get("three_d_jobs")
        jobs: list[Any] = list(jobs_value.values()) if isinstance(jobs_value, Mapping) else jobs_value if isinstance(jobs_value, list) else []
        for item in jobs:
            if not isinstance(item, Mapping):
                report.skipped += 1
                continue
            if dry_run:
                report.three_d_jobs += 1
                continue
            self.upsert_three_d_job(item, user_id=target_user)
            report.three_d_jobs += 1
        return report


# A concise alias makes future ``from backend.storage import Storage`` imports
# read naturally while retaining the explicit ``Database`` name for callers.
Storage = Database


__all__ = [
    "Account",
    "AuthSession",
    "Asset",
    "Base",
    "Database",
    "GenerationHistory",
    "ImportReport",
    "SchemaMigration",
    "SecretCipher",
    "SCHEMA_VERSION",
    "Storage",
    "Sub2APIImportJob",
    "Sub2APIServer",
    "ThreeDJob",
    "UsageEvent",
    "User",
    "Work",
    "resolve_database_url",
    "sanitize_json",
]
