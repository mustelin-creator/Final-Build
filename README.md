# Final-Build — Command Queue Latency Sandbox (Prototype)

> **Sandbox prototype.** This repository is a self-contained, deterministic
> simulation. It does **not** control real robots, touch live customer data,
> call real Acme services, or deploy anything. All data is synthetic. Findings
> are *directional* — they validate the shape of a problem and a fix, not exact
> production numbers.

## What this demonstrates

This prototype backs the approved PRD **"Command queue latency during shift
changes (route overrides)"** (originating signal: Jira **ROBO-2891**,
customer: *FleetOps Logistics*).

During shift changes, when 3+ operators submit route overrides concurrently,
submission latency jumps from `<1s` to **4–8s** and manual retries can create
**conflicting/duplicate** route commands. This sandbox:

1. **Reproduces** the slowdown with a deterministic discrete-event model of the
   submission path (global lock / serialization, DB write, RPC fanout).
2. **Fixes** it behind safe toggles — sharded workers (reduced lock contention),
   an **idempotency/dedupe** layer, and safety-critical **backpressure** — and
   shows p95 back under **1s**.
3. **Observes** it — p50/p95/p99 latency, queue depth, throughput, tracing
   spans across the submission path, an audit log, and example dashboards/alerts.

### Before / after (seeded, 5 concurrent operators)

| Scenario | p50 | p95 | p99 | max queue depth | duplicate commands |
|----------|-----|-----|-----|-----------------|--------------------|
| baseline (pre-fix) | ~4.1s | ~4.4s | ~4.5s | 31 | 61 |
| improved (prototype) | ~0.15s | ~0.19s | ~0.23s | 1 | 0 |

![latency comparison](dashboards/latency_comparison.svg)

Acceptance criteria checked automatically: **p95 < 1s**, **p99 < 2s**, and
**no duplicated/conflicting route commands**.

## Layout

```
sim/                     discrete-event model of the submission path
  command_service.py     event loop, toggles, audit log, traces
  bottlenecks.py         configurable lock / DB / RPC cost model
  idempotency.py         dedupe / idempotency-key store
observability/
  metrics.py             p50/p95/p99, queue depth, throughput (no deps)
  tracing.py             lightweight spans across the submission path
loadtest/
  workload.py            builds the shift-change workload from fixtures
  shift_change_loadtest.py  baseline vs improved runner + SLO check + chart
fixtures/shift_change.json   synthetic operators + command mix (no real data)
dashboards/              example Grafana-style dashboard JSON + comparison SVG
examples/                generated metrics, slowest traces, audit-log samples
tests/                   unit (dedupe) + integration (latency/dedupe SLOs)
docs/EXPLAINER.md        design write-up (background, intuition, verification)
```

## Run it

No third-party dependencies are required (Python 3.9+ standard library only).

```bash
# Baseline vs improved report + SLO pass/fail:
python -m loadtest.shift_change_loadtest --scenario both --operators 5

# Also write metrics/traces/audit-log/chart artifacts:
python -m loadtest.shift_change_loadtest --scenario both --operators 5 --write

# Tests (deterministic):
python -m pytest -q
```

## Toggles (all off by default = baseline)

| Toggle | Baseline | Improved | Effect |
|--------|----------|----------|--------|
| `num_workers` | 1 | 4 | shard the global lock so submissions don't fully serialize |
| `offload_db_rpc` | off | on | hold the shared lock only briefly (DB/RPC off the critical section) |
| `dedupe_enabled` | off | on | collapse retries/double-clicks onto the first submission (idempotency) |
| `backpressure` | off | on | prioritise safety-critical commands when the backlog is deep |

## Scope & governance

**In scope:** simulation, load test, observability, dedupe/idempotency,
example dashboards/alerts, audit-log example, fixtures, tests, docs.

**Out of scope:** production deployment, automatic merge, real robot control,
live customer data, re-architecture of real services, security-sensitive
changes. This prototype must be human-reviewed; it is not to be merged or
deployed by the agent.

## Open questions for reviewers

- **p99 bound:** the PRD leaves p99 as "an agreed bound"; this prototype assumes
  **< 2s**. Confirm the target.
- **Concurrency envelope:** peak operators / commands-per-minute at shift change
  is modelled as 3–5 operators at a configurable rate. Confirm the real target.
- **Safety-critical commands:** backpressure currently treats `priority_reroute`
  as safety-critical. Confirm the real classification.

Traceability: PRD → *Command queue latency during shift changes (route
overrides)* → Product Signal → Jira **ROBO-2891**.
