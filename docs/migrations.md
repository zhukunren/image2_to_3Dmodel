# Database Migration Runbook

The production database is PostgreSQL and is the authority for users,
accounts, works, assets, history, usage, Sub2API connections/import jobs, and
3D jobs. SQLAlchemy
`create_all()` is a development convenience only; production startup refuses
to run unless the Alembic head and required tables are present.

## Apply

1. Set `DATABASE_URL` and `IMAGE2_DB_ENCRYPTION_KEY` through the deployment
   secret store. Do not put either value in a checked-in file.
2. From a release artifact, run:

   ```powershell
   python -m backend.db.migrate upgrade
   python -m backend.db.migrate check
   ```

3. Start the ASGI process only after `check` reports
   `alembic_revision=0005_three_d_provider_job_id` and `current=true`.
   The command returns exit code `1` while the schema is missing, stale, or
   branched, so deployment automation can fail before starting the service.

## Legacy JSON

Use a copied state file as migration input. The dry run parses and validates
the complete document using an in-memory target and performs no writes:

```powershell
python -m backend.db.migrate migrate-legacy .image2-data/state.json --dry-run
python -m backend.db.migrate migrate-legacy .image2-data/state.json
```

The importer is idempotent by stable IDs and account secret hashes. It also
imports Sub2API connection metadata and nested import-job state. It reports
counts and warnings only; credentials are encrypted before insertion and never
printed. Keep the original JSON offline until the import has been verified,
then disable legacy state (`IMAGE2_ENABLE_LEGACY_STATE=false`).

## Failure and rollback

Migration commands return a non-zero exit code on parse, connection, schema,
or encryption errors. Stop workers before a destructive downgrade. Prefer a
forward fix; if a release must be rolled back, deploy the previous application
image against the already-upgraded schema and restore the database from the
provider's point-in-time backup only with an approved change record.
