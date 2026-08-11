"""Runtime dependency construction and recovery.

Keeping infrastructure setup outside the HTTP module makes startup behavior
explicit and gives workers/tests a small, injectable surface. The functions
remain synchronous because SQLAlchemy initialization and local object storage
are performed before the ASGI app starts accepting requests.
"""

from __future__ import annotations

from typing import Any, Callable

try:
    from .config import Settings
    from .db.session import assert_schema_migrated
    from .object_storage import ObjectStorage
    from .storage import Database
    from .workers.recovery import recover_stale_jobs
except ImportError:  # Supports ``python backend/main.py`` from the project root.
    from config import Settings
    from db.session import assert_schema_migrated
    from object_storage import ObjectStorage
    from storage import Database
    from workers.recovery import recover_stale_jobs


def create_database(settings: Settings, factory: Callable[..., Database] = Database) -> Database | None:
    """Create the configured database, failing closed in production.

    Development keeps the historical ``create_all`` convenience through
    ``Database(auto_initialize=True)``.  Production opens the database without
    creating tables and requires the Alembic head marker to be present.  This
    makes a missing or partially-applied migration a startup error instead of
    silently creating a divergent schema in one worker.
    """

    database: Database | None = None
    try:
        database = factory(
            settings.database_url,
            encryption_key=settings.explicit_db_encryption_key or settings.credential_key or None,
            auto_initialize=settings.environment != "production",
        )
        if settings.environment == "production":
            assert_schema_migrated(database)
        return database
    except Exception:
        # A failed production readiness check must not leak an engine/pool
        # before propagating the startup error (important for SQLite tests and
        # graceful process-manager retries).
        if database is not None:
            try:
                database.close()
            except Exception:
                pass
        if settings.environment == "production":
            raise
        return None


def create_object_storage(settings: Settings, factory: Callable[..., ObjectStorage] = ObjectStorage) -> tuple[ObjectStorage | None, str | None]:
    """Create object storage and return a safe development diagnostic."""

    try:
        return (
            factory(
                backend=settings.storage_backend,
                root=settings.storage_dir,
                endpoint=settings.s3_endpoint,
                bucket=settings.s3_bucket,
                region=settings.s3_region,
                access_key=settings.s3_access_key,
                secret_key=settings.s3_secret_key,
            ),
            None,
        )
    except Exception as exc:
        if settings.environment == "production":
            raise
        return None, str(exc)


def recover_database(database: Database | None, default_user_id: str, *, timeout_seconds: float = 900.0) -> None:
    """Ensure the local identity exists and resolve stale jobs explicitly.

    Fresh queued/running rows are left for the distributed worker; only rows
    older than the bounded lease are marked ``worker_restarted``. This avoids
    turning a rolling API restart into a mass cancellation while still
    guaranteeing abandoned work reaches a terminal state.
    """

    if database is None:
        return
    database.upsert_user({"id": default_user_id, "name": "本地开发用户", "role": "user"})
    recover_stale_jobs(database, timeout_seconds=timeout_seconds)


__all__ = ["create_database", "create_object_storage", "recover_database"]
