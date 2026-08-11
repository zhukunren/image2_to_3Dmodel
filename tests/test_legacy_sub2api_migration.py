import tempfile
import unittest
import asyncio
import json
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main
from backend.object_storage import ObjectStorage
from backend.config import Settings
from backend.context import AppContext
from backend.storage import Database
from backend.services.sub2api_service import Sub2APIService


class LegacySub2APIMigrationTests(unittest.TestCase):
    """The compatibility HTTP path must use SQL state unless explicitly opted out."""

    def test_legacy_routes_delegate_to_database_service(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(f"sqlite:///{(root / 'legacy.db').as_posix()}", encryption_key="test-only-key")
            storage = ObjectStorage(root=root / "objects")
            patches = [
                patch.object(main, "database", database),
                patch.object(main, "object_storage", storage),
                patch.object(main, "REQUIRE_AUTH", True),
                patch.object(main, "ADMIN_TOKEN", "test-admin-token"),
            ]
            for item in patches:
                item.start()
            try:
                with TestClient(main.app) as client:
                    headers = {"Authorization": "Bearer test-admin-token"}
                    created = client.post(
                        "/api/sub2api/servers",
                        headers=headers,
                        json={
                            "id": "legacy-http-server",
                            "name": "compat",
                            "base_url": "https://provider.example",
                            "api_key": "test-api-key",
                        },
                    )
                    self.assertEqual(created.status_code, 200, created.text)
                    self.assertEqual(created.json()["server"]["id"], "legacy-http-server")
                    self.assertNotIn("api_key", created.json()["server"])
                    listed = client.get("/api/sub2api/servers", headers=headers)
                    self.assertEqual(listed.status_code, 200, listed.text)
                    self.assertEqual([item["id"] for item in listed.json()["servers"]], ["legacy-http-server"])
                    self.assertEqual(
                        database.get_sub2api_server("legacy-http-server", user_id="legacy_admin")["base_url"],
                        "https://provider.example",
                    )
                    imported = client.post(
                        "/api/sub2api/servers/legacy-http-server/import",
                        headers={**headers, "Idempotency-Key": "legacy-import-1"},
                        json={"account_ids": ["remote-1"]},
                    )
                    self.assertEqual(imported.status_code, 200, imported.text)
                    self.assertEqual(imported.json()["import_job"]["status"], "pending")
                    duplicate = client.post(
                        "/api/sub2api/servers/legacy-http-server/import",
                        headers={**headers, "Idempotency-Key": "legacy-import-1"},
                        json={"account_ids": ["remote-1"]},
                    )
                    self.assertEqual(duplicate.status_code, 200, duplicate.text)
                    self.assertEqual(
                        duplicate.json()["import_job"]["job_id"],
                        imported.json()["import_job"]["job_id"],
                    )
            finally:
                for item in reversed(patches):
                    item.stop()
                database.close()

    def test_import_worker_persists_terminal_state_and_account_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(f"sqlite:///{(root / 'worker.db').as_posix()}", encryption_key="test-only-key")
            try:
                database.upsert_user({"id": "legacy_admin", "role": "admin"})
                context = AppContext(settings=Settings.from_env(root), database=database, object_storage=ObjectStorage(root=root / "objects"))
                service = Sub2APIService(context)
                service.create_server(
                    {"id": "worker-server", "base_url": "https://provider.example", "api_key": "test-api-key"},
                    "legacy_admin",
                )
                job = database.upsert_sub2api_import_job(
                    {"id": "worker-job", "server_id": "worker-server", "account_ids": ["remote-1"], "status": "pending"},
                    user_id="legacy_admin",
                )
                with patch.object(
                    service,
                    "import_accounts",
                    return_value=[{"id": "remote-1", "access_token": "test-account-token", "email": "remote@example.test", "type": "Plus"}],
                ):
                    result = asyncio.run(service.execute_import_job({**job, "user_id": "legacy_admin"}))
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["result"]["added"], 1)
                account = database.find_account_by_secret("test-account-token", user_id="legacy_admin")
                self.assertIsNotNone(account)
                self.assertEqual(account["email"], "remote@example.test")
            finally:
                database.close()

    def test_password_provider_authentication_is_cached_and_redacted(self):
        class Response:
            def __init__(self, body):
                self.body = json.dumps(body).encode()

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self, _limit):
                return self.body

        class Opener:
            def __init__(self):
                self.requests = []

            def open(self, request, timeout):
                self.requests.append((request, timeout))
                if request.full_url.endswith("/api/v1/auth/login"):
                    return Response({"access_token": "test-provider-token", "expires_in": 3600})
                return Response({"groups": []})

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database = Database(f"sqlite:///{(root / 'provider.db').as_posix()}", encryption_key="test-only-key")
            try:
                settings = Settings.from_env(root)
                service = Sub2APIService(AppContext(settings=settings, database=database, object_storage=ObjectStorage(root=root / "objects")))
                opener = Opener()
                server = {
                    "id": "password-server",
                    "base_url": "https://provider.example",
                    "email": "admin@example.test",
                    "password": "test-password",
                }
                with patch("backend.services.sub2api_service._NO_REDIRECT_OPENER", opener):
                    service.request_json(server, "/api/v1/admin/groups")
                    service.request_json(server, "/api/v1/admin/groups")
                self.assertEqual(len(opener.requests), 3)
                self.assertIn("admin@example.test", opener.requests[0][0].data.decode())
                self.assertNotIn("test-password", opener.requests[1][0].headers.get("Authorization", ""))
                self.assertEqual(opener.requests[1][0].headers.get("Authorization"), "Bearer test-provider-token")
                self.assertEqual(opener.requests[2][0].headers.get("Authorization"), "Bearer test-provider-token")
            finally:
                database.close()


if __name__ == "__main__":
    unittest.main()
