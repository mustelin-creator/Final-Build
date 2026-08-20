# Final-Build — Command-queue latency prototype (route overrides)

> **Sandboxed prototype.** Nothing here controls a real robot, touches a real
> database, or uses live customer data. All costs are modeled with
> `asyncio.sleep` and all data is synthetic. This repository exists to
> **reproduce** and **explore a fix for** a specific incident, not to ship code.

This prototype backs the approved PRD *"Command queue latency during shift
changes (route overrides)"* for FleetOps Logistics (originating signal: Jira
ROBO-2891). During shift changes, when several operators submit route overrides
at once, submission latency jumps from under 1s to 4–8s and impatient retries
can create duplicate/conflicting commands — a safety-adjacent risk.

## What it demonstrates

Running the same submission code path with feature toggles off (**baseline**,
reproduces the incident) vs on (**improved**, the prototype fix):

| Metric | Baseline (incident) | Improved (prototype) |
| --- | --- | --- |
| p95 submission latency | **5.64s** | **0.38s** |
| p99 submission latency | 5.99s | 0.39s |
| duplicate / conflicting commands | **22** | **0** |

SLOs: **p95 < 1s**, **p99 < 2s**, **zero duplicate commands**. Baseline fails
all three (as intended); improved passes all three. Full numbers regenerate into
[`docs/results/summary.md`](docs/results/summary.md).

![latency](dashboards/screenshots/latency_percentiles.png)
![queue depth](dashboards/screenshots/queue_depth.png)

## The idea in one paragraph

The baseline holds a single global lock across the *entire* submission — reserve,
DB write, and a sequential fan-out to downstream services — so every operator's
override queues behind one serialized critical section. The fix keeps only a tiny
"reserve a slot" step under the lock, moves the DB write and RPC fan-out *outside*
the lock, runs the fan-out concurrently under a bounded pool (backpressure), and
adds an **idempotency key** so retries/double-clicks collapse into a single
command instead of creating conflicts. Safety-critical overrides get a scheduling
edge so they can't be starved.

## Layout

```
sim/            modeled submission service, cost model, idempotency, config/toggles
observability/  latency percentiles + queue depth metrics, span tracing
loadtest/       shift-change load harness (operators, bursts, retries, double-clicks)
dashboards/     Grafana-style dashboard.json (+ alerts) and generated screenshots
fixtures/       synthetic operators + example override commands
tests/          unittest suite: idempotency correctness + SLO/acceptance checks
docs/           EXPLAINER.md and generated results (summary, raw json, audit logs)
run_simulation.py   entry point: runs baseline + improved, writes all artifacts
```

## Run it

```bash
python run_simulation.py          # full run (realistic seconds) + dashboards
python run_simulation.py --fast   # quick, time-scaled look
python -m unittest discover -s tests -v    # tests (no third-party runner needed)
```

Only the dashboard screenshots need `matplotlib` (see `requirements.txt`); the
simulation and tests are stdlib-only.

## Scope / non-goals

In scope: a sandboxed load test, observability, and prototype performance +
idempotency/backpressure improvements behind toggles. **Out of scope:** production
deployment, automatic merge, real robot control, live customer data,
re-architecture of the real routing system. Results are *directional* — they
validate the shape of the problem and the fix, not exact production numbers.

See [`docs/EXPLAINER.md`](docs/EXPLAINER.md) for the full walkthrough.
