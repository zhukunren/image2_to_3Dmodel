import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend import main
from backend.object_storage import ObjectStorage
from backend.storage import Database


class ThreeDProviderTests(unittest.TestCase):
    def test_provider_status_and_download_url_are_normalized(self):
        normalized = main._normalize_three_d_provider_job(
            {
                "data": {
                    "task_id": "provider-123",
                    "state": "completed",
                    "percentage": 100,
                    "url": "https://provider.example/model.glb",
                }
            }
        )
        self.assertEqual(normalized["provider_job_id"], "provider-123")
        self.assertEqual(normalized["status"], "succeeded")
        self.assertEqual(normalized["progress"], 100)
        self.assertTrue(normalized["result"]["available"])
        self.assertEqual(normalized["result"]["download_url"], "https://provider.example/model.glb")

    def test_source_image_is_read_from_owned_object_without_exposing_key(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'provider.db').as_posix()}", encryption_key="test-key")
            storage = ObjectStorage(root=Path(directory) / "objects")
            db.upsert_user({"id": "user-provider"})
            storage.put("user-provider/source.png", b"png-bytes", content_type="image/png")
            asset = db.upsert_asset(
                {
                    "id": "source",
                    "kind": "image",
                    "mime_type": "image/png",
                    "storage_key": "user-provider/source.png",
                    "bytes": 9,
                },
                user_id="user-provider",
            )
            with patch.object(main, "database", db), patch.object(main, "object_storage", storage):
                source = main._three_d_provider_source_image("source", "user-provider", asset)
            self.assertEqual(source, "data:image/png;base64,cG5nLWJ5dGVz")
            self.assertNotIn("storage_key", asset)
            db.close()

    def test_provider_model_is_persisted_as_owned_glb_asset(self):
        class Headers:
            @staticmethod
            def get_content_type():
                return "model/gltf-binary"

        class Response:
            headers = Headers()

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            @staticmethod
            def read(_limit=-1):
                return b"glTF" + b"\x00" * 16

        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'model.db').as_posix()}", encryption_key="test-key")
            storage = ObjectStorage(root=Path(directory) / "objects")
            db.upsert_user({"id": "user-model"})
            with (
                patch.object(main, "database", db),
                patch.object(main, "object_storage", storage),
                patch.object(main, "THREE_D_PROVIDER_URL", "https://provider.example"),
                patch.object(main, "THREE_D_PROVIDER_TOKEN", "provider-token"),
                patch.object(main, "urlopen_no_redirect", lambda request, timeout: Response()),
            ):
                result = main._persist_three_d_provider_model(
                    {"available": True, "download_url": "https://provider.example/models/job.glb"},
                    "user-model",
                    "job-model",
                )
            self.assertEqual(result["asset_id"], "asset_model_job-model")
            self.assertEqual(result["download_url"], "/api/assets/asset_model_job-model/download")
            storage_key = db.get_asset_storage_key("asset_model_job-model", user_id="user-model")
            self.assertTrue(storage_key.startswith("user-model/"))
            self.assertEqual(storage.get(storage_key)[0][:4], b"glTF")
            db.close()


if __name__ == "__main__":
    unittest.main()
