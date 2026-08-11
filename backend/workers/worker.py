"""Worker health and execution telemetry surface.

Queue consumers may be hosted in a separate process.  This runtime object is
deliberately independent of FastAPI so a Celery/RQ/Arq adapter can report the
same fields through its own health endpoint.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class WorkerMetrics:
    started_at: float = field(default_factory=time.monotonic)
    active: int = 0
    completed: int = 0
    failed: int = 0
    retried: int = 0
    last_error: str | None = None
    last_latency_seconds: float | None = None

    def snapshot(self, *, queue_depth: int | None = None) -> dict[str, Any]:
        result = {
            "healthy": True,
            "active": self.active,
            "completed": self.completed,
            "failed": self.failed,
            "retried": self.retried,
            "last_error": self.last_error,
            "last_latency_seconds": self.last_latency_seconds,
            "uptime_seconds": round(max(0.0, time.monotonic() - self.started_at), 3),
        }
        if queue_depth is not None:
            result["queue_depth"] = max(0, int(queue_depth))
        return result


class WorkerRuntime:
    """Process-local counters shared by whichever queue adapter is selected."""

    def __init__(self) -> None:
        self.metrics = WorkerMetrics(started_at=time.monotonic())

    def started(self) -> None:
        self.metrics.active += 1

    def finished(self, *, success: bool, latency_seconds: float | None = None, error: str | None = None, retried: bool = False) -> None:
        self.metrics.active = max(0, self.metrics.active - 1)
        if success:
            self.metrics.completed += 1
        else:
            self.metrics.failed += 1
            self.metrics.last_error = str(error or "job_failed")[:240]
        if retried:
            self.metrics.retried += 1
        self.metrics.last_latency_seconds = max(0.0, float(latency_seconds)) if latency_seconds is not None else None

    def health(self, *, queue_depth: int | None = None) -> dict[str, Any]:
        return self.metrics.snapshot(queue_depth=queue_depth)


__all__ = ["WorkerMetrics", "WorkerRuntime"]
