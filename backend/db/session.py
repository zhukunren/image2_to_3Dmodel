"""Explicit database/session construction and schema helpers.

SQLAlchemy declarations live in :mod:`backend.db.models`.  The existing
``backend.storage.Database`` class remains the compatibility connection
facade while startup and migration code use this module as the stable schema
boundary. In particular, production startup must check the Alembic marker
instead of implicitly calling ``create_all``.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator

from sqlalchemy import inspect, select, text

try:
    from ..config import Settings
    from ..storage import Database
    from .models import SCHEMA_VERSION, SchemaMigration
except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
    from config import Settings  # type: ignore[no-redef]
    from storage import Database  # type: ignore[no-redef]
    from db.models import SCHEMA_VERSION, SchemaMigration  # type: ignore[no-redef]


ALEMBIC_HEAD = "0005_three_d_provider_job_id"

# Tables that make up the service's durable state.  Keep this list explicit so
# a partially-created database cannot pass the production readiness check.
REQUIRED_TABLES = frozenset(
    {
        "users",
        "auth_sessions",
        "accounts",
        "works",
        "assets",
        "generation_history",
        "usage_events",
        "three_d_jobs",
        "schema_migrations",
        "sub2api_servers",
        "sub2api_import_jobs",
        # The revision marker is part of the production schema contract.  It
        # is kept explicit in the missing-table report instead of only being
        # represented by a null ``alembic_revision`` value.
        "alembic_version",
    }
)


def create_database(settings: Settings, *, auto_initialize: bool = True) -> Database:
    """Construct the configured database without consulting ``backend.main``."""

    return Database(
        settings.database_url,
        encryption_key=settings.explicit_db_encryption_key or settings.credential_key or None,
        auto_initialize=auto_initialize,
    )


def schema_status(database: Database) -> dict[str, object]:
    """Return a non-sensitive migration/readiness report for ``database``.

    ``schema_migrations`` is retained for compatibility with the original
    storage facade.  New production databases additionally require the
    standard Alembic ``alembic_version`` table at ``ALEMBIC_HEAD``.
    """

    tables = set(inspect(database.engine).get_table_names())
    missing = sorted(REQUIRED_TABLES - tables)
    alembic_revision: str | None = None
    alembic_revisions: set[str] = set()
    if "alembic_version" in tables:
        with database.engine.connect() as connection:
            rows = connection.execute(text("SELECT version_num FROM alembic_version ORDER BY version_num")).all()
            alembic_revisions = {str(row[0]) for row in rows if row and row[0]}
            if len(alembic_revisions) == 1:
                alembic_revision = next(iter(alembic_revisions))
            elif alembic_revisions:
                # Preserve the historical scalar field while making a
                # branched or duplicate marker unambiguously non-current.
                alembic_revision = ",".join(sorted(alembic_revisions))
    legacy_revision: int | None = None
    if "schema_migrations" in tables:
        with database.session() as session:
            legacy_revision = session.scalar(select(SchemaMigration.version).order_by(SchemaMigration.version.desc()).limit(1))
            if legacy_revision is not None:
                legacy_revision = int(legacy_revision)
    # A database with an extra stale/branched revision is not ready even if
    # one row happens to equal the current head.  Alembic normally keeps one
    # row, but checking the complete set catches interrupted/manual edits.
    current = not missing and alembic_revisions == {ALEMBIC_HEAD}
    # A development database created through Database.initialize() has no
    # Alembic table by design.  It remains usable locally, but never passes
    # ``assert_schema_migrated`` for production startup.
    return {
        "current": current,
        "missing_tables": missing,
        "alembic_revision": alembic_revision,
        "legacy_schema_version": legacy_revision,
        "expected_revision": ALEMBIC_HEAD,
        "expected_legacy_version": SCHEMA_VERSION,
    }


def assert_schema_migrated(database: Database) -> None:
    """Fail fast when a production database has not been upgraded.

    The exception intentionally contains only schema metadata; connection
    strings, credentials, and SQL statements are never included in the error.
    """

    status = schema_status(database)
    if status["current"]:
        return
    missing = ", ".join(status["missing_tables"]) or "none"
    revision = status["alembic_revision"] or "missing"
    raise RuntimeError(
        "database schema is not migrated: "
        f"revision={revision!r}, expected={ALEMBIC_HEAD!r}, missing_tables={missing}; "
        "run `python -m backend.db.migrate upgrade` before starting production"
    )


@contextmanager
def session_scope(database: Database):
    """Yield one SQLAlchemy session through the existing transaction facade."""

    with database.session() as session:
        yield session


@dataclass(slots=True)
class DatabaseSession:
    """Small injectable wrapper useful to repositories and unit tests."""

    database: Database

    def scope(self):
        return session_scope(self.database)

    def close(self) -> None:
        self.database.close()


__all__ = [
    "ALEMBIC_HEAD",
    "DatabaseSession",
    "REQUIRED_TABLES",
    "assert_schema_migrated",
    "create_database",
    "schema_status",
    "session_scope",
]
