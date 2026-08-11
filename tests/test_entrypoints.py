import unittest

from backend import app as canonical_module
from backend import main as compatibility_module


class EntryPointTests(unittest.TestCase):
    def test_main_is_a_compatibility_alias_for_canonical_app_module(self):
        self.assertIs(compatibility_module.app, canonical_module.app)
        self.assertTrue(str(compatibility_module.__file__).endswith("legacy_app.py"))


if __name__ == "__main__":
    unittest.main()
