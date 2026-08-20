"""Load-test harness: reproduce a shift change and drive the service.

We simulate ``cfg.operators`` operators who each fire a burst of route-override
commands at the same moment (the shift-change handoff). Two realistic sources of
*duplicate* submissions are modeled:

1. **Impatient double-submit** -- a fraction of commands are fired twice,
   concurrently, with the same idempotency key (the operator double-clicked).
2. **Retry under lag** -- if a submission takes longer than
   ``cfg.retry_threshold_s`` the operator resubmits, again with the same key.

With dedupe off (baseline) both sources create extra, conflicting commands. With
dedupe on (improved) they collapse to a single command.
"""

from __future__ import annotations

import asyncio
import random
from typing import Dict, List

from observability.metrics import MetricsCollector
from sim.command_service import CommandQueueService
from sim.config import SimConfig
from sim.models import Priority, RouteOverride

_ZONES = ["dock-A", "dock-B", "aisle-3", "aisle-7", "charger-2", "staging-1", "exit-N"]


def build_commands(cfg: SimConfig) -> Dict[str, List[RouteOverride]]:
    """Create a deterministic burst of overrides per operator."""
    rng = random.Random(cfg.seed)
    per_operator: Dict[str, List[RouteOverride]] = {}
    for o in range(cfg.operators):
        operator_id = f"op-{o+1}"
        cmds: List[RouteOverride] = []
        for c in range(cfg.commands_per_operator):
            is_critical = rng.random() < cfg.safety_critical_ratio
            robot_id = f"R-{o+1}{c+1:02d}"
            zone = rng.choice(_ZONES)
            cmds.append(
                RouteOverride(
                    operator_id=operator_id,
                    robot_id=robot_id,
                    target_zone=zone,
                    priority=Priority.SAFETY_CRITICAL if is_critical else Priority.NORMAL,
                )
            )
        # Backpressure/priority: when enabled, operators (and the system) push
        # safety-critical overrides first so routine work can't starve them.
        if cfg.enable_priority_scheduling:
            cmds.sort(key=lambda cmd: 0 if cmd.priority == Priority.SAFETY_CRITICAL else 1)
        per_operator[operator_id] = cmds
    return per_operator


def unique_intent_count(per_operator: Dict[str, List[RouteOverride]]) -> int:
    keys = set()
    for cmds in per_operator.values():
        for cmd in cmds:
            keys.add(cmd.key())
    return len(keys)


async def _submit_one(
    service: CommandQueueService,
    cmd: RouteOverride,
    cfg: SimConfig,
    rng: random.Random,
    stats: Dict[str, int],
) -> None:
    """Submit a single logical override, including double-click + lag retries."""
    coros = [service.submit(cmd, attempt=1)]
    # Impatient double-submit (concurrent duplicate, same key).
    if rng.random() < cfg.duplicate_submit_ratio:
        coros.append(service.submit(cmd, attempt=1))
        stats["double_submits"] += 1
    results = await asyncio.gather(*coros)

    # Retry under lag: if the primary attempt was slow, resubmit.
    primary = results[0]
    attempt = 1
    while primary.latency_s > cfg.retry_threshold_s and attempt <= cfg.max_retries:
        attempt += 1
        stats["lag_retries"] += 1
        primary = await service.submit(cmd, attempt=attempt)


async def _operator_task(
    service: CommandQueueService,
    cmds: List[RouteOverride],
    cfg: SimConfig,
    rng: random.Random,
    stats: Dict[str, int],
) -> None:
    # Shift-change reality: an operator fires their burst of overrides all at
    # once at the handoff, rather than politely waiting for each to return.
    await asyncio.gather(
        *(_submit_one(service, cmd, cfg, rng, stats) for cmd in cmds)
    )


async def run_scenario(cfg: SimConfig, scenario: str) -> dict:
    """Run one scenario end to end and return a report dict."""
    metrics = MetricsCollector(scenario=scenario)
    service = CommandQueueService(cfg, metrics=metrics)
    per_operator = build_commands(cfg)
    metrics.set_unique_intents(unique_intent_count(per_operator))

    stats = {"double_submits": 0, "lag_retries": 0}
    rng = random.Random(cfg.seed + 99)

    await asyncio.gather(
        *(
            _operator_task(service, cmds, cfg, random.Random(rng.random()), stats)
            for cmds in per_operator.values()
        )
    )

    summary = metrics.summary()
    summary["config"] = {
        "operators": cfg.operators,
        "commands_per_operator": cfg.commands_per_operator,
        "toggles": {
            "short_critical_section": cfg.short_critical_section,
            "concurrent_rpc_fanout": cfg.concurrent_rpc_fanout,
            "enable_idempotency": cfg.enable_idempotency,
            "enable_priority_scheduling": cfg.enable_priority_scheduling,
        },
        "time_scale": cfg.time_scale,
    }
    summary["injected"] = stats
    summary["idempotency"] = service.idempotency_snapshot()
    summary["slowest_trace"] = service.slowest_trace.render() if service.slowest_trace else ""
    summary["audit"] = service.audit
    return summary
