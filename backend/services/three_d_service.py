"""Durable 3D job service with an injectable executor."""

from __future__ import annotations

import base64
import binascii
import inspect
import asyncio
import re
from typing import Any, Awaitable, Callable, Mapping
from uuid import uuid4

from ..context import AppContext
from ..db.repositories.jobs import JobRepository
from ..workers.recovery import recover_stale_jobs
from ..workers.contracts import JobSpec


ExecutorCallable = Callable[[dict[str, Any]], Any | Awaitable[Any]]


class ThreeDService:
    def __init__(self, context: AppContext):
        self.context = context
        self.jobs = JobRepository(context.require_database())

    def create(
        self,
        payload: Mapping[str, Any],
        *,
        user_id: str,
        idempotency_key: str | None = None,
        enqueue: bool = True,
    ) -> dict[str, Any]:
        key = str(idempotency_key or payload.get("idempotency_key", payload.get("idempotencyKey", ""))).strip() or None
        if key:
            existing = self.jobs.get_by_idempotency(key, user_id=user_id)
            if existing:
                return existing
        body = dict(payload)
        self._materialize_inline_source(body, user_id)
        job_id = str(body.get("id") or f"job_{uuid4().hex}")
        body.update({"id": job_id, "user_id": user_id, "status": body.get("status", "queued")})
        if key:
            body["idempotency_key"] = key
        job = self.jobs.upsert(body, user_id=user_id)
        if enqueue:
            self.enqueue(job)
        return job

    def _materialize_inline_source(self, body: dict[str, Any], user_id: str) -> None:
        """Persist an inline source before a provider job enters the queue."""

        if not self.context.settings.three_d_provider_url:
            return
        source_asset_id = str(body.get("source_asset_id") or body.get("sourceAssetId") or "").strip()
        if source_asset_id:
            if self.context.require_database().get_asset(source_asset_id, user_id=user_id) is None:
                raise ValueError("source_asset_not_found")
            body["source_asset_id"] = source_asset_id
            return
        source = body.get("source_asset") if isinstance(body.get("source_asset"), Mapping) else {}
        value = source.get("src", source.get("data", source.get("url"))) if isinstance(source, Mapping) else None
        if not isinstance(value, str) or not value.strip().lower().startswith("data:"):
            raise ValueError("source_asset_required")
        match = re.match(r"^data:([^;,]+)(?:;base64)?,(.*)$", value.strip(), re.IGNORECASE | re.DOTALL)
        if not match:
            raise ValueError("source_asset_invalid")
        mime_type = match.group(1).strip().lower()
        encoded = match.group(2)
        try:
            raw = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("source_asset_invalid") from exc
        if not mime_type.startswith("image/") or not raw:
            raise ValueError("source_asset_invalid")
        if len(raw) > int(self.context.settings.three_d_provider_max_source_bytes):
            raise ValueError("source_asset_too_large")
        candidate = str(source.get("id") or "").strip() if isinstance(source, Mapping) else ""
        asset_id = candidate if candidate and all(char.isalnum() or char in "._-" for char in candidate) else None
        asset = self.context.service("asset").put_bytes(
            raw,
            user_id=user_id,
            asset_id=asset_id,
            kind="image",
            mime_type=mime_type,
            metadata={"source": "inline", "label": "3D 源图"},
        )
        body["source_asset_id"] = asset["id"]

    def enqueue(self, job: Mapping[str, Any], executor: ExecutorCallable | None = None) -> Any:
        callback = executor or self.context.extensions.get("three_d_executor")
        if callback is not None:
            result = callback(dict(job))
            return result
        task_executor = self.context.task_executor
        if task_executor is None:
            return None
        create = getattr(task_executor, "create", None)
        if create is not None:
            # A worker callback can be registered in extensions.  A bare
            # registry cannot execute provider polling on its own.
            worker = self.context.extensions.get("three_d_worker")
            if worker is not None:
                result = worker(dict(job))
                if inspect.isawaitable(result):
                    return create(result)
        submit = getattr(task_executor, "submit", None)
        if submit is not None:
            kind = "three_d_provider" if self.context.settings.three_d_provider_url else "three_d"
            spec = JobSpec(
                id=str(job.get("id") or ""),
                kind=kind,
                payload=dict(job),
                max_attempts=self.context.settings.job_max_attempts,
                timeout_seconds=self.context.settings.job_timeout_seconds,
                backoff_seconds=self.context.settings.job_backoff_seconds,
                idempotency_key=str(job.get("idempotency_key") or "") or None,
            )
            result = submit(spec)
            if inspect.isawaitable(result):
                try:
                    return asyncio.get_running_loop().create_task(result)
                except RuntimeError:
                    return result
            return result
        return None

    async def execute_job(self, job: Any) -> dict[str, Any]:
        """Run the bounded local simulation used by the modular app.

        Production provider polling is registered by the independent worker
        registry. The modular in-process executor still needs a deterministic
        development handler so a newly created job cannot remain queued or
        fail merely because no callback was injected by a test.
        """

        payload = dict(getattr(job, "payload", job) or {})
        job_id = str(payload.get("id") or payload.get("job_id") or "").strip()
        user_id = str(payload.get("user_id") or payload.get("owner_id") or "").strip()
        if not job_id or not user_id:
            raise RuntimeError("invalid_job_payload")
        current = self.get(job_id, user_id)
        if current is None:
            raise RuntimeError("job_not_found")
        for progress in (20, 55, 85, 100):
            await asyncio.sleep(0)
            current = self.get(job_id, user_id)
            if current is None:
                raise RuntimeError("job_not_found")
            if current.get("status") == "cancelled":
                return {"status": "cancelled", "available": False}
            result = current.get("result")
            if progress == 100:
                result = {
                    "available": False,
                    "message": "当前为本地任务模拟，尚未生成可下载 GLB 文件。",
                    "source_asset_id": current.get("source_asset_id") or "",
                }
            self.jobs.upsert(
                {"id": job_id, "status": "succeeded" if progress == 100 else "running", "progress": progress, "result": result},
                user_id=user_id,
            )
        final = self.get(job_id, user_id) or {"id": job_id, "status": "succeeded"}
        # The executor's result field is mirrored into the SQL result column.
        # Return the domain result, not the whole job envelope, otherwise a
        # successful local simulation becomes recursively nested in itself.
        return final.get("result") if isinstance(final, dict) else final

    def get(self, job_id: str, user_id: str) -> dict[str, Any] | None:
        return self.jobs.get(job_id, user_id=user_id)

    def cancel(self, job_id: str, user_id: str) -> dict[str, Any] | None:
        current = self.get(job_id, user_id)
        if current is None:
            return None
        if current.get("status") in {"succeeded", "failed", "cancelled"}:
            return current
        cancelled = self.jobs.upsert({"id": job_id, "status": "cancelled", "error": "cancelled_by_user"}, user_id=user_id)
        # Revoke delivery in the configured queue as soon as the SQL marker is
        # committed. Queue adapters are asynchronous by contract, while this
        # method remains synchronous for legacy callers and response parity.
        self._schedule_cancellation(job_id)
        provider_job_id = str(current.get("provider_job_id") or "").strip()
        if provider_job_id and self.context.settings.three_d_provider_url:
            self._schedule_provider_cancellation(job_id, user_id, provider_job_id)
        return cancelled

    def _schedule_cancellation(self, job_id: str) -> None:
        executor = self.context.task_executor
        cancel = getattr(executor, "cancel", None) if executor is not None else None
        if not callable(cancel):
            return
        try:
            result = cancel(job_id)
        except Exception:
            return
        if not inspect.isawaitable(result):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            # Synchronous compatibility callers still get best-effort queue
            # cancellation without leaking an unawaited coroutine.
            try:
                asyncio.run(result)
            except Exception:
                return
        else:
            loop.create_task(result)

    def _schedule_provider_cancellation(self, job_id: str, user_id: str, provider_job_id: str) -> None:
        try:
            from .three_d_provider import ThreeDProviderService

            provider = self.context.extensions.get("three_d_provider_service")
            if provider is None:
                provider = ThreeDProviderService(self.context)
                self.context.extensions["three_d_provider_service"] = provider
            result = provider.cancel_remote_job(job_id, user_id, provider_job_id)
        except Exception:
            return
        if not inspect.isawaitable(result):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                asyncio.run(result)
            except Exception:
                return
        else:
            loop.create_task(result)

    def retry(self, job_id: str, user_id: str) -> dict[str, Any] | None:
        current = self.get(job_id, user_id)
        if current is None:
            return None
        if current.get("status") not in {"failed", "cancelled"}:
            return current
        retried = self.jobs.upsert({"id": job_id, "status": "queued", "progress": 0, "error": None}, user_id=user_id)
        # The retry marker is consumed by the queue boundary only; it is not
        # persisted as user-visible job metadata and ordinary duplicate
        # submissions remain idempotent.
        self.enqueue({**retried, "_retry": True})
        return retried

    def recover_unfinished(self) -> int:
        return recover_stale_jobs(self.context.database, timeout_seconds=self.context.settings.job_timeout_seconds)["recovered"]


__all__ = ["ThreeDService", "ExecutorCallable"]
