"""Build a deterministic shift-change workload from a fixture definition.

The workload is a list of :class:`~sim.command_service.Submission` objects. It
includes "double-click" duplicates (same idempotency key submitted twice) so
the dedupe layer is exercised even when latency is low. Operator *retries*
(also same key) are generated dynamically by the simulator when latency exceeds
the retry threshold.
"""

from __future__ import annotations

import json
import random
from pathlib import Path
from typing import Dict, List

from sim.command_service import Submission

FIXTURE_PATH = Path(__file__).resolve().parent.parent / "fixtures" / "shift_change.json"


def load_fixture(path: Path = FIXTURE_PATH) -> Dict:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def _weighted_choice(rng: random.Random, command_types: List[Dict]) -> Dict:
    weights = [ct["weight"] for ct in command_types]
    return rng.choices(command_types, weights=weights, k=1)[0]


def build_workload(
    fixture: Dict,
    num_operators: int = None,
    seed: int = None,
) -> List[Submission]:
    """Turn a fixture dict into a concrete, ordered list of submissions.

    ``num_operators`` optionally overrides how many of the fixture's operators
    take part (used to sweep concurrency). ``seed`` overrides the fixture seed.
    """
    rng = random.Random(seed if seed is not None else fixture.get("seed", 42))
    operators = fixture["operators"]
    if num_operators is not None:
        operators = operators[:num_operators]

    command_types = fixture["command_types"]
    per_op = fixture["commands_per_operator"]
    start_jitter = fixture["operator_start_jitter_s"]
    interval = fixture["submit_interval_s"]
    interval_jitter = fixture.get("submit_interval_jitter_s", 0.0)
    dbl_rate = fixture.get("double_click_rate", 0.0)
    dbl_delay = fixture.get("double_click_delay_s", 0.05)

    submissions: List[Submission] = []
    counter = 0
    for op in operators:
        t = rng.uniform(0.0, start_jitter)
        for _ in range(per_op):
            ct = _weighted_choice(rng, command_types)
            counter += 1
            key = f"{op}-cmd-{counter:04d}"
            submissions.append(
                Submission(
                    key=key,
                    operator_id=op,
                    command_type=ct["type"],
                    safety_critical=ct["safety_critical"],
                    submit_s=t,
                )
            )
            # Double-click: same key resubmitted almost immediately.
            if rng.random() < dbl_rate:
                submissions.append(
                    Submission(
                        key=key,
                        operator_id=op,
                        command_type=ct["type"],
                        safety_critical=ct["safety_critical"],
                        submit_s=t + dbl_delay,
                    )
                )
            t += max(0.001, interval + rng.uniform(-interval_jitter, interval_jitter))

    submissions.sort(key=lambda s: s.submit_s)
    return submissions
