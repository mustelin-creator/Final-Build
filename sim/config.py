"""Configuration for the simulation, including the safe feature toggles.

Every performance/correctness change we prototype lives behind a toggle so the
sandbox can run a *baseline* (toggles off, reproduces the incident) and an
*improved* (toggles on, meets the SLOs) scenario from the same code path.

All durations are expressed in milliseconds of *modeled* work and are turned
into real ``asyncio.sleep`` calls, scaled by ``time_scale``. Latencies are
therefore representative, not literal production numbers.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SimConfig:
    # ---- Feature toggles (the things we are prototyping) -------------------
    #: Hold the global command-queue lock only for a tiny "reserve a slot"
    #: critical section instead of across the whole DB write + RPC fanout.
    short_critical_section: bool = False
    #: Fan out to downstream services concurrently (bounded) instead of
    #: awaiting each RPC one after another.
    concurrent_rpc_fanout: bool = False
    #: Collapse retried / duplicate submissions that share an idempotency key
    #: into a single command.
    enable_idempotency: bool = False
    #: Give safety-critical commands a scheduling edge under load (backpressure
    #: behavior) so routine overrides can't starve them.
    enable_priority_scheduling: bool = False

    # ---- Modeled costs (milliseconds) -------------------------------------
    db_write_ms: float = 45.0
    rpc_call_ms: float = 25.0
    rpc_fanout: int = 5
    lock_reserve_ms: float = 4.0
    #: Extra cost added to a DB write for each *other* write happening at the
    #: same time (models row-lock / connection-pool contention). Only bites
    #: when writes run concurrently (i.e. in the improved path).
    db_contention_ms: float = 6.0
    #: Upper bound on concurrent DB writes (models a connection pool). Also the
    #: bound on concurrent work in the improved path -> backpressure.
    db_pool_size: int = 8

    # ---- Load shape --------------------------------------------------------
    operators: int = 5
    commands_per_operator: int = 6
    #: Fraction of submitted commands that are safety-critical.
    safety_critical_ratio: float = 0.15

    # ---- Retry behavior (operators retrying under lag) --------------------
    #: If an operator's submission takes longer than this, they assume it hung
    #: and resubmit (with the same idempotency key).
    retry_threshold_s: float = 2.5
    max_retries: int = 1
    #: Fraction of commands an impatient operator double-submits concurrently
    #: (a "double click"). Reuses the same idempotency key.
    duplicate_submit_ratio: float = 0.25

    # ---- Execution ---------------------------------------------------------
    #: Real-sleep scaling. 1.0 => modeled ms == real ms. Tests use a smaller
    #: value to run fast; the headline report uses 1.0.
    time_scale: float = 1.0
    seed: int = 1729

    @classmethod
    def baseline(cls, **overrides) -> "SimConfig":
        """Reproduces the incident: one big lock, sequential fanout, no dedupe."""
        cfg = cls(
            short_critical_section=False,
            concurrent_rpc_fanout=False,
            enable_idempotency=False,
            enable_priority_scheduling=False,
        )
        for k, v in overrides.items():
            setattr(cfg, k, v)
        return cfg

    @classmethod
    def improved(cls, **overrides) -> "SimConfig":
        """All prototype improvements enabled."""
        cfg = cls(
            short_critical_section=True,
            concurrent_rpc_fanout=True,
            enable_idempotency=True,
            enable_priority_scheduling=True,
        )
        for k, v in overrides.items():
            setattr(cfg, k, v)
        return cfg
