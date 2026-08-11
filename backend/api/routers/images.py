"""Image API HTTP adapter."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, UploadFile

from ...context import AppContext
from ._utils import audit, current_user, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(tags=["images"])

    async def _generate(request: Request, payload: dict[str, Any]):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        try:
            result = await ctx.service("image").generate(payload, user_id=user["id"])
            outputs = len(result.get("data", [])) if isinstance(result, dict) and isinstance(result.get("data"), list) else 0
            audit(request, "image.generate", actor_id=user.get("id"), operation=payload.get("operation", "image"), outputs=outputs)
            return result
        except RuntimeError as exc:
            ctx.service("image").record_failure(user["id"])
            audit(request, "image.failure", actor_id=user.get("id"), code=str(exc)[:120])
            code = str(exc).strip()[:120] or "image_provider_failed"
            raise HTTPException(status_code=503, detail={"code": code, "error": "图片服务暂时不可用"}) from exc
        except Exception:
            ctx.service("image").record_failure(user["id"])
            audit(request, "image.failure", actor_id=user.get("id"), code="unexpected_error")
            raise

    @router.post("/v1/images/generations")
    async def generate_images(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        return await _generate(request, payload)

    @router.post("/api/images/generations")
    async def generate_images_alias(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        return await _generate(request, payload)

    @router.post("/v1/images/edits")
    async def edit_images(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        # The compatible client sends multipart files. Keep the JSON form
        # usable for contract tests and provider adapters that accept encoded
        # image references, while bounding uploaded bytes before orchestration.
        if request.headers.get("content-type", "").lower().startswith("multipart/"):
            form = await request.form()
            is_upload = lambda value: isinstance(value, UploadFile) or (hasattr(value, "read") and hasattr(value, "filename"))
            body = {key: value for key, value in form.items() if not is_upload(value)}
            images = form.getlist("image")
            image_files: list[dict[str, Any]] = []
            for item in images:
                if not is_upload(item):
                    continue
                raw = await item.read(ctx.settings.max_asset_bytes + 1)
                if len(raw) > ctx.settings.max_asset_bytes:
                    raise HTTPException(status_code=413, detail={"code": "asset_too_large", "error": "asset too large"})
                image_files.append({"filename": item.filename or "image.bin", "content_type": item.content_type or "application/octet-stream", "bytes": raw})
            mask = form.get("mask")
            if is_upload(mask):
                raw = await mask.read(ctx.settings.max_asset_bytes + 1)
                if len(raw) > ctx.settings.max_asset_bytes:
                    raise HTTPException(status_code=413, detail={"code": "asset_too_large", "error": "asset too large"})
                body["mask_file"] = {"filename": mask.filename or "mask.bin", "content_type": mask.content_type or "application/octet-stream", "bytes": raw}
            body["image_files"] = image_files
        else:
            body = dict(payload)
        body["operation"] = "edit"
        return await _generate(request, body)

    @router.post("/api/image-prompts/standardize")
    async def standardize_image_prompt(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        prompt = str(payload.get("prompt", "")).strip()
        if not prompt:
            raise HTTPException(status_code=400, detail={"code": "invalid_prompt", "error": "prompt 不能为空"})
        provider = ctx.extensions.get("image_provider_client")
        if provider is not None and hasattr(provider, "standardize"):
            try:
                args = {"input": prompt[:4000], "category": str(payload.get("category") or "auto"), "mode": str(payload.get("mode") or "generate")}
                result = await asyncio.to_thread(provider.standardize, args)
                if hasattr(result, "__await__"):
                    result = await result
                ctx.audit_provider(
                    "image2api",
                    "standardize",
                    "succeeded",
                    user_id=user.get("id"),
                    request_id=getattr(request.state, "request_id", None),
                )
                return result if isinstance(result, dict) else {"result": result}
            except RuntimeError as exc:
                ctx.audit_provider(
                    "image2api",
                    "standardize",
                    "failed",
                    error_code=_provider_error_code(exc),
                    status_code=getattr(exc, "status_code", None),
                    user_id=user.get("id"),
                    request_id=getattr(request.state, "request_id", None),
                )
                raise HTTPException(status_code=503, detail={"code": str(exc)[:120] or "image_provider_unavailable", "error": "图片服务暂时不可用"}) from exc
        return {"prompt": prompt}

    @router.get("/v1/models")
    async def list_image_models(request: Request):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        provider = ctx.extensions.get("image_provider_client")
        if provider is not None and hasattr(provider, "models") and ctx.settings.image2api_upstream_url:
            try:
                result = await asyncio.to_thread(provider.models)
                if hasattr(result, "__await__"):
                    result = await result
                if isinstance(result, dict):
                    ctx.audit_provider(
                        "image2api",
                        "models",
                        "succeeded",
                        user_id=user.get("id"),
                        request_id=getattr(request.state, "request_id", None),
                    )
                    return result
            except RuntimeError as exc:
                ctx.audit_provider(
                    "image2api",
                    "models",
                    "failed",
                    error_code=_provider_error_code(exc),
                    status_code=getattr(exc, "status_code", None),
                    user_id=user.get("id"),
                    request_id=getattr(request.state, "request_id", None),
                )
                raise HTTPException(status_code=503, detail={"code": str(exc)[:120] or "image_provider_unavailable", "error": "图片服务暂时不可用"}) from exc
        return {"object": "list", "data": ctx.extensions.get("image_models", [{"id": "gpt-image-2", "object": "model", "owned_by": "image2-studio"}])}

    return router


router = create_router()


def _provider_error_code(error: Exception) -> str:
    code = getattr(error, "code", None)
    if isinstance(code, str) and code and all(char.isalnum() or char in "._-" for char in code):
        return code[:120]
    lowered = str(error).lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "image_provider_timed_out"
    if "url" in lowered or "outbound" in lowered:
        return "image_provider_url_rejected"
    return "image_provider_failed"

__all__ = ["create_router", "router"]
