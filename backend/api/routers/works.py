"""Work/library HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from ...context import AppContext
from ._utils import audit, current_user, not_found, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/works", tags=["works"])

    @router.get("")
    async def list_works(request: Request, limit: int = 100, offset: int = 0, favorite: bool | None = None, q: str = ""):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        items, total = ctx.service("work").list(user["id"], favorite=favorite, query=q, limit=limit, offset=offset)
        return {"items": items, "works": items, "total": total}

    @router.get("/{work_id}")
    async def get_work(request: Request, work_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        item = ctx.service("work").get(work_id, user["id"])
        if item is None:
            raise not_found("work_not_found")
        return {"work": item}

    @router.post("")
    async def create_work(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        item = ctx.service("work").upsert(payload, user["id"])
        audit(request, "work.create", actor_id=user.get("id"), work_id=item.get("id"))
        return {"work": item}

    @router.patch("/{work_id}")
    async def patch_work(request: Request, work_id: str, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        body = dict(payload)
        body["id"] = work_id
        try:
            item = ctx.service("work").upsert(body, user["id"])
            audit(request, "work.update", actor_id=user.get("id"), work_id=work_id)
        except PermissionError as exc:
            raise not_found("work_not_found") from exc
        return {"work": item}

    @router.patch("")
    async def patch_work_by_body(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        work_id = str(payload.get("id") or payload.get("work_id") or "")
        if not work_id:
            raise not_found("work_not_found")
        return await patch_work(request, work_id, payload)

    @router.post("/{work_id}/favorite")
    async def favorite_work(request: Request, work_id: str, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        payload = dict(payload)
        payload["favorite"] = bool(payload.get("favorite", True))
        return await patch_work(request, work_id, payload)

    @router.delete("/{work_id}")
    async def delete_work(request: Request, work_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        item = ctx.service("work").delete(work_id, user["id"])
        if item is None:
            raise not_found("work_not_found")
        audit(request, "work.delete", actor_id=user.get("id"), work_id=work_id)
        return {"deleted": True, "work": item}

    return router


router = create_router()

__all__ = ["create_router", "router"]
