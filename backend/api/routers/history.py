"""Generation history HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from ...context import AppContext
from ._utils import audit, current_user, not_found, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(tags=["history"])

    async def _list(request: Request, limit: int = 100, offset: int = 0, status: str = "", type: str = ""):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        items, total = ctx.service("history").list(
            user["id"], status=status or None, history_type=type or None, limit=limit, offset=offset
        )
        return {
            "items": items,
            "history": items,
            "generation_history": items,
            "total": total,
        }

    @router.get("/api/history")
    async def list_history(request: Request, limit: int = 100, offset: int = 0, status: str = "", type: str = ""):
        return await _list(request, limit, offset, status, type)

    @router.get("/api/generation-history")
    async def list_generation_history(request: Request, limit: int = 100, offset: int = 0, status: str = "", type: str = ""):
        return await _list(request, limit, offset, status, type)

    @router.post("/api/history")
    @router.post("/api/generation-history")
    async def create_generation_history(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        item = ctx.service("history").upsert(payload, user["id"])
        audit(request, "history.create", actor_id=user.get("id"), history_id=item.get("id"))
        return {"history": item, "generation_history": item}

    @router.delete("/api/history/{history_id}")
    @router.delete("/api/generation-history/{history_id}")
    async def delete_generation_history(request: Request, history_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        item = ctx.service("history").delete(history_id, user["id"])
        if item is None:
            raise not_found("history_not_found")
        audit(request, "history.delete", actor_id=user.get("id"), history_id=history_id)
        return {"deleted": True, "history": item}

    return router


router = create_router()

__all__ = ["create_router", "router"]
