"""Database-backed recovery helpers for worker restarts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any


def recover_stale_jobs(database: Any, *, timeout_seconds: float = 900.0, requeue: bool = False) -> dict[str, int]:
    """Resolve queued/running jobs left by a dead worker.

    The existing ``Database`` facade deliberately exposes bounded dictionaries
    rather than SQLAlchemy sessions to callers.  This helper uses that public
    surface and is safe to call repeatedly during startup.  By default stale
    jobs are marked failed with a stable error code; deployments with an
    external queue may pass ``requeue=True`` and let the adapter claim them
    again.
    """

    if database is None:
        return {"examined": 0, "recovered": 0}
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=max(1.0, float(timeout_seconds)))
    recovered = 0
    examined = 0
    # 3D rows predate the generic job table and keep their own repository.
    # Sub2API imports use a dedicated table but must follow the same lease
    # semantics so a worker restart cannot strand them indefinitely.
    collections: list[tuple[list[dict[str, Any]], str]] = []
    list_three_d_jobs = getattr(database, "list_three_d_jobs", None)
    if callable(list_three_d_jobs):
        three_d_jobs = list_three_d_jobs(statuses={"queued", "running"}, limit=10_000)
        if isinstance(three_d_jobs, list):
            collections.append((three_d_jobs, "three_d"))
    list_import_jobs = getattr(database, "list_sub2api_import_jobs", None)
    if callable(list_import_jobs):
        import_jobs = list_import_jobs(statuses={"pending", "queued", "running"}, limit=10_000)
        if isinstance(import_jobs, list):
            collections.append((import_jobs, "sub2api_import"))

    for jobs, kind in collections:
        for job in jobs:
            examined += 1
            updated_at = job.get("updated_at")
            if isinstance(updated_at, str):
                try:
                    updated_at = datetime.fromisoformat(updated_at.replace("Z", "+00:00"))
                except ValueError:
                    updated_at = None
            if updated_at is not None and getattr(updated_at, "tzinfo", None) is None:
                updated_at = updated_at.replace(tzinfo=timezone.utc)
            if updated_at is not None and updated_at > cutoff:
                continue
            if kind == "sub2api_import":
                status = "pending" if requeue else "failed"
                error = None if requeue else "worker_restarted"
                database.upsert_sub2api_import_job(
                    {"id": job["id"], "server_id": job["server_id"], "status": status, "error": error},
                    user_id=job["user_id"],
                )
            else:
                status = "queued" if requeue else "failed"
                error = None if requeue else "worker_restarted"
                database.upsert_three_d_job(
                    {"id": job["id"], "status": status, "progress": job.get("progress", 0), "error": error},
                    user_id=job.get("user_id"),
                )
            recovered += 1
    return {"examined": examined, "recovered": recovered}


__all__ = ["recover_stale_jobs"]
