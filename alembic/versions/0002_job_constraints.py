"""Add ownership foreign keys for cross-aggregate references."""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect


revision = "0002_job_constraints"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite requires table recreation for foreign-key additions; Alembic's
    # batch mode handles both SQLite and PostgreSQL without raw SQL.
    inspector = inspect(op.get_bind())
    if not _has_fk(inspector, "works", "asset_id", "assets"):
        with op.batch_alter_table("works", recreate="always") as batch:
            batch.create_foreign_key("fk_works_asset_id_assets", "assets", ["asset_id"], ["id"], ondelete="SET NULL")
    if not _has_fk(inspector, "generation_history", "work_id", "works") or not _has_fk(inspector, "generation_history", "source_asset_id", "assets"):
        with op.batch_alter_table("generation_history", recreate="always") as batch:
            if not _has_fk(inspector, "generation_history", "work_id", "works"):
                batch.create_foreign_key("fk_history_work_id_works", "works", ["work_id"], ["id"], ondelete="SET NULL")
            if not _has_fk(inspector, "generation_history", "source_asset_id", "assets"):
                batch.create_foreign_key("fk_history_source_asset_id_assets", "assets", ["source_asset_id"], ["id"], ondelete="SET NULL")
    if not _has_fk(inspector, "three_d_jobs", "source_asset_id", "assets"):
        with op.batch_alter_table("three_d_jobs", recreate="always") as batch:
            batch.create_foreign_key("fk_three_d_source_asset_id_assets", "assets", ["source_asset_id"], ["id"], ondelete="SET NULL")


def _has_fk(inspector, table: str, column: str, target: str) -> bool:
    try:
        return any(column in item.get("constrained_columns", []) and item.get("referred_table") == target for item in inspector.get_foreign_keys(table))
    except Exception:
        return False


def downgrade() -> None:
    # The initial revision creates the complete SQLAlchemy metadata, which
    # means fresh databases may already have equivalent (unnamed) foreign
    # keys before this additive revision runs.  Only remove constraints that
    # this revision explicitly named; attempting to drop a missing named
    # constraint makes an otherwise valid downgrade fail on SQLite/Postgres.
    for table, names in (
        ("three_d_jobs", {"fk_three_d_source_asset_id_assets"}),
        ("generation_history", {"fk_history_source_asset_id_assets", "fk_history_work_id_works"}),
        ("works", {"fk_works_asset_id_assets"}),
    ):
        inspector = inspect(op.get_bind())
        present = {item.get("name") for item in inspector.get_foreign_keys(table)}
        removable = names & present
        if not removable:
            continue
        with op.batch_alter_table(table, recreate="always") as batch:
            for name in sorted(removable):
                batch.drop_constraint(name, type_="foreignkey")
