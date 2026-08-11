# Production Operations

Run `python -m backend.serve` (or `uvicorn backend.app:app`) behind a managed
HTTPS reverse proxy. The proxy owns TLS certificates, HSTS, request body
limits, and edge rate limits. Forward `X-Forwarded-Proto: https` only from the
trusted proxy network and set `IMAGE2_REQUIRE_HTTPS=true`.

Use [docs/deployment.md](deployment.md) for the release order, schema gate,
legacy-state cutover, and multi-replica scaling checklist.

Run `python -m backend.workers.serve` in one or more separate worker
containers. `IMAGE2_WORKER_REGISTRY` selects the explicit `module:attribute`
handler registry; API processes only enqueue durable identifiers and bounded
options.

Required production dependencies:

- PostgreSQL with the Alembic head applied.
- S3-compatible object storage for image/model bytes.
- Redis and one or more worker processes when `IMAGE2_QUEUE_BACKEND=redis`.
- Install the pinned runtime dependencies from `requirements.txt`; the Redis
  Python client is required by the API readiness probe and queue worker.
- A secret manager for `IMAGE2_DB_ENCRYPTION_KEY`, admin/upstream tokens, Redis
  credentials, and S3 credentials.

Readiness and monitoring:

- `GET /health/live` checks process liveness only.
- `GET /health/ready` performs a database `SELECT 1`, verifies local storage
  availability, probes S3 with `head_bucket` when configured, and probes Redis
  queue depth when the Redis adapter is active;
  it returns HTTP 503 with bounded dependency codes while degraded.
- `GET /metrics` emits Prometheus text metrics for request count/latency and
  queue activity.
- Every response has `X-Request-ID`; JSON logs and audit records are bounded
  and redact token/password/cookie fields.
- Monitor the Redis dead-letter list at `<IMAGE2_REDIS_QUEUE>:dead`; replay only
  idempotent jobs after correcting the provider failure and preserve the
  database row as the source of truth.

Use the edge limiter plus `IMAGE2_RATE_LIMIT_PER_MINUTE` for login, generation,
uploads, admin/account, and Sub2API routes. Configure explicit CORS origins,
provider/sub2api outbound host allowlists, upload/image response size limits,
and provider timeouts. Investigate failed jobs by database status and retry
attempt count; do not infer state from a worker's memory.

## Incident response

1. Preserve request IDs, sanitized logs, metrics, and database job rows.
2. Disable the affected provider or queue consumer with configuration, keeping
   API reads available where possible.
3. Rotate the exposed secret in the secret manager; never paste it into an
   issue, test, or log.
4. Reconcile stale jobs with the worker recovery command/repository and replay
   only idempotent jobs after the provider is healthy.
