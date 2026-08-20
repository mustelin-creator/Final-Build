"""The modeled cost sources for the submission path.

The PRD calls out four candidate bottlenecks: locking/serialization, DB
contention, and downstream RPC fanout. This module turns those into small,
awaitable costs so the rest of the code can read like the real thing:

    await db_write(cfg, concurrent_writers)
    await rpc_call(cfg)

Keeping the cost model in one place means the "shape" of the bottleneck is
explicit and tunable, and the service code stays about *control flow* (what is
serialized, what runs concurrently) rather than magic numbers.
"""

from __future__ import annotations

import asyncio

from .config import SimConfig


async def _sleep_ms(ms: float, cfg: SimConfig) -> None:
    await asyncio.sleep(max(0.0, ms) / 1000.0 * cfg.time_scale)


async def acquire_reserve(cfg: SimConfig) -> None:
    """The tiny critical section: reserve a queue slot / sequence number."""
    await _sleep_ms(cfg.lock_reserve_ms, cfg)


async def db_write(cfg: SimConfig, concurrent_writers: int) -> None:
    """Persist the command.

    Cost grows with the number of *concurrent* writers, modeling row-lock and
    connection-pool contention. When the caller serializes writes behind a
    global lock (baseline) ``concurrent_writers`` is always 1, so there is no
    contention penalty -- the pain there is pure serialization, not contention.
    """
    penalty = cfg.db_contention_ms * max(0, concurrent_writers - 1)
    await _sleep_ms(cfg.db_write_ms + penalty, cfg)


async def rpc_call(cfg: SimConfig) -> None:
    """A single downstream RPC (e.g. notify routing planner, telemetry, audit)."""
    await _sleep_ms(cfg.rpc_call_ms, cfg)
