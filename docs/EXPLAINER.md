# Explainer — Command Queue Latency Sandbox

> **Audience note.** This document starts from deep background for readers new
> to queueing/observability, then narrows to the specific change. If you already
> know how single-server queues back up under load, skip to *Intuition*.

## Background

### The wider picture (for newcomers)

A *command queue* is the path a user action takes from "button pressed" to
"the system has durably accepted and acted on it." For Acme's fleet, an
operator issuing a **route override** submits a command that must be recorded
and fanned out to downstream services. Three forces make this path slow under
load:

- **Serialization / locking.** If a shared lock is held for the whole operation,
  concurrent submissions must wait their turn. With one lock and *N* operators,
  the *N*-th submission waits behind *N-1* others — latency grows linearly with
  concurrency.
- **Contention (DB / RPC).** Writing to a datastore and fanning out RPCs each
  take time; doing them *inside* the lock lengthens the time the lock is held,
  which multiplies the serialization cost above.
- **Retries and double-clicks.** When the UI feels slow, operators resubmit. If
  the system has no notion of "I've seen this before," each resubmission becomes
  a *new* command — adding load *and* risking conflicting route commands.

> **Key concept — idempotency.** An operation is *idempotent* if doing it twice
> has the same effect as doing it once. Attaching an *idempotency key* to a
> submission lets the server collapse retries/duplicates onto the first
> accepted command instead of creating a second one.

### The specific problem

Per the PRD (Jira **ROBO-2891**, customer *FleetOps Logistics*): during shift
changes, 3+ operators submit overrides concurrently and submission latency jumps
from `<1s` to **4–8s**, with retries producing conflicting/duplicate commands.
This is flagged **safety-adjacent** and a renewal risk.

This repository was greenfield (only a `README.md`). The change adds a
**sandboxed simulation** that reproduces the slowdown and demonstrates a fix,
with the observability the PRD requires.

## Intuition

Model the submission path as a queue with a fixed amount of work per command
(lock + DB write + RPC fanout ≈ 150 ms). Two things determine latency:

1. **How many servers run in parallel?** One global lock = one server. During a
   burst of ~40 submissions arriving over ~2s, a single 6.7-req/s server cannot
   keep up, so a backlog forms and the tail balloons to multiple seconds.
2. **Do retries add more work or collapse?** Without dedupe, every retry/
   double-click is extra work *and* an extra (possibly conflicting) command.

The fix is two orthogonal moves. **Shard the lock** (4 parallel workers) and
**hold it only briefly** (DB/RPC off the critical section) so service rate
exceeds arrival rate and no backlog forms. **Turn on dedupe** so retries and
double-clicks collapse to a single command. Concretely, with seeded input:

```
baseline : p50 4.14s  p95 4.45s  p99 4.52s  maxdepth 31  duplicates 61
improved : p50 0.15s  p95 0.19s  p99 0.23s  maxdepth  1  duplicates  0
```

## Code

The simulator is a deterministic discrete-event loop; nothing sleeps or hits a
network, so a seed fully determines the result.

**`sim/bottlenecks.py`** — the cost model. `lock_hold_s` is the whole critical
section in baseline, but only `lock` overhead when `offload_db_rpc` is on:

```python
@property
def lock_hold_s(self) -> float:
    if self.offloaded:
        return self.lock
    return self.lock + self.db + self.rpc
```

**`sim/idempotency.py`** — the dedupe store. First key wins; later ones collapse:

```python
def register(self, key: str, now_s: float) -> RegisterResult:
    existing = self._records.get(key)
    if existing is not None:
        self.collapsed_count += 1
        return RegisterResult(is_new=False, record=existing)
    record = IdempotencyRecord(key, SubmissionState.IN_FLIGHT, now_s)
    self._records[key] = record
    return RegisterResult(is_new=True, record=record)
```

**`sim/command_service.py`** — the event loop with two event kinds (`ARRIVAL`,
`DEPARTURE`) and a `try_dispatch` that assigns waiting work to free workers. On
arrival, dedupe may collapse the submission; otherwise it enters a ready queue
(safety-critical first under backpressure). On departure, a command is emitted,
a trace is recorded, and if the operator would have perceived lag beyond
`retry_threshold_s`, a retry (same key) is scheduled. `ServiceConfig.baseline()`
and `ServiceConfig.improved()` bundle the toggles.

**`observability/metrics.py` / `tracing.py`** — nearest-rank percentiles, queue
depth samples, throughput; and per-command spans (`queue_wait`, `lock_hold`,
`db_write`, `rpc_fanout`) exported as JSON for incident diagnosis.

**`loadtest/`** — `workload.py` builds the seeded shift-change burst (including
double-click duplicates) from `fixtures/shift_change.json`;
`shift_change_loadtest.py` runs both scenarios, prints a PASS/FAIL SLO report,
and writes artifacts (metrics, slowest traces, audit log, comparison SVG).

## Verification

Automated (deterministic, `python -m pytest -q` → **14 passed**):

- **Unit** (`tests/test_idempotency.py`): first submission is new; duplicates and
  many retries collapse; distinct keys don't collapse; completed records are
  reused.
- **Integration** (`tests/test_latency_slo.py`): baseline p95 > 3s with
  duplicates > 0 (degradation reproduced); improved p95 < 1s and p99 < 2s;
  improved emits exactly one command per key with dedupe collapses > 0; improved
  beats baseline on p95 and queue depth; traces cover the whole path; identical
  seeds give identical results; SLO holds for 3, 4 and 5 operators.

Manual QA:

1. `python -m loadtest.shift_change_loadtest --scenario both --operators 5` and
   confirm baseline FAILs the SLOs while improved PASSes.
2. Add `--write` and inspect `examples/*_metrics.json`,
   `examples/*_slowest_traces.json`, `examples/*_audit_log.jsonl` and
   `dashboards/latency_comparison.svg`.
3. Sweep `--operators 3|4|5` to see the SLO hold under the improved config.

## Alternatives

<table>
<tr><th>Approach</th><th>Pros</th><th>Cons</th></tr>
<tr>
<td><b>Real asyncio service + wall-clock load test</b> (instead of a discrete-event sim)</td>
<td>Closer to production semantics; exercises real concurrency primitives.</td>
<td>Flaky/slow tests (wall-clock timing in CI); harder to reproduce 4–8s deterministically; more setup for a directional prototype.</td>
</tr>
<tr>
<td><b>Pure analytical queueing model</b> (M/D/1 formulas, no event loop)</td>
<td>Instant; no code to run; textbook-clean.</td>
<td>Can't show retries/dedupe/backpressure dynamics or emit traces/audit logs; less convincing as a before/after artifact.</td>
</tr>
</table>

## Suggested people to talk to

This repository was greenfield — the only prior commit is the initial scaffold
by **mustelin-creator (mmustelin@makenotion.com)**, so there is no existing
code-owner history for these files. For the *domain*, the best people to review
are whoever owns **ROBO-2891** and the FleetOps command-queue/routing service,
since the cost model's assumptions (lock hold time, DB/RPC split, safety-critical
classification) should be validated against the real submission path.

## Quiz

<details>
<summary>1. Why does baseline latency reach ~4.5s with only ~150 ms of work per command?</summary>

**Answer: B — a single global lock serializes submissions, so a burst forms a
backlog.** (A) The per-command work is unchanged between scenarios. (C) There is
no real network. (D) Nothing sleeps. With one server at ~6.7 req/s and ~40
arrivals over ~2s, the queue backs up and the tail grows to multiple seconds.
</details>

<details>
<summary>2. In the improved config, where does the biggest latency win come from?</summary>

**Answer: parallelism + short lock hold.** Sharding to 4 workers and moving
DB/RPC off the critical section pushes service rate above arrival rate, so
essentially no backlog forms (max depth drops from 31 to 1). Dedupe is important
for *correctness* (no duplicates) but here retries never fire because latency is
already low.
</details>

<details>
<summary>3. Why are there 61 "duplicate commands" in baseline but 0 in improved?</summary>

**Answer:** In baseline, dedupe is off, so retries (triggered once latency
exceeds 1.5s) and double-clicks each become separate emitted commands for the
same key. In improved, dedupe collapses any repeat of a key, so each key emits
exactly one command.
</details>

<details>
<summary>4. Why is the simulator a discrete-event model instead of real asyncio?</summary>

**Answer:** Determinism and speed. A seeded event loop reproduces the exact same
p95/p99 every run, so the SLO tests are stable and fast — critical for a
directional prototype and CI. See *Alternatives* for the trade-off.
</details>

<details>
<summary>5. What does backpressure do, and when does it engage?</summary>

**Answer:** When `backpressure` is on and the ready-queue depth is at/above
`backpressure_depth` (default 8), safety-critical commands (e.g.
`priority_reroute`) are dispatched ahead of routine ones. It only matters under
deep backlog; in the healthy improved run the depth stays at ~1, so it rarely
triggers — which is the point.
</details>
