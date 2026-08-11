import tempfile
import unittest
from pathlib import Path

from backend.storage import Database


class UsageLedgerTests(unittest.TestCase):
    def test_usage_aggregates_success_and_failure_without_sensitive_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Database(f"sqlite:///{(Path(directory) / 'usage.db').as_posix()}", encryption_key="test-key")
            db.upsert_user({"id": "user-usage"})

            success = db.record_usage(
                "user-usage",
                operation="image",
                status="success",
                outputs=2,
                bytes=2048,
                metadata={"access_token": "must-not-persist", "model": "gpt-image-2"},
            )
            failure = db.record_usage("user-usage", operation="image", status="failed", error_code="provider_down")

            self.assertEqual(success["status"], "succeeded")
            self.assertEqual(failure["status"], "failed")
            self.assertEqual(success["metadata"], {"model": "gpt-image-2"})
            summary = db.get_usage("user-usage")
            self.assertEqual(summary["requests"], 2)
            self.assertEqual(summary["succeeded"], 1)
            self.assertEqual(summary["failed"], 1)
            self.assertEqual(summary["outputs"], 2)
            self.assertEqual(summary["bytes"], 2048)
            self.assertEqual(summary["operations"]["image"]["failed"], 1)
            db.close()


if __name__ == "__main__":
    unittest.main()
