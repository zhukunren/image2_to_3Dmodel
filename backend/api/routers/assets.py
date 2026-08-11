"""Asset HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, File, Request, UploadFile
from fastapi.responses import Response

from ...context import AppContext
from ._utils import audit, current_user, not_found, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/assets", tags=["assets"])

    @router.get("")
    async def list_assets(request: Request, limit: int = 100, offset: int = 0):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        service = ctx.service("asset")
        items = service.list(user["id"], limit=limit, offset=offset)
        return {"items": items, "assets": items, "total": service.count(user["id"])}

    @router.post("")
    async def create_asset(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        return {"asset": ctx.service("asset").upsert_metadata(payload, user["id"])}

    @router.post("/upload")
    async def upload_asset(
        request: Request,
        file: UploadFile = File(...),
        kind: str = "image",
        work_id: str = "",
    ):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        raw = await file.read(ctx.settings.max_asset_bytes + 1)
        if len(raw) > ctx.settings.max_asset_bytes:
            return Response(status_code=413, content='{"detail":{"code":"asset_too_large","error":"asset too large"}}', media_type="application/json")
        asset = ctx.service("asset").put_bytes(
            raw,
            user_id=user["id"],
            kind=kind,
            mime_type=file.content_type or "application/octet-stream",
            metadata={"filename": file.filename or ""},
            work_id=work_id or None,
        )
        return {"asset": asset}

    @router.get("/{asset_id}")
    async def get_asset(request: Request, asset_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        item = ctx.service("asset").get(asset_id, user["id"])
        if item is None:
            raise not_found("asset_not_found")
        return {"asset": item}

    @router.get("/{asset_id}/content")
    async def get_asset_content(request: Request, asset_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        try:
            body, content_type = ctx.service("asset").content(asset_id, user["id"])
        except FileNotFoundError as exc:
            raise not_found("asset_not_found") from exc
        return Response(content=body, media_type=content_type or "application/octet-stream")

    @router.get("/{asset_id}/download")
    async def download_asset(request: Request, asset_id: str, format: str = "glb"):
        return await get_asset_content(request, asset_id)

    @router.delete("/{asset_id}")
    async def delete_asset(request: Request, asset_id: str):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        result = ctx.service("asset").delete(asset_id, user["id"])
        if result is None:
            raise not_found("asset_not_found")
        audit(request, "asset.delete", actor_id=user.get("id"), asset_id=asset_id, deleted=bool(result.get("deleted", False)))
        return result

    return router


router = create_router()

__all__ = ["create_router", "router"]
