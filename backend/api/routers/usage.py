"""Usage and quota HTTP adapter."""

from __future__ import annotations

from fastapi import APIRouter, Request

from ...context import AppContext
from ._utils import current_user, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(tags=["usage"])

    @router.get("/api/usage")
    @router.get("/api/quota")
    async def get_usage(request: Request):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        usage = ctx.service("history").usage(user["id"])
        usage["quota"] = ctx.settings.user_image_quota
        return usage

    @router.get("/api/me")
    async def me(request: Request):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        return {"user": ctx.service("auth").public_user(user)}

    return router


router = create_router()

__all__ = ["create_router", "router"]
