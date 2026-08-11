import unittest

from fastapi.testclient import TestClient

from backend import main


class FrontendBoundaryTests(unittest.TestCase):
    def test_backend_does_not_serve_project_root_files(self):
        with TestClient(main.app) as client:
            self.assertEqual(client.get("/package.json").status_code, 404)
            self.assertEqual(client.get("/backend/main.py").status_code, 404)
            self.assertEqual(client.get("/README.md").status_code, 404)
            self.assertEqual(client.get("/").status_code, 200)


if __name__ == "__main__":
    unittest.main()
