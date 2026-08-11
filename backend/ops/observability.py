"""Small dependency-free observability primitives.

The application can export these metrics to Prometheus and emit structured
JSON logs without requiring a vendor SDK.  OpenTelemetry/Prometheus clients
can be layered on later because callers depend only on this narrow interface.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Mapping


_SECRET_PARTS = ("token", "secret", "password", "credential", "authorization", "api_key", "apikey", "cookie")


def sanitize_log_value(value: Any, *, depth: int = 0) -> Any:
    """Remove credential-like fields before a value reaches logs/metrics."""

    if depth > 4:
        return "<truncated>"
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in list(value.items())[:80]:
            key_text = str(key)
            lowered = key_text.lower().replace("-", "_")
            if any(part in lowered for part in _SECRET_PARTS):
                result[key_text] = "<redacted>"
            else:
                result[key_text] = sanitize_log_value(item, depth=depth + 1)
        return result
    if isinstance(value, (list, tuple, set)):
        return [sanitize_log_value(item, depth=depth + 1) for item in list(value)[:80]]
    if isinstance(value, bytes):
        return f"<bytes:{len(value)}>"
    if isinstance(value, str):
        return value[:1000]
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return str(value)[:1000]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage()[:2000],
        }
        request_id = getattr(record, "request_id", None)
        if request_id:
            payload["request_id"] = str(request_id)[:160]
        fields = getattr(record, "fields", None)
        if isinstance(fields, Mapping):
            payload["fields"] = sanitize_log_value(fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=True, separators=(",", ":"))


def configure_json_logging(level: str = "INFO") -> None:
    """Configure one JSON stream handler without duplicating handlers."""

    root = logging.getLogger()
    root.setLevel(getattr(logging, str(level).upper(), logging.INFO))
    for handler in root.handlers:
        if getattr(handler, "_image2_json", False):
            return
    handler = logging.StreamHandler()
    handler._image2_json = True  # type: ignore[attr-defined]
    handler.setFormatter(JsonFormatter())
    root.addHandler(handler)


class MetricsRegistry:
    """Thread-safe counters and gauges rendered in Prometheus text format."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = defaultdict(float)
        self._histograms: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = defaultdict(list)

    @staticmethod
    def _labels(labels: Mapping[str, Any] | None) -> tuple[tuple[str, str], ...]:
        return tuple(sorted((str(key), str(value)[:80]) for key, value in (labels or {}).items()))

    def inc(self, name: str, value: float = 1.0, *, labels: Mapping[str, Any] | None = None) -> None:
        with self._lock:
            self._counters[(str(name), self._labels(labels))] += float(value)

    def set(self, name: str, value: float, *, labels: Mapping[str, Any] | None = None) -> None:
        with self._lock:
            self._gauges[(str(name), self._labels(labels))] = float(value)

    def observe(self, name: str, value: float, *, labels: Mapping[str, Any] | None = None) -> None:
        with self._lock:
            values = self._histograms[(str(name), self._labels(labels))]
            values.append(float(value))
            if len(values) > 2_000:
                del values[:-2_000]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "counters": {name: value for (name, _), value in self._counters.items()},
                "gauges": {name: value for (name, _), value in self._gauges.items()},
                "histograms": {name: list(values) for (name, _), values in self._histograms.items()},
            }

    def render_prometheus(self) -> str:
        lines: list[str] = []
        with self._lock:
            for (name, labels), value in sorted(self._counters.items()):
                lines.append(f"{name}_total{_format_labels(labels)} {value:g}")
            for (name, labels), value in sorted(self._gauges.items()):
                lines.append(f"{name}{_format_labels(labels)} {value:g}")
            for (name, labels), values in sorted(self._histograms.items()):
                if not values:
                    continue
                ordered = sorted(values)
                total = sum(ordered)
                for quantile, index in (("0.5", len(ordered) // 2), ("0.9", int(len(ordered) * 0.9)), ("0.99", int(len(ordered) * 0.99))):
                    index = min(len(ordered) - 1, max(0, index))
                    merged = tuple(labels) + (("quantile", quantile),)
                    lines.append(f"{name}{_format_labels(merged)} {ordered[index]:g}")
                lines.append(f"{name}_count{_format_labels(labels)} {len(ordered)}")
                lines.append(f"{name}_sum{_format_labels(labels)} {total:g}")
        return "\n".join(lines) + ("\n" if lines else "")


class AuditLogger:
    """Emit bounded, redacted audit events through the structured logger."""

    def __init__(self, logger: logging.Logger | None = None) -> None:
        self.logger = logger or logging.getLogger("image2.audit")

    def record(self, event: str, *, actor_id: str | None = None, request_id: str | None = None, **fields: Any) -> None:
        safe_fields = {"event": str(event)[:120], "actor_id": str(actor_id)[:160] if actor_id else None, **fields}
        self.logger.info(
            "audit_event",
            extra={"request_id": request_id, "fields": sanitize_log_value(safe_fields)},
        )


def _format_labels(labels: tuple[tuple[str, str], ...]) -> str:
    if not labels:
        return ""
    encoded = []
    for key, value in labels:
        escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")
        encoded.append(f'{key}="{escaped}"')
    return "{" + ",".join(encoded) + "}"


__all__ = ["AuditLogger", "MetricsRegistry", "configure_json_logging", "sanitize_log_value"]
