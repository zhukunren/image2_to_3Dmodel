"""Sub2API provider boundary with outbound host validation."""

from __future__ import annotations

import json
import asyncio
import inspect
import urllib.error
import urllib.parse
import urllib.request
import time
from typing import Any, Mapping
from uuid import uuid4

from ..context import AppContext
from ..db.repositories.sub2api import Sub2APIRepository
from ..ops.security import SecurityPolicyError, validate_http_url


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


class Sub2APIService:
    def __init__(self, context: AppContext):
        self.context = context
        self.servers = Sub2APIRepository(context.require_database())
        self._token_cache: dict[str, tuple[str, float]] = {}

    def validate_url(self, value: str, *, resolve_dns: bool = True) -> str:
        try:
            return validate_http_url(
                value,
                allowed_hosts=self.context.settings.sub2api_allowed_hosts,
                require_allowlist=self.context.settings.environment == "production",
                allow_private=self.context.settings.allow_private_outbound,
                # Resolve hostnames immediately before a provider request in
                # production.  This rejects DNS answers that point at loopback
                # or other private ranges even when the configured hostname is
                # allowlisted, closing the common DNS-rebinding SSRF bypass.
                resolve_dns=resolve_dns and not self.context.settings.allow_private_outbound,
            )
        except SecurityPolicyError as exc:
            raise ValueError(str(exc)) from exc

    def request_json(
        self,
        server: Mapping[str, Any],
        path: str,
        *,
        method: str = "GET",
        payload: Mapping[str, Any] | None = None,
    ) -> Any:
        started = time.perf_counter()
        cache_server_id = str(server.get("id", server.get("server_id", "")) or "").strip()[:160]
        server_id = cache_server_id or None
        user_id = str(server.get("_audit_user_id", "") or "").strip()[:160] or None
        operation = f"{method.upper()} /" + str(path or "").lstrip("/")

        def audit_result(status: str, *, error_code: str | None = None, status_code: int | None = None) -> None:
            self.context.audit_provider(
                "sub2api",
                operation,
                status,
                error_code=error_code,
                status_code=status_code,
                user_id=user_id,
                server_id=server_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )

        # Re-resolve immediately before opening the provider connection. URL
        # persistence itself still validates syntax and literal IPs without
        # making a network-dependent DNS lookup.
        try:
            base_url = self.validate_url(
                str(server.get("base_url", server.get("url", ""))),
                resolve_dns=True,
            )
        except Exception as exc:
            audit_result("failed", error_code=_safe_remote_error(exc))
            raise
        suffix = "/" + str(path or "").lstrip("/")
        url = base_url + suffix
        body = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        api_key = str(server.get("api_key", server.get("apiKey", "")) or "").strip()
        if api_key:
            # Sub2API deployments historically accept X-API-Key.  Keep the
            # bearer form as a compatibility header for installations that
            # expose an OAuth-style gateway, without ever logging the value.
            headers["X-API-Key"] = api_key
            headers["Authorization"] = f"Bearer {api_key}"
        else:
            email = str(server.get("email", "") or "").strip()
            password = str(server.get("password", "") or "")
            server_cache_id = str(server.get("id", server.get("server_id", "")) or "")
            if email and password:
                cached = self._token_cache.get(server_cache_id)
                if cached is None or cached[1] <= time.monotonic():
                    login_url = base_url + "/api/v1/auth/login"
                    login_body = json.dumps({"email": email, "password": password}, ensure_ascii=False).encode("utf-8")
                    login_request = urllib.request.Request(
                        login_url,
                        data=login_body,
                        headers={"Accept": "application/json", "Content-Type": "application/json"},
                        method="POST",
                    )
                    try:
                        with _NO_REDIRECT_OPENER.open(login_request, timeout=self.context.settings.remote_timeout_seconds) as response:
                            login_raw = response.read(self.context.settings.max_body_bytes + 1)
                        if len(login_raw) > self.context.settings.max_body_bytes:
                            raise RuntimeError("remote_response_too_large")
                        login_payload = json.loads(login_raw.decode("utf-8") or "{}") if login_raw else {}
                    except RuntimeError as exc:
                        self.context.audit_provider(
                            "sub2api",
                            "POST /api/v1/auth/login",
                            "failed",
                            error_code=_safe_remote_error(exc),
                            user_id=user_id,
                            server_id=server_id,
                            duration_ms=(time.perf_counter() - started) * 1000,
                        )
                        raise
                    except (urllib.error.URLError, TimeoutError, OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                        self.context.audit_provider(
                            "sub2api",
                            "POST /api/v1/auth/login",
                            "failed",
                            error_code="remote_authorization_failed",
                            status_code=getattr(exc, "code", None),
                            user_id=user_id,
                            server_id=server_id,
                            duration_ms=(time.perf_counter() - started) * 1000,
                        )
                        raise RuntimeError("remote_authorization_failed") from exc
                    login_data = login_payload.get("data") if isinstance(login_payload, dict) and "data" in login_payload and "code" in login_payload else login_payload
                    token = login_data.get("access_token") if isinstance(login_data, dict) else None
                    if not token:
                        self.context.audit_provider(
                            "sub2api",
                            "POST /api/v1/auth/login",
                            "failed",
                            error_code="remote_authorization_failed",
                            user_id=user_id,
                            server_id=server_id,
                            duration_ms=(time.perf_counter() - started) * 1000,
                        )
                        raise RuntimeError("remote_authorization_failed")
                    try:
                        expires_in = max(60, int(login_data.get("expires_in", 3600))) if isinstance(login_data, dict) else 3600
                    except (TypeError, ValueError):
                        expires_in = 3600
                    cached = (str(token), time.monotonic() + expires_in - 300)
                    self._token_cache[server_cache_id] = cached
                    self.context.audit_provider(
                        "sub2api",
                        "POST /api/v1/auth/login",
                        "succeeded",
                        user_id=user_id,
                        server_id=server_id,
                        duration_ms=(time.perf_counter() - started) * 1000,
                    )
                headers["Authorization"] = f"Bearer {cached[0]}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=headers, method=method.upper())
        try:
            with _NO_REDIRECT_OPENER.open(request, timeout=self.context.settings.remote_timeout_seconds) as response:
                raw = response.read(self.context.settings.max_body_bytes + 1)
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            status_code = getattr(exc, "code", None)
            audit_result("failed", error_code=_safe_remote_error(exc), status_code=status_code)
            raise RuntimeError("remote_request_failed") from exc
        if len(raw) > self.context.settings.max_body_bytes:
            audit_result("failed", error_code="remote_response_too_large")
            raise RuntimeError("remote_response_too_large")
        try:
            result = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            audit_result("failed", error_code="remote_response_invalid")
            raise RuntimeError("remote_response_invalid") from exc
        audit_result("succeeded")
        return result

    def list_servers(self, user_id: str, *, limit: int = 100, offset: int = 0) -> list[dict[str, Any]]:
        return self.servers.list_servers(user_id, limit=limit, offset=offset)

    def get_server(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        return self.servers.get_server(server_id, user_id)

    def create_server(self, payload: Mapping[str, Any], user_id: str) -> dict[str, Any]:
        body = dict(payload)
        body["base_url"] = self.validate_url(
            str(body.get("base_url", body.get("url", ""))),
            resolve_dns=False,
        )
        if "api_key" not in body and "apiKey" in body:
            body["api_key"] = body.get("apiKey")
        return self.servers.upsert_server(body, user_id)

    def update_server(self, server_id: str, payload: Mapping[str, Any], user_id: str) -> dict[str, Any] | None:
        current = self.get_server(server_id, user_id)
        if current is None:
            return None
        if self.servers.active_import(server_id, user_id):
            raise RuntimeError("import_in_progress")
        body = dict(payload)
        body["id"] = server_id
        if "api_key" not in body and "apiKey" in body:
            body["api_key"] = body.get("apiKey")
        if "base_url" in body or "url" in body:
            body["base_url"] = self.validate_url(
                str(body.get("base_url", body.get("url", ""))),
                resolve_dns=False,
            )
        return self.servers.upsert_server(body, user_id)

    def delete_server(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        if self.servers.active_import(server_id, user_id):
            raise RuntimeError("import_in_progress")
        return self.servers.delete_server(server_id, user_id)

    def _remote_server(self, server_id: str, user_id: str) -> dict[str, Any]:
        server = self.get_server(server_id, user_id)
        if server is None:
            raise LookupError("server_not_found")
        # Secrets are read for the outbound request only and are never returned
        # through the HTTP adapter or copied into durable metadata.
        api_key = self.servers.secret(server_id, user_id, kind="api_key")
        password = self.servers.secret(server_id, user_id, kind="password")
        return {**server, "api_key": api_key or "", "password": password or "", "_audit_user_id": user_id}

    def list_groups(self, server_or_id: str | Mapping[str, Any], user_id: str | None = None) -> Any:
        # The mapping form is retained for provider-only unit callers; the
        # identifier form is the tenant-scoped production path.
        server = server_or_id if isinstance(server_or_id, Mapping) else self._remote_server(server_or_id, user_id or "")
        if self.context.settings.sub2api_mock:
            return [{
                "id": str(server.get("group_id") or "default"),
                "name": "默认分组",
                "description": "本地 Sub2API 演示分组",
                "platform": "openai",
                "status": "active",
                "account_count": 3,
                "active_account_count": 3,
            }]
        return self.request_json(server, "/api/v1/admin/groups")

    def list_accounts(self, server_or_id: str | Mapping[str, Any], user_id: str | None = None) -> Any:
        server = server_or_id if isinstance(server_or_id, Mapping) else self._remote_server(server_or_id, user_id or "")
        if self.context.settings.sub2api_mock:
            group = str(server.get("group_id") or "default")
            return [{
                "id": f"{server.get('id', 'server')}-remote-{index:02d}",
                "name": f"演示账号 {index:02d}",
                "email": f"remote-{index:02d}@example.test",
                "plan_type": "Plus" if index == 1 else "Pro" if index == 2 else "Free",
                "status": "active" if index < 3 else "attention",
                "expires_at": None,
                "has_refresh_token": index < 3,
                "group_id": group,
            } for index in range(1, 4)]
        return self.request_json(server, "/api/v1/admin/accounts")

    def start_import(
        self,
        server_id: str,
        account_ids: list[str],
        user_id: str,
        *,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        server = self.get_server(server_id, user_id)
        if server is None:
            raise LookupError("server_not_found")
        normalized_ids = list(dict.fromkeys(str(item).strip()[:160] for item in account_ids if str(item).strip()))
        if not normalized_ids or len(normalized_ids) > 1_000:
            raise ValueError("account_ids_invalid")
        key = str(idempotency_key or "").strip()[:240] or None
        if key:
            existing = self.servers.get_import_by_idempotency(key, user_id)
            if existing:
                return existing
        active = self.servers.active_import(server_id, user_id)
        if active:
            raise RuntimeError("import_in_progress")
        job = self.servers.upsert_import(
            {
                "id": f"sub2api_import_{uuid4().hex}",
                "server_id": server_id,
                "account_ids": normalized_ids,
                "status": "pending",
                "idempotency_key": key,
            },
            user_id,
        )
        self.enqueue_import(job)
        return job

    def enqueue_import(self, job: Mapping[str, Any]) -> Any:
        callback = self.context.extensions.get("sub2api_import_worker")
        if callback is not None:
            result = callback(dict(job))
            return result
        executor = self.context.task_executor
        submit = getattr(executor, "submit", None)
        if submit is None:
            return None
        from ..workers.contracts import JobSpec

        result = submit(
            JobSpec(
                id=str(job.get("job_id") or job.get("id")),
                kind="sub2api_import",
                payload={**dict(job), "user_id": str(job.get("user_id") or "")[:160]},
                max_attempts=self.context.settings.job_max_attempts,
                timeout_seconds=self.context.settings.job_timeout_seconds,
                backoff_seconds=self.context.settings.job_backoff_seconds,
                idempotency_key=str(job.get("idempotency_key") or "")[:240] or None,
            )
        )
        if inspect.isawaitable(result):
            try:
                return asyncio.get_running_loop().create_task(result)
            except RuntimeError:
                return result
        return result

    def get_import(self, job_id: str, user_id: str) -> dict[str, Any] | None:
        return self.servers.get_import(job_id, user_id)

    def latest_import(self, server_id: str, user_id: str) -> dict[str, Any] | None:
        return self.servers.latest_import(server_id, user_id)

    def import_accounts(self, server: Mapping[str, Any], account_ids: list[str]) -> Any:
        if self.context.settings.sub2api_mock:
            wanted = set(account_ids)
            values = []
            for index in range(1, 4):
                account_id = f"{server.get('id', 'server')}-remote-{index:02d}"
                if account_id in wanted:
                    values.append({
                        "id": account_id,
                        "access_token": f"sub2api_import_{account_id}",
                        "email": f"remote-{index:02d}@example.test",
                        "type": "Plus" if index == 1 else "Pro" if index == 2 else "Free",
                    })
            return values
        return self.request_json(server, "/v1/accounts/import", method="POST", payload={"account_ids": account_ids})

    async def execute_import_job(self, job: Mapping[str, Any]) -> dict[str, Any]:
        """Run one durable import job and persist every state transition.

        The queue owns retries and timeouts; this method owns provider polling
        and account writes.  It deliberately stores only aggregate counters and
        redacted error categories in the job row.
        """

        job_id = str(job.get("job_id") or job.get("id") or "").strip()
        user_id = str(job.get("user_id") or job.get("owner_id") or "").strip()
        server_id = str(job.get("server_id") or "").strip()
        account_ids = [str(item).strip() for item in (job.get("account_ids") or []) if str(item).strip()]
        if not job_id or not user_id or not server_id or not account_ids:
            raise RuntimeError("invalid_job_payload")
        current = self.get_import(job_id, user_id)
        if current is None:
            raise RuntimeError("import_job_not_found")
        counters: dict[str, Any] = {
            "total": len(account_ids),
            "completed": 0,
            "processed": 0,
            "added": 0,
            "skipped": 0,
            "refreshed": 0,
            "failed": 0,
            "errors": [],
        }
        account_service = self.context.service("account")
        self.servers.upsert_import({"id": job_id, "server_id": server_id, "status": "running", "result": counters}, user_id)
        try:
            server = self._remote_server(server_id, user_id)
            raw = await asyncio.to_thread(self.import_accounts, server, account_ids)
            payload = raw.get("data") if isinstance(raw, dict) and "data" in raw and "code" in raw else raw
            imported = _import_items(payload)
            by_id = {str(item.get("id", item.get("account_id", item.get("accountId", "")))).strip(): item for item in imported}
            for account_id in account_ids:
                source = by_id.get(account_id)
                if source is None and len(imported) == 1 and len(account_ids) == 1:
                    source = imported[0]
                counters["completed"] += 1
                counters["processed"] = counters["completed"]
                if source is None:
                    counters["failed"] += 1
                    counters["errors"].append({"name": account_id[:80], "error": "remote_account_not_found"})
                    continue
                credentials = source.get("credentials") if isinstance(source.get("credentials"), Mapping) else {}
                token = _import_token(source, credentials)
                if not token:
                    counters["failed"] += 1
                    counters["errors"].append({"name": str(source.get("email", account_id))[:80], "error": "remote_account_missing_credentials"})
                    continue
                account_payload = {
                    "access_token": token,
                    "email": source.get("email", credentials.get("email")),
                    "type": source.get("type", source.get("plan_type", credentials.get("plan_type", "Free"))),
                    "status": "正常",
                    "quota": 0,
                }
                existing = account_service.find_by_secret(token, user_id=user_id)
                if existing:
                    account_service.upsert({"id": existing["id"], "lastUsedAt": _iso_now()}, user_id=user_id)
                    counters["refreshed"] += 1
                else:
                    account_service.upsert(account_payload, user_id=user_id)
                    counters["added"] += 1
            status = "failed" if counters["failed"] and not (counters["added"] or counters["refreshed"]) else "completed"
            stored = self.servers.upsert_import({"id": job_id, "server_id": server_id, "status": status, "result": counters}, user_id)
            self.context.audit_provider(
                "sub2api",
                "accounts.import_job",
                "succeeded" if status == "completed" else "failed",
                error_code="remote_account_import_failed" if status == "failed" else None,
                user_id=user_id,
                job_id=job_id,
                server_id=server_id,
                processed=counters["processed"],
                added=counters["added"],
                refreshed=counters["refreshed"],
                failed=counters["failed"],
            )
            return stored
        except Exception as exc:
            counters["failed"] = max(int(counters["failed"]), len(account_ids) - int(counters["completed"]))
            error_code = _safe_remote_error(exc)
            counters["errors"] = [{"name": "remote accounts", "error": error_code}]
            self.servers.upsert_import({"id": job_id, "server_id": server_id, "status": "failed", "result": counters, "error": error_code}, user_id)
            self.context.audit_provider(
                "sub2api",
                "accounts.import_job",
                "failed",
                error_code=error_code,
                user_id=user_id,
                job_id=job_id,
                server_id=server_id,
                processed=counters["processed"],
                failed=counters["failed"],
            )
            raise

    def import_accounts_for_user(self, server_id: str, user_id: str, account_ids: list[str]) -> Any:
        """Import accounts through a tenant-scoped, decrypted server lookup."""

        server = self._remote_server(server_id, user_id)
        return self.import_accounts(server, account_ids)


def _iso_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _safe_remote_error(error: Exception) -> str:
    text = str(error).lower()
    if "401" in text or "403" in text or "authorization" in text or "login" in text:
        return "remote_authorization_failed"
    if "timeout" in text or "timed out" in text:
        return "remote_request_timed_out"
    if "not found" in text or "404" in text:
        return "remote_account_not_found"
    if "credential" in text or "token" in text:
        return "remote_account_missing_credentials"
    return "remote_account_import_failed"


def _import_items(value: Any) -> list[dict[str, Any]]:
    """Normalize provider account-list wrappers without retaining secrets."""

    if isinstance(value, list):
        return [dict(item) for item in value if isinstance(item, Mapping)]
    if not isinstance(value, Mapping):
        return []
    for key in ("accounts", "items", "results"):
        candidate = value.get(key)
        if isinstance(candidate, list):
            return [dict(item) for item in candidate if isinstance(item, Mapping)]
    nested = value.get("data")
    if isinstance(nested, (list, Mapping)):
        nested_items = _import_items(nested)
        if nested_items:
            return nested_items
    if any(key in value for key in ("id", "account_id", "token", "access_token", "accessToken", "credentials")):
        return [dict(value)]
    return []


def _import_token(source: Mapping[str, Any], credentials: Mapping[str, Any]) -> str:
    for key in ("access_token", "accessToken", "token"):
        value = source.get(key)
        if value in (None, ""):
            value = credentials.get(key)
        if value not in (None, ""):
            return str(value).strip()[:4_000]
    return ""

__all__ = ["Sub2APIService"]
