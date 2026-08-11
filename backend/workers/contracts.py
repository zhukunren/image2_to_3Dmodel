"""Provider-neutral queue and executor contracts.

The executor deliberately owns lifecycle, retries, timeout and cancellation
semantics.  Domain services persist the authoritative job state through the
``on_state`` callback; an executor restart can therefore reconcile queued or
running records instead of relying on in-memory task handles.
"""

from __future__ import annotations

import asyncio
import inspect
import time
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping

from .worker import WorkerRuntime


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


JobHandler = Callable[["JobSpec"], Awaitable[Any]]
StateCallback = Callable[["JobRecord"], Any]
TERMINAL_STATUSES = frozenset({"succeeded", "failed", "cancelled"})


@dataclass(frozen=True, slots=True)
class JobSpec:
    """Immutable input accepted by a queue.

    ``idempotency_key`` is carried by adapters so a durable queue can map a
    provider retry to the same database job.  The database remains the source
    of truth; queue payloads should contain identifiers and bounded options,
    never credentials or raw image bytes.
    """

    id: str
    kind: str
    payload: Mapping[str, Any] = field(default_factory=dict)
    max_attempts: int = 3
    timeout_seconds: float = 900.0
    backoff_seconds: float = 1.0
    idempotency_key: str | None = None

    def bounded(self) -> "JobSpec":
        return JobSpec(
            id=str(self.id)[:160],
            kind=str(self.kind)[:120],
            payload=dict(self.payload),
            max_attempts=max(1, min(int(self.max_attempts), 20)),
            timeout_seconds=max(0.1, min(float(self.timeout_seconds), 86_400.0)),
            backoff_seconds=max(0.0, min(float(self.backoff_seconds), 3_600.0)),
            idempotency_key=(str(self.idempotency_key)[:240] if self.idempotency_key else None),
        )


@dataclass(slots=True)
class JobRecord:
    id: str
    kind: str
    status: str = "queued"
    attempts: int = 0
    max_attempts: int = 3
    created_at: datetime = field(default_factory=utc_now)
    updated_at: datetime = field(default_factory=utc_now)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None
    result: Any = None
    idempotency_key: str | None = None
    owner_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        value = asdict(self)
        for key, item in list(value.items()):
            if isinstance(item, datetime):
                value[key] = item.isoformat().replace("+00:00", "Z")
        return value


class Queue(ABC):
    """Minimal durable queue contract used by API workers."""

    @abstractmethod
    async def enqueue(self, job: JobSpec) -> JobRecord:
        raise NotImplementedError

    @abstractmethod
    async def get(self, job_id: str) -> JobRecord | None:
        raise NotImplementedError

    @abstractmethod
    async def cancel(self, job_id: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def depth(self) -> int:
        raise NotImplementedError

    async def close(self) -> None:
        return None


class JobExecutor(ABC):
    """Execution lifecycle shared by local and distributed adapters."""

    @abstractmethod
    async def submit(self, job: JobSpec) -> JobRecord:
        raise NotImplementedError

    @abstractmethod
    async def cancel(self, job_id: str) -> bool:
        raise NotImplementedError

    @abstractmethod
    async def shutdown(self) -> None:
        raise NotImplementedError

    @abstractmethod
    def health(self) -> dict[str, Any]:
        raise NotImplementedError


class InMemoryQueue(Queue):
    """Small queue used by development and deterministic tests."""

    def __init__(self) -> None:
        self._records: dict[str, JobRecord] = {}
        self._pending: set[str] = set()
        self._lock = asyncio.Lock()

    async def enqueue(self, job: JobSpec) -> JobRecord:
        bounded = job.bounded()
        async with self._lock:
            existing = self._records.get(bounded.id)
            if existing:
                if bool(bounded.payload.get("_retry")) and existing.status in {"failed", "cancelled"}:
                    existing.status = "queued"
                    existing.attempts = 0
                    existing.max_attempts = bounded.max_attempts
                    existing.updated_at = utc_now()
                    existing.started_at = None
                    existing.finished_at = None
                    existing.error = None
                    existing.result = None
                    self._pending.add(existing.id)
                return existing
            record = JobRecord(
                id=bounded.id,
                kind=bounded.kind,
                max_attempts=bounded.max_attempts,
                idempotency_key=bounded.idempotency_key,
                owner_id=str(bounded.payload.get("user_id") or bounded.payload.get("owner_id") or "")[:160] or None,
                metadata={
                    key: str(bounded.payload.get(key))[:240]
                    for key in ("server_id", "provider_job_id")
                    if bounded.payload.get(key) not in (None, "")
                },
            )
            self._records[record.id] = record
            self._pending.add(record.id)
            return record

    async def get(self, job_id: str) -> JobRecord | None:
        async with self._lock:
            return self._records.get(str(job_id))

    async def cancel(self, job_id: str) -> bool:
        async with self._lock:
            record = self._records.get(str(job_id))
            if not record or record.status in {"succeeded", "failed", "cancelled"}:
                return False
            record.status = "cancelled"
            record.error = "cancelled"
            record.updated_at = utc_now()
            record.finished_at = record.updated_at
            self._pending.discard(record.id)
            return True

    async def depth(self) -> int:
        async with self._lock:
            return sum(1 for job_id in self._pending if self._records.get(job_id, None) and self._records[job_id].status == "queued")

    def depth_sync(self) -> int:
        """Best-effort depth snapshot for synchronous health endpoints."""
        return sum(1 for job_id in self._pending if self._records.get(job_id, None) and self._records[job_id].status == "queued")

    async def update(self, record: JobRecord) -> None:
        async with self._lock:
            # A late provider response must not move a cancelled (or any
            # other terminal) record back to a different terminal state.
            # Explicit retries reset the record in ``enqueue`` first.
            current = self._records.get(record.id)
            if current is not None and current.status in TERMINAL_STATUSES and current.status != record.status:
                record = current
            elif current is not None and current.status == record.status:
                if current.status == "succeeded" and current.result is not None and record.result is None:
                    record.result = current.result
                if current.status in TERMINAL_STATUSES and current.error and not record.error:
                    record.error = current.error
            self._records[record.id] = record
            if record.status in TERMINAL_STATUSES:
                self._pending.discard(record.id)
            elif record.status == "queued":
                self._pending.add(record.id)


class InProcessExecutor(JobExecutor):
    """Retrying async executor for development and single-node operation."""

    def __init__(
        self,
        handler: JobHandler,
        *,
        queue: InMemoryQueue | None = None,
        on_state: StateCallback | None = None,
    ) -> None:
        self.handler = handler
        self.queue = queue or InMemoryQueue()
        self.on_state = on_state
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._started_at = time.monotonic()
        self._lock = asyncio.Lock()
        self.runtime = WorkerRuntime()

    async def _notify(self, record: JobRecord) -> None:
        await self.queue.update(record)
        callback = self.on_state
        if callback:
            # Queue terminal precedence may have retained an externally
            # cancelled record. Mirror the accepted state, not the stale
            # handler-local object, into the authoritative database.
            accepted = await self.queue.get(record.id) or record
            result = callback(accepted)
            if inspect.isawaitable(result):
                await result

    async def submit(self, job: JobSpec) -> JobRecord:
        bounded = job.bounded()
        record = await self.queue.enqueue(bounded)
        async with self._lock:
            current = self._tasks.get(record.id)
            if current and not current.done():
                return record
            if record.status in {"succeeded", "failed", "cancelled"}:
                return record
            task = asyncio.create_task(self._run(bounded, record), name=f"image2-job-{record.id}")
            self._tasks[record.id] = task

            def cleanup(done: asyncio.Task[Any], *, job_id: str = record.id, expected: asyncio.Task[Any] = task) -> None:
                # Do not remove a replacement retry task when an older task's
                # done callback runs after the replacement was installed.
                if self._tasks.get(job_id) is expected:
                    self._tasks.pop(job_id, None)

            task.add_done_callback(cleanup)
        return record

    async def _run(self, job: JobSpec, record: JobRecord) -> None:
        for attempt in range(record.attempts + 1, job.max_attempts + 1):
            if record.status == "cancelled":
                return
            record.attempts = attempt
            record.status = "running"
            record.started_at = record.started_at or utc_now()
            record.updated_at = utc_now()
            record.error = None
            self.runtime.started()
            await self._notify(record)
            started = time.monotonic()
            try:
                result = await asyncio.wait_for(self.handler(job), timeout=job.timeout_seconds)
            except asyncio.CancelledError:
                record.status = "cancelled"
                record.error = "cancelled"
                record.updated_at = utc_now()
                record.finished_at = record.updated_at
                await self._notify(record)
                self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error)
                raise
            except Exception as exc:  # provider failures are retriable by default
                record.error = _safe_error(exc)
                record.updated_at = utc_now()
                if attempt >= job.max_attempts:
                    record.status = "failed"
                    record.finished_at = record.updated_at
                    await self._notify(record)
                    self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error)
                    return
                record.status = "queued"
                await self._notify(record)
                self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error, retried=True)
                delay = min(job.backoff_seconds * (2 ** (attempt - 1)), 3_600.0)
                if delay:
                    await asyncio.sleep(delay)
                continue
            record.status = "succeeded"
            record.result = result
            record.error = None
            record.updated_at = utc_now()
            record.finished_at = record.updated_at
            await self._notify(record)
            self.runtime.finished(success=True, latency_seconds=time.monotonic() - started)
            return

    async def cancel(self, job_id: str) -> bool:
        task = self._tasks.get(str(job_id))
        changed = await self.queue.cancel(str(job_id))
        if task and not task.done():
            task.cancel()
            changed = True
        return changed

    async def shutdown(self) -> None:
        tasks = tuple(self._tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()
        await self.queue.close()

    def health(self) -> dict[str, Any]:
        result = self.runtime.health(queue_depth=self.queue.depth_sync())
        result["executor"] = "in-process"
        result["started_seconds"] = round(max(0.0, time.monotonic() - self._started_at), 3)
        return result


def _safe_error(error: Exception) -> str:
    text = str(error).strip().replace("\n", " ")
    if not text:
        return error.__class__.__name__
    return text[:240]


__all__ = [
    "InMemoryQueue",
    "InProcessExecutor",
    "JobExecutor",
    "JobRecord",
    "JobSpec",
    "Queue",
]
