"""Latency, queue-depth and throughput metrics for the sandbox.

These helpers intentionally avoid any third-party dependency (no numpy, no
prometheus client). They operate on the *virtual* timestamps emitted by the
simulator, so a run is fully deterministic given a seed.

The two things a reviewer usually cares about are:

* percentile latencies (p50/p95/p99) overall and per command type, and
* queue depth over time (how deep the backlog got during the shift change).
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Dict, List, Tuple


def percentile(sorted_values: List[float], pct: float) -> float:
    """Return the ``pct`` percentile of an already-sorted list.

    Uses the "nearest rank" method, which is stable and easy to reason about
    for the small sample sizes in this sandbox. ``pct`` is expressed as a
    fraction in ``[0, 1]`` (e.g. ``0.95`` for p95).
    """
    if not sorted_values:
        return 0.0
    if pct <= 0:
        return sorted_values[0]
    if pct >= 1:
        return sorted_values[-1]
    rank = math.ceil(pct * len(sorted_values))
    return sorted_values[min(rank, len(sorted_values)) - 1]


@dataclass
class LatencySummary:
    """A compact summary of a set of latency observations (seconds)."""

    count: int
    p50: float
    p95: float
    p99: float
    maximum: float
    mean: float

    def as_dict(self) -> Dict[str, float]:
        return {
            "count": self.count,
            "p50_s": round(self.p50, 4),
            "p95_s": round(self.p95, 4),
            "p99_s": round(self.p99, 4),
            "max_s": round(self.maximum, 4),
            "mean_s": round(self.mean, 4),
        }


class MetricsCollector:
    """Accumulates latency samples, queue-depth samples and counters."""

    def __init__(self) -> None:
        self._latencies: List[float] = []
        self._latencies_by_type: Dict[str, List[float]] = defaultdict(list)
        self._queue_depth: List[Tuple[float, int]] = []  # (virtual_time, depth)
        self.counters: Dict[str, int] = defaultdict(int)

    # -- recording -------------------------------------------------------
    def record_latency(self, command_type: str, latency_s: float) -> None:
        self._latencies.append(latency_s)
        self._latencies_by_type[command_type].append(latency_s)

    def record_queue_depth(self, virtual_time: float, depth: int) -> None:
        self._queue_depth.append((virtual_time, depth))

    def increment(self, name: str, amount: int = 1) -> None:
        self.counters[name] += amount

    # -- summarising -----------------------------------------------------
    def _summarise(self, values: List[float]) -> LatencySummary:
        if not values:
            return LatencySummary(0, 0.0, 0.0, 0.0, 0.0, 0.0)
        ordered = sorted(values)
        return LatencySummary(
            count=len(ordered),
            p50=percentile(ordered, 0.50),
            p95=percentile(ordered, 0.95),
            p99=percentile(ordered, 0.99),
            maximum=ordered[-1],
            mean=sum(ordered) / len(ordered),
        )

    def latency_summary(self) -> LatencySummary:
        return self._summarise(self._latencies)

    def latency_summary_by_type(self) -> Dict[str, LatencySummary]:
        return {ctype: self._summarise(vals) for ctype, vals in self._latencies_by_type.items()}

    def max_queue_depth(self) -> int:
        return max((depth for _, depth in self._queue_depth), default=0)

    def queue_depth_series(self) -> List[Tuple[float, int]]:
        return list(self._queue_depth)

    def throughput(self, makespan_s: float) -> float:
        """Commands emitted per virtual second across the run."""
        emitted = self.counters.get("commands_emitted", 0)
        if makespan_s <= 0:
            return 0.0
        return emitted / makespan_s

    # -- export ----------------------------------------------------------
    def export(self, makespan_s: float) -> Dict[str, object]:
        return {
            "overall_latency": self.latency_summary().as_dict(),
            "latency_by_type": {
                ctype: summary.as_dict()
                for ctype, summary in self.latency_summary_by_type().items()
            },
            "max_queue_depth": self.max_queue_depth(),
            "throughput_per_s": round(self.throughput(makespan_s), 3),
            "counters": dict(self.counters),
        }
