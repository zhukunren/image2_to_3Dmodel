"""Provider-facing 3D orchestration.

This module is intentionally independent from ``backend.legacy_app``.  Queue
workers use it to submit bounded provider requests, poll remote jobs and copy
completed model bytes into object storage.  The database remains the source of
truth for job state; the provider is never allowed to return an internal
storage key or a credential-bearing URL to callers.
"""

from __future__ import annotations

import asyncio
import base64
import json
import urllib.error
import urllib.parse
import urllib.request
import time
from pathlib import Path
from typing import Any, Mapping

from ..context import AppContext
from ..db.repositories.assets import AssetRepository
from ..db.repositories.history import HistoryRepository
from ..db.repositories.jobs import JobRepository
from ..object_storage import ObjectNotFound
from ..ops.security import SecurityPolicyError, validate_http_url


SUPPORTED_MODEL_FORMATS = ("glb", "obj", "fbx", "stl")
MAX_PROVIDER_JSON_BYTES = 4 * 1024 * 1024


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Do not follow provider redirects, which could bypass host policy."""

    def redirect_request(self, request, *_args, **_kwargs):  # type: ignore[no-untyped-def]
        return None


def _open_no_redirect(request: urllib.request.Request, *, timeout: float):
    opener = urllib.request.build_opener(_NoRedirect)
    return opener.open(request, timeout=timeout)


class ThreeDProviderService:
    """Provider HTTP client plus durable 3D job orchestration."""

    def __init__(self, context: AppContext):
        self.context = context
        self.settings = context.settings
        self.database = context.require_database()
        self.jobs = JobRepository(self.database)
        self.assets = AssetRepository(self.database)
        self.history = HistoryRepository(self.database)
        self.storage = context.require_object_storage()

    @property
    def configured(self) -> bool:
        return bool(str(self.settings.three_d_provider_url or "").strip())

    def _base_url(self) -> str:
        value = str(self.settings.three_d_provider_url or "").strip().rstrip("/")
        if not value:
            raise RuntimeError("three_d_provider_not_configured")
        try:
            return validate_http_url(
                value,
                allowed_hosts=self.settings.provider_allowed_hosts,
                allow_private=self.settings.allow_private_outbound,
                resolve_dns=not self.settings.allow_private_outbound,
            )
        except SecurityPolicyError as exc:
            raise RuntimeError("three_d_provider_url_invalid") from exc

    @staticmethod
    def provider_path(template: str, provider_job_id: str | None = None) -> str:
        value = str(template or "").strip() or "/v1/3d/jobs"
        if provider_job_id is not None:
            value = value.replace("{job_id}", urllib.parse.quote(str(provider_job_id), safe=""))
        # A path template is configuration, not a free-form URL.  Reject
        # query/fragment/credentials before appending it to the trusted base.
        parsed = urllib.parse.urlsplit(value)
        if parsed.scheme or parsed.netloc or parsed.query or parsed.fragment or parsed.username or parsed.password:
            raise RuntimeError("three_d_provider_path_invalid")
        return value if value.startswith("/") else f"/{value}"

    def _url(self, path: str) -> str:
        base = self._base_url()
        value = f"{base}{self.provider_path(path)}"
        try:
            # The final request must remain on the configured provider host.
            parsed_base = urllib.parse.urlsplit(base)
            final = validate_http_url(
                value,
                allowed_hosts={parsed_base.hostname or ""},
                require_allowlist=True,
                allow_private=self.settings.allow_private_outbound,
                resolve_dns=not self.settings.allow_private_outbound,
            )
        except SecurityPolicyError as exc:
            raise RuntimeError("three_d_provider_url_invalid") from exc
        return final

    def request(
        self,
        path: str,
        *,
        payload: Mapping[str, Any] | None = None,
        method: str | None = None,
        idempotency_key: str | None = None,
        audit_user_id: str | None = None,
        audit_job_id: str | None = None,
        audit_operation: str | None = None,
    ) -> Any:
        """Call the configured provider with bounded body/response limits."""

        started = time.perf_counter()
        operation = str(audit_operation or "request")[:160]

        def audit_result(status: str, *, error_code: str | None = None, status_code: int | None = None) -> None:
            self.context.audit_provider(
                "three_d",
                operation,
                status,
                error_code=error_code,
                status_code=status_code,
                user_id=audit_user_id,
                job_id=audit_job_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )

        try:
            url = self._url(path)
        except Exception as exc:
            audit_result("failed", error_code=_provider_error_code(exc))
            raise
        headers = {"Accept": "application/json"}
        token = str(self.settings.three_d_provider_token or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        normalized_idempotency = str(idempotency_key or "").strip()
        if normalized_idempotency:
            headers["Idempotency-Key"] = normalized_idempotency[:240]
        data = None
        if payload is not None:
            try:
                data = json.dumps(dict(payload), ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            except (TypeError, ValueError) as exc:
                raise RuntimeError("three_d_provider_payload_invalid") from exc
            if len(data) > int(self.settings.max_body_bytes):
                raise RuntimeError("three_d_provider_payload_too_large")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            url,
            data=data,
            headers=headers,
            method=method or ("POST" if payload is not None else "GET"),
        )
        try:
            with _open_no_redirect(request, timeout=self.settings.three_d_provider_timeout_seconds) as response:
                raw = response.read(MAX_PROVIDER_JSON_BYTES + 1)
                if len(raw) > MAX_PROVIDER_JSON_BYTES:
                    raise RuntimeError("three_d_provider_response_too_large")
                result = json.loads(raw.decode("utf-8") or "{}")
                audit_result("succeeded")
                return result
        except urllib.error.HTTPError as exc:
            # Keep provider response details bounded and out of logs.  The
            # worker records only a stable error code in the SQL row.
            try:
                detail_raw = exc.read(min(MAX_PROVIDER_JSON_BYTES, 64 * 1024))
                detail = json.loads(detail_raw.decode("utf-8") or "{}")
            except Exception:
                detail = {}
            error = RuntimeError(f"three_d_provider_http_{exc.code}")
            setattr(error, "detail", detail if isinstance(detail, dict) else {})
            audit_result("failed", error_code=f"three_d_provider_http_{exc.code}", status_code=exc.code)
            raise error from exc
        except RuntimeError as exc:
            audit_result("failed", error_code=_provider_error_code(exc))
            raise
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, UnicodeDecodeError, ValueError) as exc:
            audit_result("failed", error_code="three_d_provider_unavailable")
            raise RuntimeError("three_d_provider_unavailable") from exc

    @staticmethod
    def provider_body(value: Any) -> dict[str, Any]:
        if isinstance(value, dict):
            for key in ("job", "data", "result", "output"):
                nested = value.get(key)
                if isinstance(nested, dict) and any(k in nested for k in ("id", "job_id", "status", "state", "progress")):
                    return nested
            return value
        return {}

    @classmethod
    def normalize_job(cls, value: Any) -> dict[str, Any]:
        body = cls.provider_body(value)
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

    def source_image(self, asset_id: str, user_id: str, asset: Mapping[str, Any] | None = None) -> str:
        """Read an owned image and encode it for a provider request."""

        storage_key = self.assets.storage_key(asset_id, user_id=user_id)
        if not storage_key:
            raise RuntimeError("source_asset_content_missing")
        try:
            raw, stored_type = self.storage.get(
                storage_key,
                max_bytes=int(self.settings.three_d_provider_max_source_bytes),
            )
        except ObjectNotFound as exc:
            raise RuntimeError("source_asset_content_missing") from exc
        except ValueError as exc:
            raise RuntimeError("source_asset_too_large") from exc
        except Exception as exc:
            raise RuntimeError("asset_storage_unavailable") from exc
        metadata = dict(asset or {})
        mime_type = str(stored_type or metadata.get("mime_type") or "image/png").lower()
        if not mime_type.startswith("image/"):
            raise RuntimeError("invalid_source_asset")
        return f"data:{mime_type};base64,{base64.b64encode(raw).decode('ascii')}"

    def persist_model(self, result: Mapping[str, Any], user_id: str, job_id: str) -> dict[str, Any]:
        """Download and persist a provider model as a tenant-owned asset."""

        url = str(result.get("download_url") or result.get("downloadUrl") or result.get("url") or "").strip()
        if not url:
            raise RuntimeError("model_asset_persistence_failed")
        try:
            candidate = urllib.parse.urlsplit(url)
            trusted = urllib.parse.urlsplit(self._base_url())
            # The model URL is provider output, but it must not redirect to a
            # different host or carry credentials/query parameters.
            validated = validate_http_url(
                url,
                allowed_hosts={trusted.hostname or ""},
                require_allowlist=True,
                allow_private=self.settings.allow_private_outbound,
                resolve_dns=not self.settings.allow_private_outbound,
            )
            candidate = urllib.parse.urlsplit(validated)
        except (ValueError, SecurityPolicyError, RuntimeError) as exc:
            raise RuntimeError("model_asset_source_untrusted") from exc
        if (candidate.scheme, candidate.netloc.lower()) != (trusted.scheme, trusted.netloc.lower()):
            raise RuntimeError("model_asset_source_untrusted")
        headers = {"Accept": "model/gltf-binary,model/*,application/octet-stream"}
        token = str(self.settings.three_d_provider_token or "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(validated, headers=headers, method="GET")
        started = time.perf_counter()
        try:
            with _open_no_redirect(request, timeout=self.settings.three_d_provider_timeout_seconds) as response:
                raw = response.read(int(self.settings.max_asset_bytes) + 1)
                response_headers = getattr(response, "headers", {})
                get_content_type = getattr(response_headers, "get_content_type", None)
                if callable(get_content_type):
                    content_type = str(get_content_type() or "").lower()
                else:
                    raw_content_type = getattr(response_headers, "get", lambda *_args: "")("Content-Type", "")
                    content_type = str(raw_content_type or "").split(";", 1)[0].strip().lower()
        except urllib.error.HTTPError as exc:
            self.context.audit_provider(
                "three_d",
                "download_model",
                "failed",
                error_code=f"three_d_provider_http_{exc.code}",
                status_code=exc.code,
                user_id=user_id,
                job_id=job_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise RuntimeError("model_asset_persistence_failed") from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            self.context.audit_provider(
                "three_d",
                "download_model",
                "failed",
                error_code=_provider_error_code(exc),
                user_id=user_id,
                job_id=job_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise RuntimeError("model_asset_persistence_failed") from exc
        if len(raw) > int(self.settings.max_asset_bytes) or not raw:
            self.context.audit_provider(
                "three_d",
                "download_model",
                "failed",
                error_code="three_d_provider_response_too_large",
                user_id=user_id,
                job_id=job_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise RuntimeError("model_asset_persistence_failed")
        extension = Path(candidate.path).suffix.lower()
        if raw[:4] == b"glTF":
            mime_type = "model/gltf-binary"
        elif extension in {".obj", ".fbx", ".stl"} and content_type in {"", "application/octet-stream", "text/plain", "model/obj", "model/stl"}:
            mime_type = {".obj": "text/plain", ".fbx": "application/octet-stream", ".stl": "model/stl"}[extension]
        else:
            self.context.audit_provider(
                "three_d",
                "download_model",
                "failed",
                error_code="model_asset_invalid_format",
                user_id=user_id,
                job_id=job_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise RuntimeError("model_asset_invalid_format")
        try:
            asset = self.context.service("asset").put_bytes(
                raw,
                user_id=user_id,
                asset_id=f"asset_model_{job_id}",
                kind="model",
                mime_type=mime_type,
                metadata={"provider_url": candidate.path},
            )
        except RuntimeError:
            raise
        except Exception as exc:
            self.context.audit_provider(
                "three_d",
                "download_model",
                "failed",
                error_code="model_asset_persistence_failed",
                user_id=user_id,
                job_id=job_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise RuntimeError("model_asset_persistence_failed") from exc
        self.context.audit_provider(
            "three_d",
            "download_model",
            "succeeded",
            user_id=user_id,
            job_id=job_id,
            duration_ms=(time.perf_counter() - started) * 1000,
            bytes=len(raw),
        )
        return {
            **dict(result),
            "available": True,
            "asset_id": asset["id"],
            "download_url": f"/api/assets/{asset['id']}/download",
            "mime_type": mime_type,
            "bytes": len(raw),
        }

    def _record_history(self, job: Mapping[str, Any], *, user_id: str, provider_job_id: str | None = None) -> None:
        status = str(job.get("status") or "queued")
        self.history.upsert(
            {
                "id": f"history_3d_{job.get('id')}",
                "type": "image_to_3d",
                "operation": "image_to_3d",
                "status": status,
                "prompt": job.get("prompt", ""),
                "source_asset_id": job.get("source_asset_id"),
                "result": job.get("result"),
                "error": job.get("error"),
                "metadata": {
                    "job_id": job.get("id"),
                    "provider_job_id": provider_job_id,
                    "options": job.get("options", {}),
                },
            },
            user_id=user_id,
        )

    async def poll_job(self, job_id: str, user_id: str, provider_job_id: str) -> dict[str, Any] | None:
        """Poll a provider job and mirror transitions into SQL.

        Transient provider errors are raised to the queue adapter so its
        bounded retry/backoff policy can decide when the task is terminal.
        """

        deadline = asyncio.get_running_loop().time() + float(self.settings.three_d_provider_max_poll_seconds)
        while asyncio.get_running_loop().time() < deadline:
            normalized = self.normalize_job(
                await asyncio.to_thread(
                    self.request,
                    self.provider_path(self.settings.three_d_provider_status_path, provider_job_id),
                    audit_user_id=user_id,
                    audit_job_id=job_id,
                    audit_operation="poll",
                )
            )
            current = self.jobs.get(job_id, user_id=user_id)
            if not current:
                raise RuntimeError("job_not_found")
            if current.get("status") in {"cancelled", "succeeded"}:
                return current
            status = normalized.get("status") or "running"
            result = normalized.get("result")
            provider_error = normalized.get("error")
            if status == "succeeded" and isinstance(result, dict) and result.get("available"):
                result = await asyncio.to_thread(self.persist_model, result, user_id, job_id)
            updated = self.jobs.upsert_if_active(
                {
                    "id": job_id,
                    "provider_job_id": provider_job_id,
                    "status": status,
                    "progress": normalized.get("progress", current.get("progress", 0)),
                    "result": result,
                    "error": provider_error,
                },
                user_id=user_id,
            )
            if updated is None:
                raise RuntimeError("job_not_found")
            self._record_history(updated, user_id=user_id, provider_job_id=provider_job_id)
            if status in {"succeeded", "failed", "cancelled"}:
                self.context.audit_provider(
                    "three_d",
                    "job",
                    status,
                    error_code=_provider_error_code(provider_error) if provider_error else None,
                    user_id=user_id,
                    job_id=job_id,
                    provider_status=status,
                )
                return updated
            # A concurrent cancel can win the row lock while the provider
            # response is being normalized. Never continue polling after SQL
            # has reached a terminal state.
            if updated.get("status") in {"succeeded", "failed", "cancelled"}:
                final_status = str(updated.get("status"))
                self.context.audit_provider(
                    "three_d",
                    "job",
                    final_status,
                    user_id=user_id,
                    job_id=job_id,
                    provider_status=final_status,
                )
                return updated
            await asyncio.sleep(float(self.settings.three_d_provider_poll_seconds))
        self.context.audit_provider(
            "three_d",
            "job",
            "failed",
            error_code="provider_timeout",
            user_id=user_id,
            job_id=job_id,
        )
        raise RuntimeError("provider_timeout")

    async def cancel_remote_job(self, job_id: str, user_id: str, provider_job_id: str) -> bool:
        """Ask the provider to stop work after the SQL cancellation commit.

        Cancellation is best effort: the database row remains the authority
        even when a provider has no cancel endpoint or is temporarily down.
        The worker also checks that row before persisting any late result.
        """

        if not self.configured or not str(provider_job_id or "").strip():
            return False
        current = self.jobs.get(job_id, user_id=user_id)
        if current is None or current.get("status") != "cancelled":
            return False
        try:
            await asyncio.to_thread(
                self.request,
                self.provider_path(self.settings.three_d_provider_cancel_path, provider_job_id),
                method="POST",
                idempotency_key=f"cancel:{job_id}",
                audit_user_id=user_id,
                audit_job_id=job_id,
                audit_operation="cancel",
            )
        except Exception:
            # Do not turn a successful local cancellation into a 5xx merely
            # because the remote provider cannot acknowledge it.
            return False
        return True

    async def submit_job(self, job: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        """Submit one SQL-owned job and persist its remote id before polling."""

        job_id = str(job.get("id") or job.get("job_id") or "").strip()
        source_asset_id = str(job.get("source_asset_id") or "").strip()
        if not job_id or not source_asset_id:
            raise RuntimeError("source_asset_required")
        asset = self.assets.get(source_asset_id, user_id=user_id)
        if asset is None:
            raise RuntimeError("source_asset_not_found")
        source = self.source_image(source_asset_id, user_id, asset)
        outgoing: dict[str, Any] = {
            "prompt": str(job.get("prompt") or "")[:4000],
            "source_image": source,
            "source_asset_id": source_asset_id,
            "options": job.get("options") if isinstance(job.get("options"), Mapping) else {},
        }
        idempotency_key = str(job.get("idempotency_key") or job.get("idempotencyKey") or "").strip()
        if idempotency_key:
            # Providers that understand the field can deduplicate a worker
            # retry after a network timeout; it contains no credential data.
            outgoing["idempotency_key"] = idempotency_key[:240]
        request_kwargs: dict[str, Any] = {"payload": outgoing, "method": "POST"}
        if idempotency_key:
            request_kwargs["idempotency_key"] = idempotency_key
        created = await asyncio.to_thread(
            self.request,
            self.provider_path(self.settings.three_d_provider_create_path),
            **request_kwargs,
            audit_user_id=user_id,
            audit_job_id=job_id,
            audit_operation="submit",
        )
        normalized = self.normalize_job(created)
        provider_job_id = str(normalized.get("provider_job_id") or "").strip()
        status = str(normalized.get("status") or "queued")
        result = normalized.get("result")
        if status == "succeeded" and isinstance(result, dict) and result.get("available"):
            result = await asyncio.to_thread(self.persist_model, result, user_id, job_id)
        if not provider_job_id and status not in {"succeeded", "failed", "cancelled"}:
            raise RuntimeError("three_d_provider_job_id_missing")
        updated = self.jobs.upsert(
            {
                "id": job_id,
                "provider": "image2api",
                "provider_job_id": provider_job_id,
                "status": status,
                "progress": normalized.get("progress", 0),
                "result": result,
                "error": normalized.get("error"),
            },
            user_id=user_id,
        )
        self._record_history(updated, user_id=user_id, provider_job_id=provider_job_id)
        if status in {"succeeded", "failed", "cancelled"}:
            self.context.audit_provider(
                "three_d",
                "job",
                status,
                error_code=_provider_error_code(normalized.get("error")) if normalized.get("error") else None,
                user_id=user_id,
                job_id=job_id,
                provider_status=status,
            )
        return updated

    async def handle(self, job: Any) -> dict[str, Any] | None:
        payload = dict(getattr(job, "payload", job) or {})
        job_id = str(payload.get("job_id") or payload.get("id") or "").strip()
        user_id = str(payload.get("user_id") or payload.get("owner_id") or "").strip()
        provider_job_id = str(payload.get("provider_job_id") or "").strip()
        if not job_id or not user_id:
            raise RuntimeError("invalid_job_payload")
        current = self.jobs.get(job_id, user_id=user_id)
        if not current:
            raise RuntimeError("job_not_found")
        if current.get("status") in {"succeeded", "failed", "cancelled"}:
            return None
        provider_job_id = provider_job_id or str(current.get("provider_job_id") or "").strip()
        if not provider_job_id:
            current = await self.submit_job(current, user_id)
            provider_job_id = str(current.get("provider_job_id") or "").strip()
        if not provider_job_id:
            if current.get("status") in {"succeeded", "failed", "cancelled"}:
                return None
            raise RuntimeError("three_d_provider_job_id_missing")
        # ``poll_job`` writes each transition and the provider model result to
        # SQL. Returning no queue result keeps the generic worker state mirror
        # from replacing that domain result with the full job envelope.
        await self.poll_job(job_id, user_id, provider_job_id)
        return None


__all__ = ["SUPPORTED_MODEL_FORMATS", "ThreeDProviderService"]


def _provider_error_code(error: Any) -> str:
    """Return a stable provider error code without exposing response text."""

    code = getattr(error, "code", None)
    if isinstance(code, str) and code and all(char.isalnum() or char in "._-" for char in code):
        return code[:120]
    lowered = str(error or "").lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "three_d_provider_timed_out"
    if "http_" in lowered:
        suffix = lowered.split("http_", 1)[1].split()[0]
        if suffix.isdigit():
            return f"three_d_provider_http_{suffix}"[:120]
    if "url" in lowered or "outbound" in lowered or "untrusted" in lowered:
        return "three_d_provider_url_rejected"
    if "payload" in lowered:
        return "three_d_provider_payload_invalid"
    return "three_d_provider_failed"
