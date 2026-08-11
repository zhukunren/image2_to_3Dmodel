"""Image-generation orchestration boundary.

Provider-specific HTTP clients are injected through ``AppContext.extensions``;
the service owns durable history, usage accounting, and asset persistence.
"""

from __future__ import annotations

import base64
import binascii
import asyncio
import inspect
import time
from typing import Any, Awaitable, Callable, Mapping
from uuid import uuid4

from ..context import AppContext
from ..db.repositories.history import HistoryRepository
from .asset_service import AssetService


ProviderCallable = Callable[[Mapping[str, Any]], Any | Awaitable[Any]]


class ImageService:
    def __init__(self, context: AppContext):
        self.context = context
        database = context.require_database()
        self.history = HistoryRepository(database)
        self.assets = AssetService(context)

    async def _call_provider(self, payload: Mapping[str, Any], provider: ProviderCallable | None = None) -> Any:
        callback = provider or self.context.extensions.get("image_provider")
        if callback is None:
            raise RuntimeError("image provider is not configured")
        if inspect.iscoroutinefunction(callback):
            result = callback(payload)
        else:
            result = await asyncio.to_thread(callback, payload)
        return await result if inspect.isawaitable(result) else result

    @staticmethod
    def _request_payload(payload: Mapping[str, Any], operation: str) -> dict[str, Any]:
        request = dict(payload)
        request["operation"] = operation
        prompt = request.get("prompt")
        if operation == "image" and (not isinstance(prompt, str) or not prompt.strip()):
            raise ValueError("invalid_prompt")
        if isinstance(prompt, str):
            request["prompt"] = prompt.strip()[:4000]
        count = request.get("n", 1)
        if isinstance(count, bool) or not isinstance(count, (int, float)) or int(count) < 1 or int(count) > 4:
            raise ValueError("invalid_count")
        request["n"] = int(count)
        if request.get("stream"):
            raise ValueError("image_stream_not_supported")
        return request

    async def _persist_result(self, result: dict[str, Any], *, user_id: str, payload: Mapping[str, Any]) -> tuple[int, int, list[str]]:
        items = result.get("data")
        if not isinstance(items, list):
            return 0, 0, []
        callback = self.context.extensions.get("image_provider_client") or self.context.extensions.get("image_provider")
        fetcher = getattr(callback, "fetch_image", None)
        asset_ids: list[str] = []
        total_bytes = 0
        try:
            for item in items:
                if not isinstance(item, dict):
                    continue
                encoded = item.get("b64_json", item.get("b64Json"))
                raw: bytes | None = None
                mime_type = str(item.get("mime_type") or item.get("mimeType") or "image/png").lower()
                if isinstance(encoded, str) and encoded.strip():
                    try:
                        raw = base64.b64decode(encoded.split(",", 1)[-1], validate=True)
                    except (ValueError, binascii.Error) as exc:
                        raise RuntimeError("image_provider_invalid_image") from exc
                else:
                    source = item.get("url") or item.get("download_url") or item.get("downloadUrl")
                    if isinstance(source, str) and source.strip() and callable(fetcher):
                        if inspect.iscoroutinefunction(fetcher):
                            downloaded = await fetcher(source.strip())
                        else:
                            # The provider client is synchronous urllib code;
                            # keep a custom synchronous fetcher off the event
                            # loop as well.
                            downloaded = await asyncio.to_thread(fetcher, source.strip())
                            if inspect.isawaitable(downloaded):
                                downloaded = await downloaded
                        raw, fetched_type = downloaded
                        mime_type = str(fetched_type or mime_type).lower()
                if raw is None:
                    # Some provider adapters return metadata-only entries. They
                    # are kept for compatibility, but cannot become durable
                    # assets until bytes are available from object storage.
                    continue
                if not raw or not mime_type.startswith("image/"):
                    raise RuntimeError("image_provider_invalid_image")
                asset = self.persist_bytes(
                    raw,
                    user_id=user_id,
                    metadata={
                        "label": "生成结果",
                        "prompt": str(payload.get("prompt") or "")[:4000],
                        "source": "provider",
                        "provider_asset_id": item.get("id"),
                    },
                )
                item["asset_id"] = asset["id"]
                item["download_url"] = f"/api/assets/{asset['id']}/content"
                if item.get("url"):
                    item["url"] = item["download_url"]
                asset_ids.append(asset["id"])
                total_bytes += len(raw)
        except Exception:
            for asset_id in asset_ids:
                try:
                    self.assets.delete(asset_id, user_id)
                except Exception:
                    pass
            raise
        if asset_ids:
            result["asset_ids"] = asset_ids
        return len(asset_ids), total_bytes, asset_ids

    async def generate(
        self,
        payload: Mapping[str, Any],
        *,
        user_id: str,
        provider: ProviderCallable | None = None,
        operation: str = "image",
    ) -> Any:
        """Call a provider and persist returned image bytes as owned assets."""

        request = self._request_payload(payload, operation)
        if self.context.settings.user_image_quota > 0:
            usage = self.history.usage(user_id)
            current = int(usage.get("operations", {}).get(operation, {}).get("succeeded", 0))
            if current + int(request["n"]) > self.context.settings.user_image_quota:
                raise RuntimeError("image_quota_exceeded")
        provider_name = "image2api" if self.context.settings.image2api_upstream_url else "injected"
        started = time.perf_counter()
        try:
            result = await self._call_provider(request, provider)
        except Exception as exc:
            self.context.audit_provider(
                provider_name,
                operation,
                "failed",
                error_code=_provider_error_code(exc),
                user_id=user_id,
                duration_ms=(time.perf_counter() - started) * 1000,
            )
            raise
        self.context.audit_provider(
            provider_name,
            operation,
            "succeeded",
            user_id=user_id,
            duration_ms=(time.perf_counter() - started) * 1000,
        )
        normalized = result if isinstance(result, dict) else {"data": result}
        outputs, bytes_written, _ = await self._persist_result(normalized, user_id=user_id, payload=request)
        self.history.record_usage(
            user_id,
            operation=operation,
            status="succeeded",
            units=1,
            outputs=outputs,
            bytes=bytes_written,
        )
        self.save_history(
            {
                "id": f"history_{uuid4().hex}",
                "type": operation,
                "operation": operation,
                "status": "succeeded",
                "prompt": request.get("prompt", ""),
                "result": normalized,
            },
            user_id=user_id,
        )
        return normalized

    def record_failure(self, user_id: str, *, operation: str = "image", error_code: str = "provider_error") -> None:
        self.history.record_usage(user_id, operation=operation, status="failed", units=1, error_code=error_code)

    def save_history(self, payload: Mapping[str, Any], *, user_id: str) -> dict[str, Any]:
        return self.history.upsert(payload, user_id=user_id)

    def persist_bytes(
        self,
        data: bytes,
        *,
        user_id: str,
        mime_type: str = "image/png",
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.assets.put_bytes(
            data,
            user_id=user_id,
            kind="image",
            mime_type=mime_type,
            metadata=metadata,
        )


__all__ = ["ImageService", "ProviderCallable"]


def _provider_error_code(error: Exception) -> str:
    """Map an image provider exception to a stable, non-sensitive code."""

    code = getattr(error, "code", None)
    if isinstance(code, str) and code and all(char.isalnum() or char in "._-" for char in code):
        return code[:120]
    lowered = str(error).lower()
    if "timeout" in lowered or "timed out" in lowered:
        return "image_provider_timed_out"
    if "quota" in lowered:
        return "image_quota_exceeded"
    if "url" in lowered or "ssrf" in lowered or "outbound" in lowered:
        return "image_provider_url_rejected"
    return "image_provider_failed"
