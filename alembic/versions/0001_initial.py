"""Initial durable schema for IMAGE2 Studio.

The model metadata is imported from the compatibility storage boundary while
the package split completes.  ``create_all(checkfirst=True)`` is deliberately
confined to this migration revision; application startup never invokes it in
production.  Future revisions should use normal Alembic ``op`` operations so
schema changes remain reviewable and reversible.
"""

from __future__ import annotations

import hashlib

from alembic import op
from sqlalchemy import select

from backend.db.models import Base, SchemaMigration
from backend.storage import SCHEMA_VERSION


revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, checkfirst=True)
    # Keep the old compatibility marker in sync while callers migrate from
    # ``backend.storage.Database.initialize`` to Alembic.
    existing = bind.execute(select(SchemaMigration.version).where(SchemaMigration.version == SCHEMA_VERSION)).first()
    if existing is None:
        bind.execute(
            SchemaMigration.__table__.insert().values(
                version=SCHEMA_VERSION,
                checksum=hashlib.sha256(f"image2-studio-schema-{SCHEMA_VERSION}".encode()).hexdigest(),
            )
        )


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, checkfirst=True)
