"""Database-backed Sub2API import worker.

The queue envelope contains only tenant and provider identifiers.  This
handler resolves encrypted credentials through :class:`Sub2APIService`,
imports remote account metadata in a thread (the provider client is
synchronous), and persists account secrets through the account repository.
It intentionally does not import the HTTP compatibility application or read
its process-local JSON state.
"""

from __future__ import annotations

from typing import Any, Mapping

from ..context import AppContext
from ..services.sub2api_service import Sub2APIService
from .contracts import JobSpec
from .registry import JobHandlerRegistry


def _required_text(payload: Mapping[str, Any], *keys: str, maximum: int = 240) -> str:
    for key in keys:
        value = str(payload.get(key) or "").strip()
        if value:
            if len(value) > maximum:
                raise RuntimeError("invalid_job_payload")
            return value
    raise RuntimeError("invalid_job_payload")


def _account_ids(payload: Mapping[str, Any]) -> list[str]:
    value = payload.get("account_ids", payload.get("accountIds"))
    if not isinstance(value, list) or not value or len(value) > 1_000:
        raise RuntimeError("invalid_job_payload")
    result = list(dict.fromkeys(str(item).strip()[:160] for item in value if str(item).strip()))
    if not result:
        raise RuntimeError("invalid_job_payload")
    return result


def _error_code(error: Exception) -> str:
    """Map provider failures to stable, non-sensitive audit/job codes."""

    lowered = str(error).lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "remote_request_timed_out"
    if "401" in lowered or "403" in lowered or "auth" in lowered or "login" in lowered:
        return "remote_authorization_failed"
    if "404" in lowered or "not found" in lowered:
        return "remote_account_not_found"
    if "credential" in lowered or "token" in lowered:
        return "remote_account_missing_credentials"
    return "remote_account_import_failed"


class Sub2APIImportWorker:
    """Execute one tenant-scoped Sub2API import envelope."""

    def __init__(self, context: AppContext, *, service: Sub2APIService | None = None) -> None:
        self.context = context
        self.service = service or context.service("sub2api")

    async def __call__(self, job: JobSpec) -> dict[str, Any]:
        payload = dict(job.payload or {})
        job_id = _required_text(payload, "job_id", "id")
        server_id = _required_text(payload, "server_id", "serverId")
        user_id = _required_text(payload, "user_id", "owner_id")
        account_ids = _account_ids(payload)
        current = self.service.get_import(job_id, user_id)
        if current is None or str(current.get("server_id") or "") != server_id:
            raise RuntimeError("import_job_not_found")
        if current.get("status") in {"completed", "failed", "cancelled"}:
            # Recovery or another worker may have already reached a terminal
            # SQL state while this at-least-once envelope was still queued.
            # Do not repeat provider calls or resurrect that state.
            result = dict(current.get("result") or {}) if isinstance(current.get("result"), Mapping) else {}
            result["status"] = current.get("status")
            return result
        try:
            stored = await self.service.execute_import_job(
                {
                    **payload,
                    "id": job_id,
                    "job_id": job_id,
                    "server_id": server_id,
                    "user_id": user_id,
                    "account_ids": account_ids,
                }
            )
        except Exception as exc:
            code = _error_code(exc)
            # Let the queue adapter apply bounded retry/backoff and dead-letter
            # semantics. The exception text is already reduced to a stable
            # code and never contains provider credentials.
            raise RuntimeError(code) from None
        result = dict(stored.get("result") or {}) if isinstance(stored, Mapping) else {}
        result["status"] = str(stored.get("status") or "completed") if isinstance(stored, Mapping) else "completed"
        return result


def create_handler(context: AppContext) -> Sub2APIImportWorker:
    """Build the explicit handler used by independent worker processes."""

    if not isinstance(context, AppContext):
        raise TypeError("create_handler requires an AppContext")
    return Sub2APIImportWorker(context)


def create_registry(context: AppContext) -> JobHandlerRegistry:
    """Build a registry containing the database-backed Sub2API handler."""

    registry = JobHandlerRegistry()
    registry.register("sub2api_import", create_handler(context))
    return registry


__all__ = ["Sub2APIImportWorker", "create_handler", "create_registry"]
