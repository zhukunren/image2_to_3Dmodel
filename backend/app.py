"""Canonical ASGI entry point for deployments.

The legacy ``python backend/main.py`` command remains available for local
development. Production servers should import ``backend.app:app`` so the
process manager owns worker and reload lifecycle decisions.
"""

from contextlib import asynccontextmanager
import asyncio
import inspect
import os
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from .api.routes import register_modular_routes
from .config import Settings
from .context import AppContext
from .frontend_static import register_frontend
from .ops.middleware import install_observability
from .ops.security import create_rate_limiter
from .workers.recovery import recover_stale_jobs


# Loaded only for development/explicit rollback. Importing the legacy module
# constructs its own database and compatibility state, which must not happen
# as a side effect of a production modular worker import.
legacy_app: FastAPI | None = None


def _load_legacy_app() -> FastAPI:
    global legacy_app
    if legacy_app is None:
        from .legacy_app import app as loaded

        legacy_app = loaded
    return legacy_app


def create_modular_app(context: AppContext) -> FastAPI:
    """Create the dependency-injected application used during route migration.

    Development keeps the compatibility app as a rollback surface, while the
    production default is selected below without importing ``backend.main``.
    Tests and staged migrations can construct this factory with an explicit
    context and inject only the dependencies they need.
    """

    if not isinstance(context, AppContext):
        raise TypeError("create_modular_app requires an AppContext")

    limiter = create_rate_limiter(
        backend=context.settings.rate_limit_backend,
        limit=context.settings.rate_limit_per_minute,
        redis_url=context.settings.rate_limit_redis_url,
        redis_prefix=context.settings.rate_limit_redis_prefix,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            yield
        finally:
            close_limiter = getattr(limiter, "close", None)
            if close_limiter is not None:
                result = close_limiter()
                if inspect.isawaitable(result):
                    await result
            executor = context.task_executor
            cancel_all = getattr(executor, "cancel_all", None)
            if cancel_all is not None:
                result = cancel_all()
                if hasattr(result, "__await__"):
                    await result
            shutdown = getattr(executor, "shutdown", None)
            if shutdown is not None:
                result = shutdown()
                if hasattr(result, "__await__"):
                    await result
            context.close()

    modular = FastAPI(title="IMAGE2 Studio", version="0.1.0", lifespan=lifespan)
    modular.state.image2_context = context
    modular.add_middleware(
        CORSMiddleware,
        allow_origins=context.settings.configured_origins(),
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Accept", "Authorization", "Content-Type", "Idempotency-Key", "X-Request-ID"],
    )
    @modular.middleware("http")
    async def modular_security(request: Request, call_next):
        settings = context.settings
        # Liveness is an in-process probe used by the orchestrator before a
        # reverse proxy can attach its trusted forwarded-proto header. Keep
        # that endpoint reachable over the pod network; all user-facing and
        # readiness traffic still requires HTTPS in production.
        if settings.require_https and settings.environment == "production" and request.url.path != "/health/live":
            forwarded = request.headers.get("x-forwarded-proto", request.url.scheme).split(",", 1)[0].strip().lower()
            if forwarded != "https":
                return JSONResponse(status_code=400, content={"detail": {"code": "https_required", "error": "生产环境必须通过 HTTPS 访问"}})

        mutating = request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}
        origin = request.headers.get("origin", "").strip().rstrip("/")
        if settings.csrf_enabled and mutating and origin and request.cookies.get("image2_session"):
            configured = set(settings.configured_origins())
            forwarded = request.headers.get("x-forwarded-proto", request.url.scheme).split(",", 1)[0].strip().lower()
            host = request.headers.get("host", "").strip()
            same_origin = origin == f"{forwarded}://{host}".rstrip("/")
            if not same_origin and origin not in configured:
                return JSONResponse(status_code=403, content={"detail": {"code": "csrf_origin_rejected", "error": "请求来源未被允许"}})

        if request.url.path.startswith(("/api/auth/", "/api/assets/upload", "/v1/images/", "/api/images/", "/api/image-prompts/", "/api/admin/", "/api/accounts", "/api/sub2api/", "/api/three-d/")):
            address = request.client.host if request.client else "unknown"
            bucket = "/".join(request.url.path.strip("/").split("/")[:4])
            rate_result = limiter.allow(f"{address}:{bucket}")
            if inspect.isawaitable(rate_result):
                rate_result = await rate_result
            allowed, retry_after = rate_result
            if not allowed:
                return JSONResponse(status_code=429, content={"detail": {"code": "rate_limited", "error": "请求过于频繁，请稍后再试"}}, headers={"Retry-After": str(retry_after)})

        maximum = settings.max_asset_bytes + 1024 * 1024 if request.url.path.startswith("/api/assets") or request.url.path.endswith("/v1/images/edits") else settings.max_body_bytes
        content_length = request.headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > maximum:
                    return JSONResponse(status_code=413, content={"detail": {"code": "request_too_large", "error": "请求体过大"}})
            except ValueError:
                return JSONResponse(status_code=400, content={"detail": {"code": "invalid_content_length", "error": "请求长度无效"}})
        received = 0
        original_receive = request._receive

        async def limited_receive():
            nonlocal received
            message = await original_receive()
            if message.get("type") == "http.request":
                received += len(message.get("body") or b"")
                if received > maximum:
                    raise HTTPException(status_code=413, detail={"code": "request_too_large", "error": "请求体过大"})
            return message

        request._receive = limited_receive
        return await call_next(request)

    context.metrics = install_observability(modular, readiness=lambda: _modular_readiness(context))
    # Services and independent workers use the same context-level audit seam;
    # attach the ASGI logger after middleware setup so request IDs are carried
    # for HTTP calls while worker calls remain valid without a Request object.
    context.audit_logger = modular.state.audit_logger

    @modular.exception_handler(RequestValidationError)
    async def modular_validation_error(_: Request, __: RequestValidationError):
        return JSONResponse(status_code=400, content={"detail": {"code": "invalid_json", "error": "请求 JSON 或字段格式无效"}})

    @modular.exception_handler(PermissionError)
    async def modular_permission_error(_: Request, __: PermissionError):
        return JSONResponse(status_code=404, content={"detail": {"code": "resource_not_found", "error": "请求的资源不存在"}})

    @modular.exception_handler(ValueError)
    async def modular_value_error(_: Request, exc: ValueError):
        return JSONResponse(status_code=400, content={"detail": {"code": "invalid_request", "error": str(exc)[:240] or "请求无效"}})

    @modular.exception_handler(Exception)
    async def modular_unexpected_error(_: Request, __: Exception):
        return JSONResponse(status_code=500, content={"detail": {"code": "internal_error", "error": "服务端发生未预期错误"}})

    @modular.get("/api/health", include_in_schema=False)
    async def compatibility_health():
        """Keep the historical health path while probes use standard paths."""

        return await _modular_readiness(context)

    register_modular_routes(modular, context)
    register_frontend(modular, context.settings.root)
    return modular


async def _modular_readiness(context: AppContext) -> dict[str, Any]:
    errors: list[str] = []
    database = context.database
    if database is None:
        errors.append("database_unavailable")
    else:
        try:
            with database.engine.connect() as connection:
                connection.exec_driver_sql("SELECT 1")
        except Exception:
            errors.append("database_unavailable")
    storage = context.object_storage
    if storage:
        try:
            storage_probe = await asyncio.wait_for(
                asyncio.to_thread(storage.health_check, timeout_seconds=context.settings.storage_health_timeout_seconds),
                timeout=context.settings.storage_health_timeout_seconds + 0.5,
            )
        except Exception:
            storage_probe = {"healthy": False, "backend": getattr(storage, "backend", "unavailable"), "error": "storage_unavailable"}
    else:
        storage_probe = {"healthy": False, "backend": "unavailable"}
    if not storage_probe.get("healthy"):
        errors.append("storage_unavailable")
    queue_probe: dict[str, Any] = {"healthy": True, "executor": "unconfigured"}
    executor = context.task_executor
    if executor is not None:
        try:
            health_async = getattr(executor, "health_async", None)
            if callable(health_async):
                queue_probe = dict(await health_async())
            else:
                queue_probe = dict(executor.health())
            queue = getattr(executor, "queue", None)
            depth = getattr(queue, "depth", None)
            if depth is not None:
                value = depth()
                if hasattr(value, "__await__"):
                    value = await value
                queue_probe["queue_depth"] = int(value)
        except Exception:
            queue_probe = {"healthy": False, "executor": executor.__class__.__name__}
    if not queue_probe.get("healthy", False):
        errors.append("queue_unavailable")
    metrics = context.metrics
    if metrics is not None:
        try:
            depth = queue_probe.get("queue_depth")
            if depth is not None:
                metrics.set("image2_worker_queue_depth", float(depth))
            metrics.set("image2_worker_healthy", 1.0 if queue_probe.get("healthy", False) else 0.0)
            if "dead_lettered" in queue_probe:
                metrics.set("image2_worker_dead_lettered", float(queue_probe.get("dead_lettered") or 0))
            if "dead_letter_depth" in queue_probe:
                metrics.set("image2_worker_dead_letter_depth", float(queue_probe.get("dead_letter_depth") or 0))
        except Exception:
            pass
    status = {
        "status": "ok" if not errors else "degraded",
        "service": "image2-studio",
        "storage_probe": storage_probe,
        "queue": queue_probe,
    }
    if errors:
        status.update({"error": "required_dependency_unavailable", "dependencies": errors})
    return status

def _default_app() -> FastAPI:
    """Select the runtime app without breaking the legacy development alias.

    Development keeps the exact legacy object so existing local integrations
    and compatibility tests remain valid. Production defaults to the
    dependency-injected app and therefore performs the database/schema gate at
    import time, which makes an invalid deployment fail before workers accept
    traffic. ``IMAGE2_APP_MODE=legacy`` is an explicit, temporary rollback
    switch for controlled migrations.
    """

    mode = os.getenv("IMAGE2_APP_MODE", "").strip().lower()
    settings = Settings.from_env()
    settings.validate()
    legacy_override = os.getenv("IMAGE2_ALLOW_LEGACY_APP", "false").strip().lower() in {"1", "true", "yes", "on"}
    if settings.environment == "production" and mode == "legacy" and not legacy_override:
        raise RuntimeError("legacy compatibility app is disabled in production; use the modular ASGI app")
    if mode == "legacy" or (not mode and settings.environment != "production"):
        return _load_legacy_app()
    context = AppContext.from_settings(settings, initialize_database=False)
    # Resolve abandoned SQL jobs before the API starts accepting traffic. The
    # distributed worker performs the same bounded recovery, but doing this at
    # API startup closes the window where readiness could expose stale
    # ``running`` rows after an unclean worker restart.
    recover_stale_jobs(context.database, timeout_seconds=settings.job_timeout_seconds)
    return create_modular_app(context)


app = _default_app()

__all__ = ["app", "legacy_app", "create_modular_app"]
