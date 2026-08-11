"""Account management HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Request

from ...context import AppContext
from ._utils import admin_user, audit, not_found, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/accounts", tags=["accounts"])

    @router.get("")
    async def list_accounts(request: Request, limit: int = 100, offset: int = 0):
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        items = ctx.service("account").list(user["id"], limit=limit, offset=offset)
        return {"items": items, "accounts": items, "total": len(items)}

    @router.post("")
    async def create_accounts(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        values = payload.get("accounts", payload.get("items", payload if isinstance(payload, list) else [payload]))
        if not isinstance(values, list):
            values = [values]
        items = ctx.service("account").upsert_many((item for item in values if isinstance(item, dict)), user["id"])
        audit(request, "account.create", actor_id=user.get("id"), count=len(items))
        return {"items": items, "accounts": items}

    @router.delete("")
    async def delete_accounts(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        ids = payload.get("ids", payload.get("account_ids", payload.get("accountIds", [])))
        if isinstance(ids, str):
            ids = [ids]
        items = ctx.service("account").delete_many(ids if isinstance(ids, list) else [], user["id"])
        audit(request, "account.delete", actor_id=user.get("id"), count=len(items))
        return {"deleted": items, "count": len(items)}

    @router.post("/update")
    async def update_account(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        account_id = str(payload.get("id", payload.get("account_id", "")))
        if not account_id:
            raise not_found("account_not_found")
        payload = dict(payload)
        payload["id"] = account_id
        account = ctx.service("account").upsert(payload, user["id"])
        audit(request, "account.update", actor_id=user.get("id"), account_id=account_id)
        return {"account": account}

    @router.post("/refresh")
    async def refresh_accounts(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        items = ctx.service("account").list(user["id"])
        audit(request, "account.refresh", actor_id=user.get("id"), count=len(items))
        return {"items": items, "accounts": items}

    return router


router = create_router()

__all__ = ["create_router", "router"]
