"""Default worker registry for the staged modular migration.

Sub2API and 3D jobs are handled through context-aware services.  Legacy JSON
3D jobs are rejected explicitly and must be migrated before they are requeued;
the production worker never imports ``backend.legacy_app``.
"""

from __future__ import annotations

from ..context import AppContext
from .registry import JobHandlerRegistry
from .sub2api import create_handler
from .three_d import create_registry as create_three_d_registry


def create_registry(context: AppContext) -> JobHandlerRegistry:
    if not isinstance(context, AppContext):
        raise TypeError("create_registry requires an AppContext")
    registry = JobHandlerRegistry()
    registry.register("sub2api_import", create_handler(context))
    # Merge the context-aware 3D handlers without importing the compatibility
    # HTTP app. ``JobHandlerRegistry`` intentionally rejects duplicate kinds,
    # so only the names owned by the 3D module are copied here.
    three_d_registry = create_three_d_registry(context)
    for kind in three_d_registry.kinds():
        registry.register(kind, three_d_registry.resolve(kind))
    return registry


__all__ = ["create_registry"]
