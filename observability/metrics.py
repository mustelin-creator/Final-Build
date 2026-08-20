"""Metrics collection: latency percentiles, queue depth, and throughput.

Everything is in-memory and stdlib-only. The collector records one latency
sample per successful submission (tagged by command type and priority), plus a
time series of queue-depth samples taken while the load test runs.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Dict, List, Tuple


def percentile(samples: List[float], pct: float) -> float:
    """Nearest-rank percentile. ``pct`` is in [0, 100]."""
    if not samples:
        return 0.0
    ordered = sorted(samples)
    if pct <= 0:
        return ordered[0]
    if pct >= 100:
        return ordered[-1]
    # Nearest-rank: rank = ceil(pct/100 * N), 1-indexed.
    rank = max(1, min(len(ordered), (int((pct / 100.0) * len(ordered) + 0.9999999))))
    return ordered[rank - 1]


@dataclass
class MetricsCollector:
    scenario: str = "unnamed"
    _latencies: List[float] = field(default_factory=list)
    _latencies_by_type: Dict[str, List[float]] = field(default_factory=dict)
    _latencies_by_priority: Dict[str, List[float]] = field(default_factory=dict)
    _queue_depth: List[Tuple[float, int]] = field(default_factory=list)
    _submitted: int = 0
    _created: int = 0
    _deduplicated: int = 0
    _t0: float = field(default_factory=time.perf_counter)

    # ---- recording --------------------------------------------------------
    def record_latency(self, latency_s: float, command_type: str, priority: str) -> None:
        self._latencies.append(latency_s)
        self._latencies_by_type.setdefault(command_type, []).append(latency_s)
        self._latencies_by_priority.setdefault(priority, []).append(latency_s)

    def record_submission(self, *, created: bool, deduplicated: bool) -> None:
        self._submitted += 1
        if created:
            self._created += 1
        if deduplicated:
            self._deduplicated += 1

    def sample_queue_depth(self, depth: int) -> None:
        self._queue_depth.append((time.perf_counter() - self._t0, depth))

    # ---- reporting --------------------------------------------------------
    def _pctiles(self, samples: List[float]) -> Dict[str, float]:
        return {
            "count": len(samples),
            "p50_s": round(percentile(samples, 50), 4),
            "p95_s": round(percentile(samples, 95), 4),
            "p99_s": round(percentile(samples, 99), 4),
            "max_s": round(max(samples), 4) if samples else 0.0,
        }

    def summary(self) -> dict:
        elapsed = max(1e-9, time.perf_counter() - self._t0)
        return {
            "scenario": self.scenario,
            "submissions": self._submitted,
            "commands_created": self._created,
            "deduplicated": self._deduplicated,
            "duplicate_commands": max(0, self._created - self._unique_intents()),
            "throughput_per_s": round(self._submitted / elapsed, 2),
            "latency": self._pctiles(self._latencies),
            "latency_by_priority": {
                k: self._pctiles(v) for k, v in sorted(self._latencies_by_priority.items())
            },
            "queue_depth_max": max((d for _, d in self._queue_depth), default=0),
            "queue_depth_series": self._queue_depth,
        }

    # The number of *distinct* logical actions is tracked by the harness; the
    # collector approximates duplicates as (commands_created - unique intents).
    # The harness sets this explicitly to keep the summary honest.
    _unique_intent_count: int = 0

    def set_unique_intents(self, n: int) -> None:
        self._unique_intent_count = n

    def _unique_intents(self) -> int:
        return self._unique_intent_count or self._created
