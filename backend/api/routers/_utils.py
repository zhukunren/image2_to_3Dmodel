"""Shared HTTP-only adapter helpers."""

from __future__ import annotations

import ipaddress
import hmac
from typing import Any

from fastapi import HTTPException, Request

from ...context import AppContext, context_from_request


def resolve_context(request: Request, explicit: AppContext | None = None) -> AppContext:
    try:
        return explicit or context_from_request(request)
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail={"code": "context_unavailable", "error": str(exc)}) from exc


def bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    return token or request.cookies.get("image2_session", "").strip()


def _is_loopback(request: Request) -> bool:
    host = request.client.host.strip() if request.client else ""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


async def current_user(request: Request, context: AppContext, *, allow_anonymous: bool = True) -> dict[str, Any]:
    auth = context.service("auth")
    token = bearer(request)
    if token:
        admin_token = context.settings.admin_token
        if admin_token and hmac.compare_digest(token, admin_token):
            return auth.ensure_identity("legacy_admin", name=context.settings.admin_name, role="admin")
        user = auth.authenticate(token)
        if user:
            return user
        raise HTTPException(status_code=401, detail={"code": "invalid_session", "error": "session is invalid"})
    if (
        allow_anonymous
        and not context.settings.require_auth
        and context.settings.allow_dev_anonymous
        and _is_loopback(request)
    ):
        return auth.ensure_identity(context.settings.default_user_id, name="Local user")
    raise HTTPException(status_code=401, detail={"code": "authentication_required", "error": "authentication required"})


async def admin_user(request: Request, context: AppContext) -> dict[str, Any]:
    user = await current_user(request, context, allow_anonymous=False)
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail={"code": "admin_required", "error": "administrator access required"})
    return user


def not_found(code: str, message: str = "resource not found") -> HTTPException:
    return HTTPException(status_code=404, detail={"code": code, "error": message})


def conflict(code: str, message: str) -> HTTPException:
    return HTTPException(status_code=409, detail={"code": code, "error": message})


def audit(request: Request, event: str, *, actor_id: str | None = None, **fields: Any) -> None:
    """Write a bounded audit event without coupling routers to logging setup."""

    logger = getattr(getattr(request.app, "state", None), "audit_logger", None)
    record = getattr(logger, "record", None)
    if callable(record):
        record(event, actor_id=actor_id, request_id=getattr(request.state, "request_id", None), **fields)


__all__ = ["resolve_context", "bearer", "current_user", "admin_user", "not_found", "conflict", "audit"]
