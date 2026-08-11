import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from backend.object_storage import ObjectStorage
from backend.storage import Database


class AssetLifecycleTests(unittest.TestCase):
    def test_legacy_migration_creates_target_user_before_foreign_key_rows(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'migration.db').as_posix()}", encryption_key="test-key")
            report = db.import_legacy_state({"works": [{"id": "legacy-work", "title": "Imported"}]}, user_id="legacy_admin")
            self.assertEqual(report.works, 1)
            self.assertIsNotNone(db.get_user("legacy_admin"))
            self.assertEqual(db.get_work("legacy-work", user_id="legacy_admin")["title"], "Imported")
            db.close()

    def test_legacy_migration_imports_cyclic_work_asset_references(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'cyclic.db').as_posix()}", encryption_key="test-key")
            report = db.import_legacy_state(
                {
                    "works": [{"id": "legacy-work", "asset_id": "legacy-asset"}],
                    "assets": [{"id": "legacy-asset", "work_id": "legacy-work", "kind": "image"}],
                },
                user_id="legacy_admin",
            )
            self.assertEqual(report.works, 1)
            self.assertEqual(report.assets, 1)
            self.assertEqual(db.get_work("legacy-work", user_id="legacy_admin")["asset_id"], "legacy-asset")
            self.assertEqual(db.get_asset("legacy-asset", user_id="legacy_admin")["work_id"], "legacy-work")
            db.close()

    def test_asset_history_and_job_creation_return_timestamps_and_retry_clears_completion(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'timestamps.db').as_posix()}", encryption_key="test-key")
            db.upsert_user({"id": "user-time"})
            asset = db.upsert_asset({"id": "asset-time", "kind": "image", "bytes": 4}, user_id="user-time")
            history = db.upsert_generation_history({"id": "history-time", "type": "image", "status": "completed"}, user_id="user-time")
            queued = db.upsert_three_d_job({"id": "job-time", "status": "queued", "source_asset_id": "asset-time"}, user_id="user-time")
            failed = db.upsert_three_d_job({"id": "job-time", "status": "failed", "error": "provider_down"}, user_id="user-time")
            retried = db.upsert_three_d_job({"id": "job-time", "status": "queued", "error": None}, user_id="user-time")
            self.assertIsNotNone(asset["created_at"])
            self.assertIsNotNone(history["created_at"])
            self.assertIsNotNone(queued["created_at"])
            self.assertIsNotNone(failed["completed_at"])
            self.assertIsNone(retried["completed_at"])
            self.assertIsNotNone(retried["updated_at"])
            self.assertIsNotNone(db.delete_generation_history("history-time", user_id="user-time"))
            db.close()

    def test_asset_delete_is_tenant_scoped_and_reference_protected(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'assets.db').as_posix()}", encryption_key="test-key")
            db.upsert_user({"id": "user-a"})
            db.upsert_user({"id": "user-b"})

            asset = db.upsert_asset(
                {
                    "id": "asset-a",
                    "kind": "image",
                    "mime_type": "image/png",
                    "bytes": 4,
                    "storage_key": "user-a/asset-a.png",
                },
                user_id="user-a",
            )
            self.assertNotIn("storage_key", asset)
            self.assertIsNone(db.get_asset("asset-a", user_id="user-b"))

            db.upsert_work({"id": "work-a", "asset_id": "asset-a"}, user_id="user-a")
            blocked = db.delete_asset("asset-a", user_id="user-a")
            self.assertFalse(blocked["deleted"])
            self.assertEqual(blocked["references"]["works"], ["work-a"])

            db.delete_work("work-a", user_id="user-a")
            deleted = db.delete_asset("asset-a", user_id="user-a")
            self.assertTrue(deleted["deleted"])
            self.assertIsNone(db.get_asset("asset-a", user_id="user-a"))
            db.close()

    def test_local_object_storage_lists_and_deletes_owned_key(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = ObjectStorage(root=directory)
            self.assertEqual(storage.health_check()["healthy"], True)
            storage.put("user-a/asset-a.png", b"data", content_type="image/png")
            storage.put("user-b/asset-b.png", b"data", content_type="image/png")
            self.assertEqual(storage.list_keys("user-a/"), ["user-a/asset-a.png"])
            storage.delete("user-a/asset-a.png")
            self.assertFalse(storage.exists("user-a/asset-a.png"))
            self.assertTrue(storage.exists("user-b/asset-b.png"))

    def test_s3_object_storage_health_probe_redacts_provider_errors(self):
        storage = object.__new__(ObjectStorage)
        storage.backend = "s3"
        storage.bucket = "test-bucket"
        storage._client = Mock()
        storage._client.head_bucket.side_effect = RuntimeError("credential should not escape")
        result = storage.health_check(timeout_seconds=1)
        self.assertEqual(result, {"healthy": False, "backend": "s3", "error": "storage_unavailable", "timeout_seconds": 1.0})
        storage._client.head_bucket.assert_called_once_with(Bucket="test-bucket")


if __name__ == "__main__":
    unittest.main()
