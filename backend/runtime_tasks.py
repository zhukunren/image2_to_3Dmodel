"""Lifecycle-aware registry for short-lived in-process async tasks.

This compatibility registry remains available to the legacy route handlers.
New production work should use :mod:`backend.workers` so queue state and retry
policy are explicit and can be replaced by a distributed adapter.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Coroutine
from typing import Any


class TaskRegistry:
    def __init__(self) -> None:
        self._tasks: set[asyncio.Task[Any]] = set()
        self._started_at = time.monotonic()
        self._submitted = 0
        self._completed = 0
        self._failed = 0

    def create(self, coroutine: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        task = asyncio.create_task(coroutine)
        self._submitted += 1
        self._tasks.add(task)
        def finish(done: asyncio.Task[Any]) -> None:
            self._tasks.discard(done)
            if done.cancelled():
                return
            try:
                done.exception()
            except BaseException:
                self._failed += 1
            else:
                if done.exception() is None:
                    self._completed += 1
                else:
                    self._failed += 1
        task.add_done_callback(finish)
        return task

    async def cancel_all(self) -> None:
        tasks = tuple(self._tasks)
        if not tasks:
            return
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

    @property
    def active_count(self) -> int:
        return sum(not task.done() for task in self._tasks)

    def health(self) -> dict[str, Any]:
        return {
            "executor": "legacy-in-process",
            "healthy": True,
            "active": self.active_count,
            "submitted": self._submitted,
            "completed": self._completed,
            "failed": self._failed,
            "uptime_seconds": round(max(0.0, time.monotonic() - self._started_at), 3),
        }


__all__ = ["TaskRegistry"]
