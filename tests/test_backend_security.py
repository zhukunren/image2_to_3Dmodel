import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from fastapi import Request

from backend import main


ROOT = Path(__file__).resolve().parents[1]


def make_request(host: str, token: str = "") -> Request:
    headers = [(b"authorization", f"Bearer {token}".encode("ascii"))] if token else []
    return Request(
        {
            "type": "http",
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/test",
            "raw_path": b"/api/test",
            "query_string": b"",
            "headers": headers,
            "client": (host, 50000),
            "server": ("testserver", 80),
        }
    )


class DevelopmentAccessTests(unittest.TestCase):
    def test_anonymous_user_and_admin_access_require_loopback(self):
        remote = make_request("203.0.113.25")
        loopback = make_request("127.0.0.1")
        with (
            patch.object(main, "REQUIRE_AUTH", False),
            patch.object(main, "ALLOW_DEV_ANONYMOUS", True),
            patch.object(main, "ADMIN_TOKEN", ""),
            patch.object(main, "database", None),
        ):
            with self.assertRaises(main.ApiError):
                asyncio.run(main.get_current_user(remote))
            with self.assertRaises(main.ApiError):
                asyncio.run(main.require_admin(remote))
            with self.assertRaises(main.ApiError):
                main.request_user(remote, required=False)

            self.assertEqual(asyncio.run(main.get_current_user(loopback))["id"], main.ANONYMOUS_USER_ID)
            self.assertIsNone(asyncio.run(main.require_admin(loopback)))

    def test_builtin_dev_admin_token_is_loopback_only(self):
        remote = make_request("198.51.100.8", "dev-admin-token")
        loopback = make_request("::ffff:127.0.0.1", "dev-admin-token")
        with (
            patch.object(main, "REQUIRE_AUTH", False),
            patch.object(main, "ADMIN_TOKEN", ""),
            patch.object(main, "database", None),
        ):
            with self.assertRaises(main.ApiError):
                asyncio.run(main.get_current_user(remote, allow_anonymous=False))
            self.assertEqual(asyncio.run(main.get_current_user(loopback, allow_anonymous=False))["role"], "admin")

    def test_explicit_admin_token_remains_available_to_remote_clients(self):
        remote = make_request("198.51.100.8", "configured-secret")
        with (
            patch.object(main, "REQUIRE_AUTH", False),
            patch.object(main, "ADMIN_TOKEN", "configured-secret"),
            patch.object(main, "database", None),
        ):
            self.assertEqual(asyncio.run(main.get_current_user(remote, allow_anonymous=False))["role"], "admin")

    def test_loopback_detection_rejects_prefix_spoofing(self):
        self.assertFalse(main.is_loopback(make_request("::ffff:127.0.0.1.evil")))
        self.assertTrue(main.is_loopback(make_request("::1")))


class OutboundRedirectTests(unittest.TestCase):
    def test_sub2api_redirect_is_not_followed_or_sent_credentials(self):
        captured_headers: list[dict[str, str]] = []

        class CaptureHandler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib handler API
                captured_headers.append(dict(self.headers.items()))
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(b'{"ok": true}')

            def log_message(self, format, *args):  # noqa: A002
                return

        capture_server = ThreadingHTTPServer(("127.0.0.1", 0), CaptureHandler)
        capture_thread = threading.Thread(target=capture_server.serve_forever, daemon=True)
        capture_thread.start()
        redirect_target = f"http://localhost:{capture_server.server_port}/capture"

        class RedirectHandler(BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - stdlib handler API
                self.send_response(302)
                self.send_header("Location", redirect_target)
                self.end_headers()

            def log_message(self, format, *args):  # noqa: A002
                return

        redirect_server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectHandler)
        redirect_thread = threading.Thread(target=redirect_server.serve_forever, daemon=True)
        redirect_thread.start()
        server = {
            "id": "redirect-security-test",
            "base_url": f"http://127.0.0.1:{redirect_server.server_port}",
            "api_key": "must-not-leak",
        }

        try:
            with (
                patch.object(main, "ENVIRONMENT", "production"),
                patch.object(main, "SUB2API_ALLOWED_HOSTS", {"127.0.0.1"}),
                patch.object(main, "REMOTE_TIMEOUT_SECONDS", 2),
            ):
                with self.assertRaisesRegex(RuntimeError, "remote_request_failed"):
                    asyncio.run(main.remote_json(server, "/redirect"))
            self.assertEqual(captured_headers, [])
        finally:
            redirect_server.shutdown()
            redirect_server.server_close()
            capture_server.shutdown()
            capture_server.server_close()
            redirect_thread.join(timeout=2)
            capture_thread.join(timeout=2)


class ProductionEncryptionTests(unittest.TestCase):
    def test_production_requires_explicit_database_encryption_key(self):
        with tempfile.TemporaryDirectory() as directory:
            env = os.environ.copy()
            env.pop("IMAGE2_DB_ENCRYPTION_KEY", None)
            env.update(
                {
                    "ENVIRONMENT": "production",
                    "IMAGE2_ADMIN_TOKEN": "admin-token-is-not-a-db-key",
                    "IMAGE2_CREDENTIAL_KEY": "legacy-credential-key-is-not-a-db-key",
                    "IMAGE2_DATA_DIR": directory,
                    "IMAGE2_STATE_FILE": str(Path(directory) / "state.json"),
                    "IMAGE2_STORAGE_DIR": str(Path(directory) / "objects"),
                }
            )
            result = subprocess.run(
                [sys.executable, "-c", "import backend.main"],
                cwd=ROOT,
                env=env,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("IMAGE2_DB_ENCRYPTION_KEY must be configured in production", result.stderr)


if __name__ == "__main__":
    unittest.main()
