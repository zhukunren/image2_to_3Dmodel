import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_modular_app
from backend.context import AppContext
from backend.object_storage import ObjectStorage
from backend.config import Settings
from backend.db.migrations import upgrade
from backend.storage import Database


class Sub2APIPersistenceTests(unittest.TestCase):
    def test_server_credentials_and_import_jobs_are_tenant_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'sub2api.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            try:
                database.upsert_user({"id": "admin-a", "role": "admin"})
                database.upsert_user({"id": "admin-b", "role": "admin"})
                server = database.upsert_sub2api_server(
                    {"id": "server-a", "name": "demo", "base_url": "https://provider.example", "api_key": "secret"},
                    user_id="admin-a",
                )
                self.assertNotIn("api_key", server)
                self.assertTrue(server["has_api_key"])
                self.assertEqual(database.get_sub2api_server_secret("server-a", user_id="admin-a"), "secret")
                self.assertIsNone(database.get_sub2api_server("server-a", user_id="admin-b"))

                job = database.upsert_sub2api_import_job(
                    {"id": "import-a", "server_id": "server-a", "account_ids": ["remote-1"], "status": "pending", "idempotency_key": "request-1"},
                    user_id="admin-a",
                )
                self.assertEqual(job["status"], "pending")
                self.assertEqual(database.get_sub2api_import_job_by_idempotency("request-1", user_id="admin-a")["id"], "import-a")
                self.assertIsNone(database.get_sub2api_import_job("import-a", user_id="admin-b"))
            finally:
                database.close()

    def test_modular_router_persists_server_and_import_contract(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ",
            {
                "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                "IMAGE2_ADMIN_TOKEN": "admin-token",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_DATA_DIR": directory,
                "IMAGE2_STORAGE_DIR": str(Path(directory) / "objects"),
            },
            clear=False,
        ):
            settings = Settings.from_env(Path.cwd())
            url = f"sqlite:///{(Path(directory) / 'modular.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            context = AppContext(settings=settings, database=database, object_storage=ObjectStorage(root=Path(directory) / "objects"))
            app = create_modular_app(context)
            with TestClient(app) as client:
                headers = {"Authorization": "Bearer admin-token"}
                created = client.post(
                    "/api/sub2api/servers",
                    headers=headers,
                    json={"id": "server-http", "base_url": "https://provider.example", "api_key": "secret"},
                )
                self.assertEqual(created.status_code, 200)
                self.assertNotIn("api_key", created.json()["server"])
                imported = client.post(
                    "/api/sub2api/servers/server-http/import",
                    headers={**headers, "Idempotency-Key": "http-request-1"},
                    json={"account_ids": ["remote-1"]},
                )
                self.assertEqual(imported.status_code, 200)
                self.assertEqual(imported.json()["job"]["status"], "pending")

    def test_admin_migration_endpoint_rejects_paths_outside_data_dir(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ",
            {
                "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                "IMAGE2_ADMIN_TOKEN": "admin-token",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_DATA_DIR": directory,
                "IMAGE2_STORAGE_DIR": str(Path(directory) / "objects"),
            },
            clear=False,
        ):
            settings = Settings.from_env(Path.cwd())
            url = f"sqlite:///{(Path(directory) / 'admin.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            context = AppContext(settings=settings, database=database, object_storage=ObjectStorage(root=Path(directory) / "objects"))
            app = create_modular_app(context)
            outside = str(Path(directory).parent / "not-allowed.json")
            with TestClient(app) as client:
                response = client.post(
                    "/api/admin/migrate-json",
                    headers={"Authorization": "Bearer admin-token"},
                    json={"source": outside, "dry_run": True},
                )
            self.assertEqual(response.status_code, 400)
            self.assertEqual(response.json()["detail"]["code"], "migration_source_not_allowed")


if __name__ == "__main__":
    unittest.main()
