import tempfile
import time
import base64
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.app import create_modular_app
from backend.context import AppContext
from backend.db.migrations import upgrade
from backend.object_storage import ObjectStorage
from backend.storage import Database
from backend.config import Settings


class ModularRuntimeTests(unittest.TestCase):
    def test_production_liveness_probe_is_reachable_before_proxy_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = f"sqlite:///{(root / 'liveness.db').as_posix()}"
            with patch.dict(
                "os.environ",
                {
                    "ENVIRONMENT": "development",
                    "IMAGE2_QUEUE_BACKEND": "inprocess",
                    "IMAGE2_DATA_DIR": directory,
                    "IMAGE2_STORAGE_DIR": str(root / "objects"),
                },
                clear=False,
            ):
                upgrade(url)
            with patch.dict(
                "os.environ",
                {
                    "ENVIRONMENT": "production",
                    "DATABASE_URL": url,
                    "IMAGE2_ALLOW_SQLITE_PRODUCTION": "true",
                    "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                    "IMAGE2_QUEUE_BACKEND": "inprocess",
                    "IMAGE2_ALLOW_INPROCESS_WORKERS": "true",
                    "IMAGE2_DATA_DIR": directory,
                    "IMAGE2_STORAGE_DIR": str(root / "objects"),
                    "IMAGE2_REQUIRE_HTTPS": "true",
                },
                clear=False,
            ):
                settings = Settings.from_env(root)
                database = Database(url, encryption_key="test-only-key", auto_initialize=False)
                context = AppContext.from_settings(
                    settings,
                    database=database,
                    object_storage=ObjectStorage(root=root / "objects"),
                    initialize_database=False,
                )
                app = create_modular_app(context)
                with TestClient(app) as client:
                    self.assertEqual(client.get("/health/live").status_code, 200)
                    self.assertEqual(client.get("/").status_code, 400)

    def test_modular_image_generation_uses_injected_provider_and_asset_store(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ",
            {
                "ENVIRONMENT": "development",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_DATA_DIR": directory,
                "IMAGE2_STORAGE_DIR": str(Path(directory) / "objects"),
            },
            clear=False,
        ):
            url = f"sqlite:///{(Path(directory) / 'modular-image.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            context = AppContext.from_settings(
                Settings.from_env(Path.cwd()),
                database=database,
                object_storage=ObjectStorage(root=Path(directory) / "objects"),
                initialize_database=False,
            )
            fake = lambda payload: {"data": [{"b64_json": base64.b64encode(b"generated-png").decode(), "mime_type": "image/png"}]}
            context.extensions["image_provider"] = fake
            context.extensions["image_provider_client"] = fake
            app = create_modular_app(context)
            with TestClient(app) as client:
                registered = client.post("/api/auth/register", json={"email": "image@example.test", "password": "password-123"})
                self.assertEqual(registered.status_code, 200, registered.text)
                headers = {"Authorization": f"Bearer {registered.json()['access_token']}"}
                response = client.post("/v1/images/generations", headers=headers, json={"prompt": "a chair"})
                self.assertEqual(response.status_code, 200, response.text)
                item = response.json()["data"][0]
                self.assertTrue(item["asset_id"])
                self.assertEqual(database.count_assets(user_id=registered.json()["user"]["id"]), 1)

    def test_modular_three_d_job_reaches_database_terminal_state(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ",
            {
                "ENVIRONMENT": "development",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_DATA_DIR": directory,
                "IMAGE2_STORAGE_DIR": str(Path(directory) / "objects"),
            },
            clear=False,
        ):
            url = f"sqlite:///{(Path(directory) / 'modular.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            context = AppContext.from_settings(
                Settings.from_env(Path.cwd()),
                database=database,
                object_storage=ObjectStorage(root=Path(directory) / "objects"),
                initialize_database=False,
            )
            app = create_modular_app(context)
            with TestClient(app) as client:
                registered = client.post(
                    "/api/auth/register",
                    json={"email": "modular@example.test", "password": "password-123"},
                )
                self.assertEqual(registered.status_code, 200, registered.text)
                token = registered.json()["access_token"]
                headers = {"Authorization": f"Bearer {token}"}
                created = client.post("/api/three-d/jobs", headers=headers, json={"id": "modular-job", "prompt": "test"})
                self.assertEqual(created.status_code, 200, created.text)
                for _ in range(40):
                    current = client.get("/api/three-d/jobs/modular-job", headers=headers).json()["job"]
                    if current["status"] == "succeeded":
                        break
                    time.sleep(0.005)
                self.assertEqual(current["status"], "succeeded")
                self.assertEqual(client.get("/api/health").status_code, 200)


if __name__ == "__main__":
    unittest.main()
