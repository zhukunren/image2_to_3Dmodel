import asyncio
import tempfile
import unittest
import urllib.error
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from backend.config import Settings
from backend.context import AppContext
from backend.db.migrations import upgrade
from backend.object_storage import ObjectStorage
from backend.services.image_service import ImageService
from backend.services.three_d_provider import ThreeDProviderService
from backend.storage import Database


class _Recorder:
    def __init__(self):
        self.events = []

    def record(self, event, **fields):
        self.events.append({"event": event, **fields})


class ProviderAuditTests(unittest.TestCase):
    def test_context_provider_audit_whitelists_scalar_metadata(self):
        recorder = _Recorder()
        context = AppContext(settings=Settings.from_env(Path(tempfile.gettempdir())), audit_logger=recorder)
        context.audit_provider(
            "provider",
            "generate",
            "failed",
            error_code="provider_error",
            user_id="tenant-a",
            job_id="job-a",
            payload={"token": "must-not-be-recorded"},
            count=2,
            token="must-not-be-recorded",
        )
        event = recorder.events[0]
        self.assertEqual(event["event"], "provider.request")
        self.assertEqual(event["provider"], "provider")
        self.assertEqual(event["count"], 2)
        self.assertNotIn("payload", event)
        self.assertNotIn("token", event)
        self.assertNotIn("must-not-be-recorded", repr(event))

    def test_image_provider_failure_records_stable_code_and_owner(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = f"sqlite:///{(root / 'audit-image.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            recorder = _Recorder()
            context = AppContext(
                settings=Settings.from_env(root),
                database=database,
                object_storage=ObjectStorage(root=root / "objects"),
                audit_logger=recorder,
                extensions={"image_provider": lambda _payload: (_ for _ in ()).throw(RuntimeError("token=secret"))},
            )
            database.upsert_user({"id": "tenant-a", "name": "Tenant A"})
            with self.assertRaisesRegex(RuntimeError, "token=secret"):
                asyncio.run(ImageService(context).generate({"prompt": "chair"}, user_id="tenant-a"))
            event = recorder.events[-1]
            self.assertEqual(event["provider"], "injected")
            self.assertEqual(event["status"], "failed")
            self.assertEqual(event["error_code"], "image_provider_failed")
            self.assertEqual(event["user_id"], "tenant-a")
            self.assertNotIn("secret", repr(event))
            database.close()

    def test_three_d_transport_failure_records_job_without_response_body(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            url = f"sqlite:///{(root / 'audit-three-d.db').as_posix()}"
            upgrade(url)
            database = Database(url, encryption_key="test-only-key", auto_initialize=False)
            recorder = _Recorder()
            settings = replace(
                Settings.from_env(root),
                three_d_provider_url="https://provider.example",
                three_d_provider_token="token-not-recorded",
            )
            context = AppContext(
                settings=settings,
                database=database,
                object_storage=ObjectStorage(root=root / "objects"),
                audit_logger=recorder,
            )
            service = ThreeDProviderService(context)
            with patch(
                "backend.services.three_d_provider._open_no_redirect",
                side_effect=urllib.error.URLError("secret response token"),
            ):
                with self.assertRaisesRegex(RuntimeError, "three_d_provider_unavailable"):
                    service.request(
                        "/v1/3d/jobs",
                        audit_user_id="tenant-a",
                        audit_job_id="job-a",
                        audit_operation="submit",
                    )
            event = recorder.events[-1]
            self.assertEqual(event["provider"], "three_d")
            self.assertEqual(event["operation"], "submit")
            self.assertEqual(event["job_id"], "job-a")
            self.assertEqual(event["error_code"], "three_d_provider_unavailable")
            self.assertNotIn("secret", repr(event))
            database.close()


if __name__ == "__main__":
    unittest.main()
