import os
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

import backend.context as context_module
from backend.bootstrap import create_database
from backend.config import Settings
from backend.context import AppContext
from backend.db.migrate import _safe_error, main as migration_cli
from backend.db.migrations import ALEMBIC_HEAD, check, migrate_legacy_json, upgrade
from backend.storage import Database
from sqlalchemy import text


class DatabaseMigrationTests(unittest.TestCase):
    def test_upgrade_records_alembic_head_and_legacy_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}"
            result = upgrade(url)
            status = check(url)
        self.assertEqual(result["engine"], "alembic")
        self.assertEqual(result["revision"], "0001_initial")
        self.assertEqual(status["alembic_revision"], ALEMBIC_HEAD)
        self.assertEqual(status["legacy_schema_version"], 2)
        self.assertTrue(status["current"])

    def test_cli_check_returns_failure_for_unmigrated_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}"
            output = StringIO()
            with redirect_stdout(output):
                code = migration_cli(["check", "--database-url", url])
        self.assertEqual(code, 1)
        self.assertIn('"current": false', output.getvalue())

    def test_cli_check_returns_success_after_upgrade(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}"
            upgrade(url)
            output = StringIO()
            with redirect_stdout(output):
                code = migration_cli(["check", "--database-url", url])
        self.assertEqual(code, 0)
        self.assertIn('"current": true', output.getvalue())

    def test_production_check_requires_database_encryption_key(self):
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "IMAGE2_DB_ENCRYPTION_KEY": "",
                "IMAGE2_ALLOW_SQLITE_PRODUCTION": "true",
            },
            clear=False,
        ):
            with self.assertRaisesRegex(RuntimeError, "IMAGE2_DB_ENCRYPTION_KEY"):
                check("sqlite:///:memory:")

    def test_legacy_dry_run_does_not_create_target_schema(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}"
            report = migrate_legacy_json({"works": [{"id": "w1"}]}, url, dry_run=True)
            target = Path(directory) / "schema.db"
            self.assertFalse(target.exists())
            status = check(url)
        self.assertEqual(report.works, 1)
        self.assertFalse(status["current"])

    def test_production_database_requires_migrated_schema(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                "IMAGE2_ALLOW_SQLITE_PRODUCTION": "true",
                "DATABASE_URL": f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}",
            },
            clear=False,
        ):
            settings = Settings.from_env(Path.cwd())
            with self.assertRaisesRegex(RuntimeError, "database schema is not migrated"):
                create_database(settings)

    def test_context_closes_database_when_schema_gate_fails(self):
        fake_database = Mock()
        with patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                "IMAGE2_ALLOW_SQLITE_PRODUCTION": "true",
                "IMAGE2_QUEUE_BACKEND": "inprocess",
                "IMAGE2_ALLOW_INPROCESS_WORKERS": "true",
            },
            clear=False,
        ):
            production = Settings.from_env(Path.cwd())
        with patch.object(context_module, "assert_schema_migrated", side_effect=RuntimeError("schema gate")):
            with self.assertRaisesRegex(RuntimeError, "schema gate"):
                AppContext.from_settings(production, database=fake_database, object_storage=Mock())
        fake_database.close.assert_called_once_with()

    def test_production_never_uses_sqlalchemy_fallback_when_alembic_missing(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(
            os.environ,
            {
                "ENVIRONMENT": "production",
                "IMAGE2_DB_ENCRYPTION_KEY": "test-only-key",
                "IMAGE2_ALLOW_SQLITE_PRODUCTION": "true",
                "DATABASE_URL": f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}",
            },
            clear=False,
        ), patch.dict("sys.modules", {"alembic": None}):
            with self.assertRaisesRegex(RuntimeError, "alembic is required"):
                upgrade(os.environ["DATABASE_URL"])

    def test_production_migration_requires_database_encryption_key(self):
        with patch.dict(
            os.environ,
            {"ENVIRONMENT": "production", "IMAGE2_DB_ENCRYPTION_KEY": ""},
            clear=False,
        ):
            with self.assertRaisesRegex(RuntimeError, "IMAGE2_DB_ENCRYPTION_KEY"):
                upgrade("sqlite:///:memory:")

    def test_schema_status_rejects_multiple_revision_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            url = f"sqlite:///{(Path(directory) / 'schema.db').as_posix()}"
            upgrade(url)
            database = Database(url, auto_initialize=False)
            try:
                with database.engine.begin() as connection:
                    connection.execute(text("INSERT INTO alembic_version (version_num) VALUES ('0004_asset_work_reference')"))
                status = check(url)
            finally:
                database.close()
        self.assertFalse(status["current"])
        self.assertIn("0004_asset_work_reference", str(status["alembic_revision"]))

    def test_migration_error_redacts_connection_credentials(self):
        with patch.dict(
            os.environ,
            {
                "DATABASE_URL": "postgresql+psycopg2://operator:db-secret@db.example/studio",
                "IMAGE2_DB_ENCRYPTION_KEY": "fernet-secret",
            },
            clear=False,
        ):
            message = _safe_error(
                RuntimeError(
                    "failed for postgresql+psycopg2://operator:db-secret@db.example/studio "
                    "with fernet-secret"
                )
            )
        self.assertNotIn("db-secret", message)
        self.assertNotIn("fernet-secret", message)
        self.assertIn("[redacted]", message)


if __name__ == "__main__":
    unittest.main()
