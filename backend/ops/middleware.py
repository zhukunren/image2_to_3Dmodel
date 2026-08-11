"""FastAPI middleware and probe endpoints for production operation."""

from __future__ import annotations

import logging
import time
from typing import Any, Awaitable, Callable
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from .observability import AuditLogger, MetricsRegistry, configure_json_logging


def install_observability(
    app: FastAPI,
    *,
    metrics: MetricsRegistry | None = None,
    readiness: Callable[[], Awaitable[dict[str, Any]] | dict[str, Any]] | None = None,
    logger: logging.Logger | None = None,
) -> MetricsRegistry:
    """Install request IDs, structured request metrics, and health probes."""

    registry = metrics or MetricsRegistry()
    log = logger or logging.getLogger("image2.http")
    audit = AuditLogger()
    configure_json_logging()
    app.state.metrics_registry = registry
    app.state.audit_logger = audit

    @app.middleware("http")
    async def request_observability(request: Request, call_next):
        request_id = request.headers.get("x-request-id", "").strip()[:160] or uuid4().hex
        request.state.request_id = request_id
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
        except Exception:
            registry.inc("image2_http_requests", labels={"method": request.method, "path": _metric_path(request.url.path), "status": "500"})
            raise
        finally:
            elapsed = time.perf_counter() - started
            path = _metric_path(request.url.path)
            registry.inc("image2_http_requests", labels={"method": request.method, "path": path, "status": str(status)})
            registry.observe("image2_http_request_duration_seconds", elapsed, labels={"method": request.method, "path": path})
            log.info(
                "http_request",
                extra={
                    "request_id": request_id,
                    "fields": {"method": request.method, "path": path, "status": status, "duration_ms": round(elapsed * 1000, 3)},
                },
            )
        response.headers["X-Request-ID"] = request_id
        response.headers.setdefault("Cache-Control", "no-store" if request.url.path.startswith("/api") else "public, max-age=60")
        if request.url.path.startswith("/api"):
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    @app.get("/health/live", include_in_schema=False)
    async def liveness_probe():
        return {"status": "ok", "service": "image2-studio"}

    @app.get("/health/ready", include_in_schema=False)
    async def readiness_probe():
        if readiness is None:
            return {"status": "ok", "service": "image2-studio"}
        value = readiness()
        if hasattr(value, "__await__"):
            value = await value  # type: ignore[misc]
        if isinstance(value, dict) and value.get("status") not in {None, "ok"}:
            return JSONResponse(status_code=503, content=value)
        return value

    @app.get("/metrics", include_in_schema=False)
    async def metrics_probe():
        return PlainTextResponse(registry.render_prometheus(), media_type="text/plain; version=0.0.4; charset=utf-8")

    return registry


def _metric_path(path: str) -> str:
    # Keep labels bounded and avoid high-cardinality IDs in Prometheus.
    parts = [part for part in str(path or "").split("/") if part]
    normalized = []
    for part in parts:
        if len(part) > 32 or (part.startswith(("job_", "asset_", "work_", "history_", "user_")) and any(char.isdigit() for char in part)):
            normalized.append(":id")
        else:
            normalized.append(part[:48])
    return "/" + "/".join(normalized) if normalized else "/"


__all__ = ["install_observability"]
