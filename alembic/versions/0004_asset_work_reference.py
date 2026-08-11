"""Protect asset-to-work references with an explicit nullable foreign key."""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect


revision = "0004_asset_work_reference"
down_revision = "0003_sub2api_jobs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = inspect(op.get_bind())
    if not any(
        "work_id" in item.get("constrained_columns", []) and item.get("referred_table") == "works"
        for item in inspector.get_foreign_keys("assets")
    ):
        with op.batch_alter_table("assets", recreate="always") as batch:
            batch.create_foreign_key("fk_assets_work_id_works", "works", ["work_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    inspector = inspect(op.get_bind())
    names = {item.get("name") for item in inspector.get_foreign_keys("assets")}
    if "fk_assets_work_id_works" in names:
        with op.batch_alter_table("assets", recreate="always") as batch:
            batch.drop_constraint("fk_assets_work_id_works", type_="foreignkey")
