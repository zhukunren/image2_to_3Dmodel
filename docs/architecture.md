# IMAGE2 Studio Architecture

## Runtime boundaries

The FastAPI application is the only supported application server. It serves
the browser entry points and API from one origin, while the browser modules
are mounted from the explicit `/src` and `/vendor/three` paths. The project
root is never mounted as a static directory.

`backend.config.Settings` is the single environment configuration object.
`backend.bootstrap` constructs the database and object-storage dependencies and
marks in-flight jobs as failed during startup recovery.
`backend.app:app` is the canonical ASGI entry point and `backend.serve` is the
environment-aware launcher. The legacy implementation lives in
`backend.legacy_app`; `backend.main` is now only a compatibility alias for
older imports and the local runner command.

Database schema changes are managed by Alembic. Run
`python -m backend.db.migrate upgrade` before starting a production worker and
use `python -m backend.db.migrate check` as a deployment/readiness probe. A
production process fails immediately when the `alembic_version` head is
missing or any durable table is absent. Local development `Database(...)`
instances may still create their SQLite schema for backwards-compatible tests;
that path is never used by production startup. Revision
`0005_three_d_provider_job_id` stores the remote 3D provider job id so polling
survives worker restarts.

## Data ownership

SQL is the source of truth for users, sessions, accounts, works, assets,
history, usage, Sub2API connections/import jobs, and 3D jobs. Object storage
owns image/model bytes. The legacy JSON state is migration input only and must
not be used by production workers.
The browser library is a cache and presentation layer, not an authoritative
database.

## Target module boundaries

The current API module remains a compatibility surface while routes are moved
incrementally into these boundaries:

```text
backend/
  config.py                 # immutable Settings and startup validation
  bootstrap.py              # infrastructure construction and recovery
  frontend_static.py        # browser asset allowlist
  api/routers/              # HTTP contracts by feature
  services/                 # provider orchestration and domain workflows
  db/models.py              # SQLAlchemy schema
  db/repositories/          # persistence operations by aggregate
  object_storage.py         # byte storage adapter (compatibility path)
  workers/                  # Queue/JobExecutor contracts and Redis adapter
  ops/                      # JSON logging, audit, metrics and probes
```

New code should receive dependencies explicitly rather than reading module
globals. Compatibility aliases in `backend.main` can be removed once the
legacy tests and route modules no longer patch them.

The user, work, account, asset, and history repositories now query the
canonical SQLAlchemy models directly. The compatibility handlers for auth,
history, usage, account listing, account creation/deletion/update, and selected
account-secret lookups use those repositories as well; JSON-backed behavior is
kept only for explicit offline/development fallback. 3D job reads and Sub2API
server/import reads follow the same rule; write transitions that require row
locks, terminal-state protection, encrypted credentials, or operator-wide
recovery still use narrow compatibility helpers. `backend.db.tenant` validates
every work/asset/history/3D source reference against the authenticated tenant
before flush, so a valid foreign-key ID cannot be used to cross tenant
boundaries.

The current application registers the legacy handlers for exact response
compatibility and exposes `register_modular_routes(app, context)` for new
deployments/tests. Every modular router is a factory that receives
`AppContext`; services use tenant-scoped repositories and object storage, never
`backend.main` globals.

Long-running jobs use `backend.workers.JobSpec`, `Queue`, and `JobExecutor`.
Development uses the retrying in-process executor. Production selects the
Redis adapter with `IMAGE2_QUEUE_BACKEND=redis`; an independent
`RedisWorker(queue, handler, on_state=...)` consumes envelopes, applies
timeouts and exponential retry limits, skips cancelled jobs, and copies
terminal failures to `<queue-key>:dead`. The injected `on_state` callback is
where a deployment writes the authoritative database row. The compatibility
registry can be started with `python -m backend.workers.serve`: Sub2API imports
and migrated 3D jobs use independent database-backed handlers. Legacy JSON 3D
jobs are rejected with an explicit migration error rather than importing the
compatibility app. Sub2API connections and import jobs
now have tenant-scoped SQL rows with encrypted credentials and idempotent job
keys; the compatibility JSON endpoint remains only for old clients during
migration.

Frontend transport is centralized in `src/api/request.js` with bounded
timeouts, cancellation, retryable-status handling, and typed errors. The
`src/api/client-request.js` factory injects endpoint, access-token, and stable
error metadata into domain clients without moving credentials into persistent
browser storage. Page
controllers under `src/pages` own idempotent startup and install the shared
error boundary; `src/entries` only selects and mounts a page. Existing DOM
renderers in `src/app.js` and `src/accounts.js` remain compatibility modules
behind those controllers, while feature facades live under `src/features` and
state under `src/state`. The dependency-free `npm run build` copies only the
browser allowlist into `dist/`.
Pure account, creation, and 3D presentation helpers live under the feature
directories and are contract-tested independently from DOM orchestration.
The active 3D job cache is isolated in `src/state/three-d-job.js`; it stores
only an opaque job ID so IndexedDB/local storage never becomes a source of
truth and never receives credentials.
`vite@8.2.0` is pinned in `package.json`/`package-lock.json`; `npm run
build:vite` is the CI bundler path. The dependency-free import-map build
remains available for offline development, and the Three.js import map is
preserved for that fallback. The studio entry lazy-loads the Three.js viewer
only when a completed model has a downloadable asset, keeping the initial
workspace bundle small while preserving the same viewer and download fallback.
The Vite build keeps the Three.js runtime in its own cacheable vendor chunk;
the remaining vendor-size warning is isolated to that optional runtime.

## Production rules

- Set `ENVIRONMENT=production` and provide `IMAGE2_DB_ENCRYPTION_KEY` through a
  secret manager.
- Use PostgreSQL and S3-compatible object storage for multiple workers.
- Restrict `CORS_ORIGINS` and `SUB2API_ALLOWED_HOSTS` to deployment values.
  CORS origins are explicit HTTP(S) origins; wildcards, credentials, query
  strings, and paths are rejected at startup.
- Set `IMAGE2_REQUIRE_HTTPS=true` behind a TLS reverse proxy and forward only
  a trusted `X-Forwarded-Proto` header. Browser cookie mutations are checked
  against the same explicit CORS origin allowlist (`IMAGE2_CSRF_ENABLED=true`).
- Configure `IMAGE2_PROVIDER_ALLOWED_HOSTS` for image/3D providers and keep
  `IMAGE2_ALLOW_PRIVATE_OUTBOUND=false` unless a private provider is an
  intentional, network-isolated dependency. Redirects are disabled for
  provider requests.
- Provider, Sub2API, polling, and account-sync timeout settings are clamped at
  startup to bounded operational ranges; invalid or excessive environment
  values cannot create unbounded outbound waits.
- Apply application and edge rate limits to login, image generation, uploads,
  account/admin, and Sub2API routes. The in-process limiter is a safety net;
  shared deployments should enforce the same policy at the proxy.
- Use `GET /health/live` for liveness, `GET /health/ready` for dependency
  readiness, and `GET /metrics` for Prometheus scraping. `X-Request-ID` is
  propagated in every response and audit events redact credential-like fields.
- Provider adapters emit the structured `provider.request` audit event through
  `AppContext.audit_provider`. It contains only provider/operation/status,
  stable error and HTTP codes, bounded duration/counters, and tenant/job/server
  identifiers. Request bodies, upstream responses, access tokens, passwords,
  and arbitrary extension mappings are rejected at the helper boundary.
- Redis-backed readiness performs bounded ping, queue-depth, and dead-letter
  depth probes; a static API process health response is not sufficient when
  Redis is down.
- Run `python -m backend.db.migrate migrate-legacy <state.json> --dry-run`,
  review the count-only report, then repeat without `--dry-run`. The importer
  is idempotent and encrypts account credentials with
  `IMAGE2_DB_ENCRYPTION_KEY`; legacy JSON remains an offline backup and is not
  read during normal production requests.
- Keep `.image2-data`, exports, logs, and test output outside source control.
- The HTTP legacy migration endpoint accepts only the configured state file or
  a JSON file below `IMAGE2_DATA_DIR`; use the CLI for an offline source kept
  outside the application host.
