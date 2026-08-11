"""Run a Redis worker with an explicitly registered handler module.

The module path is configured with ``IMAGE2_WORKER_REGISTRY`` and must expose
either a ``JobHandlerRegistry`` instance named ``registry`` or a factory named
``create_registry``. No credentials are printed by this command.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import os
from typing import Any

from ..config import Settings
from ..context import AppContext
from .recovery import recover_stale_jobs
from .redis_adapter import RedisQueue, RedisWorker
from .registry import JobHandlerRegistry


def _load_registry(value: str, *, context: AppContext | None = None) -> JobHandlerRegistry:
    module_name, separator, attribute = value.partition(":")
    if not separator:
        raise RuntimeError("IMAGE2_WORKER_REGISTRY must use module:attribute syntax")
    module = importlib.import_module(module_name)
    candidate: Any = getattr(module, attribute)
    if callable(candidate) and not isinstance(candidate, JobHandlerRegistry):
        if context is not None:
            try:
                signature = inspect.signature(candidate)
            except (TypeError, ValueError):
                signature = None
            parameters = tuple(signature.parameters.values()) if signature is not None else ()
            accepts_context = any(parameter.kind == inspect.Parameter.VAR_POSITIONAL for parameter in parameters)
            accepts_context = accepts_context or any(
                parameter.name == "context" and parameter.kind in {inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY}
                for parameter in parameters
            )
            accepts_context = accepts_context or any(
                parameter.kind in {inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD}
                and parameter.default is inspect.Parameter.empty
                for parameter in parameters
            )
            registry = candidate(context) if accepts_context else candidate()
        else:
            registry = candidate()
    else:
        registry = candidate
    if not isinstance(registry, JobHandlerRegistry):
        raise RuntimeError("configured worker registry is invalid")
    return registry


def persist_worker_state(context: AppContext, record: Any) -> None:
    """Mirror queue transitions into the authoritative SQL job rows.

    Keeping this callback outside :func:`run` makes the state contract usable
    by Celery/RQ adapters and directly testable without starting a Redis
    consumer. Queue records never contain credentials; only bounded result and
    error fields are copied into the tenant-owned job row.
    """

    database = context.database
    owner_id = record.owner_id
    if database is None or not owner_id:
        return
    if record.kind in {"three_d_simulation", "three_d_provider", "three_d_legacy_simulation", "three_d"}:
        # Queue delivery is at-least-once and provider calls can finish after
        # a user cancellation. Preserve the first terminal SQL state instead
        # of allowing a late generic ``succeeded`` transition to resurrect it.
        current = database.get_three_d_job(record.id, user_id=owner_id)
        if current and current.get("status") in {"succeeded", "failed", "cancelled"} and current.get("status") != record.status:
            return
        payload = {
            "id": record.id,
            "status": record.status,
            "error": record.error,
        }
        # Domain handlers may persist a provider result directly (for
        # example, after downloading a model into object storage). A queue
        # transition with no result must not erase that authoritative value.
        if record.result is not None:
            payload["result"] = record.result
        database.upsert_three_d_job(payload, user_id=owner_id)
    elif record.kind == "sub2api_import":
        server_id = str(record.metadata.get("server_id") or "").strip()
        if not server_id:
            return
        current = database.get_sub2api_import_job(record.id, user_id=owner_id)
        mapped_status = "completed" if record.status == "succeeded" else "failed" if record.status == "failed" else "pending" if record.status == "queued" else record.status
        if current and current.get("status") in {"completed", "failed", "cancelled"} and current.get("status") != mapped_status:
            return
        payload = {
            "id": record.id,
            "server_id": server_id,
            # Queue ``queued`` is the domain's initial ``pending`` state;
            # retaining that distinction keeps retries active without
            # making them look terminal to the API.
            "status": "completed" if record.status == "succeeded" else "failed" if record.status == "failed" else "pending" if record.status == "queued" else record.status,
            "error": record.error,
        }
        # A terminal provider failure may already have persisted aggregate
        # counters. Do not replace that durable result with ``null`` when the
        # queue envelope only carries a sanitized error code.
        if record.result is not None:
            payload["result"] = record.result
        database.upsert_sub2api_import_job(payload, user_id=owner_id)


async def run() -> None:
    settings = Settings.from_env()
    settings.validate()
    if settings.queue_backend != "redis":
        raise RuntimeError("worker serve requires IMAGE2_QUEUE_BACKEND=redis")
    context = AppContext.from_settings(settings, initialize_database=False)
    # A previous worker may have died after claiming a job. Resolve stale
    # rows before consuming new envelopes so readiness never leaves them
    # indefinitely in ``running``.
    recover_stale_jobs(context.database, timeout_seconds=settings.job_timeout_seconds)
    registry = _load_registry(
        os.getenv("IMAGE2_WORKER_REGISTRY", "backend.workers.compat_registry:create_registry"),
        context=context,
    )
    queue = RedisQueue(settings.redis_url, key=settings.redis_queue_name)

    async def persist_state(record: Any) -> None:
        persist_worker_state(context, record)

    worker = RedisWorker(queue, registry.dispatch, on_state=persist_state)
    try:
        await worker.run_forever(poll_timeout=5)
    finally:
        await queue.close()
        context.close()


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()


__all__ = ["main", "persist_worker_state", "run"]
