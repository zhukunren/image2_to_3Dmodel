"""3D job HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from ...context import AppContext
from ._utils import audit, current_user, not_found, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/three-d", tags=["three-d"])

    @router.get("/capabilities")
    async def capabilities(request: Request):
        ctx = resolve_context(request, context)
        await current_user(request, ctx)
        return ctx.extensions.get("three_d_capabilities", {"enabled": ctx.settings.three_d_enabled, "formats": ["glb", "obj", "fbx", "stl"]})

    @router.post("/jobs")
    async def create_job(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        idempotency_key = request.headers.get("idempotency-key") or payload.get("idempotency_key")
        job = ctx.service("three_d").create(payload, user_id=user["id"], idempotency_key=idempotency_key)
        audit(request, "three_d.create", actor_id=user.get("id"), job_id=job.get("id"))
        return {"job": job}

    @router.get("/jobs/{job_id}")
    async def get_job(request: Request, job_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        job = ctx.service("three_d").get(job_id, user["id"])
        if job is None:
            raise not_found("job_not_found")
        audit(request, "three_d.get", actor_id=user.get("id"), job_id=job_id)
        return {"job": job}

    @router.post("/jobs/{job_id}/cancel")
    async def cancel_job(request: Request, job_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        job = ctx.service("three_d").cancel(job_id, user["id"])
        if job is None:
            raise not_found("job_not_found")
        audit(request, "three_d.cancel", actor_id=user.get("id"), job_id=job_id)
        return {"job": job}

    @router.post("/jobs/{job_id}/retry")
    async def retry_job(request: Request, job_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        job = ctx.service("three_d").retry(job_id, user["id"])
        if job is None:
            raise not_found("job_not_found")
        audit(request, "three_d.retry", actor_id=user.get("id"), job_id=job_id)
        return {"job": job}

    return router


router = create_router()

__all__ = ["create_router", "router"]
