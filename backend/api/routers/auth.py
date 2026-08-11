"""Authentication HTTP adapter."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request, Response

from ...context import AppContext
from ...services.auth_service import AuthenticationError
from ._utils import audit, bearer, current_user, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/auth", tags=["auth"])

    @router.post("/register")
    async def register(request: Request, response: Response, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        service = ctx.service("auth")
        try:
            user = service.register(payload.get("email", ""), payload.get("password", ""), name=payload.get("name"))
            stored = service.users.get_by_email(str(payload.get("email", "")).strip().lower()) or user
            result = service.issue_session(stored)
            audit(request, "auth.register", actor_id=user.get("id"), email=user.get("email"))
        except AuthenticationError as exc:
            code = str(exc)
            status = 409 if code == "email_already_registered" else 400
            raise HTTPException(status_code=status, detail={"code": code, "error": "registration failed"}) from exc
        response.set_cookie("image2_session", result["access_token"], max_age=ctx.settings.session_ttl_seconds, httponly=True, samesite="lax", secure=ctx.settings.environment == "production", path="/")
        return result

    @router.post("/login")
    async def login(request: Request, response: Response, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        service = ctx.service("auth")
        try:
            result = service.login(payload.get("email", ""), payload.get("password", ""))
            audit(request, "auth.login", actor_id=result.get("user", {}).get("id"), email=result.get("user", {}).get("email"))
        except AuthenticationError as exc:
            raise HTTPException(status_code=401, detail={"code": str(exc), "error": "invalid credentials"}) from exc
        response.set_cookie("image2_session", result["access_token"], max_age=ctx.settings.session_ttl_seconds, httponly=True, samesite="lax", secure=ctx.settings.environment == "production", path="/")
        return result

    @router.post("/logout")
    async def logout(request: Request, response: Response):
        ctx = resolve_context(request, context)
        token = bearer(request)
        user = await current_user(request, ctx, allow_anonymous=False) if token else None
        ctx.service("auth").logout(token)
        audit(request, "auth.logout", actor_id=user.get("id") if user else None)
        response.delete_cookie("image2_session")
        return {"ok": True}

    @router.get("/me")
    async def me(request: Request):
        ctx = resolve_context(request, context)
        user = await current_user(request, ctx)
        return {"user": ctx.service("auth").public_user(user)}

    return router


router = create_router()

__all__ = ["create_router", "router"]
