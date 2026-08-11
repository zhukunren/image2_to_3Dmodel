from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class StartupScriptTests(unittest.TestCase):
    def test_startup_wrappers_use_canonical_entrypoints(self):
        powershell = (ROOT / "scripts" / "start.ps1").read_text(encoding="utf-8")
        shell = (ROOT / "scripts" / "start.sh").read_text(encoding="utf-8")
        for script in (powershell, shell):
            self.assertIn("backend.serve", script)
            self.assertIn("backend.workers.serve", script)
            self.assertIn("backend.db.migrate", script)
            self.assertNotIn("IMAGE2_DB_ENCRYPTION_KEY=", script)
            self.assertNotIn("POSTGRES_PASSWORD=", script)

    def test_startup_wrappers_expose_only_expected_modes(self):
        powershell = (ROOT / "scripts" / "start.ps1").read_text(encoding="utf-8")
        shell = (ROOT / "scripts" / "start.sh").read_text(encoding="utf-8")
        self.assertIn('ValidateSet("dev", "production", "compose")', powershell)
        self.assertIn('case "$mode" in', shell)
        self.assertIn("IMAGE2_QUEUE_BACKEND=redis", powershell)
        self.assertIn("IMAGE2_QUEUE_BACKEND=redis", shell)


if __name__ == "__main__":
    unittest.main()
