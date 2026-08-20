"""Configurable cost model for the command-submission critical section.

The PRD calls out four representative cost sources on the submission path:
locking/serialization, DB contention, and downstream RPC fanout. This module
turns those into a seeded, deterministic distribution of service times so the
simulator can reproduce the slowdown.

The important toggle is ``offload_db_rpc``. In the *baseline* the global lock is
held for the whole critical section (lock + DB write + RPC fanout), so requests
serialize behind it. In the *improved* configuration the DB write and RPC
fanout are moved outside the lock (and workers run in parallel shards), so the
time spent holding a shared resource shrinks dramatically.
"""

from __future__ import annotations

import random
from dataclasses import dataclass


@dataclass
class CostModel:
    """Draws per-command service times (in virtual seconds).

    All means are deliberately in a realistic-but-illustrative range. They are
    not measured production numbers; the sandbox is directional.
    """

    lock_overhead_s: float = 0.010
    db_write_mean_s: float = 0.060
    db_write_jitter_s: float = 0.020
    rpc_fanout_mean_s: float = 0.080
    rpc_fanout_jitter_s: float = 0.030
    # When True, only the lock overhead is served on the shared resource; the
    # DB write and RPC fanout happen off the critical section.
    offload_db_rpc: bool = False

    def _jittered(self, rng: random.Random, mean: float, jitter: float) -> float:
        # Uniform jitter keeps the distribution bounded and reproducible.
        return max(0.001, mean + rng.uniform(-jitter, jitter))

    def sample_components(self, rng: random.Random) -> "ServiceCost":
        lock = self.lock_overhead_s
        db = self._jittered(rng, self.db_write_mean_s, self.db_write_jitter_s)
        rpc = self._jittered(rng, self.rpc_fanout_mean_s, self.rpc_fanout_jitter_s)
        return ServiceCost(lock=lock, db=db, rpc=rpc, offloaded=self.offload_db_rpc)


@dataclass
class ServiceCost:
    lock: float
    db: float
    rpc: float
    offloaded: bool

    @property
    def critical_section_s(self) -> float:
        """Time a worker is occupied handling this command.

        In both modes the worker still does the same total work; the key
        difference modelled elsewhere is *how many* workers run in parallel and
        how long a globally shared lock is held. We keep the per-command busy
        time equal so the improvement comes from concurrency + dedupe, not from
        magically doing less work.
        """
        return self.lock + self.db + self.rpc

    @property
    def lock_hold_s(self) -> float:
        """How long the shared lock is held for this command."""
        if self.offloaded:
            return self.lock
        return self.lock + self.db + self.rpc
