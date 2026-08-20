"""Discrete-event simulator for the route-override command queue.

This is the heart of the sandbox. It replays a workload of operator
submissions through a model of the submission path and records latency,
queue depth, traces and an audit log. It is deterministic given a seed.

Two behaviours are toggle-driven so a reviewer can see a clean before/after:

* ``num_workers``   - how many submissions can be serviced in parallel. The
  baseline uses a single global lock (``1``); the improved config shards the
  lock across several workers.
* ``dedupe_enabled``- whether retries/double-clicks collapse onto the first
  submission (idempotency) instead of creating duplicate route commands.
* ``offload_db_rpc``- whether DB write + RPC fanout are held on the shared
  lock (baseline) or moved off it (improved).
* ``backpressure``  - when the backlog is deep, serve safety-critical commands
  ahead of routine ones.

No real robots, services, network or clocks are involved.
"""

from __future__ import annotations

import heapq
import itertools
import random
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from observability.metrics import MetricsCollector
from observability.tracing import TraceCollector
from sim.bottlenecks import CostModel
from sim.idempotency import IdempotencyStore


@dataclass
class ServiceConfig:
    num_workers: int = 1
    dedupe_enabled: bool = False
    offload_db_rpc: bool = False
    backpressure: bool = False
    # Operator resubmits if they have not seen a confirmation within this many
    # seconds. Retries reuse the same idempotency key.
    retry_threshold_s: float = 1.5
    max_retries: int = 2
    # Backlog depth above which backpressure starts prioritising safety-critical
    # commands (only used when ``backpressure`` is True).
    backpressure_depth: int = 8

    @classmethod
    def baseline(cls) -> "ServiceConfig":
        """The pre-fix behaviour: one global lock, no dedupe, lock held for the
        whole critical section."""
        return cls(
            num_workers=1,
            dedupe_enabled=False,
            offload_db_rpc=False,
            backpressure=False,
        )

    @classmethod
    def improved(cls) -> "ServiceConfig":
        """The prototype fix: sharded workers, dedupe on, short lock hold,
        safety-critical backpressure."""
        return cls(
            num_workers=4,
            dedupe_enabled=True,
            offload_db_rpc=True,
            backpressure=True,
        )


@dataclass
class Submission:
    """A single operator submission entering the system."""

    key: str
    operator_id: str
    command_type: str
    safety_critical: bool
    submit_s: float
    attempt: int = 0

    # Populated by the simulator.
    origin_submit_s: float = field(default=None)  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.origin_submit_s is None:
            self.origin_submit_s = self.submit_s


@dataclass
class AuditEntry:
    virtual_time_s: float
    event: str  # ACCEPTED | COLLAPSED | COMMAND_EMITTED | RETRY_SCHEDULED
    operator_id: str
    command_type: str
    idempotency_key: str
    detail: str = ""

    def as_dict(self) -> Dict[str, object]:
        return {
            "t_s": round(self.virtual_time_s, 4),
            "event": self.event,
            "operator_id": self.operator_id,
            "command_type": self.command_type,
            "idempotency_key": self.idempotency_key,
            "detail": self.detail,
        }


@dataclass
class SimulationResult:
    scenario: str
    config: ServiceConfig
    metrics: MetricsCollector
    traces: TraceCollector
    audit_log: List[AuditEntry]
    emitted_per_key: Dict[str, int]
    makespan_s: float

    @property
    def duplicate_commands(self) -> int:
        """Number of extra route commands beyond one-per-key (i.e. conflicts)."""
        return sum(count - 1 for count in self.emitted_per_key.values() if count > 1)

    @property
    def keys_with_duplicates(self) -> int:
        return sum(1 for count in self.emitted_per_key.values() if count > 1)

    def summary(self) -> Dict[str, object]:
        lat = self.metrics.latency_summary()
        return {
            "scenario": self.scenario,
            "latency": lat.as_dict(),
            "max_queue_depth": self.metrics.max_queue_depth(),
            "throughput_per_s": round(self.metrics.throughput(self.makespan_s), 3),
            "commands_emitted": self.metrics.counters.get("commands_emitted", 0),
            "duplicate_commands": self.duplicate_commands,
            "keys_with_duplicates": self.keys_with_duplicates,
            "retries": self.metrics.counters.get("retries", 0),
            "dedupe_collapses": self.metrics.counters.get("dedupe_collapses", 0),
        }


# Event kinds
_ARRIVAL = 0
_DEPARTURE = 1


class CommandService:
    """Runs one workload under one :class:`ServiceConfig`."""

    def __init__(self, config: ServiceConfig, cost_model: Optional[CostModel] = None) -> None:
        self.config = config
        self.cost_model = cost_model or CostModel(offload_db_rpc=config.offload_db_rpc)
        # Ensure the cost model's offload flag follows the config.
        self.cost_model.offload_db_rpc = config.offload_db_rpc

    def run(self, workload: List[Submission], seed: int = 7) -> SimulationResult:
        rng = random.Random(seed)
        metrics = MetricsCollector()
        traces = TraceCollector()
        idempotency = IdempotencyStore()
        audit: List[AuditEntry] = []
        emitted_per_key: Dict[str, int] = {}

        # Event heap ordered by (time, seq). ``seq`` breaks ties deterministically.
        seq = itertools.count()
        events: List[Tuple[float, int, int, object]] = []
        for sub in workload:
            heapq.heappush(events, (sub.submit_s, next(seq), _ARRIVAL, sub))

        # Ready queue: submissions that have arrived but not yet started service.
        # Ordered so that (optionally) safety-critical work is served first, then
        # by submit time (FIFO). We store a sortable tuple.
        ready: List[Tuple[int, float, int, Submission]] = []
        free_workers = self.config.num_workers
        busy_until: List[float] = []  # departure times, used only for depth samples
        current_depth = 0
        last_completion = 0.0
        trace_ids = itertools.count()

        def sample_depth(now: float) -> None:
            metrics.record_queue_depth(now, current_depth)

        def try_dispatch(now: float) -> None:
            nonlocal free_workers, current_depth
            while free_workers > 0 and ready:
                _, _, _, sub = heapq.heappop(ready)
                current_depth -= 1
                free_workers -= 1
                cost = self.cost_model.sample_components(rng)
                start = now
                finish = start + cost.critical_section_s
                # Build a trace for this attempt.
                trace = traces.start_trace(
                    f"trace-{next(trace_ids)}",
                    sub.operator_id,
                    sub.command_type,
                    sub.key,
                )
                queue_wait = start - sub.submit_s
                trace.add_span("queue_wait", sub.submit_s, start, {"attempt": sub.attempt})
                trace.add_span(
                    "lock_hold",
                    start,
                    start + cost.lock_hold_s,
                    {"offloaded_db_rpc": cost.offloaded},
                )
                trace.add_span("db_write", start + cost.lock, start + cost.lock + cost.db, {})
                trace.add_span(
                    "rpc_fanout",
                    start + cost.lock + cost.db,
                    finish,
                    {},
                )
                heapq.heappush(events, (finish, next(seq), _DEPARTURE, (sub, cost, start)))

        # Main event loop.
        while events:
            now, _, kind, payload = heapq.heappop(events)

            if kind == _ARRIVAL:
                sub: Submission = payload  # type: ignore[assignment]
                # Idempotency / dedupe check happens on arrival.
                if self.config.dedupe_enabled and idempotency.has(sub.key):
                    idempotency.register(sub.key, now)  # records the collapse
                    metrics.increment("dedupe_collapses")
                    audit.append(
                        AuditEntry(
                            now,
                            "COLLAPSED",
                            sub.operator_id,
                            sub.command_type,
                            sub.key,
                            detail=f"attempt={sub.attempt} deduped",
                        )
                    )
                    # A collapsed submission returns fast (served from the store).
                    metrics.record_latency(sub.command_type, max(0.0, now - sub.submit_s))
                    continue

                idempotency.register(sub.key, now)
                audit.append(
                    AuditEntry(now, "ACCEPTED", sub.operator_id, sub.command_type, sub.key,
                               detail=f"attempt={sub.attempt}")
                )
                # Enter the ready queue.
                priority = 0 if (self.config.backpressure and sub.safety_critical
                                 and current_depth >= self.config.backpressure_depth) else 1
                current_depth += 1
                heapq.heappush(ready, (priority, sub.submit_s, next(seq), sub))
                sample_depth(now)
                try_dispatch(now)

            else:  # _DEPARTURE
                sub, cost, start = payload  # type: ignore[misc]
                free_workers += 1
                last_completion = max(last_completion, now)
                latency = now - sub.submit_s
                metrics.record_latency(sub.command_type, latency)
                metrics.increment("commands_emitted")
                emitted_per_key[sub.key] = emitted_per_key.get(sub.key, 0) + 1
                idempotency.mark_completed(sub.key, f"cmd-{sub.key}-{emitted_per_key[sub.key]}")
                audit.append(
                    AuditEntry(now, "COMMAND_EMITTED", sub.operator_id, sub.command_type,
                               sub.key, detail=f"latency_s={latency:.3f}")
                )

                # Retry behaviour: if the operator would have perceived lag beyond
                # the threshold and retries remain, they resubmit with the same key.
                perceived = now - sub.origin_submit_s
                if perceived > self.config.retry_threshold_s and sub.attempt < self.config.max_retries:
                    retry_time = sub.origin_submit_s + self.config.retry_threshold_s * (sub.attempt + 1)
                    retry = Submission(
                        key=sub.key,
                        operator_id=sub.operator_id,
                        command_type=sub.command_type,
                        safety_critical=sub.safety_critical,
                        submit_s=max(now, retry_time),
                        attempt=sub.attempt + 1,
                        origin_submit_s=sub.origin_submit_s,
                    )
                    metrics.increment("retries")
                    audit.append(
                        AuditEntry(now, "RETRY_SCHEDULED", sub.operator_id, sub.command_type,
                                   sub.key, detail=f"attempt={retry.attempt}")
                    )
                    heapq.heappush(events, (retry.submit_s, next(seq), _ARRIVAL, retry))

                sample_depth(now)
                try_dispatch(now)

        makespan = last_completion
        scenario = "improved" if self.config.dedupe_enabled and self.config.num_workers > 1 else "baseline"
        return SimulationResult(
            scenario=scenario,
            config=self.config,
            metrics=metrics,
            traces=traces,
            audit_log=audit,
            emitted_per_key=emitted_per_key,
            makespan_s=makespan,
        )
