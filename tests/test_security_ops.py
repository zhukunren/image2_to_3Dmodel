import asyncio
import socket
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main
from backend.ops.observability import MetricsRegistry, sanitize_log_value
from backend.ops.security import RedisSlidingWindowLimiter, SecurityPolicyError, validate_http_url


class SecurityOpsTests(unittest.TestCase):
    def test_provider_url_rejects_credentials_and_private_hosts(self):
        with self.assertRaises(SecurityPolicyError):
            validate_http_url("https://user:password@example.test/api")
        with self.assertRaises(SecurityPolicyError):
            validate_http_url("http://127.0.0.1:8000")
        self.assertEqual(
            validate_http_url("https://provider.example/api", allowed_hosts={"provider.example"}),
            "https://provider.example/api",
        )

    def test_provider_hostname_is_checked_after_dns_resolution(self):
        private_answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.10.0.7", 443))]
        with patch("backend.ops.security.socket.getaddrinfo", return_value=private_answer):
            with self.assertRaisesRegex(SecurityPolicyError, "private_outbound_host_rejected"):
                validate_http_url(
                    "https://provider.example/api",
                    allowed_hosts={"provider.example"},
                    resolve_dns=True,
                )

        with patch("backend.ops.security.socket.getaddrinfo", side_effect=socket.gaierror("temporary DNS failure")):
            with self.assertRaisesRegex(SecurityPolicyError, "dns_resolution_failed"):
                validate_http_url(
                    "https://provider.example/api",
                    allowed_hosts={"provider.example"},
                    resolve_dns=True,
                )

    def test_redis_limiter_falls_back_to_bounded_local_window(self):
        class UnavailableRedis:
            async def eval(self, *_args):
                raise OSError("redis unavailable")

        async def scenario():
            limiter = RedisSlidingWindowLimiter("redis://unavailable", limit=1, client=UnavailableRedis())
            self.assertEqual(await limiter.allow("client:/api/auth/login"), (True, 0))
            allowed, retry_after = await limiter.allow("client:/api/auth/login")
            self.assertFalse(allowed)
            self.assertGreaterEqual(retry_after, 1)
            await limiter.close()

        asyncio.run(scenario())

    def test_metrics_and_log_sanitizer_are_bounded(self):
        metrics = MetricsRegistry()
        metrics.inc("image2_requests", labels={"route": "/api/test"})
        metrics.set("image2_queue_depth", 2)
        metrics.observe("image2_latency_seconds", 0.25)
        rendered = metrics.render_prometheus()
        self.assertIn("image2_requests_total", rendered)
        self.assertIn("image2_queue_depth", rendered)
        cleaned = sanitize_log_value({"access_token": "secret", "nested": {"password": "hidden"}})
        self.assertEqual(cleaned["access_token"], "<redacted>")
        self.assertEqual(cleaned["nested"]["password"], "<redacted>")

    def test_health_probes_and_request_id_are_exposed(self):
        with TestClient(main.app) as client:
            live = client.get("/health/live")
            self.assertEqual(live.status_code, 200)
            self.assertTrue(live.headers.get("x-request-id"))
            ready = client.get("/health/ready")
            self.assertIn(ready.status_code, {200, 503})
            metrics = client.get("/metrics")
            self.assertEqual(metrics.status_code, 200)
            self.assertIn("image2_http_requests", metrics.text)


if __name__ == "__main__":
    unittest.main()
