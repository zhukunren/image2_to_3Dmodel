import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

from backend.db.models import Account, Base, GenerationHistory, ThreeDJob, User, UsageEvent
from backend.db.repositories.accounts import AccountRepository
from backend.db.repositories.assets import AssetRepository
from backend.db.repositories.history import HistoryRepository
from backend.db.repositories.jobs import JobRepository
from backend.db.repositories.sub2api import Sub2APIRepository
from backend.db.repositories.works import WorkRepository
from backend.db.repositories.users import UserRepository
from backend.storage import Database


class DbModelBoundaryTests(unittest.TestCase):
    def test_storage_exports_the_canonical_model_registry(self):
        from backend.storage import Base as StorageBase
        from backend.storage import ThreeDJob as StorageThreeDJob
        from backend.storage import User as StorageUser

        self.assertIs(StorageBase, Base)
        self.assertIs(StorageUser, User)
        self.assertIs(StorageThreeDJob, ThreeDJob)
        self.assertIn("users", Base.metadata.tables)
        self.assertIn("three_d_jobs", Base.metadata.tables)
        self.assertIn("uq_three_d_jobs_user_idempotency", {constraint.name for constraint in ThreeDJob.__table__.constraints})

    def test_user_repository_uses_injected_session_and_preserves_contract(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            repository = UserRepository(database)
            created = repository.upsert(
                {
                    "id": "tenant-a",
                    "email": "OWNER@EXAMPLE.TEST",
                    "metadata": {"token": "must-not-persist", "plan": "pro"},
                }
            )
            self.assertEqual(created["email"], "owner@example.test")
            self.assertEqual(created["metadata"], {"plan": "pro"})
            self.assertEqual(repository.get("tenant-a")["id"], "tenant-a")
            self.assertEqual(repository.get_by_email("owner@example.test")["id"], "tenant-a")

            token = "hashed-session-token"
            repository.create_session(token, "tenant-a", datetime.now(timezone.utc) + timedelta(minutes=1))
            self.assertEqual(repository.get_session_user_id(token), "tenant-a")
            repository.revoke_session(token)
            self.assertIsNone(repository.get_session_user_id(token))
        finally:
            database.close()

    def test_work_repository_queries_directly_and_enforces_tenant_scope(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            database.upsert_user({"id": "tenant-a"})
            database.upsert_user({"id": "tenant-b"})
            repository = WorkRepository(database)
            with patch.object(database, "upsert_work", side_effect=AssertionError("facade should not be used")), patch.object(
                database, "list_works", side_effect=AssertionError("facade should not be used")
            ):
                created = repository.upsert(
                    {
                        "id": "work-a",
                        "title": "Chair",
                        "prompt": "A studio chair",
                        "favorite": True,
                        "metadata": {"token": "must-not-persist", "category": "furniture"},
                    },
                    user_id="tenant-a",
                )
                self.assertEqual(created["user_id"], "tenant-a")
                self.assertEqual(created["metadata"], {"category": "furniture"})
            repository.upsert({"id": "work-b", "title": "Other"}, user_id="tenant-b")
            self.assertEqual(repository.count(user_id="tenant-a"), 1)
            self.assertEqual(repository.list(user_id="tenant-a", favorite=True)[0]["id"], "work-a")
            self.assertIsNone(repository.get("work-b", user_id="tenant-a"))
            with self.assertRaises(PermissionError):
                repository.upsert({"id": "work-b", "title": "Hijack"}, user_id="tenant-a")
            self.assertIsNone(repository.delete("work-a", user_id="tenant-b"))
            self.assertIsNotNone(repository.delete("work-a", user_id="tenant-a"))
        finally:
            database.close()

    def test_account_repository_keeps_credentials_encrypted_and_tenant_scoped(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            database.upsert_user({"id": "tenant-a"})
            database.upsert_user({"id": "tenant-b"})
            repository = AccountRepository(database)
            facade_methods = (
                "list_accounts",
                "get_account",
                "upsert_account",
                "delete_account",
                "get_account_secret",
                "find_account_by_secret",
            )
            with patch.multiple(
                database,
                **{name: Mock(side_effect=AssertionError("facade should not be used")) for name in facade_methods},
            ):
                public = repository.upsert(
                    {
                        "id": "account-a",
                        "email": "owner@example.test",
                        "access_token": "access-secret",
                        "refresh_token": "refresh-secret",
                        "metadata": {"token": "must-not-persist", "region": "cn"},
                    },
                    user_id="tenant-a",
                )
                self.assertTrue(public["has_access_token"])
                self.assertTrue(public["has_refresh_token"])
                self.assertNotIn("access-secret", str(public))
                self.assertEqual(public["metadata"], {"region": "cn"})
                self.assertEqual(repository.list(user_id="tenant-a")[0]["id"], "account-a")
                self.assertEqual(repository.get("account-a", user_id="tenant-a")["id"], "account-a")
                self.assertIsNone(repository.get("account-a", user_id="tenant-b"))
                self.assertEqual(repository.secret("account-a", user_id="tenant-a"), "access-secret")
                self.assertEqual(repository.secret("account-a", kind="refresh", user_id="tenant-a"), "refresh-secret")
                self.assertIsNone(repository.secret("account-a", user_id="tenant-b"))
                self.assertEqual(repository.find_by_secret("access-secret", user_id="tenant-a")["id"], "account-a")
                self.assertIsNone(repository.find_by_secret("access-secret", user_id="tenant-b"))

            with database.session() as session:
                row = session.get(Account, "account-a")
                self.assertNotEqual(row.access_token_encrypted, "access-secret")
                self.assertNotEqual(row.refresh_token_encrypted, "refresh-secret")
            updated = repository.upsert({"id": "account-a", "status": "正常", "metadata": {"region": "us"}}, user_id="tenant-a")
            self.assertEqual(updated["metadata"], {"region": "us"})
            self.assertEqual(repository.secret("account-a", user_id="tenant-a"), "access-secret")
            self.assertIsNone(repository.delete("account-a", user_id="tenant-b"))
            self.assertIsNotNone(repository.delete("account-a", user_id="tenant-a"))
        finally:
            database.close()

    def test_asset_repository_queries_metadata_directly_and_keeps_delete_helper(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            database.upsert_user({"id": "tenant-a"})
            database.upsert_user({"id": "tenant-b"})
            repository = AssetRepository(database)
            facade_methods = (
                "list_assets",
                "count_assets",
                "get_asset",
                "get_asset_storage_key",
                "asset_references",
                "upsert_asset",
                "list_storage_keys",
                "asset_usage",
            )
            with patch.multiple(
                database,
                **{name: Mock(side_effect=AssertionError("facade should not be used")) for name in facade_methods},
            ):
                public = repository.upsert(
                    {
                        "id": "asset-a",
                        "kind": "image",
                        "mime_type": "image/png",
                        "bytes": 123,
                        "storage_key": "tenant-a/asset-a.png",
                        "metadata": {"token": "must-not-persist", "source": "upload"},
                    },
                    user_id="tenant-a",
                )
                self.assertEqual(public["user_id"], "tenant-a")
                self.assertEqual(public["metadata"], {"source": "upload"})
                self.assertNotIn("storage_key", public)
                self.assertEqual(repository.count(user_id="tenant-a"), 1)
                self.assertEqual(repository.list(user_id="tenant-a")[0]["id"], "asset-a")
                self.assertEqual(repository.get("asset-a", user_id="tenant-a")["id"], "asset-a")
                self.assertIsNone(repository.get("asset-a", user_id="tenant-b"))
                self.assertEqual(repository.storage_key("asset-a", user_id="tenant-a"), "tenant-a/asset-a.png")
                self.assertIsNone(repository.storage_key("asset-a", user_id="tenant-b"))
                self.assertEqual(repository.usage("tenant-a"), (1, 123))
                self.assertEqual(repository.live_storage_keys(user_id="tenant-a"), {"tenant-a/asset-a.png"})

            database.upsert_work({"id": "work-a", "asset_id": "asset-a"}, user_id="tenant-a")
            self.assertEqual(repository.references("asset-a", user_id="tenant-a")["works"], ["work-a"])
            self.assertEqual(repository.references("asset-a", user_id="tenant-b")["works"], [])
            with patch.object(database, "delete_asset", return_value={"deleted": True}) as helper:
                self.assertEqual(repository.delete("asset-a", user_id="tenant-a"), {"deleted": True})
                helper.assert_called_once_with("asset-a", user_id="tenant-a")
        finally:
            database.close()

    def test_history_repository_queries_history_and_usage_directly(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            database.upsert_user({"id": "tenant-a"})
            database.upsert_user({"id": "tenant-b"})
            repository = HistoryRepository(database)
            facade_methods = (
                "list_generation_history",
                "count_generation_history",
                "upsert_generation_history",
                "delete_generation_history",
                "get_usage",
                "record_usage",
            )
            with patch.multiple(
                database,
                **{name: Mock(side_effect=AssertionError("facade should not be used")) for name in facade_methods},
            ):
                created = repository.upsert(
                    {
                        "id": "history-a",
                        "type": "image",
                        "status": "completed",
                        "prompt": "A chair",
                        "metadata": {"access_token": "must-not-persist", "model": "gpt-image-2"},
                    },
                    user_id="tenant-a",
                )
                self.assertEqual(created["user_id"], "tenant-a")
                self.assertEqual(created["metadata"], {"model": "gpt-image-2"})
                self.assertEqual(repository.list(user_id="tenant-a", status="completed")[0]["id"], "history-a")
                self.assertEqual(repository.count(user_id="tenant-a", history_type="image"), 1)
                self.assertEqual(repository.get("history-a", user_id="tenant-a")["id"], "history-a")
                self.assertIsNone(repository.get("history-a", user_id="tenant-b"))
                success = repository.record_usage(
                    "tenant-a",
                    operation="image",
                    status="success",
                    outputs=2,
                    bytes=2048,
                    metadata={"access_token": "must-not-persist", "model": "gpt-image-2"},
                )
                failure = repository.record_usage("tenant-a", operation="image", status="failed", error_code="provider_down")
                self.assertEqual(success["status"], "succeeded")
                self.assertEqual(success["metadata"], {"model": "gpt-image-2"})
                self.assertEqual(failure["status"], "failed")
                summary = repository.usage("tenant-a")
                self.assertEqual(summary["requests"], 2)
                self.assertEqual(summary["succeeded"], 1)
                self.assertEqual(summary["failed"], 1)
                self.assertEqual(summary["outputs"], 2)
                self.assertEqual(summary["bytes"], 2048)
                self.assertEqual(summary["operations"]["image"]["failed"], 1)
            self.assertIsNone(repository.delete("history-a", user_id="tenant-b"))
            self.assertIsNotNone(repository.delete("history-a", user_id="tenant-a"))
            with database.session() as session:
                self.assertIsNone(session.get(GenerationHistory, "history-a"))
                self.assertEqual(session.query(UsageEvent).count(), 2)
        finally:
            database.close()

    def test_job_repository_reads_directly_and_keeps_transition_helpers(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            database.upsert_user({"id": "tenant-a"})
            database.upsert_user({"id": "tenant-b"})
            database.upsert_three_d_job(
                {"id": "job-a", "status": "queued", "idempotency_key": "key-a", "prompt": "chair"},
                user_id="tenant-a",
            )
            database.upsert_three_d_job(
                {"id": "job-b", "status": "running", "idempotency_key": "key-b", "prompt": "table"},
                user_id="tenant-b",
            )
            repository = JobRepository(database)
            facade_methods = ("get_three_d_job", "get_three_d_job_by_idempotency", "list_three_d_jobs")
            with patch.multiple(
                database,
                **{name: Mock(side_effect=AssertionError("facade should not be used")) for name in facade_methods},
            ):
                self.assertEqual(repository.get("job-a", user_id="tenant-a")["id"], "job-a")
                self.assertIsNone(repository.get("job-b", user_id="tenant-a"))
                self.assertEqual(repository.get_by_idempotency("key-a", user_id="tenant-a")["id"], "job-a")
                self.assertIsNone(repository.get_by_idempotency("key-b", user_id="tenant-a"))
                self.assertEqual(repository.list(statuses={"queued"})[0]["id"], "job-a")

            # Transition writes intentionally remain on the facade so its row
            # lock and terminal-state-wins behavior stays unchanged.
            with patch.object(database, "upsert_three_d_job", return_value={"id": "job-a"}) as upsert_helper:
                self.assertEqual(repository.upsert({"id": "job-a"}, user_id="tenant-a")["id"], "job-a")
                upsert_helper.assert_called_once_with({"id": "job-a"}, user_id="tenant-a")
        finally:
            database.close()

    def test_sub2api_repository_reads_directly_with_tenant_filters(self):
        database = Database("sqlite:///:memory:", encryption_key="test-only-key")
        try:
            database.upsert_user({"id": "tenant-a"})
            database.upsert_user({"id": "tenant-b"})
            database.upsert_sub2api_server(
                {"id": "server-a", "name": "A", "base_url": "https://a.example.test"}, user_id="tenant-a"
            )
            database.upsert_sub2api_server(
                {"id": "server-b", "name": "B", "base_url": "https://b.example.test"}, user_id="tenant-b"
            )
            database.upsert_sub2api_import_job(
                {
                    "id": "import-a",
                    "server_id": "server-a",
                    "status": "pending",
                    "idempotency_key": "import-key-a",
                    "account_ids": ["account-1"],
                },
                user_id="tenant-a",
            )
            database.upsert_sub2api_import_job(
                {
                    "id": "import-b",
                    "server_id": "server-b",
                    "status": "running",
                    "idempotency_key": "import-key-b",
                },
                user_id="tenant-b",
            )
            repository = Sub2APIRepository(database)
            facade_methods = (
                "list_sub2api_servers",
                "get_sub2api_server",
                "get_active_sub2api_import_job",
                "get_latest_sub2api_import_job",
                "get_sub2api_import_job",
                "get_sub2api_import_job_by_idempotency",
            )
            with patch.multiple(
                database,
                **{name: Mock(side_effect=AssertionError("facade should not be used")) for name in facade_methods},
            ):
                self.assertEqual(repository.list_servers("tenant-a")[0]["id"], "server-a")
                self.assertIsNone(repository.get_server("server-b", "tenant-a"))
                self.assertEqual(repository.get_server("server-a", "tenant-a")["id"], "server-a")
                self.assertEqual(repository.active_import("server-a", "tenant-a")["job_id"], "import-a")
                self.assertEqual(repository.latest_import("server-a", "tenant-a")["id"], "import-a")
                self.assertEqual(repository.get_import("import-a", "tenant-a")["id"], "import-a")
                self.assertIsNone(repository.get_import("import-b", "tenant-a"))
                self.assertEqual(repository.get_import_by_idempotency("import-key-a", "tenant-a")["id"], "import-a")
                self.assertIsNone(repository.get_import_by_idempotency("import-key-b", "tenant-a"))
        finally:
            database.close()


if __name__ == "__main__":
    unittest.main()
