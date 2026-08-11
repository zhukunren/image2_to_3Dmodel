import re
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ContainerImageReferenceTests(unittest.TestCase):
    """Keep build and disposable infrastructure images reproducible."""

    def test_dockerfile_uses_full_base_image_tags(self):
        content = (ROOT / "Dockerfile").read_text(encoding="utf-8")
        references = re.findall(r"^FROM\s+([^\s]+)", content, flags=re.MULTILINE)
        self.assertEqual(
            references,
            ["node:22.14.0-alpine3.21", "python:3.12.9-slim-bookworm"],
        )
        for reference in references:
            self.assertNotIn("latest", reference.lower())

    def test_compose_and_ci_do_not_use_floating_image_tags(self):
        files = (
            ROOT / "docker-compose.yml",
            ROOT / ".github" / "workflows" / "quality.yml",
        )
        image_references: list[str] = []
        for path in files:
            content = path.read_text(encoding="utf-8")
            self.assertNotRegex(
                content,
                r"(?i)(?:image:\s*|\s)(?:[\w.-]+/)?[\w.-]+:latest(?:\s|$)",
            )
            image_references.extend(
                re.findall(r"(?m)^\s*image:\s*([^\s]+)", content)
            )
            image_references.extend(
                re.findall(r"(?m)^\s*(minio/\S+:[^\s]+)\s+server\b", content)
            )

        expected = {
            "postgres:16.8-alpine3.21",
            "redis:7.4.2-alpine3.21",
            "minio/minio:RELEASE.2024-06-13T22-53-53Z",
            "minio/mc:RELEASE.2024-06-12T14-34-03Z",
            "postgres:16.8",
            "redis:7.4.2",
        }
        self.assertTrue(expected.issubset(set(image_references)), image_references)
        for reference in image_references:
            self.assertRegex(
                reference,
                r"^[\w.-]+/[\w.-]+:[^:@\s]+$|^[\w.-]+:[^:@\s]+$",
            )
            self.assertNotIn("latest", reference.lower())


if __name__ == "__main__":
    unittest.main()
