"""Persist tenant-owned Sub2API connections and import jobs."""

from __future__ import annotations

from alembic import op
from sqlalchemy import inspect

from backend.db.models import Sub2APIImportJob, Sub2APIServer


revision = "0003_sub2api_jobs"
down_revision = "0002_job_constraints"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    # Revision 0001 creates the complete metadata for new databases.  The
    # explicit checks make this revision safe for databases that were already
    # upgraded to 0002 before the Sub2API tables were introduced.
    if "sub2api_servers" not in existing:
        Sub2APIServer.__table__.create(bind=bind, checkfirst=True)
    if "sub2api_import_jobs" not in existing:
        Sub2APIImportJob.__table__.create(bind=bind, checkfirst=True)


def downgrade() -> None:
    bind = op.get_bind()
    Sub2APIImportJob.__table__.drop(bind=bind, checkfirst=True)
    Sub2APIServer.__table__.drop(bind=bind, checkfirst=True)

