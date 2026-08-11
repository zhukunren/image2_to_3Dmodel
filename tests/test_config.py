import os
import unittest
from pathlib import Path
from unittest.mock import patch

from backend.config import Settings


class SettingsTests(unittest.TestCase):
    def test_production_requires_database_encryption_key(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "IMAGE2_DB_ENCRYPTION_KEY": ""}, clear=False):
            settings = Settings.from_env(Path.cwd())
        with self.assertRaisesRegex(RuntimeError, "IMAGE2_DB_ENCRYPTION_KEY"):
            settings.validate()

    def test_development_defaults_are_local_and_origins_are_explicit(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "development", "CORS_ORIGINS": "http://studio.test, http://localhost:3000"}, clear=False):
            settings = Settings.from_env(Path.cwd())
        self.assertEqual(settings.storage_backend, "local")
        self.assertTrue(settings.legacy_state_enabled)
        self.assertEqual(settings.configured_origins(), ["http://studio.test", "http://localhost:3000"])

    def test_production_disables_legacy_json_by_default(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "production", "IMAGE2_DB_ENCRYPTION_KEY": "configured"}, clear=False):
            settings = Settings.from_env(Path.cwd())
        self.assertFalse(settings.legacy_state_enabled)

    def test_production_rejects_legacy_sub2api_backend(self):
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "IMAGE2_DB_ENCRYPTION_KEY": "configured",
                "IMAGE2_ALLOW_SQLITE_PRODUCTION": "true",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_ALLOW_INPROCESS_WORKERS": "true",
                "IMAGE2_SUB2API_BACKEND": "legacy",
            },
            clear=False,
        ):
            settings = Settings.from_env(Path.cwd())
        with self.assertRaisesRegex(RuntimeError, "legacy JSON"):
            settings.validate()

    def test_cors_origins_reject_wildcards_and_paths(self):
        with patch.dict(os.environ, {"ENVIRONMENT": "development", "CORS_ORIGINS": "*"}, clear=False):
            wildcard = Settings.from_env(Path.cwd())
        with self.assertRaisesRegex(RuntimeError, "CORS_ORIGINS"):
            wildcard.validate()

        with patch.dict(os.environ, {"ENVIRONMENT": "development", "CORS_ORIGINS": "https://studio.test/app"}, clear=False):
            path_origin = Settings.from_env(Path.cwd())
        with self.assertRaisesRegex(RuntimeError, "CORS_ORIGINS"):
            path_origin.validate()

    def test_redis_rate_limit_backend_requires_a_redis_url(self):
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "development",
                "IMAGE2_RATE_LIMIT_BACKEND": "redis",
                "IMAGE2_RATE_LIMIT_REDIS_URL": "",
                "IMAGE2_REDIS_URL": "",
            },
            clear=False,
        ):
            settings = Settings.from_env(Path.cwd())
        with self.assertRaisesRegex(RuntimeError, "IMAGE2_RATE_LIMIT_REDIS_URL"):
            settings.validate()

    def test_provider_timeouts_are_bounded(self):
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "development",
                "SUB2API_TIMEOUT_SECONDS": "99999",
                "IMAGE2API_IMAGE_TIMEOUT_SECONDS": "99999",
                "IMAGE2API_ACCOUNT_TIMEOUT_SECONDS": "-5",
                "THREE_D_PROVIDER_TIMEOUT_SECONDS": "0",
                "THREE_D_PROVIDER_POLL_SECONDS": "99999",
                "THREE_D_PROVIDER_MAX_POLL_SECONDS": "9999999",
            },
            clear=False,
        ):
            settings = Settings.from_env(Path.cwd())
        self.assertEqual(settings.remote_timeout_seconds, 300.0)
        self.assertEqual(settings.image_request_timeout_seconds, 3600.0)
        self.assertEqual(settings.account_sync_timeout_seconds, 0.5)
        self.assertEqual(settings.three_d_provider_timeout_seconds, 5.0)
        self.assertEqual(settings.three_d_provider_poll_seconds, 300.0)
        self.assertEqual(settings.three_d_provider_max_poll_seconds, 86_400.0)


if __name__ == "__main__":
    unittest.main()
