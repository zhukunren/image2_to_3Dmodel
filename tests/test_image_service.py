import base64
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from backend.config import Settings
from backend.context import AppContext
from backend.db.migrations import upgrade
from backend.object_storage import ObjectStorage
from backend.services.image_provider import ImageProviderClient, ImageProviderError
from backend.services.image_service import ImageService
from backend.storage import Database


class _Response:
    def __init__(self, body: bytes, content_type: str = "application/json"):
        self._body = body
        self.headers = type("Headers", (), {"get_content_type": lambda self: content_type})()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self, size=-1):
        return self._body if size < 0 else self._body[:size]


class ImageServiceTests(unittest.TestCase):
    def test_provider_result_is_persisted_as_owned_asset_and_usage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = f"sqlite:///{(root / 'image.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            context = AppContext(
                settings=Settings.from_env(root),
                database=database,
                object_storage=ObjectStorage(root=root / "objects"),
                extensions={
                    "image_provider": lambda payload: {
                        "data": [{
                            "id": "provider-image-1",
                            "b64_json": base64.b64encode(b"png-bytes").decode(),
                            "mime_type": "image/png",
                        }]
                    }
                },
            )
            database.upsert_user({"id": "tenant-a", "name": "Tenant A"})
            result = __import__("asyncio").run(ImageService(context).generate({"prompt": "a chair", "n": 1}, user_id="tenant-a"))
            item = result["data"][0]
            self.assertEqual(item["asset_id"], result["asset_ids"][0])
            self.assertEqual(item["download_url"], f"/api/assets/{item['asset_id']}/content")
            asset = database.get_asset(item["asset_id"], user_id="tenant-a")
            self.assertEqual(asset["bytes"], len(b"png-bytes"))
            self.assertEqual(context.object_storage.get(database.get_asset_storage_key(item["asset_id"], user_id="tenant-a"))[0], b"png-bytes")
            usage = database.get_usage("tenant-a")
            self.assertEqual(usage["operations"]["image"]["outputs"], 1)
            self.assertEqual(database.count_generation_history(user_id="tenant-a"), 1)
            database.close()

    def test_image_quota_is_checked_before_provider_call(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = f"sqlite:///{(root / 'quota.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            settings = replace(Settings.from_env(root), user_image_quota=1)
            called = []
            context = AppContext(settings=settings, database=database, object_storage=ObjectStorage(root=root / "objects"), extensions={"image_provider": lambda payload: called.append(payload) or {"data": []}})
            database.upsert_user({"id": "tenant-a", "name": "Tenant A"})
            database.record_usage("tenant-a", operation="image", status="succeeded", units=1, outputs=1)
            with self.assertRaisesRegex(RuntimeError, "image_quota_exceeded"):
                __import__("asyncio").run(ImageService(context).generate({"prompt": "another", "n": 1}, user_id="tenant-a"))
            self.assertEqual(called, [])
            database.close()


class ImageProviderTests(unittest.TestCase):
    def test_json_auth_and_multipart_request_are_bounded(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ",
            {
                "ENVIRONMENT": "development",
                "IMAGE2API_UPSTREAM_URL": "https://image.example.test",
                "IMAGE2API_UPSTREAM_TOKEN": "token-not-logged",
            },
            clear=False,
        ):
            settings = Settings.from_env(Path(directory))
            client = ImageProviderClient(settings)
            response = _Response(b'{"data":[]}', "application/json")
            with patch("backend.services.image_provider._OPENER.open", return_value=response) as opened:
                self.assertEqual(client({"prompt": "hello", "n": 1})["data"], [])
                request = opened.call_args.args[0]
                self.assertEqual(request.get_header("Authorization"), "Bearer token-not-logged")
                self.assertIn(b"response_format", request.data)
                client({"operation": "edit", "prompt": "cut", "n": 1, "image_files": [{"filename": "a.png", "bytes": b"raw"}]})
                edit_request = opened.call_args.args[0]
                self.assertIn(b'name="image"', edit_request.data)
                self.assertIn(b"raw", edit_request.data)

    def test_download_rejects_other_host_and_oversized_response(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            "os.environ", {"IMAGE2API_UPSTREAM_URL": "https://image.example.test"}, clear=False
        ):
            client = ImageProviderClient(Settings.from_env(Path(directory)))
            with self.assertRaisesRegex(ImageProviderError, "download_rejected"):
                client.fetch_image("https://evil.example.test/image.png")
            with patch(
                "backend.services.image_provider._OPENER.open",
                return_value=_Response(b"x" * (client.settings.max_image_response_bytes + 1), "image/png"),
            ):
                with self.assertRaisesRegex(ImageProviderError, "response_too_large"):
                    client.fetch_image("https://image.example.test/image.png")


if __name__ == "__main__":
    unittest.main()
