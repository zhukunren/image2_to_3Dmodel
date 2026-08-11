"""Reusable security policy helpers for HTTP and provider integrations."""

from __future__ import annotations

import ipaddress
import hashlib
import socket
import time
import urllib.parse
from collections import defaultdict, deque
from dataclasses import dataclass
from threading import Lock
from typing import Any, Iterable
from uuid import uuid4


class SecurityPolicyError(ValueError):
    """Raised when a configured URL/origin violates deployment policy."""


def validate_http_url(
    value: Any,
    *,
    allowed_hosts: Iterable[str] = (),
    require_allowlist: bool = False,
    allow_private: bool = False,
    resolve_dns: bool = False,
    max_length: int = 2048,
) -> str:
    """Validate an outbound HTTP(S) URL without following redirects.

    Credentials, query strings and fragments are rejected so a persisted value
    cannot smuggle secrets or change request semantics.  ``allow_private`` is
    explicit because private Sub2API deployments can be legitimate while
    arbitrary provider URLs should usually be public allowlisted hosts.
    """

    text = str(value or "").strip()
    if not text or len(text) > max_length or any(char.isspace() for char in text):
        raise SecurityPolicyError("invalid_url")
    try:
        parsed = urllib.parse.urlsplit(text)
        port = parsed.port
    except ValueError as exc:
        raise SecurityPolicyError("invalid_port") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise SecurityPolicyError("http_url_required")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise SecurityPolicyError("url_must_not_include_credentials_query_or_fragment")
    host = parsed.hostname.lower().rstrip(".")
    configured = {str(item).strip().lower().rstrip(".") for item in allowed_hosts if str(item).strip()}
    if require_allowlist and not configured:
        raise SecurityPolicyError("outbound_allowlist_required")
    if configured and not any(host == item or (item.startswith("*.") and host.endswith(item[1:])) for item in configured):
        raise SecurityPolicyError("outbound_host_not_allowed")
    if not allow_private:
        addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
        try:
            addresses.add(ipaddress.ip_address(host))
        except ValueError:
            # A hostname is safe only after its current DNS answers have been
            # checked.  Callers that perform an outbound request should enable
            # ``resolve_dns`` immediately before opening the connection.
            if resolve_dns:
                addresses = resolve_host_addresses(host, port)
        if any(is_private_address(address) for address in addresses):
            raise SecurityPolicyError("private_outbound_host_rejected")
        if resolve_dns and not addresses:
            raise SecurityPolicyError("dns_resolution_failed")
    netloc = host
    if ":" in host and not host.startswith("["):
        netloc = f"[{host}]"
    if port is not None:
        netloc += f":{port}"
    path = parsed.path.rstrip("/")
    return urllib.parse.urlunsplit((parsed.scheme, netloc, path, "", ""))


def is_private_address(address: ipaddress._BaseAddress) -> bool:
    """Return whether an address must be blocked for outbound SSRF safety.

    ``is_private`` does not cover every non-routable destination, so include
    unspecified and multicast ranges as well.  These checks are deliberately
    independent of DNS and can be reused by callers that resolve addresses
    with a custom resolver.
    """

    return bool(
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
        or address.is_multicast
    )


def resolve_host_addresses(host: str, port: int | None = None) -> set[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve a hostname and return all current A/AAAA addresses.

    Resolution failures intentionally fail closed.  This helper performs no
    network request beyond DNS and does not cache answers, which avoids using
    a stale public result after a DNS rebinding update.
    """

    try:
        infos = socket.getaddrinfo(host, port or 443, type=socket.SOCK_STREAM)
    except (OSError, socket.gaierror) as exc:
        raise SecurityPolicyError("dns_resolution_failed") from exc
    addresses: set[ipaddress.IPv4Address | ipaddress.IPv6Address] = set()
    for info in infos:
        sockaddr = info[4] if len(info) > 4 else None
        raw = sockaddr[0] if isinstance(sockaddr, tuple) and sockaddr else sockaddr
        try:
            if raw:
                addresses.add(ipaddress.ip_address(str(raw).split("%", 1)[0]))
        except ValueError:
            continue
    if not addresses:
        raise SecurityPolicyError("dns_resolution_failed")
    return addresses


def validate_origin(value: str) -> str:
    """Accept only explicit HTTP(S) origins, never wildcard credentials."""

    text = str(value or "").strip().rstrip("/")
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError as exc:
        raise SecurityPolicyError("invalid_origin") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.path not in {"", "/"} or parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise SecurityPolicyError("invalid_origin")
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, "", "", ""))


@dataclass
class SlidingWindowLimiter:
    limit: int = 120
    window_seconds: float = 60.0

    def __post_init__(self) -> None:
        self.limit = max(1, int(self.limit))
        self.window_seconds = max(1.0, float(self.window_seconds))
        self._lock = Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str, *, cost: int = 1) -> tuple[bool, int]:
        now = time.monotonic()
        bucket_key = str(key)[:240]
        with self._lock:
            bucket = self._buckets[bucket_key]
            cutoff = now - self.window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            requested = max(1, int(cost))
            if len(bucket) + requested > self.limit:
                retry_after = max(1, int(bucket[0] + self.window_seconds - now)) if bucket else int(self.window_seconds)
                return False, retry_after
            bucket.extend([now] * requested)
            return True, 0

    def snapshot(self) -> dict[str, int]:
        now = time.monotonic()
        with self._lock:
            for bucket in self._buckets.values():
                cutoff = now - self.window_seconds
                while bucket and bucket[0] <= cutoff:
                    bucket.popleft()
            return {key: len(bucket) for key, bucket in self._buckets.items() if bucket}


class RedisSlidingWindowLimiter:
    """Shared sliding-window limiter backed by Redis sorted sets.

    The adapter is lazy and optional.  If the Redis package or server is not
    available, requests use a bounded in-process limiter until a short retry
    interval elapses.  This keeps development and existing tests usable while
    allowing production deployments to share limits across API workers.
    """

    _SCRIPT = """
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local requested = math.max(1, tonumber(ARGV[4]))
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now - window)
local count = redis.call('ZCARD', KEYS[1])
if count + requested > limit then
  local first = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  local retry = window
  if first and first[2] then retry = math.max(1, tonumber(first[2]) + window - now) end
  return {0, retry}
end
for index = 1, requested do
  redis.call('ZADD', KEYS[1], now + (index / 1000000), ARGV[5] .. ':' .. index)
end
redis.call('PEXPIRE', KEYS[1], window + 1000)
return {1, 0}
"""

    def __init__(
        self,
        url: str,
        *,
        limit: int = 120,
        window_seconds: float = 60.0,
        prefix: str = "image2:ratelimit",
        client: Any | None = None,
        fallback: SlidingWindowLimiter | None = None,
    ) -> None:
        self.url = str(url).strip()
        self.limit = max(1, int(limit))
        self.window_seconds = max(1.0, float(window_seconds))
        self.prefix = str(prefix).strip() or "image2:ratelimit"
        self._redis = client
        self._fallback = fallback or SlidingWindowLimiter(self.limit, self.window_seconds)
        self._fallback_until = 0.0

    def _client(self) -> Any:
        if self._redis is None:
            try:
                from redis.asyncio import Redis
            except ImportError as exc:  # pragma: no cover - deployment dependency
                raise RuntimeError("redis package is required for Redis rate limiting") from exc
            if not self.url:
                raise RuntimeError("IMAGE2_RATE_LIMIT_REDIS_URL is required")
            # Keep a misconfigured limiter from stalling an API request while
            # the bounded local fallback takes over.
            self._redis = Redis.from_url(
                self.url,
                decode_responses=True,
                socket_connect_timeout=1.0,
                socket_timeout=1.0,
            )
        return self._redis

    def _key(self, key: str) -> str:
        digest = hashlib.sha256(str(key)[:240].encode("utf-8", "ignore")).hexdigest()
        return f"{self.prefix}:{digest}"

    async def allow(self, key: str, *, cost: int = 1) -> tuple[bool, int]:
        requested = max(1, min(int(cost), self.limit))
        if time.monotonic() < self._fallback_until:
            return self._fallback.allow(key, cost=requested)
        now_ms = int(time.time() * 1000)
        try:
            result = await self._client().eval(
                self._SCRIPT,
                1,
                self._key(key),
                str(now_ms),
                str(int(self.window_seconds * 1000)),
                str(self.limit),
                str(requested),
                uuid4().hex,
            )
            if isinstance(result, (list, tuple)) and len(result) >= 2:
                return bool(int(result[0])), max(0, int(float(result[1]) / 1000))
            raise RuntimeError("invalid_rate_limit_result")
        except Exception:
            # Keep the fallback bounded and retry Redis periodically so a
            # transient outage does not permanently pin a process to local
            # state.  Operators can still use gateway-level limits as a final
            # defense while Redis recovers.
            self._fallback_until = time.monotonic() + 5.0
            return self._fallback.allow(key, cost=requested)

    async def close(self) -> None:
        client = self._redis
        if client is not None:
            close = getattr(client, "aclose", None) or getattr(client, "close", None)
            if close is not None:
                result = close()
                if hasattr(result, "__await__"):
                    await result
            self._redis = None


def create_rate_limiter(
    *,
    backend: str,
    limit: int,
    redis_url: str = "",
    redis_prefix: str = "image2:ratelimit",
) -> SlidingWindowLimiter | RedisSlidingWindowLimiter:
    """Build the configured limiter without opening a network connection."""

    if str(backend).strip().lower() == "redis":
        return RedisSlidingWindowLimiter(redis_url, limit=limit, prefix=redis_prefix)
    return SlidingWindowLimiter(limit)


__all__ = [
    "RedisSlidingWindowLimiter",
    "SecurityPolicyError",
    "SlidingWindowLimiter",
    "create_rate_limiter",
    "is_private_address",
    "resolve_host_addresses",
    "validate_http_url",
    "validate_origin",
]
