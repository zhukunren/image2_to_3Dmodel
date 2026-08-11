import unittest

from backend.db.repositories.assets import AssetRepository
from backend.db.repositories.history import HistoryRepository
from backend.db.repositories.works import WorkRepository
from backend.storage import Database


class TenantReferenceIsolationTests(unittest.TestCase):
    def setUp(self):
        self.database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        self.database.upsert_user({"id": "tenant-a"})
        self.database.upsert_user({"id": "tenant-b"})

    def tearDown(self):
        self.database.close()

    def test_work_asset_reference_is_tenant_scoped_in_repository_and_facade(self):
        self.database.upsert_asset({"id": "asset-b"}, user_id="tenant-b")

        with self.assertRaises(PermissionError):
            WorkRepository(self.database).upsert(
                {"id": "work-a", "asset_id": "asset-b"}, user_id="tenant-a"
            )
        with self.assertRaises(PermissionError):
            self.database.upsert_work(
                {"id": "work-a-facade", "asset_id": "asset-b"}, user_id="tenant-a"
            )
        with self.assertRaises(ValueError):
            WorkRepository(self.database).upsert(
                {"id": "work-missing", "asset_id": "asset-missing"}, user_id="tenant-a"
            )

    def test_asset_work_reference_is_tenant_scoped(self):
        self.database.upsert_work({"id": "work-b"}, user_id="tenant-b")

        with self.assertRaises(PermissionError):
            AssetRepository(self.database).upsert(
                {"id": "asset-a", "work_id": "work-b"}, user_id="tenant-a"
            )
        with self.assertRaises(PermissionError):
            self.database.upsert_asset(
                {"id": "asset-a-facade", "work_id": "work-b"}, user_id="tenant-a"
            )
        with self.assertRaises(ValueError):
            AssetRepository(self.database).upsert(
                {"id": "asset-missing", "work_id": "work-missing"}, user_id="tenant-a"
            )

    def test_history_references_cannot_cross_tenant(self):
        self.database.upsert_work({"id": "work-b"}, user_id="tenant-b")
        self.database.upsert_asset({"id": "asset-b"}, user_id="tenant-b")
        repository = HistoryRepository(self.database)

        with self.assertRaises(PermissionError):
            repository.upsert(
                {"id": "history-work", "work_id": "work-b"}, user_id="tenant-a"
            )
        with self.assertRaises(PermissionError):
            repository.upsert(
                {"id": "history-asset", "source_asset_id": "asset-b"}, user_id="tenant-a"
            )
        with self.assertRaises(PermissionError):
            self.database.upsert_generation_history(
                {"id": "history-facade", "work_id": "work-b"}, user_id="tenant-a"
            )
        with self.assertRaises(ValueError):
            repository.upsert(
                {"id": "history-missing", "source_asset_id": "asset-missing"}, user_id="tenant-a"
            )

    def test_three_d_source_asset_is_tenant_scoped(self):
        self.database.upsert_asset({"id": "asset-b"}, user_id="tenant-b")

        with self.assertRaises(PermissionError):
            self.database.upsert_three_d_job(
                {"id": "job-cross-tenant", "source_asset_id": "asset-b"}, user_id="tenant-a"
            )
        with self.assertRaises(ValueError):
            self.database.upsert_three_d_job(
                {"id": "job-missing", "source_asset_id": "asset-missing"}, user_id="tenant-a"
            )


if __name__ == "__main__":
    unittest.main()
