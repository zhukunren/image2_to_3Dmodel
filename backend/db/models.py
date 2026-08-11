"""Canonical SQLAlchemy model declarations for IMAGE2 Studio.

The original persistence facade declared these models in ``backend.storage``.
Keeping the declarations in this module gives migrations and repositories a
stable dependency that does not require importing the service facade.  The
facade still re-exports every class for backwards compatibility.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


MAX_ID_LENGTH = 160
# Compatibility migration marker retained for the legacy ``schema_migrations``
# table. Alembic's revision id remains the authoritative production marker.
SCHEMA_VERSION = 2


def utc_now() -> datetime:
    """Return a timezone-aware UTC timestamp suitable for all tables."""

    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    """Shared metadata registry used by Alembic and local development."""


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False)


class User(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    email: Mapped[str | None] = mapped_column(String(320), unique=True, index=True)
    name: Mapped[str | None] = mapped_column(String(240))
    role: Mapped[str] = mapped_column(String(40), default="user", nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(512))
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    accounts: Mapped[list["Account"]] = relationship(back_populates="user", cascade="all, delete-orphan")
    works: Mapped[list["Work"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class AuthSession(Base):
    """Opaque bearer sessions stored as hashes, never reusable tokens."""

    __tablename__ = "auth_sessions"
    __table_args__ = (Index("ix_auth_sessions_user_expires", "user_id", "expires_at"),)

    token_hash: Mapped[str] = mapped_column(String(128), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class Account(TimestampMixin, Base):
    __tablename__ = "accounts"
    __table_args__ = (Index("ix_accounts_user_status", "user_id", "status"),)

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    email: Mapped[str | None] = mapped_column(String(320), index=True)
    account_type: Mapped[str] = mapped_column(String(40), default="Free", nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="正常", nullable=False)
    quota: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    image_quota_unknown: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    restore_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    success_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    fail_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    access_token_encrypted: Mapped[str | None] = mapped_column(Text)
    refresh_token_encrypted: Mapped[str | None] = mapped_column(Text)
    secret_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    user: Mapped[User | None] = relationship(back_populates="accounts")


class Work(TimestampMixin, Base):
    __tablename__ = "works"
    __table_args__ = (Index("ix_works_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    asset_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    title: Mapped[str] = mapped_column(String(240), default="未命名作品", nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    model: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    size: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    style: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    source: Mapped[str] = mapped_column(String(80), default="remote", nullable=False)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    src_url: Mapped[str | None] = mapped_column(Text)
    image_sha256: Mapped[str | None] = mapped_column(String(64))
    image_mime_type: Mapped[str | None] = mapped_column(String(120))
    image_bytes: Mapped[int | None] = mapped_column(Integer)
    tags_json: Mapped[list[str] | None] = mapped_column(JSON)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    user: Mapped[User | None] = relationship(back_populates="works")


class Asset(TimestampMixin, Base):
    __tablename__ = "assets"
    __table_args__ = (
        Index("ix_assets_user_updated", "user_id", "updated_at"),
        Index("ix_assets_sha256", "content_sha256"),
    )

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    work_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("works.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(80), default="image", nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(120))
    title: Mapped[str | None] = mapped_column(String(240))
    label: Mapped[str | None] = mapped_column(String(240))
    prompt: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str | None] = mapped_column(String(80))
    src_url: Mapped[str | None] = mapped_column(Text)
    storage_key: Mapped[str | None] = mapped_column(String(1024))
    storage_backend: Mapped[str] = mapped_column(String(40), default="object", nullable=False)
    content_sha256: Mapped[str | None] = mapped_column(String(64))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    byte_size: Mapped[int | None] = mapped_column(Integer)
    size: Mapped[int | None] = mapped_column(Integer)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class GenerationHistory(TimestampMixin, Base):
    __tablename__ = "generation_history"
    __table_args__ = (Index("ix_generation_history_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    work_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("works.id", ondelete="SET NULL"), index=True)
    source_asset_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    type: Mapped[str] = mapped_column(String(80), default="image", nullable=False)
    operation: Mapped[str] = mapped_column(String(80), default="image", nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="completed", nullable=False)
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    model: Mapped[str] = mapped_column(String(160), default="", nullable=False)
    size: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_json: Mapped[Any | None] = mapped_column(JSON)
    result_json: Mapped[Any | None] = mapped_column(JSON)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class UsageEvent(Base):
    """Durable, non-sensitive usage ledger entry."""

    __tablename__ = "usage_events"
    __table_args__ = (Index("ix_usage_events_user_created", "user_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    operation: Mapped[str] = mapped_column(String(80), default="image", nullable=False)
    status: Mapped[str] = mapped_column(String(40), default="succeeded", nullable=False)
    units: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    outputs: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(160))
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)


class ThreeDJob(TimestampMixin, Base):
    __tablename__ = "three_d_jobs"
    __table_args__ = (
        Index("ix_three_d_jobs_user_created", "user_id", "created_at"),
        Index("ix_three_d_jobs_provider_job", "provider", "provider_job_id"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_three_d_jobs_user_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source_asset_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("assets.id", ondelete="SET NULL"), index=True)
    prompt: Mapped[str] = mapped_column(Text, default="", nullable=False)
    provider: Mapped[str] = mapped_column(String(120), default="auto", nullable=False)
    provider_job_id: Mapped[str | None] = mapped_column(String(MAX_ID_LENGTH), index=True)
    status: Mapped[str] = mapped_column(String(40), default="queued", nullable=False)
    progress: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    options_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(Text)
    idempotency_key: Mapped[str | None] = mapped_column(String(240))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Sub2APIServer(TimestampMixin, Base):
    """Tenant-owned Sub2API connection metadata and encrypted credentials."""

    __tablename__ = "sub2api_servers"
    __table_args__ = (
        Index("ix_sub2api_servers_user_updated", "user_id", "updated_at"),
        UniqueConstraint("user_id", "base_url", "name", name="uq_sub2api_servers_user_url_name"),
    )

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(240), default="Sub2API", nullable=False)
    base_url: Mapped[str] = mapped_column(String(2048), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    group_id: Mapped[str | None] = mapped_column(String(160))
    has_api_key: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    api_key_encrypted: Mapped[str | None] = mapped_column(Text)
    password_encrypted: Mapped[str | None] = mapped_column(Text)
    secret_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class Sub2APIImportJob(TimestampMixin, Base):
    """Durable asynchronous import state for a Sub2API connection."""

    __tablename__ = "sub2api_import_jobs"
    __table_args__ = (
        Index("ix_sub2api_import_jobs_server_updated", "server_id", "updated_at"),
        Index("ix_sub2api_import_jobs_user_status", "user_id", "status"),
        UniqueConstraint("user_id", "idempotency_key", name="uq_sub2api_import_jobs_user_idempotency"),
    )

    id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    server_id: Mapped[str] = mapped_column(String(MAX_ID_LENGTH), ForeignKey("sub2api_servers.id", ondelete="CASCADE"), index=True)
    status: Mapped[str] = mapped_column(String(40), default="pending", nullable=False)
    account_ids_json: Mapped[list[str] | None] = mapped_column(JSON)
    result_json: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    error: Mapped[str | None] = mapped_column(String(240))
    idempotency_key: Mapped[str | None] = mapped_column(String(240))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class SchemaMigration(Base):
    __tablename__ = "schema_migrations"

    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    applied_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)


MODEL_BY_NAME = {
    "users": User,
    "auth_sessions": AuthSession,
    "accounts": Account,
    "works": Work,
    "generation_history": GenerationHistory,
    "usage_events": UsageEvent,
    "assets": Asset,
    "three_d_jobs": ThreeDJob,
    "sub2api_servers": Sub2APIServer,
    "sub2api_import_jobs": Sub2APIImportJob,
}


__all__ = [
    "Account",
    "Asset",
    "AuthSession",
    "Base",
    "GenerationHistory",
    "MAX_ID_LENGTH",
    "MODEL_BY_NAME",
    "SchemaMigration",
    "SCHEMA_VERSION",
    "Sub2APIImportJob",
    "Sub2APIServer",
    "ThreeDJob",
    "TimestampMixin",
    "UsageEvent",
    "User",
    "Work",
    "utc_now",
]
