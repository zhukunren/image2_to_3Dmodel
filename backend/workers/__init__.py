"""Pluggable background job execution primitives.

The HTTP application only depends on the small interfaces exported here.  The
default executor is intentionally process-local for development; production
deployments can replace it with the Redis adapter without changing API
contracts.
"""

from .contracts import (
    InMemoryQueue,
    InProcessExecutor,
    JobExecutor,
    JobRecord,
    JobSpec,
    Queue,
)
from .factory import create_executor
from .redis_adapter import RedisJobExecutor, RedisQueue, RedisWorker
from .registry import JobHandlerRegistry
from .sub2api import Sub2APIImportWorker
from .worker import WorkerMetrics, WorkerRuntime

__all__ = [
    "InMemoryQueue",
    "InProcessExecutor",
    "JobExecutor",
    "JobRecord",
    "JobSpec",
    "Queue",
    "create_executor",
    "RedisJobExecutor",
    "RedisQueue",
    "RedisWorker",
    "JobHandlerRegistry",
    "Sub2APIImportWorker",
    "WorkerMetrics",
    "WorkerRuntime",
]
