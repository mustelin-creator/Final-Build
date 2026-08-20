"""SLO / acceptance-criteria tests.

These encode the PRD's acceptance criteria directly:

* Baseline (the incident) has degraded tail latency -- p95 well over 1s.
* Improved (the prototype) meets p95 < 1s and p99 < 2s.
* Retries / double-clicks create duplicate commands in the baseline, but zero
  duplicates once idempotency is on.

They run with ``time_scale=1.0`` on a small workload so the absolute-second SLOs
are meaningful, while keeping the suite quick. Margins are generous to avoid
flakiness on a busy machine.
"""

import asyncio
import unittest

from sim.config import SimConfig
from loadtest.shift_change_loadtest import run_scenario


class SloTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        common = {"operators": 5, "commands_per_operator": 4, "time_scale": 1.0}
        cls.baseline = asyncio.run(run_scenario(SimConfig.baseline(**common), "baseline"))
        cls.improved = asyncio.run(run_scenario(SimConfig.improved(**common), "improved"))

    def test_baseline_reproduces_latency_degradation(self):
        self.assertGreater(
            self.baseline["latency"]["p95_s"], 1.0,
            "baseline should reproduce the shift-change slowdown (p95 > 1s)",
        )

    def test_baseline_produces_duplicate_commands(self):
        self.assertGreater(
            self.baseline["duplicate_commands"], 0,
            "with no dedupe, retries/double-clicks must create duplicate commands",
        )

    def test_improved_meets_p95_slo(self):
        self.assertLess(self.improved["latency"]["p95_s"], 1.0)

    def test_improved_meets_p99_slo(self):
        self.assertLess(self.improved["latency"]["p99_s"], 2.0)

    def test_improved_has_no_duplicate_commands(self):
        self.assertEqual(self.improved["duplicate_commands"], 0)

    def test_improved_is_faster_than_baseline(self):
        self.assertLess(
            self.improved["latency"]["p95_s"], self.baseline["latency"]["p95_s"]
        )


if __name__ == "__main__":
    unittest.main()
