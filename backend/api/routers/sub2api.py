"""Tenant-scoped Sub2API HTTP adapter.

The router owns validation, authentication, and response compatibility only.
Connection metadata, encrypted credentials, and import-job transitions live in
``Sub2APIService`` and its repositories.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from ...context import AppContext
from ._utils import admin_user, resolve_context


def _failure(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status_code=status, detail={"code": code, "error": message})


def _audit(request: Request, event: str, actor_id: str, **fields: Any) -> None:
    logger = getattr(getattr(request.app, "state", None), "audit_logger", None)
    if logger is not None:
        logger.record(event, actor_id=actor_id, request_id=getattr(request.state, "request_id", None), **fields)


def _with_latest_import(service: Any, user_id: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Preserve the legacy ``server.import_job`` response field.

    The database keeps import jobs in a separate table. Joining the latest
    tenant-scoped row at the HTTP boundary keeps the old browser contract
    without denormalizing mutable job state into the server record.
    """

    return [
        {
            **item,
            "import_job": service.latest_import(str(item.get("id") or ""), user_id),
        }
        for item in items
    ]


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/sub2api", tags=["sub2api"])

    @router.get("/servers")
    async def list_servers(request: Request, limit: int = 100, offset: int = 0):
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        service = ctx.service("sub2api")
        items = _with_latest_import(service, user["id"], service.list_servers(user["id"], limit=limit, offset=offset))
        return {"items": items, "servers": items, "total": len(items)}

    @router.post("/servers")
    async def create_server(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        try:
            server = ctx.service("sub2api").create_server(payload, user["id"])
        except ValueError as exc:
            raise _failure(400, "remote_host_not_allowed", "Sub2API 地址不符合安全策略") from exc
        except RuntimeError as exc:
            raise _failure(503, "credential_storage_unavailable", "无法安全保存 Sub2API 凭据") from exc
        _audit(request, "sub2api.server_created", user["id"], server_id=server.get("id"))
        service = ctx.service("sub2api")
        return {"server": {**server, "import_job": service.latest_import(server["id"], user["id"])}, "servers": _with_latest_import(service, user["id"], service.list_servers(user["id"]))}

    @router.post("/servers/{server_id}")
    async def update_server(server_id: str, request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        try:
            server = ctx.service("sub2api").update_server(server_id, payload, user["id"])
        except ValueError as exc:
            raise _failure(400, "remote_host_not_allowed", "Sub2API 地址不符合安全策略") from exc
        except RuntimeError as exc:
            if str(exc) == "import_in_progress":
                raise _failure(409, "import_in_progress", "导入任务正在运行") from exc
            raise _failure(503, "credential_storage_unavailable", "无法安全保存 Sub2API 凭据") from exc
        if server is None:
            raise _failure(404, "server_not_found", "未找到 Sub2API 连接")
        _audit(request, "sub2api.server_updated", user["id"], server_id=server.get("id"))
        service = ctx.service("sub2api")
        return {"server": {**server, "import_job": service.latest_import(server["id"], user["id"])}, "servers": _with_latest_import(service, user["id"], service.list_servers(user["id"]))}

    @router.delete("/servers/{server_id}")
    async def delete_server(server_id: str, request: Request):
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        try:
            server = ctx.service("sub2api").delete_server(server_id, user["id"])
        except RuntimeError as exc:
            raise _failure(409, "import_in_progress", "导入任务正在运行") from exc
        if server is None:
            raise _failure(404, "server_not_found", "未找到 Sub2API 连接")
        _audit(request, "sub2api.server_deleted", user["id"], server_id=server.get("id"))
        service = ctx.service("sub2api")
        items = _with_latest_import(service, user["id"], service.list_servers(user["id"]))
        return {"deleted": True, "server": server, "servers": items}

    @router.get("/servers/{server_id}/groups")
    async def list_server_groups(server_id: str, request: Request):
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        try:
            groups = ctx.service("sub2api").list_groups(server_id, user["id"])
        except LookupError as exc:
            raise _failure(404, "server_not_found", "未找到 Sub2API 连接") from exc
        except (RuntimeError, ValueError) as exc:
            raise _failure(502, "remote_request_failed", "Sub2API 服务暂时不可用") from exc
        return {"groups": groups.get("groups", groups) if isinstance(groups, dict) else groups}

    @router.get("/servers/{server_id}/accounts")
    async def list_server_accounts(server_id: str, request: Request):
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        try:
            accounts = ctx.service("sub2api").list_accounts(server_id, user["id"])
        except LookupError as exc:
            raise _failure(404, "server_not_found", "未找到 Sub2API 连接") from exc
        except (RuntimeError, ValueError) as exc:
            raise _failure(502, "remote_request_failed", "Sub2API 服务暂时不可用") from exc
        values = accounts.get("accounts", accounts) if isinstance(accounts, dict) else accounts
        return {"accounts": values}

    @router.post("/servers/{server_id}/import")
    async def start_server_import(server_id: str, request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        account_ids = payload.get("account_ids", payload.get("accountIds", []))
        if isinstance(account_ids, str):
            account_ids = [account_ids]
        if not isinstance(account_ids, list):
            raise _failure(400, "account_ids_invalid", "account_ids 必须是数组")
        try:
            job = ctx.service("sub2api").start_import(
                server_id,
                account_ids,
                user["id"],
                idempotency_key=request.headers.get("idempotency-key") or payload.get("idempotency_key"),
            )
        except LookupError as exc:
            raise _failure(404, "server_not_found", "未找到 Sub2API 连接") from exc
        except ValueError as exc:
            raise _failure(400, "account_ids_invalid", "请选择需要导入的账号") from exc
        except RuntimeError as exc:
            raise _failure(409, "import_in_progress", "导入任务正在运行") from exc
        _audit(request, "sub2api.import_started", user["id"], server_id=server_id, job_id=job.get("job_id"), account_count=len(account_ids))
        return {"job": job, "import_job": job}

    @router.get("/servers/{server_id}/import")
    async def get_server_import(server_id: str, request: Request):
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        server = ctx.service("sub2api").get_server(server_id, user["id"])
        if server is None:
            raise _failure(404, "server_not_found", "未找到 Sub2API 连接")
        job = ctx.service("sub2api").latest_import(server_id, user["id"])
        return {"job": job, "import_job": job}

    return router


router = create_router()

__all__ = ["create_router", "router"]
