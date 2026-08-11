"""Explicit job-kind dispatch for independent worker processes."""

from __future__ import annotations

import inspect
from typing import Any, Awaitable, Callable

from .contracts import JobSpec


JobHandler = Callable[[JobSpec], Any | Awaitable[Any]]


class JobHandlerRegistry:
    """Resolve bounded queue kinds without importing HTTP route modules."""

    def __init__(self) -> None:
        self._handlers: dict[str, JobHandler] = {}

    def register(self, kind: str, handler: JobHandler, *, replace: bool = False) -> None:
        key = str(kind).strip().lower()
        if not key or any(char.isspace() for char in key):
            raise ValueError("job kind must be a non-empty token")
        if key in self._handlers and not replace:
            raise ValueError(f"job handler already registered: {key}")
        self._handlers[key] = handler

    def kinds(self) -> tuple[str, ...]:
        return tuple(sorted(self._handlers))

    def resolve(self, kind: str) -> JobHandler:
        key = str(kind).strip().lower()
        handler = self._handlers.get(key)
        if handler is None:
            raise RuntimeError("unknown_job_kind")
        return handler

    async def dispatch(self, job: JobSpec) -> Any:
        result = self.resolve(job.kind)(job)
        return await result if inspect.isawaitable(result) else result


__all__ = ["JobHandlerRegistry", "JobHandler"]
