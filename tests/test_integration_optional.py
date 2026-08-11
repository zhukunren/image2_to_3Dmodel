"""Opt-in PostgreSQL/Redis/S3 smoke tests for deployment environments.

The normal unit/API suite must stay deterministic and offline. Set
``IMAGE2_RUN_INTEGRATION=1`` together with the documented service URLs to run
these checks in CI or against a disposable Compose stack.
"""

from __future__ import annotations

import os
import unittest


INTEGRATION_ENABLED = os.getenv("IMAGE2_RUN_INTEGRATION", "").strip().lower() in {"1", "true", "yes", "on"}


@unittest.skipUnless(INTEGRATION_ENABLED, "set IMAGE2_RUN_INTEGRATION=1 to run infrastructure smoke tests")
class InfrastructureIntegrationTests(unittest.TestCase):
    def test_postgres_schema_is_at_alembic_head(self):
        from backend.db.migrations import check, upgrade

        database_url = os.getenv("DATABASE_URL", "").strip()
        if not database_url or database_url.startswith("sqlite"):
            self.skipTest("DATABASE_URL must point to PostgreSQL for integration tests")
        upgrade(database_url, use_fallback=False)
        status = check(database_url)
        self.assertTrue(status["current"], status)

    def test_redis_round_trip(self):
        redis_url = os.getenv("IMAGE2_REDIS_URL", "").strip()
        if not redis_url:
            self.skipTest("IMAGE2_REDIS_URL is required")
        try:
            from redis import Redis
        except ImportError:
            self.skipTest("redis package is not installed")
        client = Redis.from_url(redis_url, socket_connect_timeout=2, socket_timeout=2)
        key = "image2:integration:smoke"
        try:
            self.assertTrue(client.ping())
            client.setex(key, 30, "ok")
            self.assertEqual(client.get(key), b"ok")
        finally:
            client.delete(key)
            client.close()

    def test_s3_bucket_health(self):
        from backend.object_storage import ObjectStorage

        bucket = os.getenv("IMAGE2_S3_BUCKET", "").strip()
        endpoint = os.getenv("IMAGE2_S3_ENDPOINT", "").strip() or None
        if not bucket or not endpoint:
            self.skipTest("IMAGE2_S3_BUCKET and IMAGE2_S3_ENDPOINT are required")
        storage = ObjectStorage(
            backend="s3",
            endpoint=endpoint,
            bucket=bucket,
            region=os.getenv("IMAGE2_S3_REGION", "us-east-1"),
            access_key=os.getenv("IMAGE2_S3_ACCESS_KEY") or os.getenv("AWS_ACCESS_KEY_ID"),
            secret_key=os.getenv("IMAGE2_S3_SECRET_KEY") or os.getenv("AWS_SECRET_ACCESS_KEY"),
        )
        self.assertTrue(storage.health_check(timeout_seconds=5)["healthy"])


if __name__ == "__main__":
    unittest.main()
