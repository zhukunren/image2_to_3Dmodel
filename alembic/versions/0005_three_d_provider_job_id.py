"""Persist the remote provider job id for restart-safe 3D polling."""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0005_three_d_provider_job_id"
down_revision = "0004_asset_work_reference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    columns = {column["name"] for column in inspector.get_columns("three_d_jobs")}
    if "provider_job_id" not in columns:
        op.add_column("three_d_jobs", sa.Column("provider_job_id", sa.String(length=160), nullable=True))
    indexes = {item["name"] for item in inspector.get_indexes("three_d_jobs")}
    if "ix_three_d_jobs_provider_job" not in indexes:
        op.create_index("ix_three_d_jobs_provider_job", "three_d_jobs", ["provider", "provider_job_id"], unique=False)


def downgrade() -> None:
    inspector = sa.inspect(op.get_bind())
    indexes = {item["name"] for item in inspector.get_indexes("three_d_jobs")}
    if "ix_three_d_jobs_provider_job" in indexes:
        op.drop_index("ix_three_d_jobs_provider_job", table_name="three_d_jobs")
    columns = {column["name"] for column in inspector.get_columns("three_d_jobs")}
    if "provider_job_id" in columns:
        op.drop_column("three_d_jobs", "provider_job_id")
