"""Application configuration for IMAGE2 Studio.

Configuration is intentionally represented as one immutable object so that
startup validation and tests do not have to reconstruct environment variables
in several modules.  ``backend.main`` keeps compatibility aliases for the
existing API tests while new code should depend on :class:`Settings`.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit


def _text(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def _flag(name: str, default: bool) -> bool:
    value = _text(name, "true" if default else "false").lower()
    return value not in {"0", "false", "no", "off"}


def _int(name: str, default: int) -> int:
    try:
        return int(_text(name, str(default)))
    except ValueError:
        return default


def _float(name: str, default: float) -> float:
    try:
        return float(_text(name, str(default)))
    except ValueError:
        return default


def _bounded_timeout(name: str, default: float, *, minimum: float = 0.5, maximum: float = 3600.0) -> float:
    """Parse an operator timeout while keeping outbound waits bounded."""

    value = _float(name, default)
    if value != value:  # NaN is not a useful timeout and breaks comparisons.
        value = default
    return max(minimum, min(maximum, value))


@dataclass(frozen=True, slots=True)
class Settings:
    root: Path
    data_dir: Path
    state_file: Path
    storage_dir: Path
    storage_backend: str
    s3_endpoint: str | None
    s3_bucket: str
    s3_region: str | None
    s3_access_key: str | None
    s3_secret_key: str | None
    credential_key: str
    host: str
    port: int
    environment: str
    admin_token: str
    admin_name: str
    require_auth: bool
    allow_dev_anonymous: bool
    legacy_state_enabled: bool
    default_user_id: str
    session_ttl_seconds: int
    three_d_enabled: bool
    three_d_provider_url: str
    three_d_provider_token: str
    three_d_provider_create_path: str
    three_d_provider_status_path: str
    three_d_provider_cancel_path: str
    three_d_provider_retry_path: str
    three_d_provider_capabilities_path: str
    three_d_provider_timeout_seconds: float
    three_d_provider_poll_seconds: float
    three_d_provider_max_poll_seconds: float
    three_d_provider_max_source_bytes: int
    sub2api_mock: bool
    sub2api_backend: str
    image2api_upstream_url: str
    image2api_upstream_token: str
    sub2api_allowed_hosts: frozenset[str]
    provider_allowed_hosts: frozenset[str]
    allow_private_outbound: bool
    max_body_bytes: int
    max_image_response_bytes: int
    max_asset_bytes: int
    max_user_assets: int
    max_user_asset_bytes: int
    user_image_quota: int
    rate_limit_per_minute: int
    rate_limit_backend: str
    rate_limit_redis_url: str
    rate_limit_redis_prefix: str
    remote_timeout_seconds: float
    image_request_timeout_seconds: float
    account_sync_timeout_seconds: float
    storage_health_timeout_seconds: float
    database_url: str
    explicit_db_encryption_key: str
    allow_sqlite_production: bool
    cors_origins: tuple[str, ...]
    queue_backend: str
    redis_url: str
    redis_queue_name: str
    job_max_attempts: int
    job_timeout_seconds: float
    job_backoff_seconds: float
    allow_inprocess_workers: bool
    require_https: bool
    csrf_enabled: bool
    log_level: str

    @classmethod
    def from_env(cls, root: Path | None = None) -> "Settings":
        project_root = root or Path(__file__).resolve().parents[1]
        data_dir = Path(_text("IMAGE2_DATA_DIR", str(project_root / ".image2-data")))
        environment = _text("ENVIRONMENT", _text("NODE_ENV", "development")).lower()
        explicit_db_key = _text("IMAGE2_DB_ENCRYPTION_KEY")
        credential_key = explicit_db_key or _text("IMAGE2_CREDENTIAL_KEY")
        storage_backend = _text("IMAGE2_STORAGE_BACKEND", "local").lower() or "local"
        raw_hosts = {
            item.lower().rstrip(".")
            for item in _text("SUB2API_ALLOWED_HOSTS").split(",")
            if item.strip()
        }
        provider_hosts = {
            item.lower().rstrip(".")
            for item in _text("IMAGE2_PROVIDER_ALLOWED_HOSTS").split(",")
            if item.strip()
        }
        # Normalize a harmless trailing slash once so Starlette's exact-origin
        # comparison cannot silently reject an otherwise valid deployment.
        raw_origins = tuple(item.strip().rstrip("/") for item in _text("CORS_ORIGINS").split(",") if item.strip())
        queue_backend = _text("IMAGE2_QUEUE_BACKEND", "redis" if environment == "production" else "inprocess").lower() or "inprocess"
        redis_url = _text("IMAGE2_REDIS_URL", _text("REDIS_URL"))
        rate_limit_backend = _text(
            "IMAGE2_RATE_LIMIT_BACKEND",
            "redis" if environment == "production" and queue_backend == "redis" else "inprocess",
        ).lower() or "inprocess"
        max_image_response_bytes = max(1024, _int("IMAGE2_MAX_IMAGE_RESPONSE_BYTES", 20 * 1024 * 1024))
        max_asset_bytes = max(1024, _int("IMAGE2_MAX_ASSET_BYTES", max_image_response_bytes))
        return cls(
            root=project_root,
            data_dir=data_dir,
            state_file=Path(_text("IMAGE2_STATE_FILE", str(data_dir / "state.json"))),
            storage_dir=Path(_text("IMAGE2_STORAGE_DIR", str(data_dir / "objects"))),
            storage_backend=storage_backend,
            s3_endpoint=_text("IMAGE2_S3_ENDPOINT") or None,
            s3_bucket=_text("IMAGE2_S3_BUCKET"),
            s3_region=_text("IMAGE2_S3_REGION") or None,
            s3_access_key=_text("IMAGE2_S3_ACCESS_KEY") or None,
            s3_secret_key=_text("IMAGE2_S3_SECRET_KEY") or None,
            credential_key=credential_key,
            host=_text("HOST", "127.0.0.1"),
            port=_int("PORT", 8000),
            environment=environment,
            admin_token=_text("IMAGE2_ADMIN_TOKEN", _text("ADMIN_TOKEN")),
            admin_name=_text("IMAGE2_ADMIN_NAME", "本地管理员"),
            require_auth=_flag("REQUIRE_ADMIN_AUTH", False) or environment == "production",
            allow_dev_anonymous=_flag("ALLOW_DEV_ANONYMOUS", True),
            legacy_state_enabled=_flag("IMAGE2_ENABLE_LEGACY_STATE", environment != "production"),
            default_user_id=_text("IMAGE2_DEFAULT_USER_ID", "local") or "local",
            session_ttl_seconds=max(300, _int("IMAGE2_SESSION_TTL_SECONDS", 7 * 24 * 3600)),
            three_d_enabled=_flag("THREE_D_ENABLED", True),
            three_d_provider_url=_text("THREE_D_PROVIDER_URL").rstrip("/"),
            three_d_provider_token=_text("THREE_D_PROVIDER_TOKEN"),
            three_d_provider_create_path=_text("THREE_D_PROVIDER_CREATE_PATH", "/v1/3d/jobs") or "/v1/3d/jobs",
            three_d_provider_status_path=_text("THREE_D_PROVIDER_STATUS_PATH", "/v1/3d/jobs/{job_id}") or "/v1/3d/jobs/{job_id}",
            three_d_provider_cancel_path=_text("THREE_D_PROVIDER_CANCEL_PATH", "/v1/3d/jobs/{job_id}/cancel") or "/v1/3d/jobs/{job_id}/cancel",
            three_d_provider_retry_path=_text("THREE_D_PROVIDER_RETRY_PATH", "/v1/3d/jobs/{job_id}/retry") or "/v1/3d/jobs/{job_id}/retry",
            three_d_provider_capabilities_path=_text("THREE_D_PROVIDER_CAPABILITIES_PATH", "/v1/3d/capabilities") or "/v1/3d/capabilities",
            three_d_provider_timeout_seconds=_bounded_timeout("THREE_D_PROVIDER_TIMEOUT_SECONDS", 30.0, minimum=5.0, maximum=300.0),
            three_d_provider_poll_seconds=_bounded_timeout("THREE_D_PROVIDER_POLL_SECONDS", 2.0, minimum=1.0, maximum=300.0),
            three_d_provider_max_poll_seconds=_bounded_timeout("THREE_D_PROVIDER_MAX_POLL_SECONDS", 1800.0, minimum=30.0, maximum=86_400.0),
            three_d_provider_max_source_bytes=max(1024, _int("THREE_D_PROVIDER_MAX_SOURCE_BYTES", 10 * 1024 * 1024)),
            sub2api_mock=_flag("SUB2API_MOCK", False),
            sub2api_backend=_text("IMAGE2_SUB2API_BACKEND", "database").lower(),
            image2api_upstream_url=_text("IMAGE2API_UPSTREAM_URL").rstrip("/"),
            image2api_upstream_token=_text("IMAGE2API_UPSTREAM_TOKEN"),
            sub2api_allowed_hosts=frozenset(raw_hosts),
            provider_allowed_hosts=frozenset(provider_hosts),
            allow_private_outbound=_flag("IMAGE2_ALLOW_PRIVATE_OUTBOUND", environment != "production"),
            max_body_bytes=2 * 1024 * 1024,
            max_image_response_bytes=max_image_response_bytes,
            max_asset_bytes=max_asset_bytes,
            max_user_assets=max(1, _int("IMAGE2_MAX_USER_ASSETS", 5000)),
            max_user_asset_bytes=max(max_asset_bytes, _int("IMAGE2_MAX_USER_ASSET_BYTES", 5 * 1024 * 1024 * 1024)),
            user_image_quota=max(0, _int("IMAGE2_USER_IMAGE_QUOTA", 0)),
            rate_limit_per_minute=max(10, _int("IMAGE2_RATE_LIMIT_PER_MINUTE", 120)),
            rate_limit_backend=rate_limit_backend,
            rate_limit_redis_url=_text("IMAGE2_RATE_LIMIT_REDIS_URL", redis_url),
            rate_limit_redis_prefix=_text("IMAGE2_RATE_LIMIT_REDIS_PREFIX", "image2:ratelimit") or "image2:ratelimit",
            remote_timeout_seconds=_bounded_timeout("SUB2API_TIMEOUT_SECONDS", 12.0, maximum=300.0),
            image_request_timeout_seconds=_bounded_timeout("IMAGE2API_IMAGE_TIMEOUT_SECONDS", _bounded_timeout("IMAGE_REQUEST_TIMEOUT_SECONDS", 180.0, maximum=3600.0), maximum=3600.0),
            account_sync_timeout_seconds=_bounded_timeout("IMAGE2API_ACCOUNT_TIMEOUT_SECONDS", _bounded_timeout("ACCOUNT_SYNC_TIMEOUT_SECONDS", 90.0, maximum=900.0), maximum=900.0),
            storage_health_timeout_seconds=max(0.5, min(30.0, _float("IMAGE2_STORAGE_HEALTH_TIMEOUT_SECONDS", 5.0))),
            database_url=_text("DATABASE_URL") or f"sqlite:///{(data_dir / 'studio.db').as_posix()}",
            explicit_db_encryption_key=explicit_db_key,
            allow_sqlite_production=_flag("IMAGE2_ALLOW_SQLITE_PRODUCTION", False),
            cors_origins=raw_origins,
            queue_backend=queue_backend,
            redis_url=redis_url,
            redis_queue_name=_text("IMAGE2_REDIS_QUEUE", "image2:jobs") or "image2:jobs",
            job_max_attempts=max(1, min(20, _int("IMAGE2_JOB_MAX_ATTEMPTS", 3))),
            job_timeout_seconds=max(1.0, min(86_400.0, _float("IMAGE2_JOB_TIMEOUT_SECONDS", 900.0))),
            job_backoff_seconds=max(0.0, min(3_600.0, _float("IMAGE2_JOB_BACKOFF_SECONDS", 2.0))),
            allow_inprocess_workers=_flag("IMAGE2_ALLOW_INPROCESS_WORKERS", False),
            require_https=_flag("IMAGE2_REQUIRE_HTTPS", environment == "production"),
            csrf_enabled=_flag("IMAGE2_CSRF_ENABLED", True),
            log_level=_text("LOG_LEVEL", "INFO").upper() or "INFO",
        )

    def validate(self) -> None:
        if self.environment == "production" and not self.explicit_db_encryption_key:
            raise RuntimeError("IMAGE2_DB_ENCRYPTION_KEY must be configured in production")
        if self.environment == "production" and self.database_url.startswith("sqlite") and not self.allow_sqlite_production:
            raise RuntimeError("PostgreSQL is required in production; set IMAGE2_ALLOW_SQLITE_PRODUCTION=true only for a single-node deployment")
        if self.storage_backend not in {"local", "s3"}:
            raise RuntimeError("IMAGE2_STORAGE_BACKEND must be local or s3")
        if self.port < 1 or self.port > 65535:
            raise RuntimeError("PORT must be between 1 and 65535")
        if self.queue_backend not in {"inprocess", "redis"}:
            raise RuntimeError("IMAGE2_QUEUE_BACKEND must be inprocess or redis")
        if self.rate_limit_backend not in {"inprocess", "redis"}:
            raise RuntimeError("IMAGE2_RATE_LIMIT_BACKEND must be inprocess or redis")
        if self.rate_limit_backend == "redis" and not self.rate_limit_redis_url:
            raise RuntimeError("IMAGE2_RATE_LIMIT_REDIS_URL is required when IMAGE2_RATE_LIMIT_BACKEND=redis")
        if self.sub2api_backend not in {"database", "db", "sql", "sqlalchemy", "legacy", "json"}:
            raise RuntimeError("IMAGE2_SUB2API_BACKEND must be database or explicit legacy compatibility mode")
        if self.environment == "production" and self.sub2api_backend in {"legacy", "json"}:
            raise RuntimeError("production Sub2API routes require database backend; legacy JSON is migration-only")
        if self.environment == "production" and self.queue_backend == "inprocess" and not self.allow_inprocess_workers:
            raise RuntimeError("production requires IMAGE2_QUEUE_BACKEND=redis; set IMAGE2_ALLOW_INPROCESS_WORKERS=true only for a single-node emergency deployment")
        if self.queue_backend == "redis" and not self.redis_url:
            raise RuntimeError("IMAGE2_REDIS_URL is required when IMAGE2_QUEUE_BACKEND=redis")
        for origin in self.cors_origins:
            parsed = urlsplit(origin)
            if (
                origin == "*"
                or parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
                or parsed.username
                or parsed.password
            ):
                raise RuntimeError("CORS_ORIGINS must contain explicit HTTP(S) origins without wildcards, paths, or credentials")
        for name, value in (("IMAGE2API_UPSTREAM_URL", self.image2api_upstream_url), ("THREE_D_PROVIDER_URL", self.three_d_provider_url)):
            if not value:
                continue
            try:
                parsed = urlsplit(value)
                _ = parsed.port
            except ValueError as exc:
                raise RuntimeError(f"{name} has an invalid port") from exc
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
                raise RuntimeError(f"{name} must be a credential-free HTTP(S) URL without query or fragment")
            hostname = parsed.hostname.lower().rstrip(".")
            if self.environment == "production" and not self.provider_allowed_hosts:
                raise RuntimeError(f"IMAGE2_PROVIDER_ALLOWED_HOSTS is required when {name} is configured in production")
            if self.provider_allowed_hosts and not any(hostname == allowed or (allowed.startswith("*.") and hostname.endswith(allowed[1:])) for allowed in self.provider_allowed_hosts):
                raise RuntimeError(f"{name} host is not in IMAGE2_PROVIDER_ALLOWED_HOSTS")
            if self.environment == "production" and not self.allow_private_outbound:
                import ipaddress

                try:
                    address = ipaddress.ip_address(hostname)
                except ValueError:
                    address = None
                if address is not None and (address.is_private or address.is_loopback or address.is_link_local or address.is_reserved):
                    raise RuntimeError(f"{name} points to a private outbound address")

    def configured_origins(self) -> list[str]:
        if self.cors_origins:
            return list(self.cors_origins)
        if self.environment == "production":
            return []
        return ["http://localhost", "http://127.0.0.1", "http://localhost:8000", "http://127.0.0.1:8000"]


__all__ = ["Settings"]
