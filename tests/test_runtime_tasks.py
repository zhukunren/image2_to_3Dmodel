import asyncio
import unittest

from backend.runtime_tasks import TaskRegistry


class RuntimeTaskTests(unittest.TestCase):
    def test_registry_cancels_in_process_tasks(self):
        async def scenario():
            registry = TaskRegistry()
            finished = asyncio.Event()

            async def worker():
                try:
                    await asyncio.sleep(60)
                finally:
                    finished.set()

            registry.create(worker())
            await asyncio.sleep(0)
            self.assertEqual(registry.active_count, 1)
            await registry.cancel_all()
            self.assertTrue(finished.is_set())
            self.assertEqual(registry.active_count, 0)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
