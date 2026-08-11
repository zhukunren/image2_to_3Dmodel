import asyncio
import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend import main
from backend.object_storage import ObjectStorage
from backend.storage import Database


class HttpWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.db = Database(f"sqlite:///{(root / 'http.db').as_posix()}", encryption_key="test-key")
        self.storage = ObjectStorage(root=root / "objects")
        self.patches = [
            patch.object(main, "database", self.db),
            patch.object(main, "object_storage", self.storage),
            patch.object(main, "REQUIRE_AUTH", True),
            patch.object(main, "ADMIN_TOKEN", ""),
            patch.object(main, "THREE_D_ENABLED", True),
            patch.object(main, "THREE_D_PROVIDER_URL", ""),
        ]
        for item in self.patches:
            item.start()
        self.client = TestClient(main.app)

    def tearDown(self):
        self.client.close()
        for item in reversed(self.patches):
            item.stop()
        self.db.close()
        self.directory.cleanup()

    def register(self, email):
        response = self.client.post("/api/auth/register", json={"email": email, "password": "password-123"})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["access_token"]

    def test_auth_tenant_isolation_and_history_delete(self):
        token_a = self.register("a@example.test")
        token_b = self.register("b@example.test")
        headers_a = {"Authorization": f"Bearer {token_a}"}
        headers_b = {"Authorization": f"Bearer {token_b}"}
        image = "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()
        created = self.client.post("/api/works", headers=headers_a, json={"id": "work-a", "title": "A", "src": image})
        self.assertEqual(created.status_code, 200, created.text)
        history = self.client.post("/api/history", headers=headers_a, json={"id": "history-a", "work_id": "work-a", "type": "image"})
        self.assertEqual(history.status_code, 200, history.text)
        self.assertEqual(self.client.get("/api/works", headers=headers_b).json()["total"], 0)
        deleted = self.client.delete("/api/history/history-a", headers=headers_a)
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.client.get("/api/history", headers=headers_a).json()["total"], 0)

    def test_legacy_history_handlers_use_repository_boundary(self):
        token = self.register("repository-history@example.test")
        headers = {"Authorization": f"Bearer {token}"}
        facade_methods = (
            "list_generation_history",
            "count_generation_history",
            "upsert_generation_history",
            "delete_generation_history",
        )
        patches = [
            patch.object(self.db, name, side_effect=AssertionError(f"legacy facade used: {name}"))
            for name in facade_methods
        ]
        for item in patches:
            item.start()
        try:
            created = self.client.post("/api/history", headers=headers, json={"id": "repository-history", "type": "image"})
            self.assertEqual(created.status_code, 200, created.text)
            self.assertEqual(created.json()["history"]["id"], "repository-history")
            listed = self.client.get("/api/history", headers=headers)
            self.assertEqual(listed.status_code, 200, listed.text)
            self.assertEqual(listed.json()["total"], 1)
            deleted = self.client.delete("/api/history/repository-history", headers=headers)
            self.assertEqual(deleted.status_code, 200, deleted.text)
            self.assertTrue(deleted.json()["deleted"])
        finally:
            for item in reversed(patches):
                item.stop()

    def test_legacy_usage_helpers_use_repository_boundary(self):
        self.db.upsert_user({"id": "usage-repository-user"})
        self.db.upsert_asset(
            {"id": "usage-repository-asset", "kind": "image", "bytes": 7},
            user_id="usage-repository-user",
        )
        facade_methods = ("record_usage", "get_usage", "asset_usage")
        patches = [
            patch.object(self.db, name, side_effect=AssertionError(f"legacy facade used: {name}"))
            for name in facade_methods
        ]
        for item in patches:
            item.start()
        try:
            main._record_usage_event("usage-repository-user", operation="image", outputs=2, bytes=128)
            summary = main._usage_summary("usage-repository-user")
        finally:
            for item in reversed(patches):
                item.stop()
        self.assertEqual(summary["requests"], 1)
        self.assertEqual(summary["outputs"], 2)
        self.assertEqual(summary["bytes"], 128)
        self.assertEqual(summary["assets"], {"count": 1, "bytes": 7})

    def test_legacy_auth_handlers_use_user_repository_boundary(self):
        facade_methods = (
            "get_user",
            "get_user_by_email",
            "upsert_user",
            "create_session",
            "get_session_user_id",
            "revoke_session",
        )
        patches = [
            patch.object(self.db, name, side_effect=AssertionError(f"legacy facade used: {name}"))
            for name in facade_methods
        ]
        for item in patches:
            item.start()
        try:
            registered = self.client.post(
                "/api/auth/register",
                json={"email": "repository-auth@example.test", "password": "password-123"},
            )
            self.assertEqual(registered.status_code, 200, registered.text)
            self.assertEqual(registered.json()["user"]["email"], "repository-auth@example.test")
            logged_in = self.client.post(
                "/api/auth/login",
                json={"email": "repository-auth@example.test", "password": "password-123"},
            )
            self.assertEqual(logged_in.status_code, 200, logged_in.text)
            token = logged_in.json()["access_token"]
            me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual(me.status_code, 200, me.text)
            logged_out = self.client.post("/api/auth/logout", headers={"Authorization": f"Bearer {token}"})
            self.assertEqual(logged_out.status_code, 200, logged_out.text)
        finally:
            for item in reversed(patches):
                item.stop()

    def test_legacy_account_handlers_use_account_repository_boundary(self):
        self.db.upsert_account(
            {
                "id": "repository-account",
                "access_token": "repository-secret",
                "email": "repository-account@example.test",
                "status": "正常",
                "quota": 2,
            }
        )

        async def allow_admin(_: object) -> None:
            return None

        facade_methods = (
            "list_accounts",
            "get_account_secret",
            "find_account_by_secret",
            "upsert_account",
            "delete_account",
            "get_account",
        )
        patches = [
            patch.object(self.db, name, side_effect=AssertionError(f"legacy facade used: {name}"))
            for name in facade_methods
        ]
        for item in patches:
            item.start()
        try:
            with patch.object(main, "USE_DATABASE_ACCOUNTS", True), patch.object(main, "require_admin", new=allow_admin):
                public = main.account_public_list()
                self.assertTrue(any(item["id"] == "repository-account" for item in public))
                self.assertEqual(main.database_account_tokens(["repository-account"]), ["repository-secret"])

                created = asyncio.run(main.create_accounts(object(), {"tokens": ["repository-new-secret"]}))
                self.assertEqual(created["added"], 1)

                updated = asyncio.run(
                    main.update_account(
                        object(),
                        {"id": "repository-account", "type": "Pro", "status": "正常", "quota": 4},
                    )
                )
                self.assertEqual(updated["item"]["quota"], 4)

                refreshed = asyncio.run(main.refresh_accounts(object(), {"ids": ["repository-account"]}))
                self.assertEqual(refreshed["refreshed"], 1)

                deleted = asyncio.run(main.delete_accounts(object(), {"ids": ["repository-account"]}))
                self.assertEqual(deleted["removed"], 1)
        finally:
            for item in reversed(patches):
                item.stop()

    def test_three_d_job_accepts_owned_inline_source_and_returns_contract(self):
        token = self.register("model@example.test")
        headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": "job-key"}
        image = "data:image/png;base64," + base64.b64encode(b"png-bytes").decode()
        response = self.client.post(
            "/api/three-d/jobs",
            headers=headers,
            json={
                "operation": "image_to_3d",
                "source_asset_id": "source-inline",
                "source_asset": {"id": "source-inline", "kind": "image", "src": image},
                "options": {"quality": "draft", "formats": ["glb"]},
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        job = response.json()["job"]
        self.assertEqual(job["source_asset_id"], "source-inline")
        self.assertEqual(job["status"], "queued")
        duplicate = self.client.post(
            "/api/three-d/jobs",
            headers=headers,
            json={"operation": "image_to_3d", "source_asset_id": "source-inline", "options": {"quality": "draft", "formats": ["glb"]}},
        )
        self.assertEqual(duplicate.status_code, 200, duplicate.text)
        self.assertEqual(duplicate.json()["job"]["id"], job["id"])

    def test_image_edit_proxy_accepts_cutout_fields_and_persists_result(self):
        token = self.register("cutout@example.test")
        headers = {"Authorization": f"Bearer {token}"}
        provider_result = {
            "data": [{"b64_json": base64.b64encode(b"png-result").decode(), "mime_type": "image/png"}]
        }
        with patch.object(main, "IMAGE2API_UPSTREAM_URL", "https://image.example.test"), patch.object(
            main, "image_upstream_raw", return_value=provider_result
        ) as upstream:
            response = self.client.post(
                "/v1/images/edits",
                headers=headers,
                files={"image": ("source.png", b"png-source", "image/png")},
                data={
                    "prompt": "remove background and preserve the subject",
                    "model": "gpt-image-2",
                    "n": "1",
                    "background": "transparent",
                    "output_format": "png",
                },
            )
        self.assertEqual(response.status_code, 200, response.text)
        item = response.json()["data"][0]
        self.assertTrue(item["asset_id"])
        self.assertTrue(item["download_url"])
        forwarded_body = upstream.call_args.args[1]
        self.assertIn(b'name="background"', forwarded_body)
        self.assertIn(b"transparent", forwarded_body)
        self.assertIn(b'name="output_format"', forwarded_body)
        self.assertIn(b"png", forwarded_body)


if __name__ == "__main__":
    unittest.main()
