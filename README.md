# IMAGE2 Production 3D Studio

Standalone image-to-3D production workspace. The Python backend provides the account-pool, Sub2API adapter, and asynchronous 3D job contracts used by the frontend. It can optionally proxy image-generation calls to a compatible `image2api` deployment.

## Run

```powershell
.\scripts\start.ps1 -Mode dev
```

Windows 命令提示符或资源管理器也可以直接运行根目录的 `start.bat`；不带参数时启动开发服务。

Open `http://127.0.0.1:8000`.

On Linux or macOS, use `bash scripts/start.sh dev`. The legacy
`python backend/main.py` command remains available only for compatibility.

Install Python dependencies first when needed:

```powershell
python -m pip install -r requirements.txt
```

`npm run dev` uses the local compatibility runner. `npm start` uses the environment-aware canonical ASGI entry point (`backend.serve`). `node server.mjs` remains available as `npm run legacy:static` for static-only inspection; it also serves the installed Three.js browser modules under `/vendor/three`.

Convenience startup wrappers are available for Windows PowerShell and Linux/macOS:

```powershell
start.bat
start.bat -Mode production
start.bat -Mode compose
.\scripts\start.ps1 -Mode dev
.\scripts\start.ps1 -Mode production
.\scripts\start.ps1 -Mode production -Worker
.\scripts\start.ps1 -Mode compose
```

```bash
bash scripts/start.sh dev
bash scripts/start.sh production
bash scripts/start.sh production --worker
bash scripts/start.sh compose
```

The production wrappers run the migration status check and fail if the
database is not at the Alembic head; they do not apply migrations implicitly.
The `compose` mode validates required environment interpolation before starting
the reference PostgreSQL/Redis/MinIO stack. Keep all secrets in the operator's
environment or secret manager.

For a production process manager, use the ASGI entry point instead of the
development runner: `uvicorn backend.app:app --host 0.0.0.0 --port 8000`.

Run the JavaScript contract tests with:

```powershell
npm run test:js
python -m unittest discover -s tests -v
```

The local development server allows loopback requests without a login. For a shared or production deployment bind `HOST=0.0.0.0`, set `ENVIRONMENT=production`, and require user sessions with `REQUIRE_ADMIN_AUTH=true`.

Useful environment variables:

- `HOST` / `PORT`: bind address and port (defaults `127.0.0.1:8000`).
- `DATABASE_URL`: SQLAlchemy URL. Defaults to `${IMAGE2_DATA_DIR}/studio.db` (SQLite); use `postgresql+psycopg2://...` for production PostgreSQL.
- `IMAGE2_ALLOW_SQLITE_PRODUCTION`: explicit emergency opt-in for a single-node production deployment; production defaults to requiring PostgreSQL.
- `IMAGE2_DATA_DIR` or `IMAGE2_STATE_FILE`: legacy JSON state location and local runtime data directory.
- `IMAGE2_ENABLE_LEGACY_STATE`: enables the development-only legacy JSON compatibility path (defaults to `false` in production).
- `IMAGE2_SUB2API_BACKEND`: `database` (default) for tenant-scoped SQL connections/import jobs; `legacy`/`json` is an explicit local rollback only and is rejected in production.
- `IMAGE2_DB_ENCRYPTION_KEY`: Fernet key (or secret text) used to encrypt account access/refresh tokens in the database. Set this in a secret manager and keep it stable across restarts.
- `IMAGE2_STORAGE_BACKEND`: `local` (default) or `s3` for S3-compatible object storage.
- `IMAGE2_STORAGE_HEALTH_TIMEOUT_SECONDS`: bounded S3 readiness probe timeout (default 5 seconds).
- `IMAGE2_STORAGE_DIR`: local object directory when `IMAGE2_STORAGE_BACKEND=local`.
- `IMAGE2_S3_ENDPOINT`, `IMAGE2_S3_BUCKET`, `IMAGE2_S3_REGION`, `IMAGE2_S3_ACCESS_KEY`, `IMAGE2_S3_SECRET_KEY`: S3/MinIO/R2 settings.
- `IMAGE2_MAX_IMAGE_RESPONSE_BYTES`: maximum provider response bytes (default 20 MiB); `IMAGE2_MAX_ASSET_BYTES` applies the same boundary to uploads and durable objects.
- `IMAGE2_MAX_ASSET_BYTES`: maximum image/GLB size (default 20 MiB).
- `IMAGE2_MAX_USER_ASSETS` / `IMAGE2_MAX_USER_ASSET_BYTES`: per-user object count and cumulative byte quotas (defaults `5000` and `5 GiB`).
- `IMAGE2_RATE_LIMIT_PER_MINUTE`: request window limit (default 120).
- `IMAGE2_RATE_LIMIT_BACKEND` / `IMAGE2_RATE_LIMIT_REDIS_URL` / `IMAGE2_RATE_LIMIT_REDIS_PREFIX`: set the backend to `redis` with a shared Redis URL for multi-worker limits; the default `inprocess` adapter remains a bounded development fallback when Redis is unavailable.
- `IMAGE2_ACCOUNTS_BACKEND`: set to `database` to use the encrypted SQL account pool (production enables this automatically); local development otherwise keeps the legacy demo pool.
- `IMAGE2_ADMIN_TOKEN`: administrator Bearer token.
- `IMAGE2_SESSION_TTL_SECONDS`: user session lifetime (default 7 days).
- `CORS_ORIGINS`: comma-separated Studio origins in production.
- `SUB2API_MOCK=true`: use deterministic local Sub2API data for UI development.
- `IMAGE2API_UPSTREAM_URL`: optional compatible image2api base URL for image generation proxy routes.
- `IMAGE2API_UPSTREAM_TOKEN`: optional upstream Bearer token.
- `IMAGE2API_IMAGE_TIMEOUT_SECONDS`, `IMAGE2API_ACCOUNT_TIMEOUT_SECONDS`, `SUB2API_TIMEOUT_SECONDS`, `THREE_D_PROVIDER_TIMEOUT_SECONDS`, and `THREE_D_PROVIDER_POLL_SECONDS`: bounded upstream request/poll timeouts; invalid, negative, or excessive values are clamped by startup configuration.
- `SUB2API_ALLOWED_HOSTS`: comma-separated exact hostnames/IPs (or `*.example.com`) allowed for outbound Sub2API connections; required in production to prevent SSRF through the admin connection form.
- `IMAGE2_QUEUE_BACKEND`: `inprocess` for local development or `redis` for a multi-worker deployment. Production defaults to `redis` and rejects in-process workers unless `IMAGE2_ALLOW_INPROCESS_WORKERS=true` is explicitly set for an emergency single-node deployment.
- `IMAGE2_APP_MODE`: leave unset for the normal environment-aware selection (legacy compatibility app in development, dependency-injected modular app in production). `legacy` is a development/staging rollback only; production rejects it unless the explicitly named `IMAGE2_ALLOW_LEGACY_APP=true` emergency override is set.
- `IMAGE2_REDIS_URL` / `IMAGE2_REDIS_QUEUE`: Redis connection and queue key used by the production adapter. Redis is lazy-connected by workers, so credentials never appear in API responses or logs.
- `IMAGE2_WORKER_REGISTRY`: `module:attribute` registry factory loaded by the independent Redis worker; defaults to `backend.workers.compat_registry:create_registry`, whose Sub2API and 3D handlers use the database-backed services. Legacy JSON 3D jobs are rejected until migrated.
- `IMAGE2_JOB_MAX_ATTEMPTS`, `IMAGE2_JOB_TIMEOUT_SECONDS`, `IMAGE2_JOB_BACKOFF_SECONDS`: bounded retry, timeout, and exponential-backoff policy for queue jobs.
- `IMAGE2_PROVIDER_ALLOWED_HOSTS` / `IMAGE2_ALLOW_PRIVATE_OUTBOUND`: outbound allowlist and explicit private-network override for configured image/3D providers. When the override is off, configured hostnames are resolved before each provider request and private DNS answers are rejected. Sub2API uses its separate `SUB2API_ALLOWED_HOSTS` policy.
- `IMAGE2_REQUIRE_HTTPS` / `IMAGE2_CSRF_ENABLED`: production transport and browser-session protections. Terminate TLS at a reverse proxy and forward `X-Forwarded-Proto: https`.

## Public multi-user deployment

The database is the source of truth for users, sessions, accounts, works, assets, generation history, and 3D jobs. Image and model bytes are stored as objects; only hashes, MIME type, size, ownership, and an internal storage key are stored in SQL. Account access/refresh tokens and Sub2API connection credentials are encrypted at rest. Every work, asset, history record, 3D job, and download is filtered by the authenticated `user_id`; the administrator account pool is shared by authorized administrators.

Create an account through the workspace login dialog or the API:

```text
POST /api/auth/register  { email, password, name? }
POST /api/auth/login     { email, password }
POST /api/auth/logout
GET  /api/auth/me
```

The API returns an opaque bearer token and also sets an HttpOnly session cookie for same-origin asset previews. Tokens are stored as hashes in `auth_sessions`; passwords use PBKDF2 and are never logged. Do not expose `IMAGE2_ADMIN_TOKEN`, `IMAGE2_DB_ENCRYPTION_KEY`, upstream tokens, or S3 credentials to the browser.

For an existing `.image2-data/state.json`, first configure `IMAGE2_DB_ENCRYPTION_KEY`, start the service, and call `POST /api/admin/migrate-json` with the administrator credential. The migration is idempotent and reports counts only. The old JSON file remains a compatibility backup; new image bytes are written to object storage instead of JSON.

For an operator-controlled deployment, apply the database schema before
starting workers:

```powershell
python -m backend.db.migrate upgrade
python -m backend.db.migrate check
python -m backend.db.migrate migrate-legacy .image2-data/state.json --dry-run
python -m backend.db.migrate migrate-legacy .image2-data/state.json
```

The migration command uses `DATABASE_URL` and never writes it to
`alembic.ini`. Production startup requires the `0005_three_d_provider_job_id` Alembic head;
it does not call SQLAlchemy `create_all` or silently fall back to legacy JSON.

For public internet access, put the service behind HTTPS (reverse proxy or managed ingress), restrict `CORS_ORIGINS` to the real Studio origin, use PostgreSQL and S3/MinIO, apply network egress allowlists for Sub2API, and add a proxy/WAF rate limit for login, image generation, and asset upload routes. Local filesystem storage is suitable for development or a single persistent node only.

Start the API and Redis consumer as separate processes in multi-worker deployments:

```powershell
python -m backend.serve
python -m backend.workers.serve
```

The release checklist, dependency probes, scaling boundaries, and legacy-state
cutover procedure are collected in [docs/deployment.md](docs/deployment.md).
`docker-compose.yml` provides a reference PostgreSQL/Redis/MinIO/API/worker
topology; keep its required values in an operator-managed environment file
outside the repository.

The canonical service exposes `GET /health/live`, `GET /health/ready`, and
`GET /metrics` (Prometheus text format). Every response includes an
`X-Request-ID`; structured JSON request and audit logs redact credentials.
Run `npm run build` to validate the browser bundle and `npm run check` before
publishing a deployment artifact. CI installs the pinned `vite@8.2.0` and runs
`npm run build:vite`; offline development can use the dependency-free fallback.
The browser keeps tokens in memory/HttpOnly cookies and never writes them to
`localStorage` or generated assets.

## Current behavior

- The main workspace has a **生成图片** action. When `IMAGE2API_UPSTREAM_URL` is configured it calls `/v1/images/generations` (and `/v1/images/edits` for the reference-image mode); the AI assistant calls `/api/image-prompts/standardize`. Model, quantity, style, and aspect ratio are sent with the request. Without a provider it falls back to the local preview generator and labels the result as a local preview.
- Generated results are saved to the browser's IndexedDB-backed library. The **我的作品**, **收藏夹**, **历史记录**, and **下载管理** actions open the same library with view-specific filtering; favorite state and downloads work without requiring a server-side asset store. When served by the Python backend, lightweight work and history metadata is also synchronized to `/api/works` and `/api/history` when those routes are available.
- **风格迁移** reuses the compatible `/v1/images/edits` endpoint with the selected artwork as the source image. **局部重绘** now uploads the selected base image and PNG mask to the same edit endpoint. **AI 去背景** also reuses `/v1/images/edits`, requests `background=transparent` and `output_format=png`, and warns when the returned image has no detectable alpha channel; it is a generative approximation and may redraw the subject. **高清放大** performs an honest local 2x high-quality resample without consuming provider quota; it is not presented as AI super-resolution.
- **高级生成设置** forwards supported quality, background, and output-format values to the image provider. The batch toggle controls the requested output count, and the workflow steps move focus between image creation, editing, and 3D production.
- The browser library is partitioned by the authenticated user, restores server-backed works on login, records downloads, and filters the download view to items that were actually downloaded. History records can be deleted through `/api/history/{historyId}` or `/api/generation-history/{historyId}`.
- Example artwork is generated locally with Canvas so the workspace remains usable offline and contains no third-party media dependency.
- Image-to-3D uses the contract in `src/api/three-d-client.js`. The Python service exposes a local simulation by default with queue, progress, retry, cancel, and completion states; the frontend renders those states and only shows an asset link when a provider returns one.
- Configured 3D providers are polled until terminal state. A successful provider GLB/OBJ/FBX/STL response is downloaded into owned object storage, validated, and returned through an authenticated Studio download URL so an expiring provider link is not the durable asset.
- The preview panel uses the bundled Three.js viewer for durable model assets and clearly states when the local simulation completed without producing a model.

## Python backend

`backend/legacy_app.py` remains the development/rollback compatibility app;
production `backend.app:app` and `python -m backend.serve` use the modular
dependency-injected routers by default. `backend/main.py` is only a
compatibility alias; the legacy route families remain available during the
staged migration with database-backed Sub2API handlers:

- `/api/accounts` and `/api/me` for administrator account-pool operations. When `IMAGE2API_UPSTREAM_URL` and `IMAGE2API_UPSTREAM_TOKEN` are configured, account listing and refresh merge live `quota`, image-limit reset time, status, email, and usage metadata from the compatible upstream account pool.
- `/api/sub2api/servers/*` for Sub2API connections, safe remote-account metadata, and asynchronous imports. Password connections follow the compatible Sub2API flow (`/api/v1/auth/login`, `/api/v1/admin/groups`, `/api/v1/admin/accounts`). Credentials stay encrypted in the backend state and are never included in API responses.
- `/api/three-d/*` for capabilities and queued/running/succeeded/failed/cancelled jobs. The default provider is an explicit local simulation; it does not claim to produce a downloadable GLB.
- `/api/works`, `/api/history`, `/api/generation-history`, and `/api/assets` for bounded work metadata, generation history, and source-asset metadata. History records can be deleted through the matching `DELETE` routes. `DELETE /api/assets/{assetId}` removes an owned asset and its object only when no work, history record, or 3D job references it; referenced assets return `409 asset_in_use`. Administrators can inspect or explicitly clean orphaned objects through `/api/admin/storage/orphans`. Image pixels larger than the configured metadata limit are represented by a safe digest rather than retained in state.
- `/v1/images/generations`, `/v1/images/edits`, and `/api/image-prompts/standardize` when `IMAGE2API_UPSTREAM_URL` is configured. These routes forward JSON or multipart requests to a trusted compatible image2api service; they return a clear `image_provider_not_configured` error otherwise.
- `accounts.html` is a separate administrator account-pool console with search, filters, metrics, batch refresh/delete, import, edit, and masked export. Complete account tokens are never returned by the public API; stable account IDs are used for refresh, update, and delete.
- The account-pool import dialog also supports importing selected OpenAI OAuth accounts from a configured Sub2API server. The remote credential exchange and the asynchronous import run only on the administrator backend.

## Future 3D API contract

The pages set same-origin `window.IMAGE2_STUDIO_CONFIG` automatically when
served by the canonical FastAPI app. Image requests use `imageBaseUrl` when
supplied, otherwise the account-pool base URL; set `threeDBaseUrl` explicitly
only when using a separate provider endpoint.

```text
POST   /api/three-d/jobs
GET    /api/three-d/jobs/{jobId}
POST   /api/three-d/jobs/{jobId}/cancel
POST   /api/three-d/jobs/{jobId}/retry
GET    /api/assets/{assetId}/download?format=glb
```

The create payload contains `source_asset_id` and `options.quality`/`options.formats`. The expected status values are `queued`, `running`, `succeeded`, `failed`, and `cancelled`.

When a provider is selected, the bundled Three.js GLTF viewer is used automatically for a durable model asset. A separate viewer implementation can still be supplied by replacing `src/three-d-viewer.js` without changing the API contract.

## Account pool contract

The account-pool UI is available at `/accounts.html`. When opened from the Python service it connects to the same-origin backend; when opened as a standalone file it falls back to in-memory demo data. Imported Tokens are never written to `localStorage` or the exported report. In the administrator console, **连接设置** can verify an API endpoint and administrator token for the current page session. Neither value is written to browser storage; closing or reloading the page discards the typed token.

Set `window.IMAGE2_STUDIO_CONFIG = { accountPoolBaseUrl: "https://...", getAccessToken: async () => "..." }` before loading `src/accounts.js` to use a compatible administrator API:

```text
GET    /api/me                       { item: { role: "admin", name?: string } }
GET    /api/accounts
POST   /api/accounts                 { tokens: string[] }
DELETE /api/accounts                 { account_ids: string[] }
POST   /api/accounts/refresh         { account_ids: string[] }
POST   /api/accounts/update          { account_id, type, status, quota }
```

The configured token must be an administrator credential. The backend should enforce that authorization, retain secrets server-side, and restrict CORS to the Studio domain in production.

## Sub2API remote import

The remote import entry is located in the `accounts.html` import dialog. Configure it through the same administrator API, or point it to a dedicated compatible endpoint:

```js
window.IMAGE2_STUDIO_CONFIG = {
  accountPoolBaseUrl: "https://image2api.example.com",
  // Optional. A separate trusted IMAGE2 API adapter; defaults to accountPoolBaseUrl.
  sub2apiAdapterBaseUrl: "https://image2api.example.com",
  getAccessToken: async () => "administrator-session-or-api-key",
};
```

```text
GET    /api/sub2api/servers
POST   /api/sub2api/servers
POST   /api/sub2api/servers/{serverId}
DELETE /api/sub2api/servers/{serverId}
GET    /api/sub2api/servers/{serverId}/groups
GET    /api/sub2api/servers/{serverId}/accounts
POST   /api/sub2api/servers/{serverId}/import  { account_ids: string[] }
GET    /api/sub2api/servers/{serverId}/import
```

`accountPoolBaseUrl` and `sub2apiAdapterBaseUrl` must point to a trusted IMAGE2 API backend that exposes the routes above. Do not point either setting at a remote Sub2API server: the browser sends the administrator authorization header only to the trusted adapter. Create a connection with either `email` + `password` or `api_key`, together with `name`, `base_url`, and an optional `group_id`. Passwords and API Keys are sent only to the administrator backend, are cleared from the dialog after it closes, and are never written to browser storage. The account browser receives only safe account metadata and remote account IDs; it never receives remote OAuth access or refresh tokens.

Imports return an asynchronous job with status `pending`, `running`, `completed`, or `failed`. The page uses one-shot polling with capped retry backoff while a job is active, and it reloads the local account pool when a job launched in the current session reaches a terminal state. The task result includes processed, added, skipped, refreshed, and failed counts. Upstream error text is reduced to safe categories before it reaches the browser.

The remote account browser defaults to accounts that have a refresh token and no visible health warning. Operators can switch to refresh-token-only, attention-needed, or all-account views, refresh the remote list, and receive a confirmation for large or attention-needed batches. The UI intentionally does not expose cancel or retry controls because the compatible backend has no such endpoints.

The compatible `image2api` adapter rejects non-HTTP(S) remote URLs, embedded URL credentials, malformed ports, query strings, and fragments. It also rejects updating, deleting, or starting another import for a connection with a `pending` or `running` import job with HTTP `409`. These checks are enforced in the backend, not just the Studio UI. Deployments must still apply an outbound allowlist or equivalent SSRF policy appropriate to their network: private/LAN Sub2API hosts may be legitimate, so the adapter does not unconditionally block them.
# image2_to_3Dmodel
