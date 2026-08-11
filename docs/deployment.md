# Deployment Guide

This guide describes the smallest repeatable production deployment. The API,
worker, PostgreSQL, Redis, and object storage are separate failure domains;
the API must not depend on process-local task state when more than one worker
is serving traffic.

## Release checklist

1. Build a release artifact with `npm ci`, `npm run check`, `npm test`, and
   `npm run build:vite`.
2. Put `DATABASE_URL`, `IMAGE2_DB_ENCRYPTION_KEY`, Redis credentials, object
   storage credentials, and provider tokens in the deployment secret manager.
   Do not place them in `.env.example`, an image layer, or a browser config.
3. Set `ENVIRONMENT=production`, `IMAGE2_QUEUE_BACKEND=redis`, explicit
   `CORS_ORIGINS`, `SUB2API_ALLOWED_HOSTS`, and
   `IMAGE2_PROVIDER_ALLOWED_HOSTS`. Set
   `IMAGE2_RATE_LIMIT_BACKEND=redis` and
   `IMAGE2_RATE_LIMIT_REDIS_URL` when more than one API worker is deployed;
   this shares the login, upload, image, admin, and Sub2API windows across
   workers. Leave `IMAGE2_ALLOW_PRIVATE_OUTBOUND` off unless a private
   provider is intentional and network-isolated. With the override off,
   provider hostnames are resolved immediately before outbound requests and
   DNS answers in private, loopback, link-local, reserved, unspecified, or
   multicast ranges are rejected.
4. Apply the schema before starting API or workers:

   ```powershell
   python -m backend.db.migrate upgrade
   python -m backend.db.migrate check
   ```

   `check` prints a JSON status report and exits non-zero until the Alembic
   head is current; this is intentional for CI and release gates.

5. Start the API and worker as independent processes. A process manager or
   container orchestrator should restart either process independently:

   ```powershell
   python -m backend.serve
   python -m backend.workers.serve
   ```

   The repository also includes `scripts/start.ps1` and `scripts/start.sh`.
   Use `-Mode production` or `production` for the API and add `-Worker` or
   `--worker` for the queue consumer. These wrappers run `migrate check`
   before production API/worker startup and never apply migrations implicitly.

6. Route public traffic through an HTTPS reverse proxy. Set
   `IMAGE2_REQUIRE_HTTPS=true`, forward `X-Forwarded-Proto: https` only from
   that proxy, enforce body-size and rate limits at the edge, and expose only
   the API port. Never mount the repository root as a static directory.

## Probes and alerts

- `GET /health/live` is a process liveness probe and should not require the
  database.
- `GET /health/ready` is the dependency/readiness probe. A non-200 response
  means the instance must not receive traffic.
- Redis-backed readiness performs bounded ping, queue-depth, and dead-letter
  depth probes; a static API process health response is not sufficient when
  Redis is down.
- `GET /metrics` is a Prometheus-compatible scrape endpoint. Alert on queue
  depth (`image2_worker_queue_depth`), dead-letter backlog
  (`image2_worker_dead_letter_depth`), provider failures, request latency, and
  readiness failures.
- Include `X-Request-ID` in support tickets. Logs are structured JSON and are
  expected to contain only redacted identifiers, not credentials or request
  bodies.
- Provider calls are audited as bounded `provider.request` events. They report
  the provider, operation, outcome, stable error/HTTP code, duration, and
  tenant/job identifiers only; provider payloads and credentials must never be
  added to custom log fields.

## Legacy state migration

Copy the legacy JSON file to an offline working directory and run a dry run
before importing. The report is count-only and does not change the source:

```powershell
python -m backend.db.migrate migrate-legacy .image2-data/state.json --dry-run
python -m backend.db.migrate migrate-legacy .image2-data/state.json
```

Verify user, work, asset, history, usage, and job counts in SQL, then set
`IMAGE2_ENABLE_LEGACY_STATE=false`. Keep the original file offline as a
recovery artifact; it is not a production data source.

The HTTP `/api/admin/migrate-json` endpoint is intentionally narrower: its
source must be the configured state file or a `.json` file under
`IMAGE2_DATA_DIR`. Use the CLI for an offline migration artifact outside that
directory.

## Scaling notes

PostgreSQL is the authority for job state and tenant ownership. Redis is only
the delivery queue; workers must acknowledge/retry jobs and write terminal
state to SQL. Object storage is the authority for image and model bytes. Use
shared PostgreSQL, Redis, and S3-compatible storage before running multiple
API or worker replicas. The in-process queue and local object storage are for
development or an explicitly approved single-node deployment only.

## Compose reference

`docker-compose.yml` is a deployment reference for a single host. It starts
PostgreSQL, Redis, MinIO, a one-shot Alembic migration, the API, and an
independent Redis worker. Create an operator-managed environment file outside
the repository with at least these values before starting it:

```text
POSTGRES_PASSWORD=<secret>
MINIO_ROOT_USER=<secret>
MINIO_ROOT_PASSWORD=<secret>
IMAGE2_DB_ENCRYPTION_KEY=<secret>
DATABASE_URL=postgresql+psycopg2://image2:<url-encoded-password>@db:5432/image2
CORS_ORIGINS=https://studio.example.com
```

Run `docker compose config` first to validate interpolation, then
`docker compose up -d --build`. The API is bound to loopback by default; put a
TLS reverse proxy in front of it and keep the Redis/PostgreSQL/MinIO ports
private. The compose file is a reference topology, not a replacement for
secret management, backups, ingress policy, or database maintenance.

The equivalent wrapper is `scripts/start.ps1 -Mode compose` on Windows or
`bash scripts/start.sh compose` on Linux/macOS. Both commands fail before
starting containers when required operator-managed variables are absent.

The Dockerfile and Compose/CI references use full tested version tags rather
than `latest` or major-only tags (`node:22.14.0-alpine3.21`,
`python:3.12.9-slim-bookworm`, PostgreSQL `16.8`, Redis `7.4.2`, and the
explicit MinIO/MC release tags). For a controlled production registry, resolve
these tags during release review and replace them with approved manifest
digests; do not silently reintroduce floating tags.

The repository also contains opt-in infrastructure tests at
`tests/test_integration_optional.py`. They are skipped by the normal quality
gate; set `IMAGE2_RUN_INTEGRATION=1` with PostgreSQL, Redis, and S3-compatible
service URLs to run them. The GitHub Actions `infrastructure-integration` job
uses disposable service instances and does not share production credentials.
