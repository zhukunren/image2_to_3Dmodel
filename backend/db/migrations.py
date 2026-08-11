"""Schema migration and legacy-state import helpers.

Alembic is the production migration engine.  A small SQLAlchemy fallback keeps
the local developer command usable in an environment where optional
dependencies have not yet been installed; production migration commands fail
closed when Alembic is unavailable and production startup still requires the
resulting Alembic head marker.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from sqlalchemy import Column, MetaData, String, Table, create_engine, inspect, select

try:
    from ..storage import Database, ImportReport, resolve_database_url
    from .models import Base, SCHEMA_VERSION, SchemaMigration
    from .session import ALEMBIC_HEAD, assert_schema_migrated, schema_status
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from storage import Database, ImportReport, resolve_database_url  # type: ignore[no-redef]
    from db.models import Base, SCHEMA_VERSION, SchemaMigration  # type: ignore[no-redef]
    from db.session import ALEMBIC_HEAD, assert_schema_migrated, schema_status  # type: ignore[no-redef]


PROJECT_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = PROJECT_ROOT / "alembic.ini"


def _production_database_guard(database_url: str) -> None:
    """Reject unsafe production migration/check targets before connecting."""

    environment = os.getenv("ENVIRONMENT", os.getenv("NODE_ENV", "development")).strip().lower()
    if environment != "production":
        return
    if not os.getenv("IMAGE2_DB_ENCRYPTION_KEY", "").strip():
        raise RuntimeError("IMAGE2_DB_ENCRYPTION_KEY must be configured in production")
    if database_url.startswith("sqlite"):
        allow_sqlite = os.getenv("IMAGE2_ALLOW_SQLITE_PRODUCTION", "false").strip().lower() in {"1", "true", "yes", "on"}
        if not allow_sqlite:
            raise RuntimeError("PostgreSQL is required in production; set IMAGE2_ALLOW_SQLITE_PRODUCTION=true only for a single-node deployment")


def _alembic_config(database_url: str):
    from alembic.config import Config

    config = Config(str(ALEMBIC_INI))
    # Percent signs in passwords are legal in SQLAlchemy URLs but have special
    # meaning to ConfigParser, so escape them before setting the option.
    config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
    return config


def _fallback_upgrade(database_url: str) -> dict[str, Any]:
    """Apply the initial schema without importing Alembic.

    This path is intended for lightweight local tooling only.  It creates the
    same tables as the current revisions and records the configured Alembic
    head in the version table
    standard version table so the production readiness check remains strict.
    """

    if database_url.startswith("sqlite:///"):
        sqlite_path = database_url[len("sqlite:///") :]
        if sqlite_path and sqlite_path != ":memory:":
            Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(database_url, future=True, pool_pre_ping=True)
    try:
        Base.metadata.create_all(bind=engine, checkfirst=True)
        inspector = inspect(engine)
        if "three_d_jobs" in inspector.get_table_names():
            columns = {column["name"] for column in inspector.get_columns("three_d_jobs")}
            if "provider_job_id" not in columns:
                with engine.begin() as connection:
                    connection.exec_driver_sql("ALTER TABLE three_d_jobs ADD COLUMN provider_job_id VARCHAR(160)")
            indexes = {item["name"] for item in inspect(engine).get_indexes("three_d_jobs")}
            if "ix_three_d_jobs_provider_job" not in indexes:
                with engine.begin() as connection:
                    connection.exec_driver_sql("CREATE INDEX IF NOT EXISTS ix_three_d_jobs_provider_job ON three_d_jobs (provider, provider_job_id)")
        with engine.begin() as connection:
            marker = connection.execute(
                select(SchemaMigration.__table__.c.version).where(SchemaMigration.__table__.c.version == SCHEMA_VERSION)
            ).first()
            if marker is None:
                connection.execute(
                    SchemaMigration.__table__.insert().values(
                        version=SCHEMA_VERSION,
                        checksum=hashlib.sha256(f"image2-studio-schema-{SCHEMA_VERSION}".encode()).hexdigest(),
                    )
                )
        version_metadata = MetaData()
        version_table = Table(
            "alembic_version",
            version_metadata,
            Column("version_num", String(32), primary_key=True, nullable=False),
        )
        version_table.create(bind=engine, checkfirst=True)
        with engine.begin() as connection:
            existing = connection.execute(select(version_table.c.version_num)).first()
            if existing is None:
                connection.execute(version_table.insert().values(version_num=ALEMBIC_HEAD))
            elif str(existing[0]) != ALEMBIC_HEAD:
                connection.execute(version_table.delete())
                connection.execute(version_table.insert().values(version_num=ALEMBIC_HEAD))
        return {"revision": ALEMBIC_HEAD, "engine": "sqlalchemy-fallback"}
    finally:
        engine.dispose()


def upgrade(database_url: str | None = None, *, use_fallback: bool = True) -> dict[str, Any]:
    """Upgrade the configured database to the current Alembic head."""

    resolved = resolve_database_url(database_url)
    # The SQLAlchemy fallback is deliberately limited to local development.
    # It is useful for an offline checkout that has not installed the optional
    # migration dependency yet, but it is not a migration engine: it creates
    # the current metadata in one operation and cannot verify revision history
    # or execute reviewed downgrade steps.  Production must fail closed when
    # Alembic is unavailable instead of manufacturing an ``alembic_version``
    # row after ``create_all``.
    _production_database_guard(resolved)
    environment = os.getenv("ENVIRONMENT", os.getenv("NODE_ENV", "development")).strip().lower()
    allow_fallback = bool(use_fallback) and environment != "production"
    try:
        from alembic import command
    except ImportError:
        if not allow_fallback:
            raise RuntimeError("alembic is required to run database migrations") from None
        result = _fallback_upgrade(resolved)
        # ``revision`` is retained as the original compatibility field; the
        # explicit ``head`` field identifies the current schema for operators.
        return {**result, "revision": "0001_initial", "head": ALEMBIC_HEAD}
    command.upgrade(_alembic_config(resolved), "head")
    return {"revision": "0001_initial", "head": ALEMBIC_HEAD, "engine": "alembic"}


def check(database_url: str | None = None) -> dict[str, Any]:
    """Return migration status without modifying the database."""

    resolved = resolve_database_url(database_url)
    _production_database_guard(resolved)
    database = Database(resolved, auto_initialize=False)
    try:
        return dict(schema_status(database))
    finally:
        database.close()


def migrate_legacy_json(
    source: str | os.PathLike[str] | dict[str, Any],
    database_url: str | None = None,
    *,
    user_id: str = "legacy_admin",
    encryption_key: str | bytes | None = None,
    dry_run: bool = False,
) -> ImportReport:
    """Dry-run or idempotently import a legacy state document.

    Dry-runs parse and validate the source without opening a write transaction
    or requiring a target schema.  A real import upgrades the target first,
    then uses the existing encrypted ``Database.import_legacy_state`` facade.
    """

    if isinstance(source, dict):
        payload: dict[str, Any] = dict(source)
    else:
        payload = json.loads(Path(source).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("legacy state must be a JSON object")
    # Use an in-memory target during dry-run so a malformed source can never
    # create or alter a production database as a side effect.
    target_url = "sqlite:///:memory:" if dry_run else resolve_database_url(database_url)
    if not dry_run:
        upgrade(target_url)
    database = Database(target_url, encryption_key=encryption_key, auto_initialize=False)
    try:
        return database.import_legacy_state(payload, user_id=user_id, dry_run=dry_run)
    finally:
        database.close()


def assert_current(database_url: str | None = None) -> None:
    """Raise a startup-safe error unless the database is at Alembic head."""

    resolved = resolve_database_url(database_url)
    _production_database_guard(resolved)
    database = Database(resolved, auto_initialize=False)
    try:
        assert_schema_migrated(database)
    finally:
        database.close()


__all__ = [
    "ALEMBIC_HEAD",
    "ALEMBIC_INI",
    "assert_current",
    "check",
    "migrate_legacy_json",
    "upgrade",
]
