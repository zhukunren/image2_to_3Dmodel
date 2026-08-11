"""Alembic environment for IMAGE2 Studio.

The database URL is resolved from ``DATABASE_URL`` (or the normal local
SQLite default) and is never written back to ``alembic.ini``.  Models are
imported through ``backend.db.models`` so future schema revisions have one
metadata registry.
"""

from __future__ import annotations

from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

from backend.config import Settings
from backend.db.models import Base
from backend.storage import resolve_database_url


config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

settings = Settings.from_env(Path(__file__).resolve().parents[1])
configured_url = (config.get_main_option("sqlalchemy.url") or "").strip()
database_url = resolve_database_url(configured_url or settings.database_url)
if database_url.startswith("sqlite:///"):
    sqlite_path = database_url[len("sqlite:///") :]
    if sqlite_path and sqlite_path != ":memory:":
        Path(sqlite_path).parent.mkdir(parents=True, exist_ok=True)
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
