"""Idempotency / dedupe correctness tests.

These are the safety-adjacent guarantees: retries and double-clicks must never
create a second, conflicting route command.
"""

import asyncio
import unittest

from sim.command_service import CommandQueueService
from sim.config import SimConfig
from sim.models import Priority, RouteOverride


def run(coro):
    return asyncio.run(coro)


class IdempotencyTests(unittest.TestCase):
    def _service(self, **toggles) -> CommandQueueService:
        cfg = SimConfig.improved(time_scale=0.05, **toggles)
        return CommandQueueService(cfg)

    def test_same_key_sequential_returns_same_command(self):
        svc = self._service()
        cmd = RouteOverride("op-1", "R-1", "dock-A", idempotency_key="k1")

        async def scenario():
            r1 = await svc.submit(cmd)
            r2 = await svc.submit(cmd)
            return r1, r2

        r1, r2 = run(scenario())
        self.assertEqual(r1.command_id, r2.command_id)
        self.assertFalse(r1.deduplicated)
        self.assertTrue(r2.deduplicated)
        self.assertEqual(svc.idempotency_snapshot()["created"], 1)

    def test_concurrent_duplicates_collapse_to_one(self):
        svc = self._service()
        cmd = RouteOverride("op-1", "R-1", "dock-A", idempotency_key="race")

        async def scenario():
            return await asyncio.gather(*(svc.submit(cmd) for _ in range(8)))

        results = run(scenario())
        command_ids = {r.command_id for r in results}
        self.assertEqual(len(command_ids), 1, "all racing duplicates must share one command id")
        self.assertEqual(svc.idempotency_snapshot()["created"], 1)
        self.assertEqual(svc.idempotency_snapshot()["deduplicated"], 7)

    def test_distinct_keys_create_distinct_commands(self):
        svc = self._service()

        async def scenario():
            a = await svc.submit(RouteOverride("op-1", "R-1", "dock-A", idempotency_key="a"))
            b = await svc.submit(RouteOverride("op-1", "R-2", "dock-B", idempotency_key="b"))
            return a, b

        a, b = run(scenario())
        self.assertNotEqual(a.command_id, b.command_id)
        self.assertEqual(svc.idempotency_snapshot()["created"], 2)

    def test_dedupe_disabled_creates_duplicates(self):
        cfg = SimConfig.baseline(time_scale=0.05)
        svc = CommandQueueService(cfg)
        cmd = RouteOverride("op-1", "R-1", "dock-A", idempotency_key="k1")

        async def scenario():
            r1 = await svc.submit(cmd)
            r2 = await svc.submit(cmd)
            return r1, r2

        r1, r2 = run(scenario())
        self.assertNotEqual(
            r1.command_id, r2.command_id,
            "with dedupe off, a resubmit should create a *second* (conflicting) command",
        )

    def test_priority_preserved_through_dedupe(self):
        svc = self._service()
        cmd = RouteOverride(
            "op-1", "R-9", "exit-N", priority=Priority.SAFETY_CRITICAL, idempotency_key="sc"
        )

        async def scenario():
            return await asyncio.gather(svc.submit(cmd), svc.submit(cmd))

        results = run(scenario())
        for r in results:
            self.assertEqual(r.priority, Priority.SAFETY_CRITICAL)


if __name__ == "__main__":
    unittest.main()
