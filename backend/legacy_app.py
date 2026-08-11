from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import ipaddress
import io
import inspect
import json
import mimetypes
import os
import re
import secrets
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from uuid import uuid4

from fastapi import Body, FastAPI, File, HTTPException, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from starlette.exceptions import HTTPException as StarletteHTTPException
from sqlalchemy import text as sql_text

try:
    from .bootstrap import create_database, create_object_storage, recover_database
    from .context import AppContext
    from .frontend_static import register_frontend
    from .api.routes import register_api_routes
    from .ops.middleware import install_observability
    from .ops.observability import MetricsRegistry
    from .ops.security import SecurityPolicyError, validate_http_url
    from .workers.factory import create_executor
    from .workers.contracts import JobSpec
    from .workers.registry import JobHandlerRegistry
    from .db.repositories.accounts import AccountRepository
    from .db.repositories.assets import AssetRepository
    from .db.repositories.history import HistoryRepository
    from .db.repositories.users import UserRepository
    from .runtime_tasks import TaskRegistry
    from .object_storage import ObjectNotFound, ObjectStorage
    from .storage import Database
    from .config import Settings
except ImportError:  # Allows ``python backend/main.py`` from the project root.
    from bootstrap import create_database, create_object_storage, recover_database
    from context import AppContext
    from frontend_static import register_frontend
    from api.routes import register_api_routes
    from ops.middleware import install_observability
    from ops.observability import MetricsRegistry
    from ops.security import SecurityPolicyError, validate_http_url
    from workers.factory import create_executor
    from workers.contracts import JobSpec
    from workers.registry import JobHandlerRegistry
    from db.repositories.accounts import AccountRepository
    from db.repositories.assets import AssetRepository
    from db.repositories.history import HistoryRepository
    from db.repositories.users import UserRepository
    from runtime_tasks import TaskRegistry
    from object_storage import ObjectNotFound, ObjectStorage
    from storage import Database
    from config import Settings

try:  # Optional dependency; the stdlib fallback keeps local installs working.
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover - depends on deployment extras
    Fernet = None  # type: ignore[assignment,misc]
    InvalidToken = Exception  # type: ignore[assignment,misc]

try:  # Optional dependency for the configured S3-compatible backend.
    import boto3
except ImportError:  # pragma: no cover - depends on deployment extras
    boto3 = None


settings = Settings.from_env()
settings.validate()

# Compatibility aliases are intentionally kept while the route modules are
# migrated. New code should consume ``settings`` instead of reading globals.
ROOT = settings.root
DATA_DIR = settings.data_dir
STATE_FILE = settings.state_file
STORAGE_DIR = settings.storage_dir
STORAGE_BACKEND = settings.storage_backend
S3_ENDPOINT = settings.s3_endpoint
S3_BUCKET = settings.s3_bucket
S3_REGION = settings.s3_region
S3_ACCESS_KEY = settings.s3_access_key
S3_SECRET_KEY = settings.s3_secret_key
CREDENTIAL_KEY = settings.credential_key
HOST = settings.host
PORT = settings.port
ENVIRONMENT = settings.environment
ADMIN_TOKEN = settings.admin_token
ADMIN_NAME = settings.admin_name
REQUIRE_AUTH = settings.require_auth
ALLOW_DEV_ANONYMOUS = settings.allow_dev_anonymous
LEGACY_STATE_ENABLED = settings.legacy_state_enabled
DEFAULT_USER_ID = settings.default_user_id
SESSION_TTL_SECONDS = settings.session_ttl_seconds
THREE_D_ENABLED = settings.three_d_enabled
THREE_D_PROVIDER_URL = settings.three_d_provider_url
THREE_D_PROVIDER_TOKEN = settings.three_d_provider_token
THREE_D_PROVIDER_CREATE_PATH = settings.three_d_provider_create_path
THREE_D_PROVIDER_STATUS_PATH = settings.three_d_provider_status_path
THREE_D_PROVIDER_CANCEL_PATH = settings.three_d_provider_cancel_path
THREE_D_PROVIDER_RETRY_PATH = settings.three_d_provider_retry_path
THREE_D_PROVIDER_CAPABILITIES_PATH = settings.three_d_provider_capabilities_path
THREE_D_PROVIDER_TIMEOUT_SECONDS = settings.three_d_provider_timeout_seconds
THREE_D_PROVIDER_POLL_SECONDS = settings.three_d_provider_poll_seconds
THREE_D_PROVIDER_MAX_POLL_SECONDS = settings.three_d_provider_max_poll_seconds
THREE_D_PROVIDER_MAX_SOURCE_BYTES = settings.three_d_provider_max_source_bytes
SUB2API_MOCK = settings.sub2api_mock
IMAGE2API_UPSTREAM_URL = settings.image2api_upstream_url
IMAGE2API_UPSTREAM_TOKEN = settings.image2api_upstream_token
SUB2API_ALLOWED_HOSTS = set(settings.sub2api_allowed_hosts)
PROVIDER_ALLOWED_HOSTS = set(settings.provider_allowed_hosts)
ALLOW_PRIVATE_OUTBOUND = settings.allow_private_outbound
MAX_BODY_BYTES = settings.max_body_bytes
MAX_IMAGE_RESPONSE_BYTES = settings.max_image_response_bytes
MAX_ASSET_BYTES = settings.max_asset_bytes
MAX_USER_ASSETS = settings.max_user_assets
MAX_USER_ASSET_BYTES = settings.max_user_asset_bytes
QUEUE_BACKEND = settings.queue_backend
REDIS_URL = settings.redis_url
REDIS_QUEUE_NAME = settings.redis_queue_name
JOB_MAX_ATTEMPTS = settings.job_max_attempts
JOB_TIMEOUT_SECONDS = settings.job_timeout_seconds
JOB_BACKOFF_SECONDS = settings.job_backoff_seconds
# A value of zero keeps the user-level image quota unlimited. Deployments can
# set a positive limit without changing the API contract.
USER_IMAGE_QUOTA = settings.user_image_quota
RATE_LIMIT_PER_MINUTE = settings.rate_limit_per_minute
# Work and history APIs persist metadata only. Small data URLs are retained for
# offline previews; larger image payloads are represented by a digest instead.
MAX_WORK_DATA_URL_CHARS = 512 * 1024
MAX_WORK_TEXT_LENGTH = 4000
MAX_WORKS = 500
MAX_GENERATION_HISTORY = 500
MAX_ASSETS = 1000
ACCOUNT_TYPES = {"Free", "Plus", "ProLite", "Pro", "Team"}
ACCOUNT_STATUSES = {"正常", "限流", "异常", "禁用"}
SUPPORTED_FORMATS = ["glb", "obj", "fbx", "stl"]
REMOTE_TIMEOUT_SECONDS = settings.remote_timeout_seconds
# Image generation is intentionally slower than account and metadata calls. Keep
# its timeout independent so a normal generation is not mistaken for an outage.
IMAGE_REQUEST_TIMEOUT_SECONDS = settings.image_request_timeout_seconds
# Account metadata is cheap to read, while an explicit refresh may contact every
# account concurrently. Keep this separate from the short Sub2API metadata timeout.
ACCOUNT_SYNC_TIMEOUT_SECONDS = settings.account_sync_timeout_seconds


class ApiError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        self.status_code = status_code
        self.code = code
        self.message = message
        super().__init__(message)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Turn redirects into HTTP errors so credentials never cross origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def urlopen_no_redirect(request: urllib.request.Request, *, timeout: float):
    """Open an outbound request without urllib's implicit redirect handling."""
    return _NO_REDIRECT_OPENER.open(request, timeout=timeout)


def error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": {"code": code, "error": message}})


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_now() -> str:
    return utc_now().isoformat().replace("+00:00", "Z")


def parse_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def non_negative_number(value: Any, default: int = 0) -> int:
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return default
    return max(0, number)


def optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def normalize_account(value: dict[str, Any], token: str | None = None) -> dict[str, Any]:
    raw_token = token if token is not None else value.get("access_token", value.get("accessToken", ""))
    return {
        "id": str(value.get("id") or f"acc_{uuid4().hex}"),
        "access_token": str(raw_token or "").strip(),
        "type": value.get("type") if value.get("type") in ACCOUNT_TYPES else "Free",
        "status": value.get("status") if value.get("status") in ACCOUNT_STATUSES else "正常",
        "quota": non_negative_number(value.get("quota")),
        "imageQuotaUnknown": parse_bool(value.get("imageQuotaUnknown", value.get("image_quota_unknown"))),
        "email": optional_text(value.get("email")),
        "restoreAt": optional_text(value.get("restoreAt", value.get("restore_at"))),
        "success": non_negative_number(value.get("success")),
        "fail": non_negative_number(value.get("fail")),
        "lastUsedAt": optional_text(value.get("lastUsedAt", value.get("last_used_at"))),
    }


def account_quota_from_limits(item: dict[str, Any]) -> tuple[int | None, str | None, bool | None]:
    """Read the image quota from the compatible image2api account shape."""
    limits = item.get("limits_progress")
    if not isinstance(limits, list):
        return None, None, None
    for limit in limits:
        if not isinstance(limit, dict) or str(limit.get("feature_name", "")) != "image_gen":
            continue
        return (
            non_negative_number(limit.get("remaining")),
            optional_text(limit.get("reset_after")),
            False,
        )
    return 0, None, True


def upstream_account_updates(item: dict[str, Any]) -> dict[str, Any] | None:
    """Translate live image2api account metadata into the Studio account shape."""
    if not isinstance(item, dict):
        return None
    token = optional_text(item.get("access_token", item.get("accessToken")))
    if not token:
        return None
    derived_quota, derived_restore, derived_unknown = account_quota_from_limits(item)
    raw_quota = item.get("quota")
    quota = raw_quota if raw_quota is not None else derived_quota
    unknown = item.get("imageQuotaUnknown", item.get("image_quota_unknown"))
    if unknown is None:
        unknown = derived_unknown if derived_unknown is not None else raw_quota is None
    restore = item.get("restoreAt", item.get("restore_at"))
    if restore is None:
        restore = derived_restore
    updates: dict[str, Any] = {
        "access_token": token,
        "type": item.get("type"),
        "status": item.get("status"),
        "quota": non_negative_number(quota),
        "imageQuotaUnknown": parse_bool(unknown),
        "email": item.get("email"),
        "restoreAt": restore,
        "success": item.get("success"),
        "fail": item.get("fail"),
        "lastUsedAt": item.get("lastUsedAt", item.get("last_used_at")),
    }
    return updates


def default_accounts() -> list[dict[str, Any]]:
    now = utc_now()
    seeds = [
        ("01", "Pro", "正常", 18, 42, 1, 8),
        ("02", "Plus", "正常", 12, 29, 0, 23),
        ("03", "Free", "限流", 0, 14, 3, 71),
        ("04", "Team", "正常", 36, 67, 2, 4),
        ("05", "Free", "异常", 0, 6, 11, 122),
        ("06", "ProLite", "正常", 24, 55, 0, 52),
        ("07", "Plus", "禁用", 0, 9, 4, 318),
        ("08", "Free", "正常", 4, 11, 1, 37),
    ]
    accounts: list[dict[str, Any]] = []
    for suffix, account_type, status, quota, success, fail, age_minutes in seeds:
        last_used = (now - timedelta(minutes=age_minutes)).isoformat().replace("+00:00", "Z")
        restore_at = (now + timedelta(minutes=45)).isoformat().replace("+00:00", "Z") if status == "限流" else None
        accounts.append(normalize_account({
            "id": f"acc_demo_{suffix}",
            "access_token": f"demo_access_token_{suffix}",
            "type": account_type,
            "status": status,
            "quota": quota,
            "email": f"studio-{account_type.lower()}-{suffix}@example.test",
            "restoreAt": restore_at,
            "success": success,
            "fail": fail,
            "lastUsedAt": last_used,
        }))
    return accounts


def default_state() -> dict[str, Any]:
    return {
        "version": 1,
        "accounts": default_accounts(),
        "servers": [],
        "three_d_jobs": {},
        "three_d_idempotency": {},
        "works": [],
        "generation_history": [],
        "usage_events": [],
        "assets": {},
        "users": {},
        "sessions": {},
    }


state_lock = threading.RLock()
rate_limit_lock = threading.Lock()
rate_limit_buckets: dict[str, list[float]] = {}
server_secrets: dict[str, dict[str, str]] = {}
remote_token_cache: dict[str, tuple[str, float]] = {}


_DISK_SECRET_KEYS = {
    "access_token",
    "accesstoken",
    "refresh_token",
    "refreshtoken",
    "authorization",
    "api_key",
    "apikey",
    "password",
    "client_secret",
    "clientsecret",
    "secret",
    "token",
}


def _disk_key_name(value: Any) -> str:
    return str(value).strip().lower().replace("-", "").replace("_", "")


def _credential_material() -> bytes:
    # A configured key is recommended. The development fallback remains
    # deterministic across restarts without writing another secret to disk.
    material = CREDENTIAL_KEY or ADMIN_TOKEN or f"{ROOT.resolve()}::{ENVIRONMENT}::image2"
    return hashlib.sha256(material.encode("utf-8")).digest()


_CREDENTIAL_MATERIAL = _credential_material()
_FERNET = None
if Fernet is not None:
    _FERNET = Fernet(base64.urlsafe_b64encode(_CREDENTIAL_MATERIAL))


def _xor_credential(data: bytes, nonce: bytes) -> bytes:
    output = bytearray()
    counter = 0
    while len(output) < len(data):
        block = hashlib.sha256(_CREDENTIAL_MATERIAL + nonce + counter.to_bytes(4, "big")).digest()
        output.extend(block)
        counter += 1
    return bytes(left ^ right for left, right in zip(data, output))


def encrypt_credential(value: Any) -> Any:
    if not isinstance(value, str) or not value or value.startswith("enc:"):
        return value
    raw = value.encode("utf-8")
    if _FERNET is not None:
        return "enc:fernet:" + _FERNET.encrypt(raw).decode("ascii")
    nonce = secrets.token_bytes(16)
    encrypted = _xor_credential(raw, nonce)
    mac = hmac.new(_CREDENTIAL_MATERIAL, nonce + encrypted, hashlib.sha256).digest()
    return "enc:stdlib:" + base64.urlsafe_b64encode(nonce + mac + encrypted).decode("ascii")


def decrypt_credential(value: Any) -> Any:
    if not isinstance(value, str) or not value.startswith("enc:"):
        return value
    try:
        if value.startswith("enc:fernet:") and _FERNET is not None:
            return _FERNET.decrypt(value[11:].encode("ascii")).decode("utf-8")
        if value.startswith("enc:stdlib:"):
            packed = base64.urlsafe_b64decode(value[11:].encode("ascii"))
            nonce, mac, encrypted = packed[:16], packed[16:48], packed[48:]
            expected = hmac.new(_CREDENTIAL_MATERIAL, nonce + encrypted, hashlib.sha256).digest()
            if not hmac.compare_digest(mac, expected):
                return ""
            return _xor_credential(encrypted, nonce).decode("utf-8")
    except (ValueError, UnicodeError, binascii.Error, InvalidToken):
        return ""
    return ""


def _protect_state_for_disk(value: Any, key_name: str | None = None) -> Any:
    if isinstance(value, dict):
        return {
            str(key): _protect_state_for_disk(item, str(key))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_protect_state_for_disk(item, key_name) for item in value]
    if key_name and _disk_key_name(key_name) in {_disk_key_name(item) for item in _DISK_SECRET_KEYS}:
        return encrypt_credential(value)
    return value


def _restore_state_from_disk(value: Any, key_name: str | None = None) -> Any:
    if isinstance(value, dict):
        return {str(key): _restore_state_from_disk(item, str(key)) for key, item in value.items()}
    if isinstance(value, list):
        return [_restore_state_from_disk(item, key_name) for item in value]
    if key_name and _disk_key_name(key_name) in {_disk_key_name(item) for item in _DISK_SECRET_KEYS}:
        restored = decrypt_credential(value)
        # A key mismatch must never turn an encrypted credential into an empty
        # string and then overwrite the only on-disk copy. Preserve the wrapper
        # until the deployment supplies the original encryption key.
        if isinstance(value, str) and value.startswith("enc:") and restored == "":
            return value
        return restored
    return value


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        value = default_state()
        persist_state(value)
        return value
    try:
        raw = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("state root must be an object")
        raw = _restore_state_from_disk(raw)
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        if ENVIRONMENT == "production":
            raise RuntimeError("IMAGE2_STATE_FILE is invalid or unreadable") from exc
        # Keep a recoverable copy before falling back to a clean development
        # state; a malformed state file must never be silently overwritten.
        try:
            backup = STATE_FILE.with_name(f"{STATE_FILE.name}.corrupt-{int(time.time())}")
            STATE_FILE.replace(backup)
        except OSError:
            pass
        value = default_state()
        persist_state(value)
        return value
    raw.setdefault("version", 1)
    raw.setdefault("accounts", [])
    raw.setdefault("servers", [])
    raw.setdefault("three_d_jobs", {})
    raw.setdefault("three_d_idempotency", {})
    if not isinstance(raw.get("users"), (dict, list)):
        raw["users"] = {}
    if not isinstance(raw.get("sessions"), dict):
        raw["sessions"] = {}
    # These collections were added after the original account/3D state format.
    # Keep malformed or legacy values usable without rewriting unrelated state.
    if not isinstance(raw.get("works"), list):
        raw["works"] = []
    if not isinstance(raw.get("generation_history"), list):
        raw["generation_history"] = []
    if not isinstance(raw.get("usage_events"), list):
        raw["usage_events"] = []
    if not isinstance(raw.get("assets"), (dict, list)):
        raw["assets"] = {}
    raw["accounts"] = [normalize_account(item) for item in raw["accounts"] if isinstance(item, dict)]
    for collection_name in ("works", "generation_history"):
        for item in raw.get(collection_name, []):
            if isinstance(item, dict) and not item.get("user_id"):
                item["user_id"] = "local"
    if isinstance(raw.get("assets"), dict):
        for item in raw["assets"].values():
            if isinstance(item, dict) and not item.get("user_id"):
                item["user_id"] = "local"
    elif isinstance(raw.get("assets"), list):
        for item in raw["assets"]:
            if isinstance(item, dict) and not item.get("user_id"):
                item["user_id"] = "local"
    if isinstance(raw.get("three_d_jobs"), dict):
        for item in raw["three_d_jobs"].values():
            if isinstance(item, dict) and not item.get("user_id"):
                item["user_id"] = "local"
            if isinstance(item, dict) and item.get("status") in {"queued", "running"}:
                item["status"] = "failed"
                item["updated_at"] = iso_now()
                item["error"] = {"message": "worker_restarted"}
    for server in raw["servers"]:
        job = server.get("import_job") if isinstance(server, dict) else None
        if isinstance(job, dict) and job.get("status") in {"pending", "running"}:
            job["status"] = "failed"
            job["updated_at"] = iso_now()
            job["errors"] = [{"name": "server", "error": "server_restarted"}]
    # Rewrite legacy plaintext credentials in protected form on startup.
    persist_state(raw)
    return raw


def persist_state(value: dict[str, Any] | None = None) -> None:
    if not LEGACY_STATE_ENABLED:
        return
    snapshot = value if value is not None else state
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        temporary = STATE_FILE.with_suffix(".tmp")
        protected = _protect_state_for_disk(snapshot)
        temporary.write_text(json.dumps(protected, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(STATE_FILE)
    except OSError:
        if ENVIRONMENT == "production":
            raise
        # Development can still be inspected from a read-only checkout; the
        # process-local state remains available for that offline use case.


state = load_state() if LEGACY_STATE_ENABLED else default_state()

# Database and object storage are the source of truth for authenticated users.
# The legacy JSON state is retained only for migration and offline development.
DATABASE_URL = settings.database_url
EXPLICIT_DB_ENCRYPTION_KEY = settings.explicit_db_encryption_key
DB_ENCRYPTION_KEY = EXPLICIT_DB_ENCRYPTION_KEY or CREDENTIAL_KEY or None
database = create_database(settings)
object_storage, object_storage_error = create_object_storage(settings)
recover_database(database, DEFAULT_USER_ID, timeout_seconds=settings.job_timeout_seconds)

# The prototype account console used the encrypted legacy JSON state. Public
# deployments use the SQL account table so multiple workers share one pool;
# local development keeps the demo state until an operator explicitly opts in
# with IMAGE2_ACCOUNTS_BACKEND=database.
USE_DATABASE_ACCOUNTS = database is not None and (
    ENVIRONMENT == "production" or os.getenv("IMAGE2_ACCOUNTS_BACKEND", "").strip().lower() == "database"
)


_SENSITIVE_KEY_NAMES = {
    "access_token",
    "accesstoken",
    "refresh_token",
    "refreshtoken",
    "authorization",
    "api_key",
    "apikey",
    "password",
    "client_secret",
    "clientsecret",
    "secret",
    "token",
}


def _compact_key(value: Any) -> str:
    return str(value).strip().lower().replace("-", "").replace("_", "")


def _safe_json_value(value: Any, depth: int = 0) -> Any:
    """Copy JSON-compatible metadata while dropping credential-like fields."""
    if depth > 4:
        return None
    if isinstance(value, dict):
        result: dict[str, Any] = {}
        for key, item in list(value.items())[:80]:
            if not isinstance(key, str) or _compact_key(key) in {
                _compact_key(name) for name in _SENSITIVE_KEY_NAMES
            }:
                continue
            compact = _compact_key(key)
            # Generated image responses often contain a large data URL or a
            # b64_json field. They are never part of persisted metadata.
            if compact in {"b64json", "base64", "imagebytes", "rawimage", "dataurl"}:
                continue
            if compact == "data" and isinstance(item, str) and item.lstrip().lower().startswith("data:"):
                continue
            clean = _safe_json_value(item, depth + 1)
            if clean is not None:
                result[key[:120]] = clean
        return result
    if isinstance(value, list):
        result = []
        for item in value[:80]:
            clean = _safe_json_value(item, depth + 1)
            if clean is not None:
                result.append(clean)
        return result
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return ""
        if text.lower().startswith("data:"):
            return None
        return text[:MAX_WORK_TEXT_LENGTH]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return None


def _bounded_text(value: Any, default: str = "", maximum: int = MAX_WORK_TEXT_LENGTH) -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text[:maximum] if text else default


def _safe_image_reference(value: Any) -> tuple[str | None, dict[str, Any] | None]:
    """Return a displayable image reference and a bounded metadata summary.

    Data URLs above ``MAX_WORK_DATA_URL_CHARS`` are intentionally not stored;
    callers still receive a stable digest so a 3D task can identify its source.
    """
    if not isinstance(value, str):
        return None, None
    text = value.strip()
    if not text:
        return None, None
    if text.lower().startswith("data:"):
        header, separator, encoded = text.partition(",")
        if not separator or ";base64" not in header.lower():
            return None, None
        mime = header[5:].split(";", 1)[0].strip().lower()
        if not mime.startswith("image/"):
            return None, None
        try:
            decoded = base64.b64decode(encoded, validate=True)
        except (ValueError, binascii.Error):
            return None, None
        digest = hashlib.sha256(decoded).hexdigest()
        summary = {
            "kind": "data-url",
            "sha256": digest,
            "mime_type": mime,
            "bytes": len(decoded),
        }
        if len(text) <= MAX_WORK_DATA_URL_CHARS:
            return text, summary
        return None, summary
    if text.lower().startswith(("http://", "https://", "/")):
        return text[:2048], {"kind": "url", "url": text[:2048]}
    # blob: URLs and arbitrary strings are browser-local or unsafe to persist.
    return None, None


def _record_id(value: Any, prefix: str) -> str:
    text = _bounded_text(value, maximum=160)
    if text and all(character.isalnum() or character in "._-" for character in text):
        return text
    return f"{prefix}_{uuid4().hex}"


def _asset_owner_id(payload: Any, fallback: str = "local") -> str:
    """Return a path-safe ownership component without trusting path syntax."""
    value = payload if isinstance(payload, dict) else {}
    owner = value.get("user_id", value.get("owner_id", value.get("userId", value.get("ownerId", fallback))))
    owner = _bounded_text(owner, fallback, 160)
    return owner if re.fullmatch(r"[A-Za-z0-9._-]+", owner) else fallback


def _asset_bytes_from_payload(payload: Any) -> tuple[bytes | None, str | None]:
    """Decode an optional upload payload while retaining metadata-only support.

    Existing clients send ``src``/``image_data`` data URLs.  New clients may
    send ``content_base64`` or raw ``content`` to ``/api/assets/upload``.
    Invalid or oversized data is ignored here so a metadata record can still
    be created and represented by its safe digest.
    """
    if not isinstance(payload, dict):
        return None, None
    raw_value: Any = payload.get("content")
    if isinstance(raw_value, (bytes, bytearray, memoryview)):
        raw = bytes(raw_value)
        mime = optional_text(payload.get("content_type", payload.get("mime_type", payload.get("mimeType"))))
        return (raw, mime) if raw and len(raw) <= MAX_ASSET_BYTES else (None, mime)

    encoded_value = payload.get("content_base64", payload.get("contentBase64"))
    if not isinstance(encoded_value, str):
        for key in ("src", "image_data", "imageData", "data"):
            candidate = payload.get(key)
            if isinstance(candidate, str) and candidate.strip().lower().startswith("data:"):
                encoded_value = candidate.strip()
                break
    if not isinstance(encoded_value, str) or not encoded_value.strip():
        return None, None
    text = encoded_value.strip()
    mime = optional_text(payload.get("content_type", payload.get("mime_type", payload.get("mimeType"))))
    if text.lower().startswith("data:"):
        header, separator, encoded = text.partition(",")
        if not separator or ";base64" not in header.lower():
            return None, mime
        mime = mime or optional_text(header[5:].split(";", 1)[0])
        text = encoded
    try:
        raw = base64.b64decode(text, validate=True)
    except (ValueError, binascii.Error):
        return None, mime
    if not raw or len(raw) > MAX_ASSET_BYTES:
        return None, mime
    return raw, mime


def _store_asset_bytes_locked(candidate: dict[str, Any], payload: Any) -> None:
    """Write optional bytes and attach a non-sensitive object reference."""
    raw, mime = _asset_bytes_from_payload(payload)
    if raw is None:
        return
    if object_storage is None:
        candidate["storage_error"] = "asset_storage_not_configured"
        return
    asset_id = _bounded_text(candidate.get("id"), "asset", 160)
    owner_id = _asset_owner_id(candidate, _asset_owner_id(payload))
    key = f"users/{owner_id}/assets/{asset_id}"
    content_type = mime or optional_text(candidate.get("mime_type")) or "application/octet-stream"
    try:
        object_storage.put(key, raw, content_type=content_type)
    except Exception:  # pragma: no cover - provider/network dependent
        candidate["storage_error"] = "asset_storage_unavailable"
        return
    candidate["storage_key"] = key
    candidate["storage_backend"] = object_storage.backend
    candidate["sha256"] = hashlib.sha256(raw).hexdigest()
    candidate["bytes"] = len(raw)
    candidate["size"] = len(raw)
    if not candidate.get("mime_type"):
        candidate["mime_type"] = content_type


def _asset_record(
    payload: Any,
    asset_id: str | None = None,
    work_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    resolved_id = _record_id(asset_id or payload.get("id", payload.get("asset_id", payload.get("assetId"))), "asset")
    source = payload.get(
        "src",
        payload.get(
            "url",
            payload.get("image_url", payload.get("imageUrl", payload.get("image_data", payload.get("imageData")))),
        ),
    )
    safe_src, image_ref = _safe_image_reference(source)
    created_at = _bounded_text(payload.get("created_at", payload.get("createdAt")), iso_now(), 80)
    record: dict[str, Any] = {
        "id": resolved_id,
        "kind": _bounded_text(payload.get("kind", payload.get("type")), "image", 80),
        "mime_type": _bounded_text(payload.get("mime_type", payload.get("mimeType")), "", 120),
        "created_at": created_at,
        "updated_at": iso_now(),
    }
    owner = _bounded_text(user_id or payload.get("user_id", payload.get("userId")), "", 160)
    if owner:
        record["user_id"] = owner
    owner_id = optional_text(payload.get("user_id", payload.get("owner_id", payload.get("userId", payload.get("ownerId")))))
    if owner_id:
        record["user_id"] = owner_id[:160]
        record["owner_id"] = owner_id[:160]
    storage_key = optional_text(payload.get("storage_key", payload.get("storageKey")))
    if storage_key:
        record["storage_key"] = storage_key[:1024]
        record["storage_backend"] = _bounded_text(payload.get("storage_backend", payload.get("storageBackend")), STORAGE_BACKEND, 40)
    content_sha = optional_text(payload.get("sha256", payload.get("content_sha256", payload.get("contentSha256"))))
    if content_sha:
        record["sha256"] = content_sha[:128]
    for key in ("title", "label", "prompt", "source"):
        value = _bounded_text(payload.get(key), "", MAX_WORK_TEXT_LENGTH if key == "prompt" else 240)
        if value:
            record[key] = value
    if work_id:
        record["work_id"] = work_id
    for key in ("width", "height", "bytes", "size"):
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            record[key] = max(0, int(value))
    for source_key, target_key, maximum in (
        ("storage_key", "storage_key", 1024),
        ("storageKey", "storage_key", 1024),
        ("storage_backend", "storage_backend", 40),
        ("storageBackend", "storage_backend", 40),
        ("sha256", "sha256", 64),
        ("content_sha256", "sha256", 64),
        ("original_name", "original_name", 240),
    ):
        value = _bounded_text(payload.get(source_key), "", maximum)
        if value:
            record[target_key] = value
    if safe_src:
        record["src"] = safe_src
    if image_ref:
        record["image_ref"] = image_ref
    metadata = _safe_json_value(payload.get("metadata"))
    if isinstance(metadata, dict) and metadata:
        record["metadata"] = metadata
    return record


def _asset_store_locked() -> dict[str, dict[str, Any]]:
    raw = state.get("assets")
    if isinstance(raw, dict):
        return raw
    converted: dict[str, dict[str, Any]] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict):
                normalized = _asset_record(item)
                converted[normalized["id"]] = normalized
    state["assets"] = converted
    return converted


def _remember_asset_locked(
    payload: Any,
    asset_id: str | None = None,
    work_id: str | None = None,
    user_id: str | None = None,
) -> dict[str, Any]:
    assets = _asset_store_locked()
    candidate = _asset_record(payload, asset_id=asset_id, work_id=work_id, user_id=user_id)
    existing = assets.get(candidate["id"])
    if existing:
        # Preserve the original creation time and merge only safe metadata.
        candidate["created_at"] = existing.get("created_at", candidate["created_at"])
        candidate["work_id"] = work_id or existing.get("work_id")
        candidate["user_id"] = user_id or existing.get("user_id")
        merged = dict(existing)
        merged.update({key: value for key, value in candidate.items() if value not in (None, "")})
        candidate = merged
    _store_asset_bytes_locked(candidate, payload)
    assets[candidate["id"]] = candidate
    if len(assets) > MAX_ASSETS:
        ordered = sorted(assets.items(), key=lambda pair: str(pair[1].get("updated_at", "")), reverse=True)
        state["assets"] = dict(ordered[:MAX_ASSETS])
    return candidate


def _find_asset_locked(asset_id: str) -> dict[str, Any] | None:
    assets = _asset_store_locked()
    item = assets.get(asset_id)
    if isinstance(item, dict):
        return item
    for work in state.get("works", []):
        if isinstance(work, dict) and str(work.get("id")) == asset_id:
            return _asset_record(work, asset_id=asset_id, work_id=str(work.get("id")))
    return None


def _work_record(payload: Any) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    work_id = _record_id(payload.get("id", payload.get("work_id", payload.get("workId"))), "work")
    source = payload.get(
        "src",
        payload.get(
            "url",
            payload.get("image_url", payload.get("imageUrl", payload.get("image_data", payload.get("imageData")))),
        ),
    )
    safe_src, image_ref = _safe_image_reference(source)
    created_at = _bounded_text(payload.get("created_at", payload.get("createdAt")), iso_now(), 80)
    asset_id = _record_id(payload.get("asset_id", payload.get("assetId", work_id)), "asset")
    record: dict[str, Any] = {
        "id": work_id,
        "asset_id": asset_id,
        "title": _bounded_text(payload.get("title", payload.get("name")), "未命名作品", 240),
        "prompt": _bounded_text(payload.get("prompt"), "", MAX_WORK_TEXT_LENGTH),
        "model": _bounded_text(payload.get("model"), "", 160),
        "size": _bounded_text(payload.get("size"), "", 80),
        "style": _bounded_text(payload.get("style"), "", 160),
        "source": _bounded_text(payload.get("source"), "remote", 80),
        "favorite": parse_bool(payload.get("favorite", payload.get("is_favorite"))),
        "created_at": created_at,
        "updated_at": iso_now(),
    }
    owner = _bounded_text(payload.get("user_id", payload.get("userId")), "", 160)
    if owner:
        record["user_id"] = owner
    record["is_favorite"] = record["favorite"]
    if safe_src:
        record["src"] = safe_src
    if image_ref:
        record["image_ref"] = image_ref
    tags = payload.get("tags")
    if isinstance(tags, list):
        record["tags"] = [_bounded_text(item, maximum=80) for item in tags if str(item).strip()][:32]
    metadata = _safe_json_value(payload.get("metadata"))
    if isinstance(metadata, dict) and metadata:
        record["metadata"] = metadata
    return record


def _safe_work(work: Any) -> dict[str, Any]:
    clean = _safe_json_value(work)
    return clean if isinstance(clean, dict) else {}


def _safe_asset(asset: Any) -> dict[str, Any]:
    clean = _safe_json_value(asset)
    if not isinstance(clean, dict):
        return {}
    # Storage paths are internal implementation details and must never be
    # returned to a browser or accepted as a download URL.
    clean.pop("storage_key", None)
    clean.pop("storage_backend", None)
    return clean


def _redact_storage_metadata(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _redact_storage_metadata(item)
            for key, item in value.items()
            if key not in {"storage_key", "storage_backend"}
        }
    if isinstance(value, list):
        return [_redact_storage_metadata(item) for item in value]
    return value


def _state_owner_matches(item: Any, user: dict[str, Any] | None) -> bool:
    if not isinstance(item, dict):
        return False
    owner = str(item.get("user_id", item.get("owner_id", "")) or "")
    if not owner:
        return False
    if user is None:
        return False
    user_id = str(user.get("id", ""))
    if owner == user_id:
        return True
    # Legacy records were assigned to local/dev-anonymous during migration.
    return (
        owner in {"local", "dev-anonymous"}
        and user_id in {"local", "dev-anonymous"}
        and not REQUIRE_AUTH
        and ENVIRONMENT != "production"
    )


def _history_record(payload: Any, history_id: str | None = None) -> dict[str, Any]:
    payload = payload if isinstance(payload, dict) else {}
    resolved_id = _record_id(history_id or payload.get("id", payload.get("history_id", payload.get("historyId"))), "history")
    source_asset_id = payload.get("source_asset_id", payload.get("sourceAssetId"))
    source_asset_id = _bounded_text(source_asset_id, "", 160)
    record: dict[str, Any] = {
        "id": resolved_id,
        "type": _bounded_text(payload.get("type", payload.get("kind", payload.get("operation"))), "image", 80),
        "status": _bounded_text(payload.get("status"), "completed", 40),
        "prompt": _bounded_text(payload.get("prompt"), "", MAX_WORK_TEXT_LENGTH),
        "model": _bounded_text(payload.get("model"), "", 160),
        "size": _bounded_text(payload.get("size"), "", 80),
        "source_asset_id": source_asset_id,
        "work_id": _bounded_text(payload.get("work_id", payload.get("workId")), "", 160),
        "created_at": _bounded_text(payload.get("created_at", payload.get("createdAt")), iso_now(), 80),
        "updated_at": iso_now(),
    }
    owner = _bounded_text(payload.get("user_id", payload.get("userId")), "", 160)
    if owner:
        record["user_id"] = owner
    record["operation"] = record["type"]
    source_asset = _safe_json_value(payload.get("source_asset", payload.get("sourceAsset")))
    if isinstance(source_asset, dict) and source_asset:
        record["source_asset"] = source_asset
    for key in ("duration_ms", "count"):
        value = payload.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            record[key] = max(0, int(value))
    error = _safe_json_value(payload.get("error"))
    result = _safe_json_value(payload.get("result"))
    metadata = _safe_json_value(payload.get("metadata"))
    if error not in (None, "", {}):
        record["error"] = error
    if result not in (None, "", {}):
        record["result"] = result
    if metadata not in (None, "", {}):
        record["metadata"] = metadata
    return record


def _safe_history(item: Any) -> dict[str, Any]:
    clean = _safe_json_value(item)
    return clean if isinstance(clean, dict) else {}


ANONYMOUS_USER_ID = DEFAULT_USER_ID


def _users_store_locked() -> dict[str, dict[str, Any]]:
    raw = state.get("users")
    if isinstance(raw, dict):
        return raw
    converted: dict[str, dict[str, Any]] = {}
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, dict) and item.get("id"):
                converted[str(item["id"])] = item
    state["users"] = converted
    return converted


def _sessions_store_locked() -> dict[str, dict[str, Any]]:
    raw = state.get("sessions")
    if isinstance(raw, dict):
        return raw
    state["sessions"] = {}
    return state["sessions"]


def _password_hash(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 180_000)
    return "pbkdf2_sha256$180000$" + base64.urlsafe_b64encode(salt).decode("ascii") + "$" + digest.hex()


def _password_matches(password: str, encoded: Any) -> bool:
    if not isinstance(encoded, str) or not encoded.startswith("pbkdf2_sha256$"):
        return False
    try:
        _, rounds_text, salt_text, digest_text = encoded.split("$", 3)
        rounds = int(rounds_text)
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds).hex()
    except (TypeError, ValueError, binascii.Error):
        return False
    return hmac.compare_digest(expected, digest_text)


def _public_user(user: dict[str, Any] | None) -> dict[str, Any]:
    if not user:
        return {"id": ANONYMOUS_USER_ID, "name": "本地访客", "role": "anonymous"}
    return {
        "id": str(user.get("id", "")),
        "email": _bounded_text(user.get("email"), "", 320),
        "name": _bounded_text(user.get("name"), "", 240),
        "role": _bounded_text(user.get("role"), "user", 40),
        "created_at": _bounded_text(user.get("created_at"), "", 80),
    }


def _session_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _session_user_locked(token: str) -> dict[str, Any] | None:
    digest = _session_digest(token)
    sessions = _sessions_store_locked()
    session = sessions.get(digest)
    if not isinstance(session, dict):
        return None
    expires_at = str(session.get("expires_at", ""))
    try:
        expires = datetime.fromisoformat(expires_at.replace("Z", "+00:00"))
    except ValueError:
        expires = utc_now() - timedelta(seconds=1)
    if expires <= utc_now() or session.get("revoked"):
        sessions.pop(digest, None)
        return None
    user_id = str(session.get("user_id", ""))
    user = _users_store_locked().get(user_id)
    return user if isinstance(user, dict) else None


def request_user(request: Request, *, required: bool | None = None) -> dict[str, Any]:
    """Resolve a session bearer token while preserving local dev anonymity."""
    if required is None:
        required = REQUIRE_AUTH
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    if token and ADMIN_TOKEN and hmac.compare_digest(token, ADMIN_TOKEN):
        return {"id": "admin", "name": ADMIN_NAME, "role": "admin", "email": ""}
    if token:
        with state_lock:
            user = _session_user_locked(token)
            if user:
                return user
        raise ApiError(401, "session_invalid", "登录会话无效或已过期")
    if not required and not REQUIRE_AUTH and ALLOW_DEV_ANONYMOUS and is_loopback(request):
        return {"id": ANONYMOUS_USER_ID, "name": "本地访客", "role": "anonymous", "email": ""}
    raise ApiError(401, "authentication_required", "需要登录会话")


def _session_response(user: dict[str, Any]) -> dict[str, Any]:
    token = secrets.token_urlsafe(32)
    now = utc_now()
    expires = now + timedelta(seconds=SESSION_TTL_SECONDS)
    session = {
        "user_id": str(user["id"]),
        "created_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": expires.isoformat().replace("+00:00", "Z"),
        "revoked": False,
    }
    with state_lock:
        _sessions_store_locked()[_session_digest(token)] = session
        persist_state()
    return {"token": token, "token_type": "Bearer", "expires_at": session["expires_at"], "user": _public_user(user)}


def _lookup_user_locked(identifier: str) -> dict[str, Any] | None:
    needle = identifier.strip().lower()
    for user in _users_store_locked().values():
        if not isinstance(user, dict):
            continue
        if str(user.get("email", "")).lower() == needle or str(user.get("name", "")).lower() == needle or str(user.get("id", "")).lower() == needle:
            return user
    return None


def _upsert_history_locked(payload: Any, history_id: str | None = None) -> dict[str, Any]:
    record = _history_record(payload, history_id=history_id)
    records = state.setdefault("generation_history", [])
    if not isinstance(records, list):
        records = []
        state["generation_history"] = records
    for index, existing in enumerate(records):
        if isinstance(existing, dict) and str(existing.get("id")) == record["id"]:
            record["created_at"] = existing.get("created_at", record["created_at"])
            records[index] = record
            return record
    records.insert(0, record)
    del records[MAX_GENERATION_HISTORY:]
    return record


def _source_asset_locked(asset_id: str, supplied: Any = None) -> dict[str, Any] | None:
    existing = _find_asset_locked(asset_id)
    if existing:
        return _safe_asset(existing)
    if isinstance(supplied, dict):
        remembered = _remember_asset_locked(supplied, asset_id=asset_id)
        return _safe_asset(remembered)
    return None


def _source_asset_for_user(asset_id: str, user_id: str, supplied: Any = None) -> dict[str, Any] | None:
    if database is not None:
        existing = database.get_asset(asset_id, user_id=user_id)
        if existing:
            return existing
        if isinstance(supplied, dict):
            payload = dict(supplied)
            payload["id"] = asset_id
            return _persist_asset_for_user(payload, user_id)
        return None
    return _source_asset_locked(asset_id, supplied)


def _history_repository_for_database() -> HistoryRepository | None:
    """Resolve the SQL history boundary for the compatibility handlers.

    The legacy app still owns the JSON fallback for offline development, but
    authenticated requests backed by SQL must go through the repository so
    route code no longer depends on ``Database``'s broad facade methods.
    """

    if database is None:
        return None
    return HistoryRepository(database)


def _record_image_generation_history(payload: dict[str, Any], result: Any, operation: str = "image", user_id: str | None = None) -> None:
    """Persist a small completion record without retaining generated pixels."""
    if not isinstance(result, dict):
        result = {}
    data = result.get("data")
    count = len(data) if isinstance(data, list) else 0
    history_payload = {
        "id": f"history_{uuid4().hex}",
        "type": operation,
        "status": "completed",
        "prompt": payload.get("prompt", ""),
        "model": payload.get("model", ""),
        "size": payload.get("size", ""),
        "count": count,
        "result": {
            "created": result.get("created"),
            "count": count,
            "response_format": payload.get("response_format", "b64_json"),
        },
    }
    repository = _history_repository_for_database()
    if repository is not None and user_id:
        repository.upsert(history_payload, user_id=user_id)
        return
    with state_lock:
        _upsert_history_locked(history_payload)
        persist_state()


def _record_usage_event(
    user_id: str,
    *,
    operation: str = "image",
    status: str = "succeeded",
    outputs: int = 0,
    bytes: int = 0,
    error_code: str | None = None,
) -> None:
    """Write a redacted usage event for an image request attempt."""

    resolved_user = _bounded_text(user_id, "", 160) or ANONYMOUS_USER_ID
    repository = _history_repository_for_database()
    if repository is not None:
        repository.record_usage(
            resolved_user,
            operation=operation,
            status=status,
            units=1,
            outputs=max(0, int(outputs or 0)),
            bytes=max(0, int(bytes or 0)),
            error_code=_bounded_text(error_code, "", 160) or None,
        )
        return
    # Keep the local compatibility path observable when the optional database
    # is unavailable.  The same event shape is used by the usage endpoint.
    event = {
        "id": f"usage_{uuid4().hex}",
        "user_id": resolved_user,
        "operation": _bounded_text(operation, "image", 80),
        "status": "failed" if str(status).lower() in {"failed", "error", "failure"} else "succeeded",
        "units": 1,
        "outputs": max(0, int(outputs or 0)),
        "bytes": max(0, int(bytes or 0)),
        "error_code": _bounded_text(error_code, "", 160) or None,
        "created_at": iso_now(),
    }
    with state_lock:
        events = state.setdefault("usage_events", [])
        if not isinstance(events, list):
            events = []
            state["usage_events"] = events
        events.insert(0, event)
        del events[MAX_GENERATION_HISTORY:]
        persist_state()


def _usage_summary(user_id: str) -> dict[str, Any]:
    """Return durable request totals plus the user's current asset footprint."""

    resolved_user = _bounded_text(user_id, "", 160) or ANONYMOUS_USER_ID
    repository = _history_repository_for_database()
    if repository is not None:
        summary = repository.usage(resolved_user)
        asset_count, asset_bytes = AssetRepository(database).usage(resolved_user)
    else:
        with state_lock:
            events = [
                item for item in state.get("usage_events", [])
                if isinstance(item, dict) and str(item.get("user_id", "")) == resolved_user
            ]
            summary = {
                "user_id": resolved_user,
                "requests": sum(non_negative_number(item.get("units"), 1) for item in events),
                "succeeded": sum(non_negative_number(item.get("units"), 1) for item in events if str(item.get("status", "")).lower() == "succeeded"),
                "failed": sum(non_negative_number(item.get("units"), 1) for item in events if str(item.get("status", "")).lower() == "failed"),
                "outputs": sum(non_negative_number(item.get("outputs")) for item in events),
                "bytes": sum(non_negative_number(item.get("bytes")) for item in events),
                "operations": {},
                "last_request_at": events[0].get("created_at") if events else None,
            }
            for item in events:
                operation = _bounded_text(item.get("operation"), "image", 80)
                bucket = summary["operations"].setdefault(operation, {"requests": 0, "succeeded": 0, "failed": 0, "outputs": 0, "bytes": 0})
                units = non_negative_number(item.get("units"), 1)
                bucket["requests"] += units
                bucket["outputs"] += non_negative_number(item.get("outputs"))
                bucket["bytes"] += non_negative_number(item.get("bytes"))
                if str(item.get("status", "")).lower() == "succeeded":
                    bucket["succeeded"] += units
                elif str(item.get("status", "")).lower() == "failed":
                    bucket["failed"] += units
            assets = state.get("assets", {})
            values = list(assets.values()) if isinstance(assets, dict) else assets if isinstance(assets, list) else []
            owned_assets = [item for item in values if isinstance(item, dict) and str(item.get("user_id", "")) == resolved_user]
            asset_count = len(owned_assets)
            asset_bytes = sum(non_negative_number(item.get("bytes", item.get("byte_size"))) for item in owned_assets)
    limit = USER_IMAGE_QUOTA or None
    used = int(summary.get("outputs", 0) or 0)
    summary["assets"] = {"count": int(asset_count), "bytes": int(asset_bytes)}
    summary["quota"] = {
        "limit": limit,
        "used": used,
        "remaining": max(0, int(limit) - used) if limit is not None else None,
        "unlimited": limit is None,
    }
    return summary


def _check_image_quota(user_id: str, requested_outputs: int = 1, *, operation: str = "image") -> None:
    """Reject a request that would exceed the configured user image quota."""

    if not USER_IMAGE_QUOTA:
        return
    summary = _usage_summary(user_id)
    requested = max(1, int(requested_outputs or 1))
    if int(summary.get("outputs", 0) or 0) + requested <= USER_IMAGE_QUOTA:
        return
    _record_usage_event(user_id, operation=operation, status="failed", error_code="image_quota_exceeded")
    raise ApiError(429, "image_quota_exceeded", "图片额度已用尽，请稍后再试")


def safe_server(server: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(server.get("id", "")),
        "name": str(server.get("name", "")),
        "base_url": str(server.get("base_url", "")),
        "email": str(server.get("email", "")),
        "has_api_key": bool(server.get("has_api_key", False)),
        "group_id": str(server.get("group_id", "")),
        "import_job": server.get("import_job"),
    }


def safe_job(job: dict[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    safe_errors = {"remote_authorization_failed", "remote_request_timed_out", "remote_account_missing_credentials", "remote_account_not_found", "remote_account_import_failed", "server_restarted"}
    errors = []
    for item in (job.get("errors") or []):
        if not isinstance(item, dict):
            continue
        error = str(item.get("error", "remote_account_import_failed"))
        errors.append({
            "name": str(item.get("name", "remote account"))[:120],
            "error": error if error in safe_errors else "remote_account_import_failed",
        })
    return {
        "job_id": str(job.get("job_id", "")),
        "status": str(job.get("status", "pending")),
        "created_at": str(job.get("created_at", "")),
        "updated_at": str(job.get("updated_at", "")),
        "total": non_negative_number(job.get("total")),
        "completed": non_negative_number(job.get("completed")),
        "processed": non_negative_number(job.get("completed", job.get("processed"))),
        "added": non_negative_number(job.get("added")),
        "skipped": non_negative_number(job.get("skipped")),
        "refreshed": non_negative_number(job.get("refreshed")),
        "failed": non_negative_number(job.get("failed")),
        "errors": errors,
    }


# Sub2API is now database-backed by default whenever the database dependency
# exists.  ``IMAGE2_SUB2API_BACKEND=legacy`` is an explicit, temporary escape
# hatch for local state.json compatibility and is intentionally unsupported as
# a production default.  This lookup is dynamic so test harnesses and rolling
# deployments can change the compatibility switch without importing globals.
_sub2api_context: AppContext | None = None


def _database_sub2api_enabled() -> bool:
    mode = os.getenv("IMAGE2_SUB2API_BACKEND", "").strip().lower()
    if not mode:
        mode = str(getattr(settings, "sub2api_backend", "database" if database is not None else "legacy")).strip().lower()
    return database is not None and mode in {"database", "db", "sql", "sqlalchemy"}


def _sub2api_context_for_legacy() -> AppContext:
    """Resolve an injected context without importing the HTTP router."""

    global _sub2api_context
    if _sub2api_context is not None and _sub2api_context.database is database:
        return _sub2api_context
    # The legacy in-process registry has no ``submit`` contract.  Give the
    # modular service a bounded executor for development, while production
    # reuses the Redis executor and leaves provider polling to workers.
    executor = durable_executor if "durable_executor" in globals() and hasattr(durable_executor, "submit") else None
    context = AppContext.from_settings(
        settings,
        database=database,
        object_storage=object_storage,
        task_executor=executor,
        initialize_database=False,
    )
    if executor is None:
        try:
            from .workers.sub2api import create_handler as create_sub2api_handler
        except ImportError:  # Supports ``python backend/main.py`` compatibility mode.
            from workers.sub2api import create_handler as create_sub2api_handler

        handler = create_sub2api_handler(context)

        async def dispatch_local(job: Any) -> Any:
            return await handler(job)

        context.extensions["job_handler:sub2api_import"] = dispatch_local
    _sub2api_context = context
    return context


def _safe_database_server(server: Mapping[str, Any] | None, *, import_job: Mapping[str, Any] | None = None) -> dict[str, Any] | None:
    if not server:
        return None
    value = {
        "id": str(server.get("id", "")),
        "name": str(server.get("name", "")),
        "base_url": str(server.get("base_url", "")),
        "email": str(server.get("email", "")),
        "has_api_key": bool(server.get("has_api_key", False)),
        "group_id": str(server.get("group_id", "")),
        "import_job": _safe_database_job(import_job),
    }
    return value


def _safe_database_job(job: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not job:
        return None
    result = job.get("result") if isinstance(job.get("result"), Mapping) else {}
    return safe_job({
        "job_id": job.get("job_id", job.get("id")),
        "status": job.get("status", "pending"),
        "created_at": job.get("created_at", ""),
        "updated_at": job.get("updated_at", ""),
        "total": result.get("total", len(job.get("account_ids") or [])),
        "completed": result.get("completed", 0),
        "processed": result.get("processed", result.get("completed", 0)),
        "added": result.get("added", 0),
        "skipped": result.get("skipped", 0),
        "refreshed": result.get("refreshed", 0),
        "failed": result.get("failed", 0),
        "errors": result.get("errors", []),
    })


def _safe_database_servers(service: Any, user_id: str, items: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        _safe_database_server(item, import_job=service.latest_import(str(item.get("id", "")), user_id))
        for item in items
    ]


def _account_repository_for_database() -> AccountRepository | None:
    """Resolve the SQL account boundary for compatibility handlers."""

    if database is None:
        return None
    return AccountRepository(database)


def account_public_list() -> list[dict[str, Any]]:
    repository = _account_repository_for_database()
    if USE_DATABASE_ACCOUNTS and repository is not None:
        return repository.list(limit=1000, offset=0)
    with state_lock:
        result: list[dict[str, Any]] = []
        for item in state["accounts"]:
            normalized = normalize_account(item)
            token = str(normalized.pop("access_token", ""))
            normalized["has_access_token"] = bool(token)
            normalized["token_hint"] = f"...{token[-4:]}" if token else ""
            result.append(normalized)
        return result


def find_account(token: str) -> dict[str, Any] | None:
    return next((item for item in state["accounts"] if item.get("access_token") == token), None)


def database_account_tokens(account_ids: list[str]) -> list[str]:
    """Resolve selected SQL account IDs to secrets only inside the backend."""
    repository = _account_repository_for_database()
    if not USE_DATABASE_ACCOUNTS or repository is None:
        return []
    wanted = {str(item) for item in account_ids}
    tokens: list[str] = []
    for item in repository.list(limit=1000, offset=0):
        if str(item.get("id")) not in wanted:
            continue
        secret = repository.secret(str(item["id"]), kind="access")
        if secret:
            tokens.append(secret)
    return tokens


def find_server(server_id: str) -> dict[str, Any]:
    server = next((item for item in state["servers"] if item.get("id") == server_id), None)
    if not server:
        raise ApiError(404, "server_not_found", "未找到 Sub2API 连接")
    return server


def active_import(server: dict[str, Any]) -> bool:
    return (server.get("import_job") or {}).get("status") in {"pending", "running"}


def validate_remote_url(value: Any) -> str:
    text = str(value or "").strip()
    if len(text) > 2048:
        raise ApiError(400, "invalid_base_url", "服务地址过长")
    if any(character.isspace() for character in text):
        raise ApiError(400, "invalid_base_url", "服务地址不能包含空白字符")
    try:
        parsed = urllib.parse.urlsplit(text)
        # Accessing port forces urllib to reject malformed values such as :abc or :99999.
        _ = parsed.port
    except ValueError:
        raise ApiError(400, "invalid_base_url", "服务地址端口无效") from None
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ApiError(400, "invalid_base_url", "服务地址必须使用 http 或 https")
    hostname = parsed.hostname.lower().rstrip(".")
    if ENVIRONMENT == "production" and not SUB2API_ALLOWED_HOSTS:
        raise ApiError(400, "remote_host_not_allowed", "生产环境必须配置 SUB2API_ALLOWED_HOSTS")
    if SUB2API_ALLOWED_HOSTS and not any(
        hostname == allowed or (allowed.startswith("*.") and hostname.endswith(allowed[1:]))
        for allowed in SUB2API_ALLOWED_HOSTS
    ):
        raise ApiError(400, "remote_host_not_allowed", "该服务地址不在允许的出站主机列表中")
    if parsed.username or parsed.password:
        raise ApiError(400, "invalid_base_url", "服务地址不能包含嵌入式凭据")
    if parsed.query or parsed.fragment:
        raise ApiError(400, "invalid_base_url", "服务地址不能包含查询参数或片段")
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, path, "", ""))


def validate_provider_url(value: Any) -> str:
    """Validate configured image/3D provider URLs before every outbound call."""
    try:
        return validate_http_url(
            value,
            allowed_hosts=PROVIDER_ALLOWED_HOSTS,
            allow_private=ALLOW_PRIVATE_OUTBOUND,
            resolve_dns=not ALLOW_PRIVATE_OUTBOUND,
        )
    except SecurityPolicyError as exc:
        # Preserve the long-standing compatibility error codes used by the
        # legacy route handlers while sharing the hardened URL policy.
        code = str(exc)
        if code == "outbound_host_not_allowed":
            code = "provider_host_not_allowed"
        elif code == "private_outbound_host_rejected":
            code = "provider_private_host_rejected"
        elif code.startswith("http_url") or code.startswith("invalid_") or code == "url_must_not_include_credentials_query_or_fragment":
            code = "provider_url_invalid"
        raise RuntimeError(code) from exc


def is_loopback(request: Request) -> bool:
    address = request.client.host.strip().lower() if request.client else ""
    if address == "localhost":
        return True
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    if parsed.is_loopback:
        return True
    return bool(parsed.version == 6 and parsed.ipv4_mapped and parsed.ipv4_mapped.is_loopback)


def _hash_password(password: str, *, salt: bytes | None = None) -> str:
    """Hash passwords with a slow, salted stdlib KDF (no plaintext storage)."""
    raw_salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), raw_salt, 310_000)
    return "pbkdf2_sha256$310000$%s$%s" % (
        base64.urlsafe_b64encode(raw_salt).decode("ascii").rstrip("="),
        base64.urlsafe_b64encode(digest).decode("ascii").rstrip("="),
    )


def _verify_password(password: str, encoded: str | None) -> bool:
    if not isinstance(password, str) or len(password) > 1024:
        return False
    if not encoded or not isinstance(encoded, str):
        return False
    try:
        scheme, iterations, salt_text, digest_text = encoded.split("$", 3)
        if scheme != "pbkdf2_sha256":
            return False
        count = int(iterations)
        if count < 100_000 or count > 1_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text + "===")
        expected = base64.urlsafe_b64decode(digest_text + "===")
    except (ValueError, TypeError, binascii.Error):
        return False
    actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, count)
    return hmac.compare_digest(actual, expected)


def _session_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _user_repository_for_database() -> UserRepository | None:
    """Resolve the SQL user/session boundary for compatibility handlers."""

    if database is None:
        return None
    return UserRepository(database)


def _public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(user.get("id", "")),
        "email": user.get("email"),
        "name": user.get("name") or user.get("email") or "用户",
        "role": user.get("role", "user"),
    }


def _ensure_identity(user_id: str, *, name: str = "用户", role: str = "user") -> dict[str, Any]:
    repository = _user_repository_for_database()
    if repository is None:
        return {"id": user_id, "name": name, "role": role}
    existing = repository.get(user_id)
    if existing:
        return existing
    return repository.upsert({"id": user_id, "name": name, "role": role})


def _request_bearer(request: Request) -> str:
    header = request.headers.get("authorization", "")
    token = header[7:].strip() if header.lower().startswith("bearer ") else ""
    # Same-origin browser requests intentionally use the HttpOnly cookie. Do
    # not require an Authorization header before falling back to that cookie.
    return token or request.cookies.get("image2_session", "").strip()


async def get_current_user(request: Request, *, allow_anonymous: bool = True) -> dict[str, Any]:
    supplied = _request_bearer(request)
    if supplied:
        configured_admin = ADMIN_TOKEN or ("dev-admin-token" if not REQUIRE_AUTH and is_loopback(request) else "")
        if configured_admin and hmac.compare_digest(supplied, configured_admin):
            return _ensure_identity("legacy_admin", name=ADMIN_NAME, role="admin")
        repository = _user_repository_for_database()
        if repository is not None:
            user_id = repository.get_session_user_id(_session_hash(supplied))
            if user_id:
                user = repository.get(user_id)
                if user:
                    return user
        raise ApiError(401, "invalid_session", "登录状态已失效，请重新登录")
    if allow_anonymous and not REQUIRE_AUTH and ALLOW_DEV_ANONYMOUS and is_loopback(request):
        return _ensure_identity(ANONYMOUS_USER_ID, name="本地开发用户")
    raise ApiError(401, "authentication_required", "请先登录")


async def require_user(request: Request) -> dict[str, Any]:
    return await get_current_user(request, allow_anonymous=True)


async def require_admin(request: Request) -> None:
    if not REQUIRE_AUTH and ALLOW_DEV_ANONYMOUS and is_loopback(request):
        return
    user = await get_current_user(request, allow_anonymous=False)
    if user.get("role") == "admin":
        return
    raise ApiError(403, "admin_required", "需要管理员权限")


async def _get_admin_user(request: Request) -> dict[str, Any]:
    """Return the authenticated administrator without changing the old hook."""

    await require_admin(request)
    if not REQUIRE_AUTH and ALLOW_DEV_ANONYMOUS and is_loopback(request):
        return _ensure_identity(ANONYMOUS_USER_ID, name="本地开发用户", role="admin")
    return await get_current_user(request, allow_anonymous=False)


async def require_admin_dependency(request: Request) -> None:
    await require_admin(request)


def auth_dependency(request: Request):
    # Kept as a callable for FastAPI dependency injection without importing Depends everywhere.
    return require_admin_dependency(request)


async def remote_json(server: dict[str, Any], path: str, method: str = "GET", payload: dict[str, Any] | None = None) -> Any:
    # Revalidate persisted connections on every outbound request. This covers
    # legacy state files and prevents a stale URL from bypassing the allowlist.
    base_url = validate_remote_url(server.get("base_url")).rstrip("/")
    url = f"{base_url}/{path.lstrip('/')}"
    secrets = server_secrets.get(server["id"], {})
    headers = {"Accept": "application/json"}
    # Secrets are kept in memory when available and also encrypted in the
    # server record so a restart or a second worker can still authenticate.
    api_key = secrets.get("api_key") or str(server.get("api_key", ""))
    email = secrets.get("email") or str(server.get("email", ""))
    password = secrets.get("password") or str(server.get("password", ""))

    def perform(request_url: str, request_headers: dict[str, str], request_method: str, request_payload: dict[str, Any] | None) -> Any:
        request_data = json.dumps(request_payload).encode() if request_payload is not None else None
        request = urllib.request.Request(request_url, data=request_data, headers=request_headers, method=request_method)
        try:
            with urlopen_no_redirect(request, timeout=REMOTE_TIMEOUT_SECONDS) as response:
                raw = response.read(MAX_BODY_BYTES)
                return json.loads(raw.decode("utf-8") or "{}")
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise RuntimeError("remote_request_failed") from exc

    if api_key:
        headers["X-API-Key"] = api_key
    elif email or password:
        cached = remote_token_cache.get(server["id"])
        if not cached or cached[1] <= asyncio.get_running_loop().time():
            login_headers = {"Accept": "application/json", "Content-Type": "application/json"}
            try:
                login_payload = await asyncio.to_thread(
                    perform,
                    f"{base_url}/api/v1/auth/login",
                    login_headers,
                    "POST",
                    {"email": email, "password": password},
                )
            except RuntimeError as exc:
                raise RuntimeError("remote_authorization_failed") from exc
            login_body = login_payload.get("data") if isinstance(login_payload, dict) and "data" in login_payload and "code" in login_payload else login_payload
            token = login_body.get("access_token") if isinstance(login_body, dict) else None
            if not token:
                raise RuntimeError("remote_authorization_failed")
            expires_in = non_negative_number(login_body.get("expires_in"), 3600) if isinstance(login_body, dict) else 3600
            cached = (str(token), asyncio.get_running_loop().time() + max(60, expires_in) - 300)
            remote_token_cache[server["id"]] = cached
        headers["Authorization"] = f"Bearer {cached[0]}"
    if payload is not None:
        headers["Content-Type"] = "application/json"
    return await asyncio.to_thread(perform, url, headers, method, payload)


def image_upstream_json(path: str, payload: dict[str, Any] | None = None) -> Any:
    """Forward a JSON image request without exposing upstream response details in errors."""
    if not IMAGE2API_UPSTREAM_URL:
        raise RuntimeError("image_provider_not_configured")
    url = f"{validate_provider_url(IMAGE2API_UPSTREAM_URL)}/{path.lstrip('/')}"
    headers = {"Accept": "application/json"}
    if IMAGE2API_UPSTREAM_TOKEN:
        headers["Authorization"] = f"Bearer {IMAGE2API_UPSTREAM_TOKEN}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    try:
        with urlopen_no_redirect(request, timeout=IMAGE_REQUEST_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_IMAGE_RESPONSE_BYTES)
            return json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"image_provider_http_{exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("image_provider_unavailable") from exc


def image_upstream_raw(path: str, body: bytes, content_type: str) -> Any:
    if not IMAGE2API_UPSTREAM_URL:
        raise RuntimeError("image_provider_not_configured")
    url = f"{validate_provider_url(IMAGE2API_UPSTREAM_URL)}/{path.lstrip('/')}"
    headers = {"Accept": "application/json", "Content-Type": content_type}
    if IMAGE2API_UPSTREAM_TOKEN:
        headers["Authorization"] = f"Bearer {IMAGE2API_UPSTREAM_TOKEN}"
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urlopen_no_redirect(request, timeout=IMAGE_REQUEST_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_IMAGE_RESPONSE_BYTES)
            return json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"image_provider_http_{exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("image_provider_unavailable") from exc


def _three_d_provider_path(template: str, provider_job_id: str | None = None) -> str:
    value = str(template or "").strip() or "/v1/3d/jobs"
    if provider_job_id is not None:
        value = value.replace("{job_id}", urllib.parse.quote(str(provider_job_id), safe=""))
    return value if value.startswith("/") else f"/{value}"


def three_d_provider_request(path: str, *, payload: dict[str, Any] | None = None, method: str | None = None) -> Any:
    """Call the configured 3D provider using a small provider-neutral contract."""
    if not THREE_D_PROVIDER_URL:
        raise RuntimeError("three_d_provider_not_configured")
    url = f"{validate_provider_url(THREE_D_PROVIDER_URL)}{_three_d_provider_path(path)}"
    headers = {"Accept": "application/json"}
    if THREE_D_PROVIDER_TOKEN:
        headers["Authorization"] = f"Bearer {THREE_D_PROVIDER_TOKEN}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=data, headers=headers, method=method or ("POST" if payload is not None else "GET"))
    try:
        with urlopen_no_redirect(request, timeout=THREE_D_PROVIDER_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_BODY_BYTES)
            return json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            body = exc.read(MAX_BODY_BYTES)
            detail = json.loads(body.decode("utf-8") or "{}")
        except Exception:
            detail = {}
        error = RuntimeError(f"three_d_provider_http_{exc.code}")
        setattr(error, "detail", detail)
        raise error from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("three_d_provider_unavailable") from exc


def _three_d_provider_body(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        for key in ("job", "data", "result", "output"):
            nested = value.get(key)
            if isinstance(nested, dict) and any(k in nested for k in ("id", "job_id", "status", "state", "progress")):
                return nested
        return value
    return {}


def _normalize_three_d_provider_job(value: Any) -> dict[str, Any]:
    body = _three_d_provider_body(value)
    provider_id = body.get("id", body.get("job_id", body.get("jobId", body.get("task_id", body.get("taskId")))))
    raw_status = str(body.get("status", body.get("state", "queued")) or "queued").strip().lower()
    status_map = {
        "created": "queued",
        "pending": "queued",
        "waiting": "queued",
        "processing": "running",
        "in_progress": "running",
        "in-progress": "running",
        "generating": "running",
        "complete": "succeeded",
        "completed": "succeeded",
        "success": "succeeded",
        "succeed": "succeeded",
        "done": "succeeded",
        "error": "failed",
        "failure": "failed",
        "canceled": "cancelled",
        "cancel": "cancelled",
    }
    status = status_map.get(raw_status, raw_status if raw_status in {"queued", "running", "succeeded", "failed", "cancelled"} else "running")
    progress_value = body.get("progress", body.get("percent", body.get("percentage", 0)))
    try:
        progress = max(0, min(100, int(float(progress_value))))
    except (TypeError, ValueError):
        progress = 100 if status == "succeeded" else 0
    result = body.get("result", body.get("output"))
    if not isinstance(result, dict):
        result = {}
    download_url = result.get("download_url", result.get("downloadUrl", result.get("url")))
    if not download_url:
        download_url = body.get("download_url", body.get("downloadUrl", body.get("asset_url", body.get("assetUrl", body.get("url")))))
    if isinstance(download_url, str) and download_url.startswith(("http://", "https://")):
        result = {**result, "available": True, "download_url": download_url}
    error = body.get("error", body.get("message")) if status == "failed" else None
    return {
        "provider_job_id": str(provider_id).strip() if provider_id else None,
        "status": status,
        "progress": progress,
        "result": result or None,
        "error": error,
        "raw": body,
    }


def _three_d_provider_source_image(asset_id: str, user_id: str, asset: dict[str, Any]) -> str:
    """Return a provider-readable data URL without exposing internal object keys."""
    if database is None or object_storage is None:
        raise ApiError(503, "asset_storage_unavailable", "源图片存储暂时不可用")
    storage_key = database.get_asset_storage_key(asset_id, user_id=user_id)
    if not storage_key:
        raise ApiError(409, "source_asset_content_missing", "源图片没有可提交给 3D 服务商的内容")
    try:
        raw, stored_type = object_storage.get(storage_key, max_bytes=THREE_D_PROVIDER_MAX_SOURCE_BYTES)
    except ObjectNotFound:
        raise ApiError(409, "source_asset_content_missing", "对象存储中未找到源图片") from None
    except ValueError:
        raise ApiError(413, "source_asset_too_large", "源图片超过 3D 服务商提交大小限制") from None
    except Exception:
        raise ApiError(503, "asset_storage_unavailable", "源图片存储暂时不可用") from None
    mime_type = str(stored_type or asset.get("mime_type") or "image/png").lower()
    if not mime_type.startswith("image/"):
        raise ApiError(400, "invalid_source_asset", "3D 源资产必须是图片")
    return f"data:{mime_type};base64,{base64.b64encode(raw).decode('ascii')}"


def _persist_three_d_provider_model(result: dict[str, Any], user_id: str, job_id: str) -> dict[str, Any]:
    """Download a trusted provider model into object storage before success."""
    if database is None or object_storage is None:
        raise RuntimeError("model_asset_persistence_unavailable")
    url = str(result.get("download_url") or result.get("downloadUrl") or result.get("url") or "").strip()
    if not url or not THREE_D_PROVIDER_URL:
        raise RuntimeError("model_asset_persistence_failed")
    try:
        candidate = urllib.parse.urlsplit(url)
        trusted = urllib.parse.urlsplit(THREE_D_PROVIDER_URL)
    except ValueError as exc:
        raise RuntimeError("model_asset_persistence_failed") from exc
    if (
        candidate.scheme not in {"http", "https"}
        or candidate.username
        or candidate.password
        or (candidate.scheme, candidate.netloc.lower()) != (trusted.scheme, trusted.netloc.lower())
    ):
        raise RuntimeError("model_asset_source_untrusted")
    headers = {"Accept": "model/gltf-binary,model/*,application/octet-stream"}
    if THREE_D_PROVIDER_TOKEN:
        headers["Authorization"] = f"Bearer {THREE_D_PROVIDER_TOKEN}"
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urlopen_no_redirect(request, timeout=THREE_D_PROVIDER_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_ASSET_BYTES + 1)
            content_type = str(response.headers.get_content_type() or "").lower()
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError) as exc:
        raise RuntimeError("model_asset_persistence_failed") from exc
    if len(raw) > MAX_ASSET_BYTES or not raw:
        raise RuntimeError("model_asset_persistence_failed")
    extension = Path(candidate.path).suffix.lower()
    if raw[:4] == b"glTF":
        mime_type = "model/gltf-binary"
        kind = "model"
    elif extension in {".obj", ".fbx", ".stl"} and content_type in {"", "application/octet-stream", "text/plain", "model/obj", "model/stl"}:
        mime_type = {".obj": "text/plain", ".fbx": "application/octet-stream", ".stl": "model/stl"}[extension]
        kind = "model"
    else:
        raise RuntimeError("model_asset_invalid_format")
    asset = _persist_raw_asset(
        raw,
        mime_type,
        {
            "id": f"asset_model_{job_id}",
            "kind": kind,
            "title": "3D 模型",
            "label": "生成模型",
            "source": "configured-provider",
            "metadata": {"provider_url": candidate.path},
        },
        user_id,
    )
    return {
        **result,
        "available": True,
        "asset_id": asset["id"],
        "download_url": asset.get("download_url") or f"/api/assets/{asset['id']}/download",
        "mime_type": mime_type,
        "bytes": len(raw),
    }


def three_d_provider_capabilities() -> dict[str, Any]:
    if not THREE_D_PROVIDER_URL:
        return {}
    result = three_d_provider_request(THREE_D_PROVIDER_CAPABILITIES_PATH)
    body = _three_d_provider_body(result)
    formats = body.get("supportedFormats", body.get("supported_formats", SUPPORTED_FORMATS))
    if not isinstance(formats, list):
        formats = SUPPORTED_FORMATS
    formats = [str(item).lower() for item in formats if str(item).lower() in SUPPORTED_FORMATS]
    return {
        "enabled": True,
        "operations": body.get("operations") if isinstance(body.get("operations"), list) else ["image_to_3d"],
        "providers": ["configured-provider"],
        "supportedFormats": formats or SUPPORTED_FORMATS,
        "supported_formats": formats or SUPPORTED_FORMATS,
    }


def collection_from_payload(payload: Any, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [item for item in payload if isinstance(item, dict)]
    if not isinstance(payload, dict):
        return []
    for key in keys:
        value = payload.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    data = payload.get("data")
    if isinstance(data, dict):
        return collection_from_payload(data, keys)
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def account_upstream_json(path: str, payload: dict[str, Any] | None = None) -> Any:
    """Read account metadata from the compatible image2api administrator API."""
    if not IMAGE2API_UPSTREAM_URL or not IMAGE2API_UPSTREAM_TOKEN:
        raise RuntimeError("account_provider_not_configured")
    url = f"{IMAGE2API_UPSTREAM_URL}/{path.lstrip('/')}"
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {IMAGE2API_UPSTREAM_TOKEN}",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data, headers=headers, method="POST" if payload is not None else "GET")
    try:
        with urlopen_no_redirect(request, timeout=ACCOUNT_SYNC_TIMEOUT_SECONDS) as response:
            raw = response.read(MAX_BODY_BYTES)
            return json.loads(raw.decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"account_provider_http_{exc.code}") from exc
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise RuntimeError("account_provider_unavailable") from exc


async def sync_accounts_from_upstream(
    access_tokens: list[str] | None = None,
    *,
    refresh: bool = False,
) -> dict[str, Any]:
    """Merge live image quota/status metadata without exposing upstream errors."""
    if not IMAGE2API_UPSTREAM_URL or not IMAGE2API_UPSTREAM_TOKEN:
        return {"configured": False, "available": False, "matched": 0, "errors": []}
    tokens = {str(token).strip() for token in (access_tokens or []) if str(token).strip()}
    path = "/api/accounts/refresh" if refresh else "/api/accounts"
    payload = {"access_tokens": sorted(tokens)} if refresh else None
    try:
        result = await asyncio.to_thread(account_upstream_json, path, payload)
    except RuntimeError:
        return {
            "configured": True,
            "available": False,
            "matched": 0,
            "errors": [{"name": "account pool", "error": "account_refresh_failed" if refresh else "account_sync_failed"}],
        }
    remote_items = collection_from_payload(result, ("items", "accounts"))
    matched = 0
    changed = False
    if USE_DATABASE_ACCOUNTS and database is not None:
        for remote_item in remote_items:
            updates = upstream_account_updates(remote_item)
            if not updates:
                continue
            token = updates["access_token"]
            if tokens and token not in tokens:
                continue
            local = database.find_account_by_secret(token)
            if not local:
                continue
            matched += 1
            clean_updates = {
                key: value
                for key, value in updates.items()
                if key in {"access_token", "type", "status", "quota", "imageQuotaUnknown", "email", "restoreAt", "success", "fail", "lastUsedAt"}
            }
            if clean_updates.get("type") not in ACCOUNT_TYPES:
                clean_updates.pop("type", None)
            if clean_updates.get("status") not in ACCOUNT_STATUSES:
                clean_updates.pop("status", None)
            database.upsert_account({"id": local["id"], **clean_updates})
        return {
            "configured": True,
            "available": True,
            "matched": matched,
            "errors": [],
        }
    with state_lock:
        local_by_token = {
            str(item.get("access_token")): item
            for item in state["accounts"]
            if item.get("access_token")
        }
        for remote_item in remote_items:
            updates = upstream_account_updates(remote_item)
            if not updates:
                continue
            token = updates["access_token"]
            if tokens and token not in tokens:
                continue
            local = local_by_token.get(token)
            if not local:
                continue
            matched += 1
            for key in ("type", "status", "quota", "imageQuotaUnknown", "email", "restoreAt", "success", "fail", "lastUsedAt"):
                if key not in updates:
                    continue
                value = updates[key]
                if key == "type" and value not in ACCOUNT_TYPES:
                    continue
                if key == "status" and value not in ACCOUNT_STATUSES:
                    continue
                if key in {"email", "restoreAt", "lastUsedAt"}:
                    value = optional_text(value)
                if key in {"success", "fail"}:
                    value = non_negative_number(value)
                if local.get(key) != value:
                    local[key] = value
                    changed = True
        if changed:
            persist_state()
    return {
        "configured": True,
        "available": True,
        "matched": matched,
        "errors": [],
    }


def normalize_group(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(item.get("id", item.get("group_id", ""))),
        "name": str(item.get("name", item.get("title", ""))),
        "description": str(item.get("description", "")),
        "platform": str(item.get("platform", "")),
        "status": str(item.get("status", "active")),
        "account_count": non_negative_number(item.get("account_count", item.get("accounts_count"))),
        "active_account_count": non_negative_number(item.get("active_account_count", item.get("active_accounts_count"))),
    }


def normalize_remote_account(item: dict[str, Any]) -> dict[str, Any]:
    credentials = item.get("credentials") if isinstance(item.get("credentials"), dict) else {}
    refresh = item.get("has_refresh_token")
    if refresh is None:
        refresh = bool(item.get("refresh_token") or item.get("refreshToken") or credentials.get("refresh_token"))
    return {
        "id": str(item.get("id", item.get("account_id", credentials.get("chatgpt_account_id", "")))),
        "name": str(item.get("name", item.get("username", ""))),
        "email": str(item.get("email", credentials.get("email", item.get("name", "")))),
        "plan_type": str(item.get("plan_type", credentials.get("plan_type", item.get("plan", item.get("type", ""))))),
        "status": str(item.get("status", "")),
        "expires_at": optional_text(item.get("expires_at", item.get("expiresAt", credentials.get("expires_at")))),
        "has_refresh_token": bool(refresh),
    }


def mock_groups(server: dict[str, Any]) -> list[dict[str, Any]]:
    return [{
        "id": server.get("group_id") or "default",
        "name": "默认分组",
        "description": "本地 Sub2API 演示分组",
        "platform": "openai",
        "status": "active",
        "account_count": 3,
        "active_account_count": 3,
    }]


def mock_accounts(server: dict[str, Any]) -> list[dict[str, Any]]:
    group = server.get("group_id") or "default"
    return [
        {"id": f"{server['id']}-remote-01", "name": "演示账号 01", "email": "remote-01@example.test", "plan_type": "Plus", "status": "active", "expires_at": None, "has_refresh_token": True, "group_id": group},
        {"id": f"{server['id']}-remote-02", "name": "演示账号 02", "email": "remote-02@example.test", "plan_type": "Pro", "status": "active", "expires_at": None, "has_refresh_token": True, "group_id": group},
        {"id": f"{server['id']}-remote-03", "name": "演示账号 03", "email": "remote-03@example.test", "plan_type": "Free", "status": "attention", "expires_at": None, "has_refresh_token": False, "group_id": group},
    ]


async def get_remote_groups(server: dict[str, Any]) -> list[dict[str, Any]]:
    if SUB2API_MOCK:
        return mock_groups(server)
    path = os.getenv("SUB2API_GROUPS_PATH", "/api/v1/admin/groups")
    result: list[dict[str, Any]] = []
    for page in range(1, 101):
        page_path = f"{path}{'&' if '?' in path else '?'}page={page}&page_size=200"
        try:
            payload = await remote_json(server, page_path)
        except RuntimeError as exc:
            raise ApiError(502, "remote_request_failed", "远端分组读取失败") from exc
        items = collection_from_payload(payload, ("groups", "items"))
        result.extend(normalize_group(item) for item in items)
        if len(items) < 200:
            break
    return result


async def get_remote_accounts(server: dict[str, Any]) -> list[dict[str, Any]]:
    if SUB2API_MOCK:
        return [normalize_remote_account(item) for item in mock_accounts(server)]
    path = os.getenv("SUB2API_ACCOUNTS_PATH", "/api/v1/admin/accounts")
    group_query = f"&group={urllib.parse.quote(str(server['group_id']))}" if server.get("group_id") else ""
    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for page in range(1, 101):
        separator = "&" if "?" in path else "?"
        page_path = f"{path}{separator}platform=openai&type=oauth&page={page}&page_size=200{group_query}"
        try:
            payload = await remote_json(server, page_path)
        except RuntimeError as exc:
            raise ApiError(502, "remote_request_failed", "远端账号读取失败") from exc
        items = collection_from_payload(payload, ("accounts", "items"))
        for item in items:
            normalized = normalize_remote_account(item)
            if normalized["id"] and normalized["id"] not in seen:
                seen.add(normalized["id"])
                result.append(normalized)
        if len(items) < 200:
            break
    return result


async def import_remote_accounts(server: dict[str, Any], account_ids: list[str]) -> list[dict[str, Any]]:
    if SUB2API_MOCK:
        wanted = set(account_ids)
        return [{
            "id": item["id"],
            "access_token": f"sub2api_import_{hashlib.sha256(item['id'].encode()).hexdigest()[:20]}",
            "email": item.get("email"),
            "type": item.get("plan_type", "Free"),
        } for item in mock_accounts(server) if item["id"] in wanted]
    template = os.getenv("SUB2API_IMPORT_PATH", "/api/v1/admin/accounts/{account_id}")
    result: list[dict[str, Any]] = []
    for account_id in account_ids:
        path = template.replace("{account_id}", urllib.parse.quote(account_id, safe=""))
        try:
            payload = await remote_json(server, path)
        except RuntimeError as exc:
            raise RuntimeError(str(exc) or "remote_request_failed") from exc
        body = payload.get("data") if isinstance(payload, dict) and "data" in payload and "code" in payload else payload
        if isinstance(body, dict):
            result.append(body)
    return result


def mask_remote_error(error: str) -> str:
    lowered = error.lower()
    if "401" in lowered or "403" in lowered or "auth" in lowered or "login" in lowered:
        return "remote_authorization_failed"
    if "timeout" in lowered or "timed out" in lowered:
        return "remote_request_timed_out"
    if "not found" in lowered or "404" in lowered:
        return "remote_account_not_found"
    if "credential" in lowered or "token" in lowered:
        return "remote_account_missing_credentials"
    return "remote_account_import_failed"


async def run_import_job(server_id: str, job_id: str, account_ids: list[str]) -> None:
    await asyncio.sleep(0.05)
    with state_lock:
        server = next((item for item in state["servers"] if item.get("id") == server_id), None)
        if not server or (server.get("import_job") or {}).get("job_id") != job_id:
            return
        server["import_job"]["status"] = "running"
        server["import_job"]["updated_at"] = iso_now()
        persist_state()
    try:
        imported = await import_remote_accounts(server, account_ids)
    except Exception as exc:  # pragma: no cover - network provider dependent
        with state_lock:
            job = server["import_job"]
            job.update({"status": "failed", "updated_at": iso_now(), "failed": len(account_ids), "completed": len(account_ids), "processed": len(account_ids), "errors": [{"name": "remote accounts", "error": mask_remote_error(str(exc))}]})
            persist_state()
        return

    imported_by_id = {str(item.get("id", item.get("account_id", ""))): item for item in imported if isinstance(item, dict)}
    with state_lock:
        job = server["import_job"]
        for account_id in account_ids:
            source = imported_by_id.get(account_id)
            if source is None and len(imported_by_id) == 1 and len(account_ids) == 1:
                source = next(iter(imported_by_id.values()))
            job["completed"] += 1
            job["processed"] = job["completed"]
            if not source:
                job["failed"] += 1
                job["errors"].append({"name": account_id[:80], "error": "remote_account_missing_credentials"})
                continue
            credentials = source.get("credentials") if isinstance(source.get("credentials"), dict) else {}
            token = str(source.get("access_token", source.get("accessToken", source.get("token", credentials.get("access_token", credentials.get("accessToken", credentials.get("token", ""))))))).strip()
            if not token:
                job["failed"] += 1
                job["errors"].append({"name": str(source.get("email", credentials.get("email", account_id)))[:80], "error": "remote_account_missing_credentials"})
                continue
            account_payload = {
                "access_token": token,
                "email": source.get("email", credentials.get("email")),
                "type": source.get("type", source.get("plan_type", credentials.get("plan_type", "Free"))),
                "status": "正常",
                "quota": 0,
            }
            if USE_DATABASE_ACCOUNTS and database is not None:
                existing = database.find_account_by_secret(token)
                if existing:
                    database.upsert_account({"id": existing["id"], "lastUsedAt": iso_now()})
                    job["refreshed"] += 1
                else:
                    database.upsert_account(account_payload)
                    job["added"] += 1
                continue
            existing = find_account(token)
            if existing:
                existing["lastUsedAt"] = iso_now()
                job["refreshed"] += 1
                continue
            state["accounts"].insert(0, normalize_account(account_payload))
            job["added"] += 1
        job["status"] = "failed" if job["failed"] and not (job["added"] or job["refreshed"]) else "completed"
        job["updated_at"] = iso_now()
        persist_state()


def require_non_empty_string(payload: dict[str, Any], key: str, max_length: int = 4096) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ApiError(400, "invalid_request", f"缺少有效的 {key}")
    value = value.strip()
    if len(value) > max_length:
        raise ApiError(400, "invalid_request", f"{key} 过长")
    return value


def require_string_list(payload: dict[str, Any], key: str, allow_empty: bool = False, max_items: int = 1000) -> list[str]:
    value = payload.get(key)
    if not isinstance(value, list):
        raise ApiError(400, "invalid_request", f"{key} 必须是数组")
    if len(value) > max_items:
        raise ApiError(400, "invalid_request", f"{key} 数量过多")
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ApiError(400, "invalid_request", f"{key} 中包含空值")
        text = item.strip()
        if len(text) > 4096:
            raise ApiError(400, "invalid_request", f"{key} 中的值过长")
        if text not in seen:
            seen.add(text)
            result.append(text)
    if not result and not allow_empty:
        raise ApiError(400, "invalid_request", f"{key} 不能为空")
    return result


task_registry = TaskRegistry()
metrics_registry = MetricsRegistry()
# The compatibility handlers still use ``task_registry`` for local polling.
# Modular routers receive a queue-backed executor when production is configured
# for Redis, so new workers do not depend on process-local task handles.
durable_executor = task_registry if settings.queue_backend == "inprocess" else create_executor(settings)


async def submit_background_job(kind: str, payload: dict[str, Any], local_factory: Any) -> Any:
    """Submit a durable envelope or use the local compatibility registry."""

    if settings.queue_backend == "redis":
        spec = JobSpec(
            id=str(payload.get("id") or payload.get("job_id") or f"job_{uuid4().hex}"),
            kind=kind,
            payload=dict(payload),
            max_attempts=settings.job_max_attempts,
            timeout_seconds=settings.job_timeout_seconds,
            backoff_seconds=settings.job_backoff_seconds,
            idempotency_key=str(payload.get("idempotency_key") or "") or None,
        )
        result = durable_executor.submit(spec)
        return await result if inspect.isawaitable(result) else result
    return task_registry.create(local_factory())


@asynccontextmanager
async def lifespan(_: FastAPI):
    yield
    await task_registry.cancel_all()
    if durable_executor is not task_registry:
        await durable_executor.shutdown()
    context = globals().get("_sub2api_context")
    context_executor = getattr(context, "task_executor", None)
    if context_executor is not None and context_executor is not durable_executor:
        shutdown = getattr(context_executor, "shutdown", None)
        if shutdown is not None:
            result = shutdown()
            if inspect.isawaitable(result):
                await result


app = FastAPI(title="IMAGE2 Studio Backend", version="0.1.0", lifespan=lifespan)

# New routers and services resolve explicit dependencies from this context.
# Legacy handlers below continue to expose compatibility globals while callers
# migrate incrementally.
app.state.image2_context = AppContext(
    settings=settings,
    database=database,
    object_storage=object_storage,
    task_executor=durable_executor,
    metrics=metrics_registry,
)


def configured_origins() -> list[str]:
    # Keep this function as the compatibility hook used by middleware/tests;
    # configuration parsing itself lives in ``backend.config.Settings``.
    return settings.configured_origins()


app.add_middleware(
    CORSMiddleware,
    allow_origins=configured_origins(),
    allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?$" if ENVIRONMENT != "production" else None,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Accept", "Authorization", "Content-Type", "Idempotency-Key"],
)


async def _readiness_status() -> dict[str, Any]:
    dependency_errors: list[str] = []
    database_ready = False
    if database is not None:
        try:
            with database.engine.connect() as connection:
                connection.execute(sql_text("SELECT 1"))
            database_ready = True
        except Exception:
            dependency_errors.append("database_unavailable")
    else:
        dependency_errors.append("database_unavailable")

    storage_ready = False
    storage_status: dict[str, Any] = {"healthy": False, "backend": "unavailable", "error": "storage_unavailable"}
    if object_storage is not None:
        try:
            storage_status = object_storage.health_check(timeout_seconds=settings.storage_health_timeout_seconds)
            storage_ready = bool(storage_status.get("healthy"))
        except Exception:
            storage_ready = False
    if not storage_ready:
        dependency_errors.append("storage_unavailable")

    queue_status = durable_executor.health() if hasattr(durable_executor, "health") else task_registry.health()
    # Redis health is deliberately probed asynchronously here.  The executor
    # health snapshot itself must remain synchronous for metrics endpoints, but
    # readiness should not claim a queue is healthy when Redis is unreachable.
    queue = getattr(durable_executor, "queue", None)
    if queue is not None and settings.queue_backend == "redis" and hasattr(queue, "depth"):
        try:
            queue_status["queue_depth"] = await queue.depth()
        except Exception:
            queue_status["healthy"] = False
            queue_status["error"] = "queue_unavailable"
    if not queue_status.get("healthy", False):
        dependency_errors.append("queue_unavailable")

    ready = not dependency_errors
    status: dict[str, Any] = {
        "status": "ok" if ready else "degraded",
        "service": "image2-studio",
        "database": "configured" if database_ready else "unavailable",
        # Keep the historical string field and expose the richer probe under a
        # separate key so health response consumers remain compatible.
        "storage": getattr(object_storage, "backend", "unavailable") if object_storage is not None else "unavailable",
        "storage_probe": storage_status,
        "queue": queue_status,
    }
    if not ready:
        status["error"] = "required_dependency_unavailable"
        status["dependencies"] = dependency_errors
    return status


install_observability(app, metrics=metrics_registry, readiness=_readiness_status)


@app.middleware("http")
async def request_size_guard(request: Request, call_next):
    if settings.require_https and ENVIRONMENT == "production":
        forwarded_scheme = request.headers.get("x-forwarded-proto", request.url.scheme).split(",", 1)[0].strip().lower()
        if forwarded_scheme != "https":
            return error_response(400, "https_required", "生产环境必须通过 HTTPS 访问")
    origin = request.headers.get("origin", "").strip()
    if settings.csrf_enabled and origin and request.method in {"POST", "PUT", "PATCH", "DELETE"} and request.cookies.get("image2_session"):
        same_origin = origin == f"{request.url.scheme}://{request.headers.get('host', '')}"
        if not same_origin and origin not in set(configured_origins()):
            return error_response(403, "csrf_origin_rejected", "请求来源未被允许")
    if request.url.path.startswith(("/api/auth/", "/api/assets/upload", "/v1/images/", "/api/images/", "/api/image-prompts/", "/api/admin/", "/api/accounts", "/api/sub2api/", "/api/three-d/")):
        client_ip = request.client.host if request.client else "unknown"
        bucket = "/".join(request.url.path.strip("/").split("/")[:4])
        bucket_key = f"{client_ip}:{bucket}"
        now = time.monotonic()
        with rate_limit_lock:
            recent = [stamp for stamp in rate_limit_buckets.get(bucket_key, []) if now - stamp < 60]
            if len(recent) >= RATE_LIMIT_PER_MINUTE:
                rate_limit_buckets[bucket_key] = recent
                return JSONResponse(status_code=429, content={"detail": {"code": "rate_limited", "error": "请求过于频繁，请稍后再试"}}, headers={"Retry-After": "60"})
            recent.append(now)
            rate_limit_buckets[bucket_key] = recent
    max_request_bytes = MAX_ASSET_BYTES + 1024 * 1024 if (
        request.url.path.startswith("/api/assets") or request.url.path.endswith("/v1/images/edits")
    ) else MAX_BODY_BYTES
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > max_request_bytes:
                return error_response(413, "request_too_large", "请求体过大")
        except ValueError:
            return error_response(400, "invalid_content_length", "请求长度无效")

    # Content-Length is optional for chunked requests. Wrap the ASGI receive
    # callable so streamed uploads are bounded before request.body()/form()
    # can accumulate them in memory.
    received_bytes = 0
    original_receive = request._receive

    async def limited_receive():
        nonlocal received_bytes
        message = await original_receive()
        if message.get("type") == "http.request":
            received_bytes += len(message.get("body") or b"")
            if received_bytes > max_request_bytes:
                raise ApiError(413, "request_too_large", "请求体过大")
        return message

    request._receive = limited_receive
    return await call_next(request)


@app.exception_handler(ApiError)
async def handle_api_error(_: Request, exc: ApiError):
    return error_response(exc.status_code, exc.code, exc.message)


@app.exception_handler(PermissionError)
async def handle_permission_error(_: Request, __: PermissionError):
    # Do not reveal whether another tenant owns a guessed identifier.
    return error_response(404, "resource_not_found", "请求的资源不存在")


@app.exception_handler(HTTPException)
async def handle_http_error(_: Request, exc: HTTPException):
    detail = exc.detail if isinstance(exc.detail, dict) else {"code": "http_error", "error": str(exc.detail)}
    return JSONResponse(status_code=exc.status_code, content={"detail": detail})


@app.exception_handler(StarletteHTTPException)
async def handle_starlette_http_error(_: Request, exc: StarletteHTTPException):
    return error_response(exc.status_code, "not_found" if exc.status_code == 404 else "http_error", "请求的资源不存在" if exc.status_code == 404 else "请求失败")


@app.exception_handler(RequestValidationError)
async def handle_validation_error(_: Request, __: RequestValidationError):
    return error_response(400, "invalid_json", "请求 JSON 或字段格式无效")


@app.exception_handler(Exception)
async def handle_unexpected_error(_: Request, __: Exception):
    return error_response(500, "internal_error", "服务端发生未预期错误")


async def health():
    return {
        "status": "ok",
        "service": "image2-studio",
        "version": "0.1.0",
        "database": "configured" if database is not None else "legacy-fallback",
        "storage": getattr(object_storage, "backend", "local"),
        "queue": durable_executor.health() if hasattr(durable_executor, "health") else task_registry.health(),
        "request_metrics": metrics_registry.snapshot(),
    }


def audit_event(event: str, request: Request | None = None, *, actor_id: str | None = None, **fields: Any) -> None:
    """Write a bounded, redacted audit event without exposing credentials."""

    logger = getattr(app.state, "audit_logger", None)
    if logger is None:
        return
    logger.record(
        event,
        actor_id=actor_id,
        request_id=getattr(getattr(request, "state", None), "request_id", None) if request else None,
        **fields,
    )


async def register(response: Response, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    repository = _user_repository_for_database()
    if repository is None:
        raise ApiError(503, "database_unavailable", "用户服务尚未配置数据库")
    email = str(payload.get("email") or "").strip().lower()
    password = str(payload.get("password") or "")
    name = _bounded_text(payload.get("name"), email.split("@", 1)[0] if "@" in email else "用户", 120)
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 320:
        raise ApiError(400, "invalid_email", "请输入有效的邮箱地址")
    if len(password) < 8 or len(password) > 256:
        raise ApiError(400, "invalid_password", "密码长度必须为 8 到 256 个字符")
    if repository.get_by_email(email):
        raise ApiError(409, "email_exists", "该邮箱已注册")
    user_id = f"user_{uuid4().hex}"
    try:
        user = repository.upsert({"id": user_id, "email": email, "name": name, "role": "user", "password_hash": _hash_password(password)})
    except Exception as exc:
        raise ApiError(409, "registration_failed", "注册失败，请更换邮箱后重试") from exc
    token = secrets.token_urlsafe(48)
    expires = utc_now() + timedelta(seconds=SESSION_TTL_SECONDS)
    repository.create_session(_session_hash(token), user_id, expires)
    response.set_cookie("image2_session", token, max_age=SESSION_TTL_SECONDS, httponly=True, samesite="lax", secure=ENVIRONMENT == "production", path="/")
    audit_event("auth.register", actor_id=str(user.get("id")), email=email)
    return {"user": _public_user(user), "access_token": token, "token_type": "bearer", "expires_at": expires.isoformat().replace("+00:00", "Z")}


async def login(response: Response, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    repository = _user_repository_for_database()
    if repository is None:
        raise ApiError(503, "database_unavailable", "用户服务尚未配置数据库")
    email = str(payload.get("email") or "").strip().lower()
    password = str(payload.get("password") or "")
    user = repository.get_by_email(email)
    if not user or not _verify_password(password, user.get("password_hash")):
        raise ApiError(401, "invalid_credentials", "邮箱或密码错误")
    token = secrets.token_urlsafe(48)
    expires = utc_now() + timedelta(seconds=SESSION_TTL_SECONDS)
    repository.create_session(_session_hash(token), str(user["id"]), expires)
    response.set_cookie("image2_session", token, max_age=SESSION_TTL_SECONDS, httponly=True, samesite="lax", secure=ENVIRONMENT == "production", path="/")
    audit_event("auth.login", actor_id=str(user.get("id")), email=email)
    return {"user": _public_user(user), "access_token": token, "token_type": "bearer", "expires_at": expires.isoformat().replace("+00:00", "Z")}


async def logout(request: Request, response: Response):
    token = _request_bearer(request)
    repository = _user_repository_for_database()
    if repository is not None and token:
        repository.revoke_session(_session_hash(token))
    response.delete_cookie("image2_session", path="/")
    audit_event("auth.logout", request)
    return {"ok": True}


async def auth_me(request: Request):
    user = await require_user(request)
    return {"user": _public_user(user)}


async def migrate_json(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    await require_admin(request)
    if database is None:
        raise ApiError(503, "database_unavailable", "数据库尚未配置")
    source_path = str(payload.get("path") or "").strip()
    if not LEGACY_STATE_ENABLED and not source_path:
        raise ApiError(400, "migration_source_required", "生产环境迁移必须显式提供 legacy JSON 文件路径")
    if source_path:
        configured = Path(STATE_FILE).expanduser().resolve()
        data_root = Path(DATA_DIR).expanduser().resolve()
        candidate = Path(source_path).expanduser()
        if not candidate.is_absolute():
            candidate = data_root / candidate
        candidate = candidate.resolve()
        try:
            candidate.relative_to(data_root)
            inside_data_dir = True
        except ValueError:
            inside_data_dir = False
        if (candidate != configured and not inside_data_dir) or candidate.suffix.lower() != ".json":
            raise ApiError(400, "migration_source_not_allowed", "迁移源必须位于配置的数据目录且为 JSON 文件")
        if not candidate.exists():
            raise ApiError(404, "state_not_found", "未找到需要迁移的 JSON 状态文件")
        try:
            source = _restore_state_from_disk(json.loads(candidate.read_text(encoding="utf-8")))
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise ApiError(400, "invalid_state_file", "状态文件不是有效 JSON") from exc
    else:
        # ``state`` is already restored in memory. Passing the file path here
        # would encrypt the ``enc:fernet:`` wrapper a second time.
        source = state
    dry_run = parse_bool(payload.get("dry_run"), False)
    try:
        report = database.import_legacy_state(source, user_id="legacy_admin", dry_run=dry_run)
    except RuntimeError as exc:
        raise ApiError(409, "migration_requires_secret", "迁移账号凭据前必须设置 IMAGE2_DB_ENCRYPTION_KEY") from exc
    return {"ok": True, "dry_run": dry_run, "report": report.as_dict()}


def _works_result(items: list[dict[str, Any]]) -> dict[str, Any]:
    # Keep both names while clients migrate from the early prototype contract.
    return {"items": items, "works": items, "data": items}


def _history_result(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"items": items, "history": items, "data": items}


def _decode_asset_data(value: Any) -> tuple[bytes, str] | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text.lower().startswith("data:"):
        return None
    header, separator, encoded = text.partition(",")
    if not separator or ";base64" not in header.lower():
        raise ApiError(400, "invalid_asset_data", "资产必须是有效的 base64 data URL")
    mime_type = header[5:].split(";", 1)[0].strip().lower()
    if not mime_type or (not mime_type.startswith("image/") and mime_type not in {"model/gltf-binary", "model/gltf+json", "application/octet-stream"}):
        raise ApiError(400, "unsupported_asset_type", "不支持的资产类型")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        raise ApiError(400, "invalid_asset_data", "资产编码无效") from None
    if not raw:
        raise ApiError(400, "invalid_asset_data", "资产内容为空")
    if len(raw) > MAX_ASSET_BYTES:
        raise ApiError(413, "asset_too_large", "资产超过大小限制")
    return raw, mime_type


def _asset_extension(mime_type: str, kind: str = "image") -> str:
    mapping = {
        "image/png": ".png",
        "image/jpeg": ".jpg",
        "image/webp": ".webp",
        "image/gif": ".gif",
        "model/gltf-binary": ".glb",
        "model/gltf+json": ".gltf",
    }
    return mapping.get(mime_type, ".bin" if kind != "image" else ".png")


def _asset_content_url(asset_id: str) -> str:
    return f"/api/assets/{asset_id}/content"


def _asset_download_url(asset_id: str, mime_type: str = "", kind: str = "image") -> str:
    if str(mime_type).lower().startswith("image/") or str(kind).lower() in {"image", "reference"}:
        return _asset_content_url(asset_id)
    return f"/api/assets/{asset_id}/download"


def _enforce_asset_quota(user_id: str, byte_size: int, asset_id: str | None = None) -> None:
    if database is None:
        return
    count, total_bytes = database.asset_usage(user_id, exclude_asset_id=asset_id)
    if count >= MAX_USER_ASSETS or total_bytes + byte_size > MAX_USER_ASSET_BYTES:
        raise ApiError(413, "asset_quota_exceeded", "当前账户的图片资产空间已用尽")


def _persist_asset_for_user(payload: dict[str, Any], user_id: str, *, work_id: str | None = None) -> dict[str, Any]:
    """Store data-URL bytes and return an ownership-scoped public metadata row."""
    if database is None:
        raise ApiError(503, "database_unavailable", "资产服务尚未配置数据库")
    data_value = payload.get("src", payload.get("url", payload.get("image_data", payload.get("imageData"))))
    decoded = _decode_asset_data(data_value)
    asset_id = _record_id(payload.get("id", payload.get("asset_id", payload.get("assetId"))), "asset")
    kind = _bounded_text(payload.get("kind", payload.get("type")), "image", 80)
    resolved_work_id = _bounded_text(work_id or payload.get("work_id", payload.get("workId")), "", 160) or None
    if resolved_work_id and database.get_work(resolved_work_id, user_id=user_id) is None:
        raise ApiError(404, "work_not_found", "未找到关联作品")
    record = dict(payload)
    record.update({"id": asset_id, "user_id": user_id, "work_id": resolved_work_id, "kind": kind})
    if decoded:
        raw, mime_type = decoded
        _enforce_asset_quota(user_id, len(raw), asset_id)
        digest = hashlib.sha256(raw).hexdigest()
        storage_key = f"{user_id}/{asset_id}{_asset_extension(mime_type, kind)}"
        try:
            object_storage.put(storage_key, raw, content_type=mime_type)
        except Exception as exc:
            raise ApiError(503, "asset_storage_unavailable", "资产存储暂时不可用") from exc
        record.update({
            "mime_type": mime_type,
            "bytes": len(raw),
            "byte_size": len(raw),
            "sha256": digest,
            "content_sha256": digest,
            "storage_key": storage_key,
            "storage_backend": object_storage.backend,
            "src": _asset_content_url(asset_id),
        })
    asset = database.upsert_asset(record, user_id=user_id)
    asset["download_url"] = _asset_download_url(asset_id, str(asset.get("mime_type") or record.get("mime_type") or ""), kind)
    return asset


def _persist_raw_asset(raw: bytes, mime_type: str, payload: dict[str, Any], user_id: str, *, work_id: str | None = None) -> dict[str, Any]:
    if database is None:
        raise ApiError(503, "database_unavailable", "资产服务尚未配置数据库")
    if len(raw) > MAX_ASSET_BYTES:
        raise ApiError(413, "asset_too_large", "资产超过大小限制")
    asset_id = _record_id(payload.get("id", payload.get("asset_id", payload.get("assetId"))), "asset")
    _enforce_asset_quota(user_id, len(raw), asset_id)
    kind = _bounded_text(payload.get("kind", payload.get("type")), "image", 80)
    resolved_work_id = _bounded_text(work_id or payload.get("work_id", payload.get("workId")), "", 160) or None
    if resolved_work_id and database.get_work(resolved_work_id, user_id=user_id) is None:
        raise ApiError(404, "work_not_found", "未找到关联作品")
    digest = hashlib.sha256(raw).hexdigest()
    storage_key = f"{user_id}/{asset_id}{_asset_extension(mime_type, kind)}"
    try:
        object_storage.put(storage_key, raw, content_type=mime_type)
    except Exception as exc:
        raise ApiError(503, "asset_storage_unavailable", "资产存储暂时不可用") from exc
    record = dict(payload)
    record.update({
        "id": asset_id,
        "user_id": user_id,
        "work_id": resolved_work_id,
        "kind": kind,
        "mime_type": mime_type,
        "bytes": len(raw),
        "byte_size": len(raw),
        "sha256": digest,
        "content_sha256": digest,
        "storage_key": storage_key,
        "storage_backend": object_storage.backend,
        "src": _asset_content_url(asset_id),
    })
    asset = database.upsert_asset(record, user_id=user_id)
    asset["download_url"] = _asset_download_url(asset_id, mime_type, kind)
    return asset


def _find_work_index_locked(work_id: str) -> int:
    works = state.get("works")
    if not isinstance(works, list):
        state["works"] = []
        return -1
    return next((index for index, item in enumerate(works) if isinstance(item, dict) and str(item.get("id")) == work_id), -1)


def _save_work_locked(payload: dict[str, Any], existing: dict[str, Any] | None = None) -> dict[str, Any]:
    candidate_payload = dict(existing or {})
    candidate_payload.update(payload)
    if existing:
        candidate_payload["id"] = existing.get("id")
        candidate_payload["created_at"] = existing.get("created_at")
    work = _work_record(candidate_payload)
    if existing:
        work["created_at"] = existing.get("created_at", work["created_at"])
        work["favorite"] = work.get("favorite", existing.get("favorite", False))
    asset = _remember_asset_locked(work, asset_id=work.get("asset_id"), work_id=work.get("id"))
    # The asset record is metadata-only and remains available after a work is
    # deleted so completed 3D jobs can continue to reference their source.
    work["asset_id"] = asset["id"]
    return work


async def list_works(
    request: Request,
    limit: int = 100,
    offset: int = 0,
    favorite: bool | None = None,
    q: str = "",
):
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    query = str(q or "").strip().lower()
    user = await require_user(request)
    if database is not None:
        items = database.list_works(user_id=user["id"], favorite=favorite, query=query, limit=limit, offset=offset)
        result = _works_result(items)
        result["total"] = database.count_works(user_id=user["id"], favorite=favorite, query=query)
        return result
    with state_lock:
        raw_works = state.get("works") if isinstance(state.get("works"), list) else []
        filtered: list[dict[str, Any]] = []
        for raw in raw_works:
            if not isinstance(raw, dict):
                continue
            if not _state_owner_matches(raw, user):
                continue
            if favorite is not None and parse_bool(raw.get("favorite")) != favorite:
                continue
            if query and query not in " ".join(str(raw.get(key, "")) for key in ("title", "prompt", "model")).lower():
                continue
            filtered.append(_safe_work(raw))
        items = filtered[offset : offset + limit]
    result = _works_result(items)
    result["total"] = len(filtered)
    return result


async def get_work(request: Request, work_id: str):
    user = await require_user(request)
    if database is not None:
        item = database.get_work(_bounded_text(work_id, maximum=160), user_id=user["id"])
        if not item:
            raise ApiError(404, "work_not_found", "未找到作品")
        return {"item": item, "work": item}
    with state_lock:
        index = _find_work_index_locked(_bounded_text(work_id, maximum=160))
        if index < 0:
            raise ApiError(404, "work_not_found", "未找到作品")
        if not _state_owner_matches(state["works"][index], user):
            raise ApiError(404, "work_not_found", "未找到作品")
        item = _safe_work(state["works"][index])
    return {"item": item, "work": item}


async def create_work(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_work", "作品数据必须是 JSON 对象")
    user = await require_user(request)
    if database is not None:
        work_id = _record_id(payload.get("id", payload.get("work_id", payload.get("workId"))), "work")
        payload = dict(payload)
        payload["id"] = work_id
        data_value = payload.get("src", payload.get("url", payload.get("image_data", payload.get("imageData"))))
        if isinstance(data_value, str) and data_value.lower().startswith("data:"):
            # The asset has a nullable FK to works, so establish the work row
            # before writing its object bytes. Remove the data URL from the
            # provisional metadata to avoid retaining pixels in SQL.
            provisional = dict(payload)
            for key in ("src", "url", "image_data", "imageData"):
                provisional.pop(key, None)
            database.upsert_work(provisional, user_id=user["id"])
            try:
                asset = _persist_asset_for_user({**payload, "id": payload.get("asset_id", payload.get("assetId", work_id))}, user["id"], work_id=work_id)
            except Exception:
                database.delete_work(work_id, user_id=user["id"])
                raise
            payload["asset_id"] = asset["id"]
            payload["src"] = asset.get("src") or asset.get("download_url")
            payload["image_sha256"] = asset.get("sha256")
            payload["image_mime_type"] = asset.get("mime_type")
            payload["image_bytes"] = asset.get("bytes")
        work = database.upsert_work(payload, user_id=user["id"])
        items = database.list_works(user_id=user["id"], limit=200, offset=0)
        return {**_works_result(items), "item": work, "work": work, "created": True}
    with state_lock:
        works = state.setdefault("works", [])
        if not isinstance(works, list):
            works = []
            state["works"] = works
        requested_id = payload.get("id", payload.get("work_id", payload.get("workId")))
        existing_index = next(
            (index for index, item in enumerate(works) if isinstance(item, dict) and requested_id and str(item.get("id")) == str(requested_id)),
            -1,
        )
        existing = works[existing_index] if existing_index >= 0 else None
        payload = dict(payload)
        payload["user_id"] = user["id"]
        work = _save_work_locked(payload, existing=existing)
        if existing_index >= 0:
            works[existing_index] = work
        else:
            works.insert(0, work)
        del works[MAX_WORKS:]
        persist_state()
        public = _safe_work(work)
        all_items = [_safe_work(item) for item in works if isinstance(item, dict)]
    result = _works_result(all_items)
    result["item"] = public
    result["work"] = public
    result["created"] = existing_index < 0
    return result


def _update_work(work_id: str, payload: dict[str, Any], user_id: str | None = None) -> dict[str, Any]:
    work_id = _bounded_text(work_id, maximum=160)
    if not work_id:
        raise ApiError(400, "invalid_work_id", "作品 ID 无效")
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_work", "作品数据必须是 JSON 对象")
    if database is not None and user_id:
        existing = database.get_work(work_id, user_id=user_id)
        if not existing:
            raise ApiError(404, "work_not_found", "未找到作品")
        updates = dict(payload)
        updates["id"] = work_id
        data_value = updates.get("src", updates.get("url", updates.get("image_data", updates.get("imageData"))))
        if isinstance(data_value, str) and data_value.lower().startswith("data:"):
            asset = _persist_asset_for_user({**existing, **updates, "id": updates.get("asset_id", existing.get("asset_id", work_id))}, user_id, work_id=work_id)
            updates.update({"asset_id": asset["id"], "src": asset.get("src") or asset.get("download_url"), "image_sha256": asset.get("sha256"), "image_mime_type": asset.get("mime_type"), "image_bytes": asset.get("bytes")})
        return database.upsert_work(updates, user_id=user_id)
    with state_lock:
        index = _find_work_index_locked(work_id)
        if index < 0:
            raise ApiError(404, "work_not_found", "未找到作品")
        existing = state["works"][index]
        if not _state_owner_matches(existing, {"id": user_id or ANONYMOUS_USER_ID}):
            raise ApiError(404, "work_not_found", "未找到作品")
        payload = dict(payload)
        payload["user_id"] = user_id or existing.get("user_id", ANONYMOUS_USER_ID)
        work = _save_work_locked(payload, existing=existing)
        state["works"][index] = work
        persist_state()
        return _safe_work(work)


async def patch_work(request: Request, work_id: str, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    user = await require_user(request)
    item = _update_work(work_id, payload, user["id"] if database is not None else None)
    return {"item": item, "work": item}


async def patch_work_by_body(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_work", "作品数据必须是 JSON 对象")
    work_id = payload.get("id", payload.get("work_id", payload.get("workId")))
    if not work_id:
        raise ApiError(400, "invalid_work_id", "缺少作品 ID")
    updates = dict(payload)
    updates.pop("id", None)
    updates.pop("work_id", None)
    updates.pop("workId", None)
    user = await require_user(request)
    item = _update_work(str(work_id), updates, user["id"] if database is not None else None)
    return {"item": item, "work": item}


async def favorite_work(request: Request, work_id: str, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    if not isinstance(payload, dict):
        payload = {}
    user = await require_user(request)
    if database is not None:
        current = database.get_work(_bounded_text(work_id, maximum=160), user_id=user["id"])
        if not current:
            raise ApiError(404, "work_not_found", "未找到作品")
        value = parse_bool(payload.get("favorite", payload.get("is_favorite"))) if "favorite" in payload or "is_favorite" in payload else not parse_bool(current.get("favorite"))
        item = database.upsert_work({"id": current["id"], "favorite": value}, user_id=user["id"])
        return {"item": item, "work": item, "favorite": bool(value)}
    with state_lock:
        index = _find_work_index_locked(work_id)
        if index < 0:
            raise ApiError(404, "work_not_found", "未找到作品")
        current = state["works"][index]
        if not _state_owner_matches(current, user):
            raise ApiError(404, "work_not_found", "未找到作品")
        if "favorite" in payload or "is_favorite" in payload:
            value = parse_bool(payload.get("favorite", payload.get("is_favorite")))
        else:
            value = not parse_bool(current.get("favorite"))
        current = _save_work_locked({"favorite": value}, existing=current)
        state["works"][index] = current
        persist_state()
        item = _safe_work(current)
    return {"item": item, "work": item, "favorite": bool(value)}


async def delete_work(request: Request, work_id: str):
    work_id = _bounded_text(work_id, maximum=160)
    user = await require_user(request)
    if database is not None:
        removed = database.delete_work(work_id, user_id=user["id"])
        if not removed:
            raise ApiError(404, "work_not_found", "未找到作品")
        return {"ok": True, "removed": True, "item": removed, "work": removed}
    with state_lock:
        index = _find_work_index_locked(work_id)
        if index < 0:
            raise ApiError(404, "work_not_found", "未找到作品")
        if not _state_owner_matches(state["works"][index], user):
            raise ApiError(404, "work_not_found", "未找到作品")
        removed = state["works"].pop(index)
        persist_state()
        item = _safe_work(removed)
    return {"ok": True, "removed": True, "item": item, "work": item}


async def list_assets(request: Request, limit: int = 100, offset: int = 0):
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    user = await require_user(request)
    if database is not None:
        items = [_safe_asset(item) for item in database.list_assets(user_id=user["id"], limit=limit, offset=offset)]
        return {"items": items, "assets": items, "total": database.count_assets(user_id=user["id"])}
    with state_lock:
        assets = _asset_store_locked()
        all_items = [
            _safe_asset(item)
            for item in assets.values()
            if isinstance(item, dict) and _state_owner_matches(item, user)
        ]
        items = all_items[offset : offset + limit]
    return {"items": items, "assets": items, "total": len(all_items)}


async def create_asset(request: Request):
    user = await require_user(request)
    content_type = request.headers.get("content-type", "").lower()
    if content_type.startswith("multipart/form-data"):
        try:
            form = await request.form()
        except (AssertionError, RuntimeError):
            raise ApiError(400, "multipart_required", "无法解析 multipart 上传") from None
        upload = form.get("file") or form.get("image") or form.get("asset")
        if upload is None or not hasattr(upload, "read"):
            raise ApiError(400, "asset_file_required", "缺少资产文件")
        raw = await upload.read(MAX_ASSET_BYTES + 1)
        if len(raw) > MAX_ASSET_BYTES:
            raise ApiError(413, "asset_too_large", "资产超过大小限制")
        mime_type = str(upload.content_type or "application/octet-stream").lower().split(";", 1)[0].strip()
        kind = _bounded_text(form.get("kind"), "image", 80)
        if kind in {"image", "reference"} and not mime_type.startswith("image/"):
            raise ApiError(400, "unsupported_asset_type", "图片资产必须使用 image/* 类型")
        item = _persist_raw_asset(
            raw,
            mime_type,
            {"kind": kind, "title": _bounded_text(form.get("title"), _bounded_text(upload.filename, "上传资产", 240), 240)},
            user["id"],
            work_id=_bounded_text(form.get("work_id", form.get("workId")), "", 160) or None,
        ) if database is not None else _remember_asset_locked(
            {"id": f"asset_{uuid4().hex}", "kind": kind, "title": _bounded_text(form.get("title"), "", 240), "content": raw, "mime_type": mime_type, "user_id": user["id"]},
            user_id=user["id"],
        )
        if database is not None:
            item = _safe_asset(item)
        return {"item": item, "asset": item}
    if content_type and not content_type.startswith(("application/json", "text/json")):
        raw = await request.body()
        if not raw:
            raise ApiError(400, "asset_content_required", "资产内容不能为空")
        if len(raw) > MAX_ASSET_BYTES:
            raise ApiError(413, "asset_too_large", "资产超过大小限制")
        kind = _bounded_text(request.headers.get("x-asset-kind"), "image", 80)
        if database is None:
            with state_lock:
                item = _safe_asset(_remember_asset_locked({"id": f"asset_{uuid4().hex}", "kind": kind, "content": raw, "mime_type": content_type, "user_id": user["id"]}, user_id=user["id"]))
            return {"item": item, "asset": item}
        item = _persist_raw_asset(raw, content_type, {"kind": kind}, user["id"])
        item = _safe_asset(item)
        return {"item": item, "asset": item}
    try:
        payload = await request.json()
    except (ValueError, json.JSONDecodeError):
        raise ApiError(400, "invalid_asset", "资产数据必须是 JSON 对象") from None
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_asset", "资产数据必须是 JSON 对象")
    if database is not None:
        data_value = payload.get("src", payload.get("url", payload.get("image_data", payload.get("imageData"))))
        if isinstance(data_value, str) and data_value.lower().startswith("data:"):
            item = _persist_asset_for_user(payload, user["id"])
        else:
            item = database.upsert_asset({**payload, "user_id": user["id"]}, user_id=user["id"])
            item["download_url"] = _asset_download_url(str(item["id"]), str(item.get("mime_type") or ""), str(item.get("kind") or "image"))
        item = _safe_asset(item)
        return {"item": item, "asset": item}
    with state_lock:
        asset = _remember_asset_locked(
            payload,
            asset_id=payload.get("id", payload.get("asset_id", payload.get("assetId"))),
            user_id=user["id"],
        )
        persist_state()
        item = _safe_asset(asset)
    return {"item": item, "asset": item}


async def upload_asset(request: Request, file: UploadFile | None = File(default=None), kind: str = "image", work_id: str = ""):  # noqa: B008
    user = await require_user(request)
    if database is None:
        raise ApiError(503, "database_unavailable", "资产服务尚未配置数据库")
    if file is not None:
        mime_type = str(file.content_type or "application/octet-stream").lower().strip()
        filename = file.filename or "上传资产"
        raw = await file.read(MAX_ASSET_BYTES + 1)
    else:
        raw = await request.body()
        mime_type = request.headers.get("content-type", "application/octet-stream").split(";", 1)[0].lower().strip()
        filename = request.headers.get("x-asset-title", "上传资产")
        kind = request.headers.get("x-asset-kind", kind)
        work_id = request.headers.get("x-work-id", work_id)
    if not raw:
        raise ApiError(400, "asset_content_required", "资产内容不能为空")
    if kind == "image" and not mime_type.startswith("image/"):
        raise ApiError(400, "unsupported_asset_type", "图片资产必须使用 image/* 类型")
    if len(raw) > MAX_ASSET_BYTES:
        raise ApiError(413, "asset_too_large", "资产超过大小限制")
    item = _persist_raw_asset(
        raw,
        mime_type,
        {"id": request.headers.get("x-asset-id", ""), "kind": _bounded_text(kind, "image", 80), "label": _bounded_text(filename, "上传资产", 240)},
        user["id"],
        work_id=_bounded_text(work_id, "", 160) or None,
    )
    item = _safe_asset(item)
    return {"item": item, "asset": item}


async def get_asset(request: Request, asset_id: str):
    user = await require_user(request)
    if database is not None:
        asset = database.get_asset(_bounded_text(asset_id, maximum=160), user_id=user["id"])
        if not asset:
            raise ApiError(404, "asset_not_found", "未找到资产")
        asset["download_url"] = _asset_download_url(str(asset_id), str(asset.get("mime_type") or ""), str(asset.get("kind") or "image"))
        asset = _safe_asset(asset)
        return {"item": asset, "asset": asset}
    with state_lock:
        asset = _find_asset_locked(_bounded_text(asset_id, maximum=160))
        if not asset or not _state_owner_matches(asset, user):
            raise ApiError(404, "asset_not_found", "未找到资产")
        item = _safe_asset(asset)
    return {"item": item, "asset": item}


async def get_asset_content(request: Request, asset_id: str):
    """Stream an object-backed asset without exposing its storage key path."""
    user = await require_user(request)
    if database is not None:
        resolved_asset_id = _bounded_text(asset_id, maximum=160)
        asset = database.get_asset(resolved_asset_id, user_id=user["id"])
        if not asset:
            raise ApiError(404, "asset_not_found", "未找到资产")
        storage_key = database.get_asset_storage_key(resolved_asset_id, user_id=user["id"])
        mime_type = optional_text(asset.get("mime_type", asset.get("mimeType"))) or "application/octet-stream"
    else:
        storage_key = None
        mime_type = "application/octet-stream"
        with state_lock:
            asset = _find_asset_locked(_bounded_text(asset_id, maximum=160))
            if not asset or not _state_owner_matches(asset, user):
                raise ApiError(404, "asset_not_found", "未找到资产")
            storage_key = optional_text(asset.get("storage_key", asset.get("storageKey")))
            mime_type = optional_text(asset.get("mime_type", asset.get("mimeType"))) or mime_type
    if not storage_key or object_storage is None:
        raise ApiError(404, "asset_content_not_available", "当前资产没有可读取的对象内容")
    try:
        content, stored_type = await asyncio.to_thread(object_storage.get, storage_key, max_bytes=MAX_ASSET_BYTES)
    except ObjectNotFound:
        raise ApiError(404, "asset_content_not_available", "当前资产没有可读取的对象内容") from None
    except Exception:
        raise ApiError(502, "asset_storage_unavailable", "资产存储暂时不可用") from None
    return Response(content=content, media_type=stored_type or mime_type, headers={"Cache-Control": "private, max-age=3600"})


def find_orphan_storage_keys(user_id: str | None = None) -> list[str]:
    """Find object keys with no matching asset row, without deleting anything."""
    if object_storage is None:
        return []
    resolved_user = _bounded_text(user_id, "", 160) if user_id else None
    prefix = f"{resolved_user}/" if resolved_user else ""
    keys = set(object_storage.list_keys(prefix))
    if database is not None:
        live_keys = database.list_storage_keys(user_id=resolved_user)
    else:
        with state_lock:
            assets = _asset_store_locked()
            live_keys = {
                str(item.get("storage_key"))
                for item in assets.values()
                if isinstance(item, dict)
                and (resolved_user is None or str(item.get("user_id", "")) == resolved_user)
                and item.get("storage_key")
            }
    return sorted(key for key in keys if key not in live_keys)


async def delete_asset(request: Request, asset_id: str):
    """Delete an owned asset only after all work/job references are gone."""
    user = await require_user(request)
    resolved_id = _bounded_text(asset_id, maximum=160)
    if not resolved_id:
        raise ApiError(400, "invalid_asset_id", "资产 ID 无效")
    if database is not None:
        asset = database.get_asset(resolved_id, user_id=user["id"])
        if not asset:
            raise ApiError(404, "asset_not_found", "未找到资产")
        references = database.asset_references(resolved_id, user_id=user["id"])
        if any(references.values()):
            return JSONResponse(
                status_code=409,
                content={
                    "detail": {
                        "code": "asset_in_use",
                        "error": "资产仍被作品、历史记录或 3D 任务引用",
                        "references": references,
                    }
                },
            )
        storage_key = database.get_asset_storage_key(resolved_id, user_id=user["id"])
        storage_backend = str(asset.get("storage_backend") or STORAGE_BACKEND)
        result = database.delete_asset(resolved_id, user_id=user["id"])
        if not result:
            raise ApiError(404, "asset_not_found", "未找到资产")
        if not result.get("deleted"):
            # A reference may have been added between the preflight and the
            # transaction. The row remains available for a safe retry.
            return JSONResponse(
                status_code=409,
                content={
                    "detail": {
                        "code": "asset_in_use",
                        "error": "资产仍被其他记录引用",
                        "references": result.get("references", {}),
                    }
                },
            )
        if storage_key:
            if object_storage is None:
                # Restore the row so a later request can retry object cleanup.
                database.upsert_asset(
                    {**(result.get("asset") or {}), "storage_key": storage_key, "storage_backend": storage_backend},
                    user_id=user["id"],
                )
                raise ApiError(503, "asset_storage_unavailable", "资产存储暂时不可用")
            try:
                await asyncio.to_thread(object_storage.delete, storage_key)
            except Exception:
                # Keep metadata and the object reference together when an S3
                # or local filesystem delete fails; the caller can retry.
                try:
                    database.upsert_asset(
                        {**(result.get("asset") or {}), "storage_key": storage_key, "storage_backend": storage_backend},
                        user_id=user["id"],
                    )
                except Exception:
                    # The original object is still the source of truth for a
                    # subsequent orphan/repair pass if restoration fails.
                    pass
                raise ApiError(502, "asset_storage_unavailable", "资产存储暂时不可用") from None
        audit_event("asset.delete", request, actor_id=str(user.get("id")), asset_id=resolved_id)
        return {"ok": True, "deleted": True, "asset": _safe_asset(result.get("asset")), "storage_deleted": bool(storage_key)}

    with state_lock:
        assets = _asset_store_locked()
        asset = assets.get(resolved_id)
        if not isinstance(asset, dict) or not _state_owner_matches(asset, user):
            raise ApiError(404, "asset_not_found", "未找到资产")
        references = {
            "works": [
                str(item.get("id"))
                for item in state.get("works", [])
                if isinstance(item, dict)
                and str(item.get("asset_id", item.get("assetId", ""))) == resolved_id
                and _state_owner_matches(item, user)
            ],
            "history": [
                str(item.get("id"))
                for item in state.get("generation_history", [])
                if isinstance(item, dict)
                and str(item.get("source_asset_id", item.get("sourceAssetId", ""))) == resolved_id
                and _state_owner_matches(item, user)
            ],
            "three_d_jobs": [
                str(item.get("id"))
                for item in state.get("three_d_jobs", {}).values()
                if isinstance(item, dict)
                and str(item.get("source_asset_id", item.get("sourceAssetId", ""))) == resolved_id
                and _state_owner_matches(item, user)
            ],
        }
        if any(references.values()):
            return JSONResponse(status_code=409, content={"detail": {"code": "asset_in_use", "error": "资产仍被其他记录引用", "references": references}})
        storage_key = optional_text(asset.get("storage_key", asset.get("storageKey")))
        removed = assets.pop(resolved_id)
        try:
            persist_state()
            if storage_key:
                if object_storage is None:
                    raise ApiError(503, "asset_storage_unavailable", "资产存储暂时不可用")
                object_storage.delete(storage_key)
        except ApiError:
            assets[resolved_id] = removed
            persist_state()
            raise
        except Exception:
            assets[resolved_id] = removed
            persist_state()
            raise ApiError(502, "asset_storage_unavailable", "资产存储暂时不可用") from None
    audit_event("asset.delete", request, actor_id=str(user.get("id")), asset_id=resolved_id)
    return {"ok": True, "deleted": True, "asset": _safe_asset(removed), "storage_deleted": bool(storage_key)}


async def storage_orphans(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    """Inspect orphan objects; deletion requires an explicit confirmation."""
    await require_admin(request)
    payload = payload if isinstance(payload, dict) else {}
    user_id = optional_text(payload.get("user_id", payload.get("userId")))
    try:
        orphan_keys = find_orphan_storage_keys(user_id)
    except Exception:
        raise ApiError(502, "asset_storage_unavailable", "资产存储暂时不可用") from None
    confirmed = parse_bool(payload.get("confirm"), False)
    delete_requested = parse_bool(payload.get("delete"), False)
    deleted = 0
    errors = 0
    if confirmed and delete_requested and object_storage is not None:
        for key in orphan_keys:
            try:
                await asyncio.to_thread(object_storage.delete, key)
                deleted += 1
            except Exception:
                errors += 1
    return {
        "ok": True,
        "dry_run": not (confirmed and delete_requested),
        "orphan_count": len(orphan_keys),
        "deleted_count": deleted,
        "error_count": errors,
    }


def _list_history(limit: int, offset: int, status: str = "", history_type: str = "", user_id: str | None = None) -> dict[str, Any]:
    limit = max(1, min(200, int(limit)))
    offset = max(0, int(offset))
    status = str(status or "").strip().lower()
    history_type = str(history_type or "").strip().lower()
    repository = _history_repository_for_database()
    if repository is not None and user_id:
        items = repository.list(user_id=user_id, status=status or None, history_type=history_type or None, limit=limit, offset=offset)
        result = _history_result(items)
        result["total"] = repository.count(user_id=user_id, status=status or None, history_type=history_type or None)
        return result
    with state_lock:
        records = state.get("generation_history") if isinstance(state.get("generation_history"), list) else []
        filtered = [
            _safe_history(item)
            for item in records
            if isinstance(item, dict)
            and _state_owner_matches(item, {"id": user_id or ANONYMOUS_USER_ID})
            and (not status or str(item.get("status", "")).lower() == status)
            and (not history_type or str(item.get("type", "")).lower() == history_type)
        ]
        items = filtered[offset : offset + limit]
    result = _history_result(items)
    result["total"] = len(filtered)
    return result


async def list_history(request: Request, limit: int = 100, offset: int = 0, status: str = "", type: str = ""):
    user = await require_user(request)
    return _list_history(limit, offset, status, type, user["id"] if database is not None else None)


async def list_generation_history(request: Request, limit: int = 100, offset: int = 0, status: str = "", type: str = ""):
    user = await require_user(request)
    return _list_history(limit, offset, status, type, user["id"] if database is not None else None)


async def delete_generation_history(request: Request, history_id: str):
    user = await require_user(request)
    resolved_id = _bounded_text(history_id, maximum=160)
    repository = _history_repository_for_database()
    if repository is not None:
        removed = repository.delete(resolved_id, user_id=user["id"])
        if not removed:
            raise ApiError(404, "history_not_found", "未找到历史记录")
        return {"ok": True, "deleted": True, "item": removed, "history": removed}
    with state_lock:
        records = state.get("generation_history") if isinstance(state.get("generation_history"), list) else []
        index = next((index for index, item in enumerate(records) if isinstance(item, dict) and str(item.get("id")) == resolved_id), -1)
        if index < 0 or not _state_owner_matches(records[index], user):
            raise ApiError(404, "history_not_found", "未找到历史记录")
        removed = records.pop(index)
        persist_state()
    return {"ok": True, "deleted": True, "item": _safe_history(removed), "history": _safe_history(removed)}


async def create_generation_history(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    if not isinstance(payload, dict):
        raise ApiError(400, "invalid_history", "历史记录必须是 JSON 对象")
    user = await require_user(request)
    repository = _history_repository_for_database()
    if repository is not None:
        data = dict(payload)
        source_asset_id = _bounded_text(data.get("source_asset_id", data.get("sourceAssetId")), "", 160)
        source_asset = data.get("source_asset", data.get("sourceAsset"))
        if source_asset_id and isinstance(source_asset, dict):
            _persist_asset_for_user({**source_asset, "id": source_asset_id}, user["id"])
        item = repository.upsert(data, user_id=user["id"])
        return {"item": item, "history": item}
    with state_lock:
        source_asset_id = _bounded_text(payload.get("source_asset_id", payload.get("sourceAssetId")), "", 160)
        source_asset = payload.get("source_asset", payload.get("sourceAsset"))
        if source_asset_id and isinstance(source_asset, dict):
            _remember_asset_locked(source_asset, asset_id=source_asset_id, user_id=user["id"])
        data = dict(payload)
        data["user_id"] = user["id"]
        record = _upsert_history_locked(data)
        persist_state()
        item = _safe_history(record)
    return {"item": item, "history": item}


async def get_usage(request: Request):
    """Return the authenticated user's image usage and quota snapshot."""

    user = await require_user(request)
    summary = _usage_summary(str(user.get("id", ANONYMOUS_USER_ID)))
    return {"item": summary, "usage": summary, "quota": summary["quota"]}


async def me(request: Request):
    await require_admin(request)
    return {"item": {"role": "admin", "name": ADMIN_NAME}}


async def list_accounts(request: Request):
    await require_admin(request)
    await sync_accounts_from_upstream()
    return {"items": account_public_list()}


async def create_accounts(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    await require_admin(request)
    tokens = require_string_list(payload, "tokens")
    repository = _account_repository_for_database()
    if USE_DATABASE_ACCOUNTS and repository is not None:
        added = 0
        skipped = 0
        for index, token in enumerate(tokens, start=1):
            if repository.find_by_secret(token):
                skipped += 1
                continue
            repository.upsert({
                "id": f"acc_{uuid4().hex}",
                "access_token": token,
                "email": f"imported-{index:03d}@local.test",
                "status": "正常",
                "quota": 0,
            })
            added += 1
        await sync_accounts_from_upstream(tokens)
        audit_event("admin.accounts.create", request, actor_id="admin", count=added)
        return {"items": account_public_list(), "added": added, "skipped": skipped}
    added = 0
    skipped = 0
    with state_lock:
        known = {item.get("access_token") for item in state["accounts"]}
        for token in tokens:
            if token in known:
                skipped += 1
                continue
            state["accounts"].insert(0, normalize_account({
                "access_token": token,
                "email": f"imported-{len(state['accounts']) + 1:03d}@local.test",
            }))
            known.add(token)
            added += 1
        persist_state()
    await sync_accounts_from_upstream(tokens)
    audit_event("admin.accounts.create", request, actor_id="admin", count=added)
    return {"items": account_public_list(), "added": added, "skipped": skipped}


async def delete_accounts(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    await require_admin(request)
    identifiers = payload.get("account_ids", payload.get("ids"))
    repository = _account_repository_for_database()
    if USE_DATABASE_ACCOUNTS and repository is not None:
        if isinstance(identifiers, list):
            ids = require_string_list({"ids": identifiers}, "ids", allow_empty=True)
        else:
            tokens = require_string_list(payload, "tokens", allow_empty=True)
            token_set = set(tokens)
            ids = [
                str(item["id"])
                for item in repository.list(limit=1000, offset=0)
                if repository.secret(str(item["id"])) in token_set
            ]
        removed = 0
        for account_id in ids:
            if repository.delete(account_id) is not None:
                removed += 1
        audit_event("admin.accounts.delete", request, actor_id="admin", count=removed)
        return {"items": account_public_list(), "removed": removed}
    if isinstance(identifiers, list):
        ids = require_string_list({"ids": identifiers}, "ids", allow_empty=True)
        with state_lock:
            tokens = [str(item.get("access_token")) for item in state["accounts"] if str(item.get("id")) in set(ids)]
    else:
        tokens = require_string_list(payload, "tokens", allow_empty=True)
    token_set = set(tokens)
    with state_lock:
        before = len(state["accounts"])
        state["accounts"] = [item for item in state["accounts"] if item.get("access_token") not in token_set]
        removed = before - len(state["accounts"])
        persist_state()
    audit_event("admin.accounts.delete", request, actor_id="admin", count=removed)
    return {"items": account_public_list(), "removed": removed}


async def refresh_accounts(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    await require_admin(request)
    identifiers = payload.get("account_ids", payload.get("ids"))
    repository = _account_repository_for_database()
    if USE_DATABASE_ACCOUNTS and repository is not None:
        if isinstance(identifiers, list):
            ids = require_string_list({"ids": identifiers}, "ids", allow_empty=True)
            selected_ids = set(ids)
            selected = [item for item in repository.list(limit=1000, offset=0) if str(item.get("id")) in selected_ids]
        else:
            tokens = require_string_list(payload, "access_tokens", allow_empty=True)
            token_set = set(tokens)
            selected = [
                item
                for item in repository.list(limit=1000, offset=0)
                if repository.secret(str(item["id"])) in token_set
            ]
        tokens = [secret for item in selected if (secret := repository.secret(str(item["id"]))) ]
        if IMAGE2API_UPSTREAM_URL and IMAGE2API_UPSTREAM_TOKEN:
            result = await sync_accounts_from_upstream(tokens, refresh=True)
            if result["available"]:
                return {"items": account_public_list(), "refreshed": result["matched"], "errors": []}
            return {"items": account_public_list(), "refreshed": 0, "errors": result["errors"]}
        refreshed = 0
        errors: list[dict[str, str]] = []
        for item in selected:
            secret = repository.secret(str(item["id"])) or ""
            if "invalid" in secret.lower():
                repository.upsert({"id": item["id"], "status": "异常", "quota": 0})
                errors.append({"name": item.get("email") or item["id"], "error": "account_refresh_failed"})
                continue
            if item.get("status") not in {"禁用", "异常"}:
                repository.upsert({"id": item["id"], "status": "正常", "quota": max(int(item.get("quota") or 0), 1), "lastUsedAt": iso_now()})
            else:
                repository.upsert({"id": item["id"], "lastUsedAt": iso_now()})
            refreshed += 1
        return {"items": account_public_list(), "refreshed": refreshed, "errors": errors}
    if isinstance(identifiers, list):
        ids = require_string_list({"ids": identifiers}, "ids", allow_empty=True)
        with state_lock:
            tokens = [str(item.get("access_token")) for item in state["accounts"] if str(item.get("id")) in set(ids)]
    else:
        tokens = require_string_list(payload, "access_tokens", allow_empty=True)
    token_set = set(tokens)

    if IMAGE2API_UPSTREAM_URL and IMAGE2API_UPSTREAM_TOKEN:
        result = await sync_accounts_from_upstream(tokens, refresh=True)
        if result["available"]:
            return {"items": account_public_list(), "refreshed": result["matched"], "errors": []}
        return {"items": account_public_list(), "refreshed": 0, "errors": result["errors"]}

    refreshed = 0
    errors: list[dict[str, str]] = []
    with state_lock:
        for account in state["accounts"]:
            if account.get("access_token") not in token_set:
                continue
            if "invalid" in account.get("access_token", "").lower():
                account["status"] = "异常"
                account["quota"] = 0
                errors.append({"name": account.get("email") or account.get("id", "account"), "error": "account_refresh_failed"})
                continue
            if account.get("status") not in {"禁用", "异常"}:
                account["status"] = "正常"
                account["quota"] = max(account.get("quota", 0), 1)
            account["lastUsedAt"] = iso_now()
            refreshed += 1
        persist_state()
    return {"items": account_public_list(), "refreshed": refreshed, "errors": errors}


async def update_account(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    await require_admin(request)
    repository = _account_repository_for_database()
    if USE_DATABASE_ACCOUNTS and repository is not None:
        account_id = str(payload.get("account_id", payload.get("id", "")) or "").strip()
        account = repository.get(account_id) if account_id else None
        if account is None:
            token = str(payload.get("access_token") or "").strip()
            account = repository.find_by_secret(token) if token else None
            account_id = str(account.get("id")) if account else ""
        if not account_id or account is None:
            raise ApiError(400, "invalid_request", "缺少有效的 account_id")
        account_type = payload.get("type")
        status = payload.get("status")
        if account_type not in ACCOUNT_TYPES or status not in ACCOUNT_STATUSES:
            raise ApiError(400, "invalid_account_state", "账号类型或状态无效")
        quota = payload.get("quota")
        if isinstance(quota, bool) or not isinstance(quota, (int, float, str)):
            raise ApiError(400, "invalid_account_state", "账号额度无效")
        item = repository.upsert({"id": account_id, "type": account_type, "status": status, "quota": non_negative_number(quota)})
        return {"item": item, "items": account_public_list()}
    token = str(payload.get("access_token") or "").strip()
    if not token and payload.get("account_id", payload.get("id")):
        account_id = str(payload.get("account_id", payload.get("id"))).strip()
        with state_lock:
            found = next((item for item in state["accounts"] if str(item.get("id")) == account_id), None)
        token = str(found.get("access_token")) if found else ""
    if not token:
        raise ApiError(400, "invalid_request", "缺少有效的 account_id")
    account_type = payload.get("type")
    status = payload.get("status")
    if account_type not in ACCOUNT_TYPES or status not in ACCOUNT_STATUSES:
        raise ApiError(400, "invalid_account_state", "账号类型或状态无效")
    quota = payload.get("quota")
    if isinstance(quota, bool) or not isinstance(quota, (int, float, str)):
        raise ApiError(400, "invalid_account_state", "账号额度无效")
    with state_lock:
        account = find_account(token)
        if not account:
            raise ApiError(404, "account_not_found", "未找到待更新账号")
        account.update({"type": account_type, "status": status, "quota": non_negative_number(quota)})
        persist_state()
        item = normalize_account(account)
    return {"item": item, "items": account_public_list()}


async def list_servers(request: Request):
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        service = _sub2api_context_for_legacy().service("sub2api")
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        items = service.list_servers(user_id, limit=500, offset=0)
        return {"servers": _safe_database_servers(service, user_id, items)}
    with state_lock:
        return {"servers": [safe_server(item) for item in state["servers"]]}


async def create_server(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        base_url = str(payload.get("base_url", payload.get("url", "")) or "").strip()
        api_key = str(payload.get("api_key", payload.get("apiKey", "")) or "").strip()
        email = str(payload.get("email") or "").strip()
        password = str(payload.get("password") or "")
        if not api_key and (not email or not password):
            raise ApiError(400, "invalid_credentials", "必须提供管理员邮箱和密码，或提供 API Key")
        try:
            service = _sub2api_context_for_legacy().service("sub2api")
            item = service.create_server({**payload, "api_key": api_key, "base_url": base_url}, str(admin.get("id") or ANONYMOUS_USER_ID))
        except ValueError as exc:
            if "remote_host" in str(exc) or "URL" in str(exc) or "url" in str(exc):
                raise ApiError(400, "remote_host_not_allowed", "该服务地址不符合安全策略") from exc
            raise ApiError(400, "invalid_base_url", "服务地址无效") from exc
        except RuntimeError as exc:
            if "credential" in str(exc).lower() or "encryption" in str(exc).lower():
                raise ApiError(503, "credential_storage_unavailable", "无法安全保存 Sub2API 凭据") from exc
            raise ApiError(502, "remote_request_failed", "Sub2API 服务暂时不可用") from exc
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        items = service.list_servers(user_id, limit=500, offset=0)
        return {"server": _safe_database_server(item), "servers": _safe_database_servers(service, user_id, items)}
    base_url = validate_remote_url(payload.get("base_url"))
    api_key = str(payload.get("api_key") or "").strip()
    email = str(payload.get("email") or "").strip()
    password = str(payload.get("password") or "")
    if not api_key and (not email or not password):
        raise ApiError(400, "invalid_credentials", "必须提供管理员邮箱和密码，或提供 API Key")
    server = {
        "id": f"sub2api_{uuid4().hex}",
        "name": str(payload.get("name") or base_url).strip()[:160],
        "base_url": base_url,
        "email": email if not api_key else "",
        "api_key": api_key,
        "password": password,
        "has_api_key": bool(api_key),
        "group_id": str(payload.get("group_id") or "").strip()[:160],
        "import_job": None,
    }
    with state_lock:
        state["servers"].append(server)
        server_secrets[server["id"]] = {"email": email, "password": password, "api_key": api_key}
        persist_state()
        result = [safe_server(item) for item in state["servers"]]
    return {"server": safe_server(server), "servers": result}


async def update_server(server_id: str, request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        service = _sub2api_context_for_legacy().service("sub2api")
        try:
            item = service.update_server(server_id, payload, user_id)
        except ValueError as exc:
            raise ApiError(400, "remote_host_not_allowed", "该服务地址不符合安全策略") from exc
        except RuntimeError as exc:
            if str(exc) == "import_in_progress":
                raise ApiError(409, "import_in_progress", "导入任务进行中，暂不能修改连接") from exc
            if "credential" in str(exc).lower() or "encryption" in str(exc).lower():
                raise ApiError(503, "credential_storage_unavailable", "无法安全保存 Sub2API 凭据") from exc
            raise ApiError(502, "remote_request_failed", "Sub2API 服务暂时不可用") from exc
        if item is None:
            raise ApiError(404, "server_not_found", "未找到 Sub2API 连接")
        items = service.list_servers(user_id, limit=500, offset=0)
        return {"server": _safe_database_server(item, import_job=service.servers.active_import(server_id, user_id)), "servers": _safe_database_servers(service, user_id, items)}
    with state_lock:
        server = find_server(server_id)
        if active_import(server):
            raise ApiError(409, "import_in_progress", "导入任务进行中，暂不能修改连接")
        base_url = validate_remote_url(payload.get("base_url", server["base_url"]))
        server["base_url"] = base_url
        server["name"] = str(payload.get("name") or base_url).strip()[:160]
        server["group_id"] = str(payload.get("group_id") or "").strip()[:160]
        secrets = server_secrets.setdefault(server_id, {
            "email": server.get("email", ""),
            "password": str(server.get("password", "")),
            "api_key": str(server.get("api_key", "")),
        })
        if "api_key" in payload:
            api_key = str(payload.get("api_key") or "").strip()
            if api_key:
                secrets.update({"api_key": api_key, "email": "", "password": ""})
                server.update({"api_key": api_key, "password": ""})
                server["has_api_key"] = True
                server["email"] = ""
            elif payload.get("email") is not None:
                secrets["api_key"] = ""
                server["api_key"] = ""
                server["has_api_key"] = False
        if not server["has_api_key"] and payload.get("email") is not None:
            email = str(payload.get("email") or "").strip()
            if not email:
                raise ApiError(400, "invalid_credentials", "密码认证连接必须保留管理员邮箱")
            secrets["email"] = email
            server["email"] = email
            if "password" in payload and str(payload.get("password") or ""):
                secrets["password"] = str(payload["password"])
                server["password"] = str(payload["password"])
        persist_state()
        result = [safe_server(item) for item in state["servers"]]
    return {"server": safe_server(server), "servers": result}


async def delete_server(server_id: str, request: Request):
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        service = _sub2api_context_for_legacy().service("sub2api")
        try:
            item = service.delete_server(server_id, user_id)
        except RuntimeError as exc:
            raise ApiError(409, "import_in_progress", "导入任务进行中，暂不能删除连接") from exc
        if item is None:
            raise ApiError(404, "server_not_found", "未找到 Sub2API 连接")
        items = service.list_servers(user_id, limit=500, offset=0)
        return {"deleted": True, "server": _safe_database_server(item), "servers": _safe_database_servers(service, user_id, items)}
    with state_lock:
        server = find_server(server_id)
        if active_import(server):
            raise ApiError(409, "import_in_progress", "导入任务进行中，暂不能删除连接")
        state["servers"] = [item for item in state["servers"] if item.get("id") != server_id]
        server_secrets.pop(server_id, None)
        persist_state()
        return {"servers": [safe_server(item) for item in state["servers"]]}


async def list_server_groups(server_id: str, request: Request):
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        service = _sub2api_context_for_legacy().service("sub2api")
        try:
            raw = await asyncio.to_thread(service.list_groups, server_id, user_id)
        except LookupError as exc:
            raise ApiError(404, "server_not_found", "未找到 Sub2API 连接") from exc
        except (RuntimeError, ValueError) as exc:
            raise ApiError(502, "remote_request_failed", "远端分组读取失败") from exc
        values = raw.get("groups", raw.get("items", raw)) if isinstance(raw, dict) else raw
        return {"groups": values if isinstance(values, list) else []}
    with state_lock:
        server = find_server(server_id)
    return {"groups": await get_remote_groups(server)}


async def list_server_accounts(server_id: str, request: Request):
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        service = _sub2api_context_for_legacy().service("sub2api")
        try:
            raw = await asyncio.to_thread(service.list_accounts, server_id, user_id)
        except LookupError as exc:
            raise ApiError(404, "server_not_found", "未找到 Sub2API 连接") from exc
        except (RuntimeError, ValueError) as exc:
            raise ApiError(502, "remote_request_failed", "远端账号读取失败") from exc
        values = raw.get("accounts", raw.get("items", raw)) if isinstance(raw, dict) else raw
        return {"accounts": values if isinstance(values, list) else []}
    with state_lock:
        server = find_server(server_id)
    return {"accounts": await get_remote_accounts(server)}


async def start_server_import(server_id: str, request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        account_value = payload.get("account_ids", payload.get("accountIds"))
        account_ids = require_string_list({"account_ids": account_value}, "account_ids") if account_value is not None else require_string_list(payload, "account_ids")
        service = _sub2api_context_for_legacy().service("sub2api")
        try:
            job = service.start_import(
                server_id,
                account_ids,
                user_id,
                idempotency_key=request.headers.get("idempotency-key") or payload.get("idempotency_key"),
            )
        except LookupError as exc:
            raise ApiError(404, "server_not_found", "未找到 Sub2API 连接") from exc
        except ValueError as exc:
            raise ApiError(400, "invalid_request", "account_ids 不能为空") from exc
        except RuntimeError as exc:
            if str(exc) == "import_in_progress":
                raise ApiError(409, "import_in_progress", "已有导入任务正在运行") from exc
            raise ApiError(503, "credential_storage_unavailable", "无法创建导入任务") from exc
        return {"import_job": _safe_database_job(job)}
    account_ids = require_string_list(payload, "account_ids")
    with state_lock:
        server = find_server(server_id)
        if active_import(server):
            raise ApiError(409, "import_in_progress", "已有导入任务正在运行")
        job = {
            "job_id": f"import_{uuid4().hex}",
            "status": "pending",
            "created_at": iso_now(),
            "updated_at": iso_now(),
            "total": len(account_ids),
            "completed": 0,
            "processed": 0,
            "added": 0,
            "skipped": 0,
            "refreshed": 0,
            "failed": 0,
            "errors": [],
        }
        server["import_job"] = job
        persist_state()
    await submit_background_job(
        "sub2api_import",
        {"id": job["job_id"], "job_id": job["job_id"], "server_id": server_id, "account_ids": account_ids},
        lambda: run_import_job(server_id, job["job_id"], account_ids),
    )
    return {"import_job": safe_job(job)}


async def get_server_import(server_id: str, request: Request):
    admin = await _get_admin_user(request)
    if _database_sub2api_enabled():
        user_id = str(admin.get("id") or ANONYMOUS_USER_ID)
        service = _sub2api_context_for_legacy().service("sub2api")
        server = service.get_server(server_id, user_id)
        if server is None:
            raise ApiError(404, "server_not_found", "未找到 Sub2API 连接")
        job = service.latest_import(server_id, user_id)
        return {"import_job": _safe_database_job(job)}
    with state_lock:
        server = find_server(server_id)
        return {"import_job": safe_job(server.get("import_job"))}


def _persist_generated_images(result: dict[str, Any], user_id: str, payload: dict[str, Any]) -> list[str]:
    """Persist provider b64 results while keeping the response contract intact."""
    if database is None:
        return []
    data = result.get("data")
    if not isinstance(data, list):
        return []
    asset_ids: list[str] = []

    def fail_persistence() -> None:
        for asset_id in asset_ids:
            storage_key = database.get_asset_storage_key(asset_id, user_id=user_id) if database is not None else None
            try:
                if storage_key and object_storage is not None:
                    object_storage.delete(storage_key)
            except Exception:
                pass
            try:
                if database is not None:
                    database.delete_asset(asset_id, user_id=user_id)
            except Exception:
                pass
        raise ApiError(502, "image_asset_persistence_failed", "图片服务返回的结果无法完整保存")

    def fetch_provider_image(url: str) -> tuple[bytes, str] | None:
        """Fetch URL responses only from the configured trusted provider."""
        if not IMAGE2API_UPSTREAM_URL:
            return None
        try:
            candidate = urllib.parse.urlsplit(url)
            trusted = urllib.parse.urlsplit(IMAGE2API_UPSTREAM_URL)
            if candidate.scheme not in {"http", "https"} or candidate.username or candidate.password:
                return None
            if (candidate.scheme, candidate.netloc.lower()) != (trusted.scheme, trusted.netloc.lower()):
                return None
            request = urllib.request.Request(url, headers={"Accept": "image/*"})
            with urlopen_no_redirect(request, timeout=IMAGE_REQUEST_TIMEOUT_SECONDS) as response:
                raw = response.read(MAX_IMAGE_RESPONSE_BYTES + 1)
                if len(raw) > MAX_IMAGE_RESPONSE_BYTES:
                    return None
                mime_type = str(response.headers.get_content_type() or "").lower()
                if not mime_type.startswith("image/") or not raw:
                    return None
                return raw, mime_type
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, ValueError):
            return None

    for index, item in enumerate(data):
        if not isinstance(item, dict):
            fail_persistence()
        encoded = item.get("b64_json", item.get("b64Json"))
        src = item.get("url") or item.get("download_url") or item.get("downloadUrl")
        if isinstance(encoded, str) and encoded.strip():
            mime_type = str(item.get("mime_type") or item.get("mimeType") or "image/png").lower()
            try:
                raw = base64.b64decode(encoded.split(",", 1)[-1], validate=True)
            except (ValueError, binascii.Error):
                fail_persistence()
            if not mime_type.startswith("image/") or not raw:
                fail_persistence()
            try:
                asset = _persist_raw_asset(raw, mime_type, {
                    "id": item.get("id") or f"asset_image_{uuid4().hex}",
                    "kind": "image",
                    "label": "生成结果",
                    "prompt": payload.get("prompt", ""),
                    "source": "remote",
                }, user_id)
            except ApiError:
                fail_persistence()
            item["asset_id"] = asset["id"]
            item["download_url"] = asset.get("download_url")
            asset_ids.append(asset["id"])
        elif isinstance(src, str) and src.strip():
            downloaded = fetch_provider_image(src.strip())
            if downloaded is None:
                fail_persistence()
            raw, mime_type = downloaded
            try:
                asset = _persist_raw_asset(raw, mime_type, {
                    "id": item.get("id") or f"asset_image_{uuid4().hex}",
                    "kind": "image",
                    "label": "生成结果",
                    "prompt": payload.get("prompt", ""),
                    "source": "remote",
                }, user_id)
            except ApiError:
                fail_persistence()
            item["asset_id"] = asset["id"]
            item["url"] = asset.get("src") or asset.get("download_url")
            item["download_url"] = asset.get("download_url")
            asset_ids.append(asset["id"])
        else:
            fail_persistence()
    if not asset_ids:
        fail_persistence()
    if asset_ids:
        result.setdefault("asset_ids", asset_ids)
    return asset_ids


async def forward_image_generation(request: Request, payload: dict[str, Any]) -> dict[str, Any]:
    user = await require_user(request)
    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise ApiError(400, "invalid_prompt", "prompt 不能为空")
    count = payload.get("n", 1)
    if isinstance(count, bool) or not isinstance(count, (int, float)) or int(count) < 1 or int(count) > 4:
        raise ApiError(400, "invalid_count", "n 必须在 1 到 4 之间")
    if payload.get("stream"):
        raise ApiError(501, "image_stream_not_supported", "当前代理只支持非流式图片生成")
    _check_image_quota(user["id"], int(count), operation="image")
    outgoing = {
        "prompt": prompt.strip()[:4000],
        "model": str(payload.get("model") or "gpt-image-2"),
        "n": int(count),
        # b64_json is required so every generated image can be copied into the
        # configured object store; URL-only responses are handled as a trusted
        # provider fallback by _persist_generated_images.
        "response_format": "b64_json",
    }
    if payload.get("size"):
        outgoing["size"] = str(payload["size"])
    for key, allowed in (("quality", {"low", "medium", "high"}), ("background", {"opaque", "transparent"}), ("output_format", {"png", "jpeg", "webp"})):
        value = str(payload.get(key) or "").strip().lower()
        if value in allowed:
            outgoing[key] = value
    try:
        result = await asyncio.to_thread(image_upstream_json, "/v1/images/generations", outgoing)
    except RuntimeError as exc:
        code = str(exc)
        _record_usage_event(user["id"], operation="image", status="failed", error_code=code)
        if code == "image_provider_not_configured":
            raise ApiError(503, code, "未配置 image2api 图片服务") from exc
        raise ApiError(502, "image_provider_unavailable", "图片服务暂时不可用") from exc
    normalized = result if isinstance(result, dict) else {"data": result}
    try:
        asset_ids = _persist_generated_images(normalized, user["id"], payload) if database is not None else []
    except ApiError as exc:
        _record_usage_event(user["id"], operation="image", status="failed", error_code=exc.code)
        raise
    data_items = normalized.get("data") if isinstance(normalized, dict) else None
    output_count = len(asset_ids) if database is not None else (len(data_items) if isinstance(data_items, list) else 0)
    output_bytes = 0
    if database is not None:
        for asset_id in asset_ids:
            item = database.get_asset(asset_id, user_id=user["id"])
            output_bytes += non_negative_number(item.get("bytes", item.get("byte_size"))) if item else 0
    _record_usage_event(user["id"], operation="image", status="succeeded", outputs=output_count, bytes=output_bytes)
    _record_image_generation_history(payload, normalized, "image", user["id"] if database is not None else None)
    return normalized


async def generate_images(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    return await forward_image_generation(request, payload)


async def generate_images_alias(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    return await forward_image_generation(request, payload)


async def edit_images(request: Request):
    user = await require_user(request)
    body = await request.body()
    if not body:
        raise ApiError(400, "image_file_required", "图生图请求不能为空")
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        raise ApiError(400, "multipart_required", "图生图请求必须使用 multipart/form-data")
    form = None
    try:
        form = await request.form()
        edit_count = int(str(form.get("n") or "1"))
        edit_prompt = str(form.get("prompt") or "")
    except (TypeError, ValueError, AssertionError, RuntimeError):
        raise ApiError(400, "invalid_count", "n 必须在 1 到 4 之间") from None
    finally:
        if form is not None:
            try:
                await form.close()
            except Exception:
                pass
    if edit_count < 1 or edit_count > 4:
        raise ApiError(400, "invalid_count", "n 必须在 1 到 4 之间")
    _check_image_quota(user["id"], edit_count, operation="image_edit")
    try:
        result = await asyncio.to_thread(image_upstream_raw, "/v1/images/edits", body, content_type)
    except RuntimeError as exc:
        code = str(exc)
        _record_usage_event(user["id"], operation="image_edit", status="failed", error_code=code)
        if code == "image_provider_not_configured":
            raise ApiError(503, code, "未配置 image2api 图片服务") from exc
        raise ApiError(502, "image_provider_unavailable", "图片服务暂时不可用") from exc
    normalized = result if isinstance(result, dict) else {"data": result}
    try:
        asset_ids = _persist_generated_images(normalized, user["id"], {"prompt": edit_prompt}) if database is not None else []
    except ApiError as exc:
        _record_usage_event(user["id"], operation="image_edit", status="failed", error_code=exc.code)
        raise
    data_items = normalized.get("data") if isinstance(normalized, dict) else None
    output_count = len(asset_ids) if database is not None else (len(data_items) if isinstance(data_items, list) else 0)
    output_bytes = 0
    if database is not None:
        for asset_id in asset_ids:
            item = database.get_asset(asset_id, user_id=user["id"])
            output_bytes += non_negative_number(item.get("bytes", item.get("byte_size"))) if item else 0
    _record_usage_event(user["id"], operation="image_edit", status="succeeded", outputs=output_count, bytes=output_bytes)
    _record_image_generation_history({"prompt": edit_prompt, "n": edit_count}, normalized, "image_edit", user["id"] if database is not None else None)
    return normalized


async def standardize_image_prompt(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    await require_user(request)
    prompt = payload.get("input", payload.get("prompt", ""))
    if not isinstance(prompt, str) or not prompt.strip():
        raise ApiError(400, "invalid_prompt", "prompt 不能为空")
    outgoing = {
        "input": prompt.strip()[:4000],
        "category": str(payload.get("category") or "auto"),
        "mode": str(payload.get("mode") or "generate"),
    }
    if payload.get("size"):
        outgoing["size"] = str(payload["size"])
    try:
        result = await asyncio.to_thread(image_upstream_json, "/api/image-prompts/standardize", outgoing)
    except RuntimeError as exc:
        code = str(exc)
        if code == "image_provider_not_configured":
            raise ApiError(503, code, "未配置 image2api 图片服务") from exc
        raise ApiError(502, "image_provider_unavailable", "图片服务暂时不可用") from exc
    return result if isinstance(result, dict) else {"result": result}


async def list_image_models(request: Request):
    await require_user(request)
    if IMAGE2API_UPSTREAM_URL:
        try:
            result = await asyncio.to_thread(image_upstream_json, "/v1/models")
            if isinstance(result, dict):
                return result
        except RuntimeError:
            raise ApiError(502, "image_provider_unavailable", "图片服务暂时不可用") from None
    return {"object": "list", "data": [{"id": "gpt-image-2", "object": "model", "owned_by": "image2-studio"}]}


def three_d_job_response(job: dict[str, Any]) -> dict[str, Any]:
    # Jobs can contain source metadata supplied by the browser. Run it through
    # the same redaction path as works/history before returning it.
    clean = _redact_storage_metadata(_safe_json_value(job))
    return {"job": clean if isinstance(clean, dict) else {}}


def _sync_three_d_history_locked(job: dict[str, Any]) -> None:
    history_id = _bounded_text(job.get("history_id"), "", 160)
    if not history_id:
        return
    payload: dict[str, Any] = {
        "id": history_id,
        "type": "image_to_3d",
        "status": job.get("status", "queued"),
        "prompt": job.get("prompt", ""),
        "source_asset_id": job.get("source_asset_id", ""),
        "source_asset": job.get("source_asset"),
        "result": job.get("result"),
        "error": job.get("error"),
        "metadata": {"job_id": job.get("id"), "options": job.get("options", {})},
        "user_id": job.get("user_id", ANONYMOUS_USER_ID),
    }
    if database is not None:
        database.upsert_generation_history(payload, user_id=str(job.get("user_id") or ANONYMOUS_USER_ID))
        return
    _upsert_history_locked(payload, history_id=history_id)


async def run_three_d_job(job_id: str) -> None:
    for progress, delay in ((12, 0.35), (36, 0.45), (68, 0.55), (100, 0.65)):
        await asyncio.sleep(delay)
        with state_lock:
            job = state["three_d_jobs"].get(job_id)
            if not job or job["status"] in {"cancelled", "failed"}:
                return
            job["status"] = "running" if progress < 100 else "succeeded"
            job["progress"] = progress
            job["updated_at"] = iso_now()
            if progress == 100:
                job["result"] = {
                    "available": False,
                    "message": "当前为本地任务模拟，尚未生成可下载 GLB 文件。",
                    "source_asset_id": job.get("source_asset_id", ""),
                    "source_asset": job.get("source_asset"),
                }
            _sync_three_d_history_locked(job)
            persist_state()


async def run_three_d_job_db(job_id: str, user_id: str) -> None:
    """Durable local simulation that updates the SQL job row between steps."""
    for progress, delay in ((12, 0.35), (36, 0.45), (68, 0.55), (100, 0.65)):
        await asyncio.sleep(delay)
        job = database.get_three_d_job(job_id, user_id=user_id) if database is not None else None
        if not job or job.get("status") in {"cancelled", "failed"}:
            return
        status = "running" if progress < 100 else "succeeded"
        result = job.get("result")
        if progress == 100:
            result = {
                "available": False,
                "message": "当前为本地任务模拟，尚未生成可下载 GLB 文件。",
                "source_asset_id": job.get("source_asset_id") or "",
            }
        updated = database.upsert_three_d_job({"id": job_id, "status": status, "progress": progress, "result": result}, user_id=user_id)
        database.upsert_generation_history({
            "id": f"history_3d_{job_id}",
            "type": "image_to_3d",
            "operation": "image_to_3d",
            "status": status,
            "prompt": updated.get("prompt", ""),
            "source_asset_id": updated.get("source_asset_id"),
            "result": result,
            "metadata": {"job_id": job_id, "options": updated.get("options", {})},
        }, user_id=user_id)


async def run_three_d_provider_job_db(job_id: str, user_id: str, provider_job_id: str) -> None:
    """Poll a configured provider and mirror its state into our durable job row."""
    deadline = time.monotonic() + THREE_D_PROVIDER_MAX_POLL_SECONDS
    while time.monotonic() < deadline:
        try:
            provider_result = await asyncio.to_thread(
                three_d_provider_request,
                _three_d_provider_path(THREE_D_PROVIDER_STATUS_PATH, provider_job_id),
            )
            normalized = _normalize_three_d_provider_job(provider_result)
        except RuntimeError as exc:
            job = database.get_three_d_job(job_id, user_id=user_id) if database is not None else None
            if job and job.get("status") not in {"cancelled", "succeeded"}:
                updated = database.upsert_three_d_job(
                    {"id": job_id, "status": "failed", "progress": job.get("progress", 0), "error": str(exc)},
                    user_id=user_id,
                )
                database.upsert_generation_history({
                    "id": f"history_3d_{job_id}",
                    "type": "image_to_3d",
                    "operation": "image_to_3d",
                    "status": "failed",
                    "prompt": updated.get("prompt", ""),
                    "source_asset_id": updated.get("source_asset_id"),
                    "error": str(exc),
                    "metadata": {"job_id": job_id, "provider_job_id": provider_job_id, "options": updated.get("options", {})},
                }, user_id=user_id)
            return
        current = database.get_three_d_job(job_id, user_id=user_id) if database is not None else None
        if not current or current.get("status") in {"cancelled", "succeeded"}:
            return
        status = normalized.get("status") or "running"
        result = normalized.get("result")
        provider_error = normalized.get("error")
        if status == "succeeded" and isinstance(result, dict) and result.get("available"):
            try:
                result = await asyncio.to_thread(_persist_three_d_provider_model, result, user_id, job_id)
            except RuntimeError as exc:
                status = "failed"
                result = None
                provider_error = str(exc)
        updated = database.upsert_three_d_job(
            {
                "id": job_id,
                "status": status,
                "progress": normalized.get("progress", current.get("progress", 0)),
                "result": result,
                "error": provider_error,
            },
            user_id=user_id,
        )
        database.upsert_generation_history({
            "id": f"history_3d_{job_id}",
            "type": "image_to_3d",
            "operation": "image_to_3d",
            "status": status,
            "prompt": updated.get("prompt", ""),
            "source_asset_id": updated.get("source_asset_id"),
            "result": result,
            "error": provider_error,
            "metadata": {"job_id": job_id, "provider_job_id": provider_job_id, "options": updated.get("options", {})},
        }, user_id=user_id)
        if status in {"succeeded", "failed", "cancelled"}:
            return
        await asyncio.sleep(THREE_D_PROVIDER_POLL_SECONDS)
    job = database.get_three_d_job(job_id, user_id=user_id) if database is not None else None
    if job and job.get("status") not in {"cancelled", "succeeded", "failed"}:
        updated = database.upsert_three_d_job(
            {"id": job_id, "status": "failed", "progress": job.get("progress", 0), "error": "provider_timeout"},
            user_id=user_id,
        )
        database.upsert_generation_history({
            "id": f"history_3d_{job_id}",
            "type": "image_to_3d",
            "operation": "image_to_3d",
            "status": "failed",
            "prompt": updated.get("prompt", ""),
            "source_asset_id": updated.get("source_asset_id"),
            "error": "provider_timeout",
            "metadata": {"job_id": job_id, "options": updated.get("options", {})},
        }, user_id=user_id)


def _worker_text(job: JobSpec, key: str) -> str:
    value = str(job.payload.get(key) or "").strip()
    if not value or len(value) > 240:
        raise RuntimeError("invalid_job_payload")
    return value


def create_worker_registry() -> JobHandlerRegistry:
    """Create the transitional worker registry without importing HTTP routes."""

    registry = JobHandlerRegistry()

    async def run_simulation(job: JobSpec) -> None:
        await run_three_d_job_db(_worker_text(job, "job_id"), _worker_text(job, "user_id"))

    async def run_provider(job: JobSpec) -> None:
        await run_three_d_provider_job_db(
            _worker_text(job, "job_id"),
            _worker_text(job, "user_id"),
            _worker_text(job, "provider_job_id"),
        )

    async def run_legacy_simulation(job: JobSpec) -> None:
        await run_three_d_job(_worker_text(job, "job_id"))

    async def run_sub2api_import(job: JobSpec) -> None:
        account_ids = job.payload.get("account_ids")
        if not isinstance(account_ids, list) or len(account_ids) > 1_000:
            raise RuntimeError("invalid_job_payload")
        bounded_ids = [str(item).strip()[:240] for item in account_ids if str(item).strip()]
        if _database_sub2api_enabled():
            try:
                from .workers.sub2api import create_handler as create_sub2api_handler
            except ImportError:  # Supports direct compatibility execution.
                from workers.sub2api import create_handler as create_sub2api_handler
            context = _sub2api_context_for_legacy()
            await create_sub2api_handler(context)(
                JobSpec(
                    id=_worker_text(job, "job_id"),
                    kind="sub2api_import",
                    payload={
                        **dict(job.payload),
                        "id": _worker_text(job, "job_id"),
                        "job_id": _worker_text(job, "job_id"),
                        "server_id": _worker_text(job, "server_id"),
                        "account_ids": bounded_ids,
                        "user_id": str(job.payload.get("user_id") or "legacy_admin")[:160],
                    },
                )
            )
            return
        await run_import_job(
            _worker_text(job, "server_id"),
            _worker_text(job, "job_id"),
            bounded_ids,
        )

    registry.register("three_d_simulation", run_simulation)
    registry.register("three_d_provider", run_provider)
    registry.register("three_d_legacy_simulation", run_legacy_simulation)
    registry.register("sub2api_import", run_sub2api_import)
    return registry


async def three_d_capabilities(request: Request):
    await require_user(request)
    if THREE_D_PROVIDER_URL and THREE_D_ENABLED:
        try:
            return three_d_provider_capabilities()
        except RuntimeError:
            # A configured provider is still a usable integration point even
            # when its optional capabilities endpoint is unavailable. Keep
            # the contract deterministic and let job creation surface errors.
            return {
                "enabled": True,
                "operations": ["image_to_3d"],
                "providers": ["configured-provider"],
                "supportedFormats": SUPPORTED_FORMATS,
                "supported_formats": SUPPORTED_FORMATS,
                "warning": "provider_capabilities_unavailable",
            }
    return {
        "enabled": THREE_D_ENABLED,
        "operations": ["image_to_3d"],
        "providers": ["local-simulation"] if THREE_D_ENABLED else [],
        "supportedFormats": SUPPORTED_FORMATS,
        "supported_formats": SUPPORTED_FORMATS,
    }


async def create_three_d_job(request: Request, payload: dict[str, Any] = Body(default={})):  # noqa: B008
    if not THREE_D_ENABLED:
        raise ApiError(503, "three_d_not_configured", "3D 服务尚未启用")
    user = await require_user(request)
    operation = payload.get("operation")
    source_asset_id = payload.get("source_asset_id", payload.get("sourceAssetId"))
    provider = payload.get("provider", "auto")
    options = payload.get("options") if isinstance(payload.get("options"), dict) else {}
    quality = options.get("quality", options.get("precision", "standard"))
    formats = options.get("formats", ["glb"])
    if operation not in {None, "image_to_3d"}:
        raise ApiError(400, "invalid_operation", "不支持的 3D 操作")
    if not isinstance(source_asset_id, str) or not source_asset_id.strip():
        raise ApiError(400, "invalid_source_asset", "缺少 source_asset_id")
    if quality not in {"draft", "standard", "high"}:
        raise ApiError(400, "invalid_quality", "模型精度无效")
    if not isinstance(formats, list) or not formats or any(item not in SUPPORTED_FORMATS for item in formats):
        raise ApiError(400, "invalid_formats", "输出格式无效")
    idempotency_key = request.headers.get("idempotency-key", "").strip()
    user = await require_user(request)
    if database is not None:
        if idempotency_key:
            existing = database.get_three_d_job_by_idempotency(idempotency_key, user_id=user["id"])
            if existing:
                return three_d_job_response(existing)
        source_asset_id = source_asset_id.strip()
        source_asset = database.get_asset(source_asset_id, user_id=user["id"])
        supplied_source_asset = payload.get("source_asset", payload.get("sourceAsset"))
        if not source_asset and isinstance(supplied_source_asset, dict):
            source_asset = _persist_asset_for_user({**supplied_source_asset, "id": source_asset_id}, user["id"])
        if not source_asset:
            raise ApiError(404, "source_asset_not_found", "未找到属于当前用户的源图片资产")
        job_id = f"job_{uuid4().hex}"
        provider_job_id = None
        provider_state: dict[str, Any] = {}
        if THREE_D_PROVIDER_URL:
            source_image = await asyncio.to_thread(
                _three_d_provider_source_image,
                source_asset_id,
                user["id"],
                source_asset,
            )
            provider_payload = {
                "operation": "image_to_3d",
                "source_asset_id": source_asset_id,
                "source_asset": source_asset,
                "source_image": source_image,
                "prompt": str(payload.get("prompt") or "")[:4000],
                "options": {"quality": quality, "formats": formats},
            }
            try:
                provider_state = _normalize_three_d_provider_job(
                    await asyncio.to_thread(
                        three_d_provider_request,
                        THREE_D_PROVIDER_CREATE_PATH,
                        payload=provider_payload,
                    )
                )
            except RuntimeError as exc:
                code = str(exc)
                if code == "three_d_provider_not_configured":
                    raise ApiError(503, "three_d_provider_not_configured", "未配置 3D 服务商") from exc
                raise ApiError(502, "three_d_provider_unavailable", "3D 服务商暂时不可用") from exc
            provider_job_id = provider_state.get("provider_job_id")
            if not provider_job_id and provider_state.get("status") != "succeeded":
                raise ApiError(502, "three_d_provider_invalid_response", "3D 服务商未返回任务 ID")
            if provider_state.get("status") == "succeeded" and isinstance(provider_state.get("result"), dict) and provider_state["result"].get("available"):
                try:
                    provider_state["result"] = await asyncio.to_thread(
                        _persist_three_d_provider_model,
                        provider_state["result"],
                        user["id"],
                        job_id,
                    )
                except RuntimeError as exc:
                    provider_state.update({"status": "failed", "progress": 100, "result": None, "error": str(exc)})
        job_payload = {
            "id": job_id,
            "user_id": user["id"],
            "status": provider_state.get("status", "queued") if provider_state else "queued",
            "progress": provider_state.get("progress", 0) if provider_state else 0,
            "source_asset_id": source_asset_id,
            "prompt": str(payload.get("prompt") or "")[:4000],
            "provider": "configured-provider" if THREE_D_PROVIDER_URL else str(provider or "auto"),
            "options": {
                "quality": quality,
                "formats": formats,
                **({"_provider_job_id": provider_job_id} if provider_job_id else {}),
            },
            "idempotency_key": idempotency_key or None,
            "result": provider_state.get("result") if provider_state else None,
            "error": provider_state.get("error") if provider_state else None,
        }
        job = database.upsert_three_d_job(job_payload, user_id=user["id"])
        job["source_asset"] = source_asset
        initial_status = job.get("status", "queued")
        database.upsert_generation_history({
            "id": f"history_3d_{job_id}",
            "type": "image_to_3d",
            "operation": "image_to_3d",
            "status": initial_status,
            "prompt": job.get("prompt", ""),
            "source_asset_id": source_asset_id,
            "result": job.get("result"),
            "error": job.get("error"),
            "metadata": {"job_id": job_id, "options": job.get("options", {})},
        }, user_id=user["id"])
        if provider_job_id and initial_status not in {"succeeded", "failed", "cancelled"}:
            await submit_background_job(
                "three_d_provider",
                {"id": job_id, "job_id": job_id, "user_id": user["id"], "provider_job_id": provider_job_id},
                lambda: run_three_d_provider_job_db(job_id, user["id"], provider_job_id),
            )
        elif not provider_job_id:
            await submit_background_job(
                "three_d_simulation",
                {"id": job_id, "job_id": job_id, "user_id": user["id"]},
                lambda: run_three_d_job_db(job_id, user["id"]),
            )
        return three_d_job_response(job)
    with state_lock:
        if idempotency_key and idempotency_key in state["three_d_idempotency"]:
            existing = state["three_d_jobs"].get(state["three_d_idempotency"][idempotency_key])
            if existing and str(existing.get("user_id", ANONYMOUS_USER_ID)) == str(user.get("id", ANONYMOUS_USER_ID)):
                return three_d_job_response(existing)
        job_id = f"job_{uuid4().hex}"
        supplied_source_asset = payload.get("source_asset", payload.get("sourceAsset"))
        source_asset = _source_asset_for_user(source_asset_id.strip(), str(user.get("id", ANONYMOUS_USER_ID)), supplied_source_asset)
        if source_asset is None:
            source_asset = _safe_asset(_remember_asset_locked(
                {"id": source_asset_id.strip(), "kind": "image", "user_id": user.get("id", ANONYMOUS_USER_ID)},
                asset_id=source_asset_id.strip(),
                user_id=str(user.get("id", ANONYMOUS_USER_ID)),
            ))
        history_id = f"history_{uuid4().hex}"
        job = {
            "id": job_id,
            "status": "queued",
            "progress": 0,
            "created_at": iso_now(),
            "updated_at": iso_now(),
            "source_asset_id": source_asset_id.strip(),
            "source_asset": source_asset,
            "user_id": str(user.get("id", ANONYMOUS_USER_ID)),
            "history_id": history_id,
            "prompt": str(payload.get("prompt") or "")[:4000],
            "provider": str(provider or "auto"),
            "options": {"quality": quality, "formats": formats},
            "error": None,
        }
        state["three_d_jobs"][job_id] = job
        if idempotency_key:
            state["three_d_idempotency"][idempotency_key] = job_id
        _sync_three_d_history_locked(job)
        persist_state()
    await submit_background_job(
        "three_d_legacy_simulation",
        {"id": job_id, "job_id": job_id},
        lambda: run_three_d_job(job_id),
    )
    return three_d_job_response(job)


async def get_three_d_job(request: Request, job_id: str):
    user = await require_user(request)
    if database is not None:
        job = database.get_three_d_job(job_id, user_id=user["id"])
        if not job:
            raise ApiError(404, "three_d_job_not_found", "未找到 3D 任务")
        source = database.get_asset(job.get("source_asset_id") or "", user_id=user["id"]) if job.get("source_asset_id") else None
        if source:
            job["source_asset"] = source
        return three_d_job_response(job)
    with state_lock:
        job = state["three_d_jobs"].get(job_id)
        if not job or not _state_owner_matches(job, user):
            raise ApiError(404, "three_d_job_not_found", "未找到 3D 任务")
        return three_d_job_response(job)


async def cancel_three_d_job(request: Request, job_id: str):
    user = await require_user(request)
    if database is not None:
        job = database.get_three_d_job(job_id, user_id=user["id"])
        if not job:
            raise ApiError(404, "three_d_job_not_found", "未找到 3D 任务")
        if job.get("status") not in {"succeeded", "failed", "cancelled"}:
            provider_job_id = (job.get("options") or {}).get("_provider_job_id")
            if THREE_D_PROVIDER_URL and provider_job_id:
                try:
                    await asyncio.to_thread(
                        three_d_provider_request,
                        _three_d_provider_path(THREE_D_PROVIDER_CANCEL_PATH, str(provider_job_id)),
                        payload={"job_id": provider_job_id},
                    )
                except RuntimeError:
                    # Keep cancellation idempotent locally even when a provider
                    # has already dropped the remote task.
                    pass
            job = database.upsert_three_d_job({"id": job_id, "status": "cancelled", "progress": job.get("progress", 0), "error": "任务已取消"}, user_id=user["id"])
            database.upsert_generation_history({
                "id": f"history_3d_{job_id}",
                "type": "image_to_3d",
                "operation": "image_to_3d",
                "status": "cancelled",
                "prompt": job.get("prompt", ""),
                "source_asset_id": job.get("source_asset_id"),
                "result": job.get("result"),
                "error": "任务已取消",
                "metadata": {"job_id": job_id, "options": job.get("options", {})},
            }, user_id=user["id"])
        return three_d_job_response(job)
    with state_lock:
        job = state["three_d_jobs"].get(job_id)
        if not job or not _state_owner_matches(job, user):
            raise ApiError(404, "three_d_job_not_found", "未找到 3D 任务")
        if job["status"] not in {"succeeded", "failed", "cancelled"}:
            job["status"] = "cancelled"
            job["updated_at"] = iso_now()
            job["error"] = {"message": "任务已取消"}
            _sync_three_d_history_locked(job)
            persist_state()
        return three_d_job_response(job)


async def retry_three_d_job(request: Request, job_id: str):
    user = await require_user(request)
    if database is not None:
        job = database.get_three_d_job(job_id, user_id=user["id"])
        if not job:
            raise ApiError(404, "three_d_job_not_found", "未找到 3D 任务")
        if job.get("status") not in {"failed", "cancelled"}:
            return three_d_job_response(job)
        provider_job_id = (job.get("options") or {}).get("_provider_job_id")
        if THREE_D_PROVIDER_URL and provider_job_id:
            try:
                provider_response = await asyncio.to_thread(
                    three_d_provider_request,
                    _three_d_provider_path(THREE_D_PROVIDER_RETRY_PATH, str(provider_job_id)),
                    payload={"job_id": provider_job_id},
                )
                normalized = _normalize_three_d_provider_job(provider_response)
                provider_job_id = normalized.get("provider_job_id") or provider_job_id
                if normalized.get("status") == "succeeded" and isinstance(normalized.get("result"), dict) and normalized["result"].get("available"):
                    try:
                        normalized["result"] = await asyncio.to_thread(
                            _persist_three_d_provider_model,
                            normalized["result"],
                            user["id"],
                            job_id,
                        )
                    except RuntimeError as exc:
                        normalized.update({"status": "failed", "result": None, "error": str(exc)})
                job = database.upsert_three_d_job(
                    {
                        "id": job_id,
                        "status": normalized.get("status", "queued"),
                        "progress": normalized.get("progress", 0),
                        "result": normalized.get("result"),
                        "error": normalized.get("error"),
                        "options": {**(job.get("options") or {}), "_provider_job_id": provider_job_id},
                    },
                    user_id=user["id"],
                )
                database.upsert_generation_history({
                    "id": f"history_3d_{job_id}",
                    "type": "image_to_3d",
                    "operation": "image_to_3d",
                    "status": job.get("status", "queued"),
                    "prompt": job.get("prompt", ""),
                    "source_asset_id": job.get("source_asset_id"),
                    "result": job.get("result"),
                    "error": job.get("error"),
                    "metadata": {"job_id": job_id, "provider_job_id": provider_job_id, "options": job.get("options", {})},
                }, user_id=user["id"])
                if job.get("status") not in {"succeeded", "failed", "cancelled"}:
                    await submit_background_job(
                        "three_d_provider",
                        {"id": job_id, "job_id": job_id, "user_id": user["id"], "provider_job_id": provider_job_id, "_retry": True},
                        lambda: run_three_d_provider_job_db(job_id, user["id"], provider_job_id),
                    )
                return three_d_job_response(job)
            except RuntimeError as exc:
                raise ApiError(502, "three_d_provider_unavailable", "3D 服务商暂时不可用") from exc
        job = database.upsert_three_d_job({"id": job_id, "status": "queued", "progress": 0, "error": None}, user_id=user["id"])
        database.upsert_generation_history({
            "id": f"history_3d_{job_id}",
            "type": "image_to_3d",
            "operation": "image_to_3d",
            "status": "queued",
            "prompt": job.get("prompt", ""),
            "source_asset_id": job.get("source_asset_id"),
            "result": job.get("result"),
            "metadata": {"job_id": job_id, "options": job.get("options", {})},
        }, user_id=user["id"])
        await submit_background_job(
            "three_d_simulation",
            {"id": job_id, "job_id": job_id, "user_id": user["id"], "_retry": True},
            lambda: run_three_d_job_db(job_id, user["id"]),
        )
        return three_d_job_response(job)
    with state_lock:
        job = state["three_d_jobs"].get(job_id)
        if not job or not _state_owner_matches(job, user):
            raise ApiError(404, "three_d_job_not_found", "未找到 3D 任务")
        if job["status"] not in {"failed", "cancelled"}:
            return three_d_job_response(job)
        job.update({"status": "queued", "progress": 0, "error": None, "updated_at": iso_now()})
        _sync_three_d_history_locked(job)
        persist_state()
    await submit_background_job(
        "three_d_legacy_simulation",
        {"id": job_id, "job_id": job_id, "_retry": True},
        lambda: run_three_d_job(job_id),
    )
    return three_d_job_response(job)


async def download_asset(request: Request, asset_id: str, format: str = "glb"):
    if format not in SUPPORTED_FORMATS:
        raise ApiError(400, "invalid_format", "不支持的资产格式")
    user = await require_user(request)
    if database is None:
        with state_lock:
            asset = _find_asset_locked(_bounded_text(asset_id, maximum=160))
            if not asset or not _state_owner_matches(asset, user):
                raise ApiError(404, "asset_not_found", "未找到资产")
            asset = _safe_asset(asset)
    else:
        asset = database.get_asset(_bounded_text(asset_id, maximum=160), user_id=user["id"])
    if not asset:
        raise ApiError(404, "asset_not_found", "未找到资产")
    storage_key = database.get_asset_storage_key(_bounded_text(asset_id, maximum=160), user_id=user["id"]) if database is not None else optional_text(asset.get("storage_key"))
    if not storage_key:
        # Provider URLs are intentionally not proxied through this endpoint.
        raise ApiError(404, "asset_not_available", "当前资产没有可下载的对象内容")
    expected = _asset_extension(str(asset.get("mime_type") or "application/octet-stream"), str(asset.get("kind") or "image")).lstrip(".")
    asset_kind = str(asset.get("kind") or "image").lower()
    if format == "glb" and asset_kind in {"image", "reference"} and expected not in {"glb", "bin"}:
        # The historical endpoint defaulted to glb. Infer the stored image
        # extension instead of rejecting a valid image download.
        format = expected
    if format and expected not in {format, "bin"} and asset_kind not in {"model", "3d", "mesh"}:
        raise ApiError(409, "asset_format_mismatch", "资产格式与请求不匹配")
    try:
        content, stored_type = await asyncio.to_thread(object_storage.get, storage_key, max_bytes=MAX_ASSET_BYTES)
    except ObjectNotFound:
        raise ApiError(404, "asset_not_available", "对象存储中未找到资产") from None
    except Exception:
        raise ApiError(502, "asset_storage_unavailable", "资产存储暂时不可用") from None
    filename = re.sub(r"[^A-Za-z0-9._-]", "_", str(asset.get("title") or asset_id))[:80] or asset_id
    if "." not in filename:
        filename += f".{format}"
    return Response(content=content, media_type=stored_type or asset.get("mime_type") or "application/octet-stream", headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "private, max-age=3600"})


register_api_routes(app, sys.modules[__name__])
register_frontend(app, ROOT)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host=HOST, port=PORT, log_level=os.getenv("LOG_LEVEL", "info"))
