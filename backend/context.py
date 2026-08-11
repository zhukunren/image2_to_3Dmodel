"""Application dependency container.

The ASGI application historically exposed infrastructure through module globals
in ``backend.main``.  New code receives an :class:`AppContext` instead.  The
container is deliberately small: it owns long-lived infrastructure and lazily
constructs domain services, which keeps tests free to inject fakes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .config import Settings
from .db.session import assert_schema_migrated
from .object_storage import ObjectStorage
from .storage import Database


@dataclass(slots=True)
class AppContext:
    """Explicit dependencies shared by routers, services, and workers.

    ``database`` and ``object_storage`` may be ``None`` for a metadata-only
    development process or a unit test.  Services fail with a clear runtime
    error when an operation requires an unavailable dependency.
    """

    settings: Settings
    database: Database | None = None
    object_storage: ObjectStorage | None = None
    task_executor: Any = None
    metrics: Any = None
    audit_logger: Any = None
    extensions: dict[str, Any] = field(default_factory=dict)
    _services: dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_settings(
        cls,
        settings: Settings | None = None,
        *,
        database: Database | None = None,
        object_storage: ObjectStorage | None = None,
        task_executor: Any = None,
        metrics: Any = None,
        audit_logger: Any = None,
        initialize_database: bool = True,
    ) -> "AppContext":
        """Build a context from configuration and optional injected objects.

        Factories are imported locally so importing this module never starts a
        database or object-store connection.  Production failures propagate;
        development callers may deliberately inject ``None``.
        """

        resolved = settings or Settings.from_env()
        resolved.validate()
        if database is None:
            database = Database(
                resolved.database_url,
                encryption_key=resolved.explicit_db_encryption_key or resolved.credential_key or None,
                # Production workers must consume an Alembic-managed schema;
                # only local development keeps the create_all convenience.
                auto_initialize=initialize_database and resolved.environment != "production",
            )
        if resolved.environment == "production" and database is not None:
            try:
                assert_schema_migrated(database)
            except Exception:
                # A failed production schema gate must not leak an engine or
                # connection pool when a context is created by a worker or a
                # test harness rather than through ``bootstrap``.
                database.close()
                raise
        if object_storage is None:
            object_storage = ObjectStorage(
                backend=resolved.storage_backend,
                root=resolved.storage_dir,
                endpoint=resolved.s3_endpoint,
                bucket=resolved.s3_bucket,
                region=resolved.s3_region,
                access_key=resolved.s3_access_key,
                secret_key=resolved.s3_secret_key,
            )
        context = cls(
            settings=resolved,
            database=database,
            object_storage=object_storage,
            task_executor=task_executor,
            metrics=metrics,
            audit_logger=audit_logger,
        )
        # The provider adapter is explicit and injectable.  It keeps the
        # modular app independent from ``legacy_app`` while still allowing
        # tests and staged deployments to replace it with a fake callback.
        from .services.image_provider import ImageProviderClient

        image_provider = ImageProviderClient(resolved)
        context.extensions.setdefault("image_provider", image_provider)
        context.extensions.setdefault("image_provider_client", image_provider)
        if task_executor is None:
            # Select the queue adapter from immutable settings.  The handler
            # closure is still shared by the in-process executor, while the
            # Redis adapter serializes the same bounded JobSpec for an
            # independent worker process.  Keeping selection here prevents a
            # modular production app from accidentally using process-local
            # tasks just because no executor was injected by a test.
            from .workers.sub2api import create_handler as create_sub2api_handler

            # Keep the local executor useful for the migrated Sub2API path.
            # Production Redis workers use the same handler through the
            # compatibility registry in a separate process.
            context.extensions.setdefault("job_handler:sub2api_import", create_sub2api_handler(context))
            from .workers.three_d import create_provider_handler as create_three_d_provider_handler

            context.extensions.setdefault("job_handler:three_d_provider", create_three_d_provider_handler(context))

            async def execute_three_d(job: Any) -> Any:
                return await context.service("three_d").execute_job(job)

            context.extensions.setdefault("job_handler:three_d", execute_three_d)

            # A configured provider uses the same service in development's
            # retrying in-process executor. Production Redis workers register
            # this handler through ``backend.workers.compat_registry``.
            if resolved.three_d_provider_url:
                from .workers.three_d import create_provider_handler

                context.extensions.setdefault("job_handler:three_d_provider", create_provider_handler(context))

            async def dispatch(job: Any) -> Any:
                callback = context.extensions.get(f"job_handler:{job.kind}") or context.extensions.get("job_handler")
                if callback is None:
                    raise RuntimeError("job_handler_not_configured")
                result = callback(job)
                if hasattr(result, "__await__"):
                    return await result
                return result

            async def persist_state(record: Any) -> None:
                if context.database is None or not record.owner_id:
                    return
                if record.kind in {"three_d", "three_d_simulation", "three_d_provider"}:
                    # SQL is authoritative. A provider handler can finish
                    # after an API request has cancelled the job; never let
                    # that late queue transition resurrect a terminal row.
                    current = context.database.get_three_d_job(record.id, user_id=record.owner_id)
                    if current and current.get("status") in {"succeeded", "failed", "cancelled"}:
                        if current.get("status") != record.status:
                            return
                    payload = {"id": record.id, "status": record.status, "error": record.error}
                    if record.result is not None:
                        payload["result"] = record.result
                    context.database.upsert_three_d_job(payload, user_id=record.owner_id)
                elif record.kind == "sub2api_import":
                    server_id = str(record.metadata.get("server_id") or "").strip()
                    if server_id:
                        current = context.database.get_sub2api_import_job(record.id, user_id=record.owner_id)
                        mapped_status = "completed" if record.status == "succeeded" else "failed" if record.status == "failed" else "pending" if record.status == "queued" else record.status
                        if current and current.get("status") in {"completed", "failed", "cancelled"} and current.get("status") != mapped_status:
                            return
                        payload = {
                            "id": record.id,
                            "server_id": server_id,
                            "status": "completed" if record.status == "succeeded" else "failed" if record.status == "failed" else "pending" if record.status == "queued" else record.status,
                            "error": record.error,
                        }
                        if record.result is not None:
                            payload["result"] = record.result
                        context.database.upsert_sub2api_import_job(payload, user_id=record.owner_id)

            from .workers.factory import create_executor

            context.task_executor = create_executor(
                resolved,
                handler=dispatch,
                on_state=persist_state,
            )
        return context

    def require_database(self) -> Database:
        if self.database is None:
            raise RuntimeError("database dependency is not configured")
        return self.database

    def require_object_storage(self) -> ObjectStorage:
        if self.object_storage is None:
            raise RuntimeError("object storage dependency is not configured")
        return self.object_storage

    def service(self, name: str) -> Any:
        """Return a lazily constructed service by its stable domain name."""

        key = str(name).strip().lower().replace("-", "_")
        if key not in self._services:
            from .services import SERVICE_TYPES

            service_type = SERVICE_TYPES.get(key)
            if service_type is None:
                raise KeyError(f"unknown service: {name}")
            self._services[key] = service_type(self)
        return self._services[key]

    def audit_event(
        self,
        event: str,
        *,
        actor_id: str | None = None,
        request_id: str | None = None,
        **fields: Any,
    ) -> None:
        """Emit one bounded audit event through the configured logger.

        The context owns this small boundary so services and workers do not
        need an HTTP ``Request`` object (or a dependency on ``backend.app``).
        ``AuditLogger`` performs recursive secret redaction; callers should
        still pass only event metadata and never request/response bodies.
        """

        logger = self.audit_logger
        if logger is None:
            # Worker processes construct a context without an ASGI app.  A
            # lazy logger keeps that path observable without importing the
            # logging stack during module import or requiring FastAPI state.
            from .ops.observability import AuditLogger, configure_json_logging

            configure_json_logging(level=getattr(self.settings, "log_level", "INFO"))
            logger = AuditLogger()
            self.audit_logger = logger
        record = getattr(logger, "record", None)
        if callable(record):
            record(
                str(event or "audit.event")[:120],
                actor_id=str(actor_id)[:160] if actor_id else None,
                request_id=str(request_id)[:160] if request_id else None,
                **fields,
            )

    def audit_provider(
        self,
        provider: str,
        operation: str,
        status: str,
        *,
        error_code: str | None = None,
        status_code: int | None = None,
        user_id: str | None = None,
        job_id: str | None = None,
        server_id: str | None = None,
        provider_status: str | None = None,
        duration_ms: float | None = None,
        request_id: str | None = None,
        **extra: Any,
    ) -> None:
        """Record provider request metadata without payloads or credentials.

        This is intentionally a whitelist of operational fields.  A provider
        adapter can report the outcome, stable error code, tenant/job identity
        and bounded numeric counters, but it cannot accidentally log a token,
        password, request body, or complete upstream response.
        """

        fields: dict[str, Any] = {
            "provider": str(provider or "unknown")[:80],
            "operation": str(operation or "request")[:160],
            "status": str(status or "unknown")[:40],
        }
        optional_text = {
            "error_code": error_code,
            "user_id": user_id,
            "job_id": job_id,
            "server_id": server_id,
            "provider_status": provider_status,
        }
        for key, value in optional_text.items():
            if value is not None and str(value).strip():
                fields[key] = str(value).strip()[:240]
        if status_code is not None:
            try:
                fields["status_code"] = max(0, min(999, int(status_code)))
            except (TypeError, ValueError):
                pass
        if duration_ms is not None:
            try:
                fields["duration_ms"] = round(max(0.0, min(86_400_000.0, float(duration_ms))), 3)
            except (TypeError, ValueError):
                pass
        # Only known numeric counters are accepted as extension fields;
        # mappings/lists could contain a provider response and arbitrary names
        # could accidentally carry a credential (for example ``token``).
        allowed_numeric = {
            "count",
            "outputs",
            "bytes",
            "processed",
            "added",
            "refreshed",
            "failed",
            "attempt",
            "retry",
            "queue_depth",
        }
        for key, value in extra.items():
            normalized_key = str(key).strip().lower().replace("-", "_")
            if normalized_key in allowed_numeric and isinstance(value, (int, float)) and not isinstance(value, bool):
                fields[normalized_key] = value
        self.audit_event("provider.request", actor_id=user_id, request_id=request_id, **fields)

    # Descriptive aliases keep call sites readable and provide a stable seam
    # for worker integrations that use a ``record_*`` naming convention.
    audit_provider_request = audit_provider

    # ``get_service`` is a deliberately boring alias for dependency-injection
    # frameworks that conventionally call their resolver ``get_*``.
    get_service = service

    @property
    def auth_service(self) -> Any:
        return self.service("auth")

    @property
    def account_service(self) -> Any:
        return self.service("account")

    @property
    def asset_service(self) -> Any:
        return self.service("asset")

    @property
    def image_service(self) -> Any:
        return self.service("image")

    @property
    def three_d_service(self) -> Any:
        return self.service("three_d")

    @property
    def work_service(self) -> Any:
        return self.service("work")

    @property
    def history_service(self) -> Any:
        return self.service("history")

    @property
    def sub2api_service(self) -> Any:
        return self.service("sub2api")

    def close(self) -> None:
        """Release owned resources; injected resources are safe to close too."""

        if self.database is not None:
            self.database.close()


def context_from_request(request: Any) -> AppContext:
    """Resolve the context attached by ASGI startup middleware.

    Keeping this dependency in ``backend.context`` means routers do not need
    to import the legacy ``backend.main`` module.  Tests can attach a context
    to ``request.app.state.image2_context`` or pass one directly to a router
    factory.
    """

    app = getattr(request, "app", None)
    state = getattr(app, "state", None)
    context = getattr(state, "image2_context", None)
    if not isinstance(context, AppContext):
        raise RuntimeError("AppContext is not attached to the application")
    return context


__all__ = ["AppContext", "context_from_request"]
