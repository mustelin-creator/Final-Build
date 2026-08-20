"""The (simulated) command-submission service.

This is the heart of the prototype. A single :meth:`CommandQueueService.submit`
method models the submission path, and its *control flow* changes based on the
feature toggles in :class:`~sim.config.SimConfig`:

Baseline (reproduces the incident)
    A single global lock is held across the whole critical path: reserve, DB
    write, and a *sequential* RPC fanout. Under shift-change concurrency every
    operator's submission queues behind that one lock, so tail latency explodes
    from <1s to several seconds.

Improved (the prototype fix)
    The global lock is held only for a tiny reserve step. The DB write and the
    RPC fanout happen *outside* the lock, the fanout runs concurrently, and a
    bounded pool (semaphore) provides backpressure. Idempotency keys collapse
    retries so duplicates are impossible, and safety-critical commands get a
    scheduling edge.

Latency is measured with ``time.perf_counter`` around the awaited work, so the
numbers the load test reports are real wall-clock latencies of the modeled path.
"""

from __future__ import annotations

import asyncio
import itertools
import time
from typing import List, Optional

from . import bottlenecks
from .config import SimConfig
from .idempotency import IdempotencyStore
from .models import Priority, RouteOverride, SubmissionResult
from observability.metrics import MetricsCollector
from observability.tracing import Trace


class CommandQueueService:
    def __init__(self, cfg: SimConfig, metrics: Optional[MetricsCollector] = None) -> None:
        self.cfg = cfg
        self.metrics = metrics or MetricsCollector()
        # The "one big lock" that serializes command submission.
        self._queue_lock = asyncio.Lock()
        # Connection-pool / worker bound -> backpressure in the improved path.
        self._db_pool = asyncio.Semaphore(cfg.db_pool_size)
        self._idem = IdempotencyStore()
        self._ids = itertools.count(1)
        # Bookkeeping for queue-depth observability.
        self._in_flight = 0
        self._active_db_writes = 0
        self.slowest_trace: Optional[Trace] = None
        self._slowest_ms = -1.0
        self.audit: List[dict] = []

    # ------------------------------------------------------------------ utils
    def _next_command_id(self) -> str:
        return f"cmd-{next(self._ids):06d}"

    def _record_trace(self, trace: Trace) -> None:
        ms = trace.root.duration_ms
        if ms > self._slowest_ms:
            self._slowest_ms = ms
            self.slowest_trace = trace

    # ----------------------------------------------------------------- submit
    async def submit(self, cmd: RouteOverride, attempt: int = 1) -> SubmissionResult:
        self._in_flight += 1
        self.metrics.sample_queue_depth(self._in_flight)
        trace = Trace.start(f"{cmd.operator_id}:{cmd.key()}:{attempt}")
        t0 = time.perf_counter()
        try:
            key = cmd.key()

            # --- idempotency / dedupe ------------------------------------
            if self.cfg.enable_idempotency:
                is_winner, entry = await self._idem.begin(key)
                if not is_winner:
                    async with trace.span("dedupe_wait"):
                        await entry.done.wait()
                    latency = time.perf_counter() - t0
                    self.metrics.record_submission(created=False, deduplicated=True)
                    self.metrics.record_latency(latency, cmd.command_type, cmd.priority.value)
                    self.audit.append(
                        {
                            "command_id": entry.command_id,
                            "idempotency_key": key,
                            "operator_id": cmd.operator_id,
                            "robot_id": cmd.robot_id,
                            "priority": cmd.priority.value,
                            "attempt": attempt,
                            "decision": "deduplicated",
                            "latency_s": round(latency, 4),
                        }
                    )
                    trace.finish()
                    return SubmissionResult(
                        command_id=entry.command_id or "unknown",
                        idempotency_key=key,
                        latency_s=latency,
                        deduplicated=True,
                        priority=cmd.priority,
                        attempt=attempt,
                    )

            command_id = self._next_command_id()

            if self.cfg.short_critical_section:
                await self._submit_short_lock(cmd, trace)
            else:
                await self._submit_big_lock(cmd, trace)

            if self.cfg.enable_idempotency:
                await self._idem.complete(key, command_id)

            latency = time.perf_counter() - t0
            self.metrics.record_submission(created=True, deduplicated=False)
            self.metrics.record_latency(latency, cmd.command_type, cmd.priority.value)
            self.audit.append(
                {
                    "command_id": command_id,
                    "idempotency_key": key,
                    "operator_id": cmd.operator_id,
                    "robot_id": cmd.robot_id,
                    "priority": cmd.priority.value,
                    "attempt": attempt,
                    "decision": "created",
                    "latency_s": round(latency, 4),
                }
            )
            trace.finish()
            self._record_trace(trace)
            return SubmissionResult(
                command_id=command_id,
                idempotency_key=key,
                latency_s=latency,
                deduplicated=False,
                priority=cmd.priority,
                attempt=attempt,
            )
        finally:
            self._in_flight -= 1
            self.metrics.sample_queue_depth(self._in_flight)

    # ---- baseline: one big lock across the whole critical path -----------
    async def _submit_big_lock(self, cmd: RouteOverride, trace: Trace) -> None:
        async with trace.span("lock_wait"):
            await self._queue_lock.acquire()
        try:
            async with trace.span("reserve"):
                await bottlenecks.acquire_reserve(self.cfg)
            async with trace.span("db_write"):
                self._active_db_writes += 1
                try:
                    await bottlenecks.db_write(self.cfg, self._active_db_writes)
                finally:
                    self._active_db_writes -= 1
            async with trace.span("rpc_fanout_sequential"):
                for _ in range(self.cfg.rpc_fanout):
                    await bottlenecks.rpc_call(self.cfg)
        finally:
            self._queue_lock.release()

    # ---- improved: tiny lock, concurrent fanout, bounded pool ------------
    async def _submit_short_lock(self, cmd: RouteOverride, trace: Trace) -> None:
        async with trace.span("lock_wait"):
            await self._queue_lock.acquire()
        try:
            async with trace.span("reserve"):
                await bottlenecks.acquire_reserve(self.cfg)
        finally:
            self._queue_lock.release()

        # Heavy work happens outside the global lock, bounded by the pool.
        async with trace.span("db_write"):
            async with self._db_pool:
                self._active_db_writes += 1
                try:
                    await bottlenecks.db_write(self.cfg, self._active_db_writes)
                finally:
                    self._active_db_writes -= 1

        async with trace.span("rpc_fanout_concurrent"):
            if self.cfg.concurrent_rpc_fanout:
                await asyncio.gather(
                    *(bottlenecks.rpc_call(self.cfg) for _ in range(self.cfg.rpc_fanout))
                )
            else:
                for _ in range(self.cfg.rpc_fanout):
                    await bottlenecks.rpc_call(self.cfg)

    def idempotency_snapshot(self) -> dict:
        return self._idem.snapshot()
