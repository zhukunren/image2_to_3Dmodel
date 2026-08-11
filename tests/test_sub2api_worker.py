import asyncio
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from backend.config import Settings
from backend.context import AppContext
from backend.db.migrations import upgrade
from backend.object_storage import ObjectStorage
from backend.storage import Database
from backend.workers.contracts import JobRecord, JobSpec
from backend.workers.recovery import recover_stale_jobs
from backend.workers.serve import persist_worker_state
from backend.workers.sub2api import Sub2APIImportWorker


class Sub2APIWorkerTests(unittest.TestCase):
    def _context(self, directory: str) -> tuple[AppContext, Database]:
        url = f"sqlite:///{(Path(directory) / 'worker.db').as_posix()}"
        upgrade(url)
        database = Database(url, encryption_key="test-only-key", auto_initialize=False)
        settings = Settings.from_env(Path.cwd())
        return AppContext(settings=settings, database=database, object_storage=ObjectStorage(root=Path(directory) / "objects")), database

    def test_import_worker_persists_accounts_and_redacts_provider_result(self):
        with tempfile.TemporaryDirectory() as directory:
            context, database = self._context(directory)
            try:
                database.upsert_user({"id": "tenant-a", "role": "admin"})
                database.upsert_sub2api_server(
                    {"id": "server-a", "base_url": "https://provider.example", "api_key": "provider-secret"},
                    user_id="tenant-a",
                )
                database.upsert_sub2api_import_job(
                    {"id": "import-a", "server_id": "server-a", "account_ids": ["remote-a"], "status": "pending"},
                    user_id="tenant-a",
                )
                worker = Sub2APIImportWorker(context)
                with patch.object(
                    worker.service,
                    "import_accounts",
                    return_value={"accounts": [{"id": "remote-a", "email": "a@example.test", "access_token": "account-secret"}]},
                ):
                    result = asyncio.run(
                        worker(
                            JobSpec(
                                "import-a",
                                "sub2api_import",
                                payload={"id": "import-a", "job_id": "import-a", "server_id": "server-a", "user_id": "tenant-a", "account_ids": ["remote-a"]},
                            )
                        )
                    )
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["added"], 1)
                job = database.get_sub2api_import_job("import-a", user_id="tenant-a")
                self.assertEqual(job["status"], "completed")
                self.assertNotIn("account-secret", str(job))
                account = database.list_accounts(user_id="tenant-a")[0]
                self.assertNotIn("access_token", account)
                self.assertEqual(database.get_account_secret(account["id"], user_id="tenant-a"), "account-secret")
            finally:
                database.close()

    def test_recovery_marks_stale_sub2api_import_terminal(self):
        with tempfile.TemporaryDirectory() as directory:
            context, database = self._context(directory)
            try:
                database.upsert_user({"id": "tenant-a", "role": "admin"})
                database.upsert_sub2api_server(
                    {"id": "server-a", "base_url": "https://provider.example", "api_key": "provider-secret"},
                    user_id="tenant-a",
                )
                database.upsert_sub2api_import_job(
                    {"id": "import-stale", "server_id": "server-a", "account_ids": ["remote-a"], "status": "running"},
                    user_id="tenant-a",
                )
                # Make the lease older than the recovery cutoff without
                # reaching into process-local state.
                with database.session() as session:
                    from backend.storage import Sub2APIImportJob

                    item = session.get(Sub2APIImportJob, "import-stale")
                    item.updated_at = datetime.now(timezone.utc) - timedelta(hours=2)
                stats = recover_stale_jobs(database, timeout_seconds=60)
                self.assertEqual(stats["examined"], 1)
                self.assertEqual(stats["recovered"], 1)
                recovered = database.get_sub2api_import_job("import-stale", user_id="tenant-a")
                self.assertEqual(recovered["status"], "failed")
                self.assertEqual(recovered["error"], "worker_restarted")
            finally:
                database.close()

    def test_worker_state_callback_maps_queue_retry_to_pending(self):
        with tempfile.TemporaryDirectory() as directory:
            context, database = self._context(directory)
            try:
                database.upsert_user({"id": "tenant-a", "role": "admin"})
                database.upsert_sub2api_server(
                    {"id": "server-a", "base_url": "https://provider.example", "api_key": "provider-secret"},
                    user_id="tenant-a",
                )
                database.upsert_sub2api_import_job(
                    {"id": "import-state", "server_id": "server-a", "account_ids": ["remote-a"], "status": "running"},
                    user_id="tenant-a",
                )
                persist_worker_state(
                    context,
                    JobRecord(
                        id="import-state",
                        kind="sub2api_import",
                        status="queued",
                        owner_id="tenant-a",
                        metadata={"server_id": "server-a"},
                        error="remote_request_failed",
                    ),
                )
                pending = database.get_sub2api_import_job("import-state", user_id="tenant-a")
                self.assertEqual(pending["status"], "pending")
                self.assertEqual(pending["error"], "remote_request_failed")
            finally:
                database.close()

    def test_context_factory_wires_local_executor_to_sub2api_handler(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'factory.db').as_posix()}"
            with patch.dict(
                os.environ,
                {
                    "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                    "DATABASE_URL": url,
                    "IMAGE2_QUEUE_BACKEND": "inprocess",
                    "IMAGE2_DATA_DIR": directory,
                    "IMAGE2_STORAGE_DIR": str(Path(directory) / "objects"),
                },
                clear=False,
            ):
                upgrade(url)
                settings = Settings.from_env(Path.cwd())
                database = Database(url, encryption_key="test-only-key", auto_initialize=False)
                context = AppContext.from_settings(
                    settings,
                    database=database,
                    object_storage=ObjectStorage(root=Path(directory) / "objects"),
                    initialize_database=False,
                )
                async def scenario() -> str:
                    try:
                        database.upsert_user({"id": "tenant-a", "role": "admin"})
                        database.upsert_sub2api_server(
                            {"id": "server-a", "base_url": "https://provider.example", "api_key": "provider-secret"},
                            user_id="tenant-a",
                        )
                        with patch.object(
                            context.sub2api_service,
                            "import_accounts",
                            return_value={"accounts": [{"id": "remote-a", "access_token": "account-secret"}]},
                        ):
                            job = context.sub2api_service.start_import("server-a", ["remote-a"], "tenant-a")
                            status = "pending"
                            for _ in range(50):
                                current = context.sub2api_service.get_import(job["id"], "tenant-a")
                                status = str(current["status"] if current else "missing")
                                if status in {"completed", "failed"}:
                                    break
                                await asyncio.sleep(0.01)
                            return status
                    finally:
                        await context.task_executor.shutdown()
                        context.close()

                self.assertEqual(asyncio.run(scenario()), "completed")


if __name__ == "__main__":
    unittest.main()
