"""Administrator-only maintenance endpoints."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, Body, HTTPException, Request

from ...context import AppContext
from ._utils import admin_user, audit, resolve_context


def create_router(context: AppContext | None = None) -> APIRouter:
    router = APIRouter(prefix="/api/admin", tags=["admin"])

    def migration_source(ctx: AppContext, value: Any) -> Path:
        configured = Path(ctx.settings.state_file).expanduser().resolve()
        data_root = Path(ctx.settings.data_dir).expanduser().resolve()
        candidate = Path(str(value).strip()).expanduser() if value not in (None, "") else configured
        if not candidate.is_absolute():
            candidate = data_root / candidate
        candidate = candidate.resolve()
        # The HTTP maintenance endpoint must never become a general local
        # file reader. CLI migration remains available for offline exports.
        try:
            candidate.relative_to(data_root)
            inside_data_dir = True
        except ValueError:
            inside_data_dir = False
        if candidate != configured and not inside_data_dir:
            raise HTTPException(status_code=400, detail={"code": "migration_source_not_allowed", "error": "迁移源必须位于配置的数据目录"})
        if candidate.suffix.lower() != ".json":
            raise HTTPException(status_code=400, detail={"code": "migration_source_not_allowed", "error": "迁移源必须是 JSON 文件"})
        return candidate

    @router.post("/migrate-json")
    async def migrate_json(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        source = migration_source(ctx, payload.get("source"))
        dry_run = bool(payload.get("dry_run", payload.get("dryRun", False)))
        report = ctx.require_database().import_legacy_state(Path(source), dry_run=dry_run)
        audit(request, "admin.migrate_json", actor_id=user.get("id"), dry_run=dry_run, report=report.as_dict())
        return {"ok": True, "dry_run": dry_run, "report": report.as_dict()}

    @router.post("/storage/orphans")
    @router.post("/storage/cleanup")
    async def storage_orphans(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
        ctx = resolve_context(request, context)
        user = await admin_user(request, ctx)
        owner = payload.get("user_id") if isinstance(payload, dict) else None
        service = ctx.service("asset")
        orphan_keys = service.orphan_keys(str(owner) if owner else None)
        removed = []
        if request.url.path.endswith("/cleanup") and payload.get("confirm") is True:
            for key in orphan_keys:
                service.storage.delete(key)
                removed.append(key)
        audit(request, "admin.storage_cleanup" if request.url.path.endswith("/cleanup") else "admin.storage_orphans", actor_id=user.get("id"), count=len(removed) if removed else len(orphan_keys))
        return {"user_id": user.get("id"), "orphans": orphan_keys, "removed": removed}

    return router


router = create_router()

__all__ = ["create_router", "router"]
