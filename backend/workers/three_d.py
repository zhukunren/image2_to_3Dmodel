"""Queue handlers for durable 3D jobs.

The handlers receive an :class:`AppContext` and never import HTTP routes or
``backend.legacy_app``.  This is the worker boundary used by Redis/Celery/RQ
adapters; all provider polling and model persistence live in
``ThreeDProviderService``.
"""

from __future__ import annotations

from typing import Any

from ..context import AppContext
from ..services.three_d_provider import ThreeDProviderService
from .contracts import JobSpec
from .registry import JobHandlerRegistry


def create_provider_handler(context: AppContext):
    if not isinstance(context, AppContext):
        raise TypeError("create_provider_handler requires an AppContext")
    service = ThreeDProviderService(context)

    async def handle(job: JobSpec) -> Any:
        return await service.handle(job)

    return handle


def create_simulation_handler(context: AppContext):
    if not isinstance(context, AppContext):
        raise TypeError("create_simulation_handler requires an AppContext")

    async def handle(job: JobSpec) -> Any:
        return await context.service("three_d").execute_job(job)

    return handle


def create_registry(context: AppContext) -> JobHandlerRegistry:
    """Build a worker registry for migrated 3D queue kinds."""

    registry = JobHandlerRegistry()
    registry.register("three_d", create_simulation_handler(context))
    registry.register("three_d_simulation", create_simulation_handler(context))
    registry.register("three_d_provider", create_provider_handler(context))

    async def unsupported_legacy(job: JobSpec) -> Any:
        # Legacy JSON jobs do not carry an authoritative SQL owner. Failing
        # them explicitly keeps production workers from silently reopening the
        # process-local state store; operators can run the documented migration
        # command before requeueing the job.
        raise RuntimeError("legacy_three_d_job_requires_migration")

    registry.register("three_d_legacy_simulation", unsupported_legacy)
    return registry


# ``create_handler`` is the concise adapter name used by worker factories.
create_handler = create_provider_handler


__all__ = [
    "create_handler",
    "create_provider_handler",
    "create_simulation_handler",
    "create_registry",
]
