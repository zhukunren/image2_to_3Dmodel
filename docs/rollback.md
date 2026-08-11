# Release Rollback

IMAGE2 Studio uses additive, reviewed schema revisions. A normal application
rollback does not downgrade the database: deploy the previous application
image against the current compatible schema and keep workers on the matching
queue contract.

Before a release, record the Alembic revision, container/image digest,
configuration version, and PostgreSQL/object-storage backup identifiers.

If a migration itself is unsafe:

1. Stop API workers and queue consumers.
2. Keep the database backup and object-store versioning points intact.
3. Restore the previous application image and run `python -m backend.db.migrate
   check`; do not start if the previous image cannot read the current schema.
4. For an approved destructive rollback only, restore PostgreSQL to the
   recorded point-in-time backup and restore referenced object versions.
5. Re-run readiness, tenant-isolation, queue-recovery, and asset download smoke
   tests before re-enabling traffic.

Legacy JSON is never a rollback source for normal production traffic. It is
only a one-time import document and must not be re-enabled as a live data
store.
