import asyncio
from collections import defaultdict
import json
import unittest

from backend.workers import InMemoryQueue, InProcessExecutor, JobHandlerRegistry, JobRecord, JobSpec, RedisQueue, RedisWorker


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.lists = defaultdict(list)

    async def set(self, key, value, nx=False):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def get(self, key):
        return self.values.get(key)

    async def rpush(self, key, value):
        self.lists[key].append(value)
        return len(self.lists[key])

    async def blpop(self, key, timeout=0):
        if not self.lists[key]:
            return None
        return key, self.lists[key].pop(0)

    async def llen(self, key):
        return len(self.lists[key])

    async def aclose(self):
        return None


class WorkerContractTests(unittest.TestCase):
    def test_handler_registry_dispatches_known_kinds_and_rejects_unknown_kinds(self):
        async def scenario():
            registry = JobHandlerRegistry()
            registry.register("three_d", lambda job: {"job": job.id})
            result = await registry.dispatch(JobSpec("registry-job", "three_d"))
            self.assertEqual(result, {"job": "registry-job"})
            self.assertEqual(registry.kinds(), ("three_d",))
            with self.assertRaisesRegex(RuntimeError, "unknown_job_kind"):
                await registry.dispatch(JobSpec("unknown-job", "unknown"))
            with self.assertRaisesRegex(ValueError, "already registered"):
                registry.register("three_d", lambda _job: None)

        asyncio.run(scenario())

    def test_retry_backoff_and_terminal_state(self):
        async def scenario():
            attempts = 0

            async def handler(_job):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise RuntimeError("provider temporarily unavailable")
                return {"ok": True}

            executor = InProcessExecutor(handler)
            record = await executor.submit(JobSpec("job-retry", "image", max_attempts=2, backoff_seconds=0, timeout_seconds=1))
            for _ in range(20):
                record = await executor.queue.get("job-retry")
                if record and record.status in {"succeeded", "failed"}:
                    break
                await asyncio.sleep(0.002)
            self.assertEqual(record.status, "succeeded")
            self.assertEqual(record.attempts, 2)
            await executor.shutdown()

        asyncio.run(scenario())

    def test_explicit_retry_reopens_a_terminal_in_process_record(self):
        async def scenario():
            attempts = 0

            async def handler(_job):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise RuntimeError("first attempt failed")
                return {"ok": True}

            executor = InProcessExecutor(handler)
            await executor.submit(JobSpec("job-explicit-retry", "image", max_attempts=1, backoff_seconds=0, timeout_seconds=1))
            for _ in range(20):
                record = await executor.queue.get("job-explicit-retry")
                if record and record.status == "failed":
                    break
                await asyncio.sleep(0.002)
            self.assertEqual(record.status, "failed")
            await executor.submit(JobSpec("job-explicit-retry", "image", payload={"_retry": True}, max_attempts=1, backoff_seconds=0, timeout_seconds=1))
            for _ in range(20):
                record = await executor.queue.get("job-explicit-retry")
                if record and record.status == "succeeded":
                    break
                await asyncio.sleep(0.002)
            self.assertEqual(record.status, "succeeded")
            self.assertEqual(record.attempts, 1)
            await executor.shutdown()

        asyncio.run(scenario())

    def test_timeout_and_cancel_are_terminal(self):
        async def scenario():
            async def slow(_job):
                await asyncio.sleep(60)

            executor = InProcessExecutor(slow)
            await executor.submit(JobSpec("job-timeout", "3d", max_attempts=1, timeout_seconds=0.01))
            for _ in range(20):
                timeout_record = await executor.queue.get("job-timeout")
                if timeout_record and timeout_record.status == "failed":
                    break
                await asyncio.sleep(0.002)
            self.assertEqual(timeout_record.status, "failed")
            self.assertIn("Timeout", timeout_record.error or "")

            await executor.submit(JobSpec("job-cancel", "3d", max_attempts=1, timeout_seconds=60))
            await asyncio.sleep(0.002)
            self.assertTrue(await executor.cancel("job-cancel"))
            cancelled = await executor.queue.get("job-cancel")
            self.assertEqual(cancelled.status, "cancelled")
            await executor.shutdown()

        asyncio.run(scenario())

    def test_terminal_state_wins_over_late_success_for_local_and_redis_queues(self):
        async def scenario():
            local = InMemoryQueue()
            await local.enqueue(JobSpec("local-terminal", "image"))
            self.assertTrue(await local.cancel("local-terminal"))
            late = JobRecord(id="local-terminal", kind="image", status="succeeded", result={"late": True})
            await local.update(late)
            local_current = await local.get("local-terminal")
            self.assertEqual(local_current.status, "cancelled")
            self.assertEqual(local_current.error, "cancelled")

            queue = RedisQueue("redis://fake", key="terminal-jobs")
            queue._redis = FakeRedis()
            await queue.enqueue(JobSpec("redis-terminal", "image"))
            self.assertTrue(await queue.cancel("redis-terminal"))
            await queue.update(JobRecord(id="redis-terminal", kind="image", status="succeeded", result={"late": True}))
            current = await queue.get("redis-terminal")
            self.assertEqual(current.status, "cancelled")
            self.assertEqual(current.error, "cancelled")
            self.assertFalse(await queue.cancel("redis-terminal"))

        asyncio.run(scenario())

    def test_malformed_redis_envelope_is_dead_lettered_without_raw_payload(self):
        async def scenario():
            queue = RedisQueue("redis://fake", key="malformed-jobs")
            queue._redis = FakeRedis()
            await queue._redis.rpush(queue.key, "not-json")
            worker = RedisWorker(queue, lambda _job: {"unexpected": True})
            self.assertTrue(await worker.run_once(poll_timeout=0))
            self.assertEqual(await queue.depth(), 0)
            self.assertEqual(await queue._redis.llen(queue.dead_letter_key), 1)
            body = json.loads(queue._redis.lists[queue.dead_letter_key][0])
            self.assertEqual(body["error"], "invalid_json")
            self.assertNotIn("not-json", body)

        asyncio.run(scenario())

    def test_redis_executor_health_async_probes_ping_and_queue_depth(self):
        async def scenario():
            class HealthyRedis(FakeRedis):
                async def ping(self):
                    return True

            queue = RedisQueue("redis://fake", key="health-jobs")
            queue._redis = HealthyRedis()
            await queue.enqueue(JobSpec("health-job", "image"))
            from backend.workers import RedisJobExecutor

            executor = RedisJobExecutor(queue)
            healthy = await executor.health_async()
            self.assertTrue(healthy["healthy"])
            self.assertEqual(healthy["queue_depth"], 1)
            self.assertEqual(healthy["dead_letter_depth"], 0)
            await queue._redis.rpush(queue.dead_letter_key, json.dumps({"error": "provider_failed"}))
            with_dead_letter = await executor.health_async()
            self.assertEqual(with_dead_letter["dead_letter_depth"], 1)

            class DownRedis(HealthyRedis):
                async def ping(self):
                    raise OSError("redis unavailable")

            queue._redis = DownRedis()
            unhealthy = await executor.health_async()
            self.assertFalse(unhealthy["healthy"])
            self.assertEqual(unhealthy["error"], "queue_unavailable")
            await executor.shutdown()

        asyncio.run(scenario())

    def test_redis_worker_retries_and_dead_letters(self):
        async def scenario():
            queue = RedisQueue("redis://fake", key="jobs")
            queue._redis = FakeRedis()
            attempts = 0

            async def retrying(_job):
                nonlocal attempts
                attempts += 1
                if attempts == 1:
                    raise RuntimeError("temporary provider error")
                return {"ok": True}

            worker = RedisWorker(queue, retrying)
            await queue.enqueue(JobSpec("redis-retry", "image", max_attempts=2, backoff_seconds=0, timeout_seconds=1))
            self.assertTrue(await worker.run_once(poll_timeout=0))
            self.assertEqual((await queue.get("redis-retry")).status, "queued")
            self.assertTrue(await worker.run_once(poll_timeout=0))
            record = await queue.get("redis-retry")
            self.assertEqual(record.status, "succeeded")
            self.assertEqual(record.attempts, 2)

            async def always_fails(_job):
                raise RuntimeError("permanent provider error")

            dead_worker = RedisWorker(queue, always_fails)
            await queue.enqueue(JobSpec("redis-dead", "image", max_attempts=1, backoff_seconds=0, timeout_seconds=1))
            await dead_worker.run_once(poll_timeout=0)
            dead = await queue.get("redis-dead")
            self.assertEqual(dead.status, "failed")
            self.assertEqual(await queue.depth(), 0)
            self.assertEqual(await queue._redis.llen(queue.dead_letter_key), 1)

            await queue.enqueue(JobSpec("redis-dead", "image", payload={"_retry": True}, max_attempts=1, backoff_seconds=0, timeout_seconds=1))
            self.assertEqual((await queue.get("redis-dead")).status, "queued")
            await dead_worker.run_once(poll_timeout=0)
            self.assertEqual((await queue.get("redis-dead")).status, "failed")

            await queue.enqueue(JobSpec("redis-cancel", "image", max_attempts=1, timeout_seconds=1))
            self.assertTrue(await queue.cancel("redis-cancel"))
            await dead_worker.run_once(poll_timeout=0)
            self.assertEqual((await queue.get("redis-cancel")).status, "cancelled")

            active_queue = RedisQueue("redis://fake", key="active-jobs")
            active_queue._redis = FakeRedis()

            async def cancel_during_handler(_job):
                self.assertTrue(await active_queue.cancel("redis-active"))
                return {"late": "provider-result"}

            active_worker = RedisWorker(active_queue, cancel_during_handler)
            await active_queue.enqueue(JobSpec("redis-active", "image", max_attempts=1, timeout_seconds=1))
            await active_worker.run_once(poll_timeout=0)
            active = await active_queue.get("redis-active")
            self.assertEqual(active.status, "cancelled")
            self.assertIsNone(active.result)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
