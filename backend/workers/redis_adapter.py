"""Optional Redis queue adapter.

Redis is intentionally an optional dependency.  Deployments that select this
adapter must install ``redis>=5`` and run a worker process that consumes the
same JSON job envelope.  Keeping serialization here makes it straightforward
to replace the adapter with Celery, RQ, or Arq without touching HTTP routes.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timezone
from inspect import isawaitable
from typing import Any, Awaitable, Callable, Mapping

from .contracts import TERMINAL_STATUSES, JobExecutor, JobRecord, JobSpec, Queue
from .worker import WorkerRuntime


StateCallback = Callable[[JobRecord], Any | Awaitable[Any]]
JobHandler = Callable[[JobSpec], Any | Awaitable[Any]]


class RedisQueue(Queue):
    def __init__(self, url: str, *, key: str = "image2:jobs") -> None:
        self.url = str(url).strip()
        self.key = str(key).strip() or "image2:jobs"
        self._redis: Any = None
        self._records: dict[str, JobRecord] = {}
        self._last_depth: int | None = None

    def _record_key(self, job_id: str) -> str:
        return f"{self.key}:record:{str(job_id)}"

    @property
    def dead_letter_key(self) -> str:
        return f"{self.key}:dead"

    def _client(self) -> Any:
        if self._redis is None:
            try:
                from redis.asyncio import Redis
            except ImportError as exc:  # pragma: no cover - optional deployment extra
                raise RuntimeError("redis package is required for IMAGE2_QUEUE_BACKEND=redis") from exc
            self._redis = Redis.from_url(
                self.url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
                health_check_interval=30,
            )
        return self._redis

    @staticmethod
    def _record(value: Any) -> JobRecord:
        if isinstance(value, JobRecord):
            return value
        body = json.loads(value) if isinstance(value, str) else value
        def parse_datetime(item: Any) -> datetime | None:
            if not item:
                return None
            try:
                parsed = datetime.fromisoformat(str(item).replace("Z", "+00:00"))
            except (TypeError, ValueError):
                return None
            return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=timezone.utc)

        return JobRecord(
            id=str(body.get("id", "")),
            kind=str(body.get("kind", "")),
            status=str(body.get("status", "queued")),
            attempts=int(body.get("attempts", 0)),
            max_attempts=int(body.get("max_attempts", 3)),
            created_at=parse_datetime(body.get("created_at")) or datetime.now(timezone.utc),
            updated_at=parse_datetime(body.get("updated_at")) or datetime.now(timezone.utc),
            started_at=parse_datetime(body.get("started_at")),
            finished_at=parse_datetime(body.get("finished_at")),
            error=str(body.get("error"))[:240] if body.get("error") else None,
            result=body.get("result"),
            idempotency_key=body.get("idempotency_key"),
            owner_id=str(body.get("owner_id") or "")[:160] or None,
            metadata=dict(body.get("metadata") or {}),
        )

    async def update(self, record: JobRecord, *, allow_reopen: bool = False) -> None:
        """Persist a worker state transition without reversing a terminal row.

        Redis ``SET`` alone permits a late success to overwrite a cancellation
        written by another API worker. The Lua branch performs the terminal
        check and write atomically; deterministic test clients use the same
        precedence rule under their local event-loop lock.
        """

        client = self._client()
        encoded = json.dumps(record.as_dict(), separators=(",", ":"))
        if hasattr(client, "eval"):
            accepted = bool(
                await client.eval(
                    """
                    local current = redis.call('GET', KEYS[1])
                    local value = ARGV[1]
                    if current then
                      local old = cjson.decode(current)
                      local incoming = cjson.decode(ARGV[1])
                      local old_status = tostring(old.status or '')
                      local new_status = tostring(incoming.status or '')
                      local terminal = (old_status == 'succeeded' or old_status == 'failed' or old_status == 'cancelled')
                      if terminal and old_status ~= new_status and ARGV[2] ~= '1' then
                        return 0
                      end
                      if old_status == new_status and (incoming.result == nil or incoming.result == cjson.null) and old.result ~= nil then
                        incoming.result = old.result
                        value = cjson.encode(incoming)
                      end
                      if (old_status == 'succeeded' or old_status == 'failed' or old_status == 'cancelled') and old_status == new_status and (incoming.error == nil or incoming.error == cjson.null) and old.error ~= nil then
                        incoming.error = old.error
                        value = cjson.encode(incoming)
                      end
                    end
                    redis.call('SET', KEYS[1], value)
                    return 1
                    """,
                    1,
                    self._record_key(record.id),
                    encoded,
                    '1' if allow_reopen else '0',
                )
            )
            if accepted:
                self._records[record.id] = record
            return
        current = await self.get(record.id)
        if not allow_reopen and current is not None and current.status in TERMINAL_STATUSES and current.status != record.status:
            record = current
        elif current is not None and current.status == record.status:
            if current.status == "succeeded" and current.result is not None and record.result is None:
                record.result = current.result
            if current.status in TERMINAL_STATUSES and current.error and not record.error:
                record.error = current.error
        self._records[record.id] = record
        await client.set(self._record_key(record.id), json.dumps(record.as_dict(), separators=(",", ":")))

    async def dequeue(self, *, timeout: int = 1) -> dict[str, Any] | None:
        """Claim one JSON envelope atomically from the dispatch list."""

        item = await self._client().blpop(self.key, timeout=max(0, int(timeout)))
        if not item:
            return None
        try:
            self._last_depth = int(await self._client().llen(self.key))
        except Exception:
            pass
        raw = item[1] if isinstance(item, (tuple, list)) and len(item) > 1 else item
        try:
            value = json.loads(raw) if isinstance(raw, str) else raw
        except (TypeError, ValueError):
            return {"_invalid": True, "_reason": "invalid_json", "_raw_length": len(str(raw))}
        if not isinstance(value, dict):
            return {"_invalid": True, "_reason": "invalid_envelope", "_raw_length": len(str(raw))}
        return value

    async def dead_letter(self, envelope: Mapping[str, Any], record: JobRecord) -> None:
        body = {"envelope": dict(envelope), "record": record.as_dict(), "failed_at": datetime.now(timezone.utc).isoformat()}
        client = self._client()
        await client.rpush(self.dead_letter_key, json.dumps(body, separators=(",", ":")))
        trim = getattr(client, "ltrim", None)
        if callable(trim):
            await trim(self.dead_letter_key, -10_000, -1)

    async def dead_letter_invalid(self, *, reason: str, raw_length: int = 0) -> None:
        """Record malformed input without persisting its potentially secret body."""

        body = {
            "error": str(reason or "invalid_envelope")[:80],
            "raw_length": max(0, min(int(raw_length), 10_000_000)),
            "failed_at": datetime.now(timezone.utc).isoformat(),
        }
        client = self._client()
        await client.rpush(self.dead_letter_key, json.dumps(body, separators=(",", ":")))
        trim = getattr(client, "ltrim", None)
        if callable(trim):
            await trim(self.dead_letter_key, -10_000, -1)

    async def enqueue(self, job: JobSpec) -> JobRecord:
        bounded = job.bounded()
        record = await self.get(bounded.id)
        retry_requested = bool(bounded.payload.get("_retry"))
        if record and not (retry_requested and record.status in {"failed", "cancelled"}):
            return record
        if record and retry_requested:
            record.status = "queued"
            record.attempts = 0
            record.max_attempts = bounded.max_attempts
            record.updated_at = datetime.now(timezone.utc)
            record.started_at = None
            record.finished_at = None
            record.error = None
            record.result = None
            # This is the explicit user-requested retry path. It is the one
            # deliberate exception to terminal-state precedence, so write the
            # reset directly instead of routing it through ``update``. Keep
            # the reset and dispatch enqueue atomic so a worker crash cannot
            # strand a fresh queued row without an envelope.
            self._records[record.id] = record
            encoded_record = json.dumps(record.as_dict(), separators=(",", ":"))
            encoded_payload = json.dumps(
                {
                    "job": bounded.id,
                    "kind": bounded.kind,
                    "payload": dict(bounded.payload),
                    "max_attempts": bounded.max_attempts,
                    "timeout_seconds": bounded.timeout_seconds,
                    "backoff_seconds": bounded.backoff_seconds,
                    "idempotency_key": bounded.idempotency_key,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                },
                separators=(",", ":"),
            )
            client = self._client()
            if hasattr(client, "eval"):
                await client.eval(
                    "redis.call('SET', KEYS[1], ARGV[1]); redis.call('RPUSH', KEYS[2], ARGV[2]); return 1",
                    2,
                    self._record_key(record.id),
                    self.key,
                    encoded_record,
                    encoded_payload,
                )
            else:
                await client.set(self._record_key(record.id), encoded_record)
                await client.rpush(self.key, encoded_payload)
            return record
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
        payload = {"job": bounded.id, "kind": bounded.kind, "payload": dict(bounded.payload), "max_attempts": bounded.max_attempts, "timeout_seconds": bounded.timeout_seconds, "backoff_seconds": bounded.backoff_seconds, "idempotency_key": bounded.idempotency_key, "created_at": datetime.now(timezone.utc).isoformat()}
        client = self._client()
        encoded_record = json.dumps(record.as_dict(), separators=(",", ":"))
        encoded_payload = json.dumps(payload, separators=(",", ":"))
        # Keep the idempotency marker and dispatch enqueue atomic when the
        # Redis client supports EVAL. The fallback preserves compatibility
        # with the deterministic fake client used by unit tests.
        if hasattr(client, "eval"):
            created = bool(
                await client.eval(
                    "if redis.call('SETNX', KEYS[1], ARGV[1]) == 1 then redis.call('RPUSH', KEYS[2], ARGV[2]); return 1 else return 0 end",
                    2,
                    self._record_key(bounded.id),
                    self.key,
                    encoded_record,
                    encoded_payload,
                )
            )
        else:
            created = await client.set(self._record_key(bounded.id), encoded_record, nx=True)
            if created:
                await client.rpush(self.key, encoded_payload)
        if created:
            self._records[bounded.id] = record
        existing = await self.get(bounded.id)
        return existing or record

    async def get(self, job_id: str) -> JobRecord | None:
        value = await self._client().get(self._record_key(str(job_id)))
        if value is None:
            return self._records.get(str(job_id))
        return self._record(value)

    async def cancel(self, job_id: str) -> bool:
        client = self._client()
        now = datetime.now(timezone.utc).isoformat()
        if hasattr(client, "eval"):
            return bool(
                await client.eval(
                    """
                    local current = redis.call('GET', KEYS[1])
                    if not current then return 0 end
                    local body = cjson.decode(current)
                    local status = tostring(body.status or '')
                    if status == 'succeeded' or status == 'failed' or status == 'cancelled' then return 0 end
                    body.status = 'cancelled'
                    body.error = 'cancelled'
                    body.updated_at = ARGV[1]
                    body.finished_at = ARGV[1]
                    redis.call('SET', KEYS[1], cjson.encode(body))
                    return 1
                    """,
                    1,
                    self._record_key(str(job_id)),
                    now,
                )
            )
        record = await self.get(job_id)
        if not record or record.status in TERMINAL_STATUSES:
            return False
        record.status = "cancelled"
        record.error = "cancelled"
        record.updated_at = datetime.now(timezone.utc)
        record.finished_at = record.updated_at
        await self.update(record)
        return True

    async def depth(self) -> int:
        value = int(await self._client().llen(self.key))
        self._last_depth = value
        return value

    async def dead_letter_depth(self) -> int:
        """Return the bounded dead-letter backlog for readiness/metrics."""

        return int(await self._client().llen(self.dead_letter_key))

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()
            self._redis = None


class RedisJobExecutor(JobExecutor):
    """Enqueue-only executor for a separate worker deployment.

    The API process never polls providers.  A worker consumes the JSON envelope,
    executes the registered handler, and writes database job state through the
    same service callback.  ``submit`` remains idempotent across API workers.
    """

    def __init__(self, queue: RedisQueue) -> None:
        self.queue = queue
        self._started = time.monotonic()

    async def submit(self, job: JobSpec) -> JobRecord:
        return await self.queue.enqueue(job)

    async def cancel(self, job_id: str) -> bool:
        return await self.queue.cancel(job_id)

    async def shutdown(self) -> None:
        await self.queue.close()

    def health(self) -> dict[str, Any]:
        result = {"executor": "redis", "healthy": True, "started_seconds": round(time.monotonic() - self._started, 3)}
        if self.queue._last_depth is not None:
            result["queue_depth"] = self.queue._last_depth
        return result

    async def health_async(self) -> dict[str, Any]:
        """Probe Redis with the same bounded timeout used by queue delivery."""

        result = {"executor": "redis", "healthy": False, "started_seconds": round(time.monotonic() - self._started, 3)}
        try:
            client = self.queue._client()
            ping = client.ping()
            if isawaitable(ping):
                await asyncio.wait_for(ping, timeout=1.5)
            result["queue_depth"] = await asyncio.wait_for(self.queue.depth(), timeout=1.5)
            result["dead_letter_depth"] = await asyncio.wait_for(self.queue.dead_letter_depth(), timeout=1.5)
            result["healthy"] = True
        except Exception:
            result["error"] = "queue_unavailable"
        return result


class RedisWorker:
    """Reliable consumer for :class:`RedisQueue` envelopes.

    The worker owns queue lifecycle only.  The injected handler performs the
    domain operation and may persist the same transitions through ``on_state``
    to the authoritative database.  A failed attempt is requeued with bounded
    exponential backoff; terminal failures are copied to a dead-letter list.
    """

    def __init__(
        self,
        queue: RedisQueue,
        handler: JobHandler,
        *,
        on_state: StateCallback | None = None,
        runtime: WorkerRuntime | None = None,
    ) -> None:
        self.queue = queue
        self.handler = handler
        self.on_state = on_state
        self.runtime = runtime or WorkerRuntime()
        self._last_queue_depth = 0
        self._dead_lettered = 0

    async def _notify(self, record: JobRecord) -> None:
        await self.queue.update(record)
        callback = self.on_state
        if callback is not None:
            accepted = await self.queue.get(record.id) or record
            result = callback(accepted)
            if isawaitable(result):
                await result

    async def _requeue(self, envelope: Mapping[str, Any], delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
        await self.queue._client().rpush(self.queue.key, json.dumps(dict(envelope), separators=(",", ":")))

    async def run_once(self, *, poll_timeout: int = 1) -> bool:
        envelope = await self.queue.dequeue(timeout=poll_timeout)
        if self.queue._last_depth is not None:
            self._last_queue_depth = self.queue._last_depth
        if not envelope:
            try:
                self._last_queue_depth = await self.queue.depth()
            except Exception:
                pass
            return False
        if envelope.get("_invalid"):
            await self.queue.dead_letter_invalid(
                reason=str(envelope.get("_reason") or "invalid_envelope"),
                raw_length=int(envelope.get("_raw_length") or 0),
            )
            self._dead_lettered += 1
            return True
        job_id = str(envelope.get("job") or envelope.get("id") or "").strip()
        if not job_id:
            await self.queue.dead_letter_invalid(reason="missing_job_id", raw_length=len(json.dumps(envelope, separators=(",", ":"))))
            self._dead_lettered += 1
            return True
        record = await self.queue.get(job_id)
        if record is None:
            record = JobRecord(
                id=job_id,
                kind=str(envelope.get("kind") or "job"),
                max_attempts=max(1, int(envelope.get("max_attempts", 3))),
                idempotency_key=envelope.get("idempotency_key"),
                owner_id=str((envelope.get("payload") or {}).get("user_id") or "")[:160] or None,
                metadata={
                    key: str((envelope.get("payload") or {}).get(key))[:240]
                    for key in ("server_id", "provider_job_id")
                    if (envelope.get("payload") or {}).get(key) not in (None, "")
                },
            )
            await self.queue.update(record)
        else:
            payload = envelope.get("payload") or {}
            if not record.owner_id:
                record.owner_id = str(payload.get("user_id") or "")[:160] or None
            for key in ("server_id", "provider_job_id"):
                if payload.get(key) not in (None, ""):
                    record.metadata[key] = str(payload.get(key))[:240]
        if record.status in {"succeeded", "failed", "cancelled"}:
            return True
        spec = JobSpec(
            id=job_id,
            kind=str(envelope.get("kind") or record.kind),
            payload=dict(envelope.get("payload") or {}),
            max_attempts=int(envelope.get("max_attempts", record.max_attempts)),
            timeout_seconds=float(envelope.get("timeout_seconds", 900.0)),
            backoff_seconds=float(envelope.get("backoff_seconds", 1.0)),
            idempotency_key=envelope.get("idempotency_key") or record.idempotency_key,
        ).bounded()
        record.attempts += 1
        record.max_attempts = spec.max_attempts
        record.status = "running"
        record.started_at = record.started_at or datetime.now(timezone.utc)
        record.updated_at = datetime.now(timezone.utc)
        record.error = None
        self.runtime.started()
        await self._notify(record)
        started = time.monotonic()
        try:
            result = self.handler(spec)
            record.result = await asyncio.wait_for(result, timeout=spec.timeout_seconds) if isawaitable(result) else result
        except asyncio.CancelledError:
            record.status = "queued"
            record.error = "worker_cancelled"
            record.updated_at = datetime.now(timezone.utc)
            await self._notify(record)
            await self._requeue(envelope, 0)
            self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error, retried=True)
            raise
        except Exception as exc:
            record.error = _safe_error(exc)
            record.updated_at = datetime.now(timezone.utc)
            if record.attempts < spec.max_attempts:
                record.status = "queued"
                await self._notify(record)
                delay = min(spec.backoff_seconds * (2 ** (record.attempts - 1)), 3_600.0)
                await self._requeue(envelope, delay)
                self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error, retried=True)
                return True
            record.status = "failed"
            record.finished_at = record.updated_at
            await self._notify(record)
            await self.queue.dead_letter(envelope, record)
            self._dead_lettered += 1
            self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error)
            return True
        # A separate API worker may cancel an in-flight job while the provider
        # call is running. The provider cannot always be interrupted, but the
        # durable cancellation marker must win over a late success response.
        latest = await self.queue.get(job_id)
        if latest is not None and latest.status == "cancelled":
            record.status = "cancelled"
            record.result = None
            record.error = "cancelled"
            record.updated_at = datetime.now(timezone.utc)
            record.finished_at = record.updated_at
            await self._notify(record)
            self.runtime.finished(success=False, latency_seconds=time.monotonic() - started, error=record.error)
            return True
        record.status = "succeeded"
        record.error = None
        record.updated_at = datetime.now(timezone.utc)
        record.finished_at = record.updated_at
        await self._notify(record)
        self.runtime.finished(success=True, latency_seconds=time.monotonic() - started)
        return True

    async def run_forever(self, *, poll_timeout: int = 5, stop_event: Any = None) -> None:
        while stop_event is None or not stop_event.is_set():
            await self.run_once(poll_timeout=poll_timeout)

    def health(self) -> dict[str, Any]:
        result = self.runtime.health(queue_depth=self._last_queue_depth)
        result["dead_lettered"] = self._dead_lettered
        return result


def _safe_error(error: Exception) -> str:
    text = str(error).strip().replace("\n", " ")
    return (text or error.__class__.__name__)[:240]


__all__ = ["RedisJobExecutor", "RedisQueue", "RedisWorker"]
