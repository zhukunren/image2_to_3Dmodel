"""Executor selection from immutable application settings."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from ..config import Settings
from .contracts import InMemoryQueue, InProcessExecutor, JobExecutor
from .redis_adapter import RedisJobExecutor, RedisQueue


def create_executor(
    settings: Settings,
    *,
    handler: Callable[[Any], Awaitable[Any]] | None = None,
    on_state: Callable[[Any], Any] | None = None,
) -> JobExecutor:
    """Create the configured executor without opening network connections."""

    if settings.queue_backend == "redis":
        return RedisJobExecutor(RedisQueue(settings.redis_url, key=settings.redis_queue_name))
    if handler is None:
        async def handler(_job: Any) -> Any:
            return None
    return InProcessExecutor(handler, queue=InMemoryQueue(), on_state=on_state)


__all__ = ["create_executor"]
