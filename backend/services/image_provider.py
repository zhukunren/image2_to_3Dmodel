"""Provider-neutral image2api HTTP adapter.

The modular application must not import ``backend.legacy_app`` just to reach
the upstream image service.  This adapter owns the bounded outbound request,
credential header, multipart encoding, and trusted provider-image download
rules.  It deliberately returns provider payloads without logging them.
"""

from __future__ import annotations

import json
import mimetypes
import secrets
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Mapping

from ..config import Settings
from ..ops.security import SecurityPolicyError, validate_http_url


class ImageProviderError(RuntimeError):
    """A bounded, operator-safe provider failure code."""

    def __init__(self, code: str, *, status_code: int | None = None):
        self.code = str(code or "image_provider_unavailable")[:120]
        self.status_code = status_code
        super().__init__(self.code)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _read_bounded(response: Any, maximum: int) -> bytes:
    body = response.read(maximum + 1)
    if len(body) > maximum:
        raise ImageProviderError("image_provider_response_too_large")
    return body


def _multipart(fields: Mapping[str, Any], files: list[Mapping[str, Any]]) -> tuple[bytes, str]:
    boundary = "----image2-" + secrets.token_hex(12)
    chunks: list[bytes] = []

    def add_text(name: str, value: Any) -> None:
        text = str(value)
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode(),
                text.encode("utf-8"),
                b"\r\n",
            ]
        )

    for name, value in fields.items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            for item in value:
                add_text(str(name), item)
        else:
            add_text(str(name), value)

    for item in files:
        name = str(item.get("field") or item.get("name") or "image")
        filename = str(item.get("filename") or "image.bin").replace('"', "")[:200]
        content_type = str(item.get("content_type") or mimetypes.guess_type(filename)[0] or "application/octet-stream")
        raw = item.get("bytes", b"")
        if not isinstance(raw, (bytes, bytearray, memoryview)):
            raise ImageProviderError("invalid_image_upload")
        chunks.extend(
            [
                f"--{boundary}\r\n".encode(),
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode(),
                f"Content-Type: {content_type}\r\n\r\n".encode(),
                bytes(raw),
                b"\r\n",
            ]
        )
    chunks.append(f"--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


class ImageProviderClient:
    """Small synchronous client used through ``asyncio.to_thread``."""

    def __init__(self, settings: Settings):
        self.settings = settings

    def _base_url(self) -> str:
        value = self.settings.image2api_upstream_url
        if not value:
            raise ImageProviderError("image_provider_not_configured")
        try:
            return validate_http_url(
                value,
                allowed_hosts=self.settings.provider_allowed_hosts,
                require_allowlist=self.settings.environment == "production",
                allow_private=self.settings.allow_private_outbound,
                resolve_dns=not self.settings.allow_private_outbound,
            ).rstrip("/")
        except SecurityPolicyError as exc:
            raise ImageProviderError("image_provider_url_rejected") from exc

    def _url(self, path: str) -> str:
        normalized = str(path or "/").strip()
        if not normalized.startswith("/"):
            normalized = "/" + normalized
        return self._base_url() + normalized

    def _request(self, path: str, *, method: str = "GET", body: bytes | None = None, content_type: str | None = None) -> Any:
        headers = {"Accept": "application/json"}
        if self.settings.image2api_upstream_token:
            headers["Authorization"] = f"Bearer {self.settings.image2api_upstream_token}"
        if content_type:
            headers["Content-Type"] = content_type
        request = urllib.request.Request(self._url(path), data=body, headers=headers, method=method)
        try:
            with _OPENER.open(request, timeout=self.settings.image_request_timeout_seconds) as response:
                raw = _read_bounded(response, self.settings.max_image_response_bytes)
        except urllib.error.HTTPError as exc:
            raise ImageProviderError(f"image_provider_http_{exc.code}", status_code=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ImageProviderError("image_provider_unavailable") from exc
        try:
            return json.loads(raw.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ImageProviderError("image_provider_invalid_response") from exc

    def __call__(self, payload: Mapping[str, Any]) -> Any:
        operation = str(payload.get("operation") or "image").strip().lower()
        if operation == "edit":
            files: list[Mapping[str, Any]] = []
            for item in payload.get("image_files", []) if isinstance(payload.get("image_files"), list) else []:
                if isinstance(item, Mapping):
                    files.append({"field": "image", **item})
            mask = payload.get("mask_file")
            if isinstance(mask, Mapping):
                files.append({"field": "mask", **mask})
            fields = {key: value for key, value in payload.items() if key not in {"operation", "image_files", "mask_file"}}
            body, content_type = _multipart(fields, files)
            return self._request("/v1/images/edits", method="POST", body=body, content_type=content_type)

        outgoing: dict[str, Any] = {
            "prompt": str(payload.get("prompt") or "").strip()[:4000],
            "model": str(payload.get("model") or "gpt-image-2"),
            "n": int(payload.get("n") or 1),
            "response_format": "b64_json",
        }
        for key, allowed in (
            ("size", None),
            ("quality", {"low", "medium", "high"}),
            ("background", {"opaque", "transparent"}),
            ("output_format", {"png", "jpeg", "webp"}),
        ):
            value = str(payload.get(key) or "").strip().lower()
            if value and (allowed is None or value in allowed):
                outgoing[key] = value
        return self._request("/v1/images/generations", method="POST", body=json.dumps(outgoing).encode("utf-8"), content_type="application/json")

    def standardize(self, payload: Mapping[str, Any]) -> Any:
        return self._request(
            "/api/image-prompts/standardize",
            method="POST",
            body=json.dumps(dict(payload)).encode("utf-8"),
            content_type="application/json",
        )

    def models(self) -> Any:
        return self._request("/v1/models")

    def fetch_image(self, value: str) -> tuple[bytes, str]:
        """Fetch a provider result only from the configured provider origin."""

        candidate = str(value or "").strip()
        try:
            parsed = urllib.parse.urlsplit(candidate)
            trusted = urllib.parse.urlsplit(self._base_url())
            if (
                parsed.hostname is None
                or trusted.hostname is None
                or parsed.hostname.lower().rstrip(".") != trusted.hostname.lower().rstrip(".")
            ):
                raise ImageProviderError("image_provider_download_rejected")
            validated = validate_http_url(
                candidate,
                allowed_hosts={trusted.hostname or ""},
                require_allowlist=True,
                allow_private=self.settings.allow_private_outbound,
                resolve_dns=not self.settings.allow_private_outbound,
            )
            parsed = urllib.parse.urlsplit(validated)
        except ImageProviderError:
            raise
        except (SecurityPolicyError, ValueError) as exc:
            raise ImageProviderError("image_provider_url_rejected") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or parsed.username
            or parsed.password
            or parsed.hostname is None
            or trusted.hostname is None
            or parsed.hostname.lower().rstrip(".") != trusted.hostname.lower().rstrip(".")
            or (parsed.port or (443 if parsed.scheme == "https" else 80)) != (trusted.port or (443 if trusted.scheme == "https" else 80))
        ):
            raise ImageProviderError("image_provider_download_rejected")
        request = urllib.request.Request(validated, headers={"Accept": "image/*"}, method="GET")
        try:
            with _OPENER.open(request, timeout=self.settings.image_request_timeout_seconds) as response:
                raw = _read_bounded(response, self.settings.max_image_response_bytes)
                content_type = str(response.headers.get_content_type() or "").lower()
        except urllib.error.HTTPError as exc:
            raise ImageProviderError(f"image_provider_http_{exc.code}", status_code=exc.code) from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ImageProviderError("image_provider_unavailable") from exc
        if not raw or not content_type.startswith("image/"):
            raise ImageProviderError("image_provider_invalid_image")
        return raw, content_type


__all__ = ["ImageProviderClient", "ImageProviderError"]
