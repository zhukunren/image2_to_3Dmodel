"""Helpers for enforcing tenant ownership across foreign-key references.

The schema currently stores resource IDs and tenant IDs in separate columns.
Until composite foreign keys can be introduced without a data backfill, every
write path must check the target row's tenant explicitly.  The helper keeps
that rule identical in repositories and in the legacy ``Database`` facade.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session


def assert_reference_owner(
    session: Session,
    model: type[Any],
    reference_id: str | None,
    user_id: str | None,
    *,
    resource: str,
) -> None:
    """Reject a cross-tenant foreign-key reference.

    Missing references fail before the row is flushed.  This gives SQLite and
    PostgreSQL the same API-visible error instead of relying on backend-specific
    foreign-key timing.  Rows without an owner are not assignable to an
    authenticated tenant; they must be migrated or explicitly created with the
    same ``user_id`` first.
    """

    if not reference_id or not user_id:
        return
    target = session.get(model, reference_id)
    if target is None:
        raise ValueError(f"{resource}_not_found")
    if getattr(target, "user_id", None) != user_id:
        raise PermissionError(f"{resource} belongs to another user")


__all__ = ["assert_reference_owner"]
