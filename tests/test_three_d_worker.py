import asyncio
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.config import Settings
from backend.context import AppContext
from backend.db.migrations import upgrade
from backend.object_storage import ObjectStorage
from backend.services.three_d_provider import ThreeDProviderService
from backend.storage import Database
from backend.workers.compat_registry import create_registry
from backend.workers.contracts import JobRecord
from backend.workers.serve import persist_worker_state


class ThreeDWorkerServiceTests(unittest.TestCase):
    def _context(self, directory: str) -> AppContext:
        root = Path(directory)
        with patch.dict(
            "os.environ",
            {
                "ENVIRONMENT": "development",
                "THREE_D_PROVIDER_URL": "https://provider.example",
                "IMAGE2_PROVIDER_ALLOWED_HOSTS": "provider.example",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_DATA_DIR": directory,
                "IMAGE2_STORAGE_DIR": str(root / "objects"),
            },
            clear=False,
        ):
            settings = Settings.from_env(root)
        url = f"sqlite:///{(root / 'worker.db').as_posix()}"
        upgrade(url)
        database = Database(url, encryption_key="test-only-key", auto_initialize=False)
        database.upsert_user({"id": "worker-user"})
        return AppContext(
            settings=settings,
            database=database,
            object_storage=ObjectStorage(root=root / "objects"),
        )

    def test_registry_builds_migrated_3d_handlers_without_legacy_import(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            registry = create_registry(context)
            self.assertEqual(
                registry.kinds(),
                ("sub2api_import", "three_d", "three_d_legacy_simulation", "three_d_provider", "three_d_simulation"),
            )
            self.assertNotIn("backend.legacy_app", registry.resolve("three_d_provider").__module__)
            context.close()

    def test_provider_normalization_and_poll_persist_sql_state(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            service = ThreeDProviderService(context)
            context.database.upsert_three_d_job(
                {"id": "job-provider", "status": "queued", "prompt": "demo"},
                user_id="worker-user",
            )
            responses = iter(
                [
                    {
                        "data": {
                            "task_id": "provider-1",
                            "state": "completed",
                            "percentage": 100,
                        }
                    }
                ]
            )
            try:
                with patch.object(service, "request", lambda *_args, **_kwargs: next(responses)):
                    result = asyncio.run(service.poll_job("job-provider", "worker-user", "provider-1"))
                self.assertEqual(result["status"], "succeeded")
                history = context.database.list_generation_history(user_id="worker-user", limit=10)
                self.assertEqual(history[0]["status"], "succeeded")
            finally:
                context.close()

    def test_provider_immediate_terminal_response_does_not_require_remote_job_id(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            context.database.upsert_asset(
                {
                    "id": "source",
                    "kind": "image",
                    "mime_type": "image/png",
                    "storage_key": "worker-user/source.png",
                    "bytes": 9,
                },
                user_id="worker-user",
            )
            context.object_storage.put("worker-user/source.png", b"png-bytes", content_type="image/png")
            service = ThreeDProviderService(context)
            context.database.upsert_three_d_job(
                {"id": "job-immediate", "status": "queued", "source_asset_id": "source", "idempotency_key": "idem-1"},
                user_id="worker-user",
            )
            with patch.object(
                service,
                "request",
                lambda *_args, **_kwargs: {"status": "failed", "message": "provider rejected"},
            ):
                result = asyncio.run(service.submit_job(context.database.get_three_d_job("job-immediate", user_id="worker-user"), "worker-user"))
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["error"], "provider rejected")
            with patch.object(
                service,
                "request",
                lambda *_args, **_kwargs: {"status": "failed", "message": "provider rejected"},
            ):
                self.assertIsNone(asyncio.run(service.handle({"id": "job-immediate", "user_id": "worker-user"})))
            context.close()

    def test_provider_job_materializes_inline_source_before_queueing(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            service = context.service("three_d")
            source = "data:image/png;base64," + base64.b64encode(b"inline-png").decode()
            job = service.create(
                {
                    "id": "job-inline-provider",
                    "source_asset": {"id": "inline-source", "src": source},
                    "options": {"quality": "draft"},
                },
                user_id="worker-user",
                enqueue=False,
            )
            self.assertEqual(job["source_asset_id"], "inline-source")
            key = context.database.get_asset_storage_key("inline-source", user_id="worker-user")
            self.assertEqual(context.object_storage.get(key)[0], b"inline-png")
            context.close()

    def test_model_download_rejects_cross_origin_provider_url(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            service = ThreeDProviderService(context)
            with self.assertRaisesRegex(RuntimeError, "model_asset_source_untrusted"):
                service.persist_model(
                    {"available": True, "download_url": "https://attacker.example/model.glb"},
                    "worker-user",
                    "job-cross-origin",
                )
            context.close()

    def test_model_download_is_saved_to_tenant_object_storage(self):
        class Headers:
            @staticmethod
            def get_content_type():
                return "model/gltf-binary"

        class Response:
            headers = Headers()

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            @staticmethod
            def read(_limit=-1):
                return b"glTF" + b"\x00" * 16

        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            service = ThreeDProviderService(context)
            with patch("backend.services.three_d_provider._open_no_redirect", lambda *_args, **_kwargs: Response()):
                result = service.persist_model(
                    {"available": True, "download_url": "https://provider.example/models/job.glb"},
                    "worker-user",
                    "job-model",
                )
            self.assertEqual(result["asset_id"], "asset_model_job-model")
            storage_key = context.database.get_asset_storage_key("asset_model_job-model", user_id="worker-user")
            self.assertTrue(storage_key.startswith("worker-user/"))
            self.assertEqual(context.object_storage.get(storage_key)[0][:4], b"glTF")
            context.close()

    def test_queue_state_without_result_does_not_erase_provider_result(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            context.database.upsert_three_d_job(
                {"id": "job-result", "status": "succeeded", "result": {"asset_id": "asset_model"}},
                user_id="worker-user",
            )
            record = JobRecord(id="job-result", kind="three_d_provider", status="succeeded", owner_id="worker-user")
            persist_worker_state(context, record)
            current = context.database.get_three_d_job("job-result", user_id="worker-user")
            self.assertEqual(current["result"], {"asset_id": "asset_model"})
            context.close()

    def test_provider_transition_cannot_overwrite_cancelled_sql_state(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            context.database.upsert_three_d_job(
                {"id": "job-cas", "status": "running", "provider_job_id": "provider-cas"},
                user_id="worker-user",
            )
            context.database.upsert_three_d_job(
                {"id": "job-cas", "status": "cancelled", "error": "cancelled_by_user"},
                user_id="worker-user",
            )
            accepted = context.service("three_d").jobs.upsert_if_active(
                {"id": "job-cas", "status": "succeeded", "result": {"asset_id": "late"}},
                user_id="worker-user",
            )
            self.assertEqual(accepted["status"], "cancelled")
            self.assertIsNone(accepted["result"])
            current = context.database.get_three_d_job("job-cas", user_id="worker-user")
            self.assertEqual(current["status"], "cancelled")
            self.assertIsNone(current["result"])
            context.close()

    def test_cancel_marks_sql_first_and_revokes_queue_and_provider(self):
        class Executor:
            def __init__(self):
                self.cancelled = []

            async def cancel(self, job_id):
                self.cancelled.append(job_id)
                return True

        class Provider:
            def __init__(self):
                self.cancelled = []

            async def cancel_remote_job(self, job_id, user_id, provider_job_id):
                self.cancelled.append((job_id, user_id, provider_job_id))
                return True

        async def scenario(context):
            executor = Executor()
            provider = Provider()
            context.task_executor = executor
            context.extensions["three_d_provider_service"] = provider
            context.database.upsert_three_d_job(
                {"id": "job-cancel", "status": "running", "provider_job_id": "provider-cancel"},
                user_id="worker-user",
            )
            result = context.service("three_d").cancel("job-cancel", "worker-user")
            await asyncio.sleep(0)
            return result, executor, provider

        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            result, executor, provider = asyncio.run(scenario(context))
            self.assertEqual(result["status"], "cancelled")
            self.assertEqual(executor.cancelled, ["job-cancel"])
            self.assertEqual(provider.cancelled, [("job-cancel", "worker-user", "provider-cancel")])
            self.assertEqual(context.database.get_three_d_job("job-cancel", user_id="worker-user")["status"], "cancelled")
            context.close()

    def test_local_simulation_executor_returns_domain_result_not_job_envelope(self):
        with tempfile.TemporaryDirectory() as directory:
            context = self._context(directory)
            context.database.upsert_three_d_job({"id": "job-sim", "status": "queued"}, user_id="worker-user")
            result = asyncio.run(context.service("three_d").execute_job({"id": "job-sim", "user_id": "worker-user"}))
            self.assertEqual(result["available"], False)
            current = context.database.get_three_d_job("job-sim", user_id="worker-user")
            self.assertEqual(current["result"]["available"], False)
            self.assertNotIn("id", current["result"])
            context.close()


if __name__ == "__main__":
    unittest.main()
