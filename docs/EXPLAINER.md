# Explainer: reproducing and fixing command-queue latency during shift changes

> **Audience note.** This is written to be read top-to-bottom by someone who has
> never seen the codebase. If you already know the incident and just want the
> change, skip to **Code** and **Verification**.

## Background

### The deep version (skip if you know the domain)

Acme Robotics fleets are supervised by human **operators**. Most of the time
robots follow planned routes on their own, but an operator can step in and issue
a **route override** — "robot R-307, go to exit-N instead." An override is a
*command*: it is submitted, persisted, and fanned out to the services that
actually act on it (the routing planner, telemetry, an audit trail, and so on).

The moment that matters is the **shift change**. Three daily handoffs, and at
each one several operators are reconciling the floor at the same time — checking
which robots are where, and re-routing a burst of them within a few seconds. So
the command-submission path, which is comfortable at one-override-at-a-time, is
suddenly asked to absorb *many concurrent submissions from several operators at
once*.

> **Definition — submission latency.** The wall-clock time from when an operator
> hits "submit" to when the system has durably accepted the command. The PRD's
> target is **under 1 second**; the incident sees **4–8 seconds**.

### The narrow version (directly relevant)

Jira **ROBO-2891** reports that during shift changes, with 3+ concurrent
operators, submission latency degrades from <1s to 4–8s. Two things go wrong at
once:

1. **Latency** balloons — operators stare at a spinner.
2. Because it is slow, operators **retry** (or double-click), and with no
   deduplication each retry becomes *another* route command. Now you have
   duplicated or conflicting commands for the same robot. That is the
   safety-adjacent part.

The PRD asks us to *reproduce this in a load test*, find the bottleneck, and
prototype a fix behind a safe toggle — without touching production or real
robots. This repository is that prototype.

## Intuition

Picture the submission path as a single-lane toll booth. In the **baseline**, a
car (a submission) drives up to the booth, and the operator in the booth does
*everything* while the barrier is down: takes a ticket (reserve), stamps a
ledger (DB write), and phones five different offices one after another (RPC
fan-out) — and only then raises the barrier for the next car. One car takes
about 175 ms of booth time. That is fine when cars trickle in. But at shift
change 30 cars arrive at once, so the 30th car waits behind 29 × 175 ms ≈ 5
seconds. The booth (a single global lock) is the bottleneck, and the trace
confirms it:

```
trace op-5:...:1 (total 5990ms)
  - lock_wait: 5814ms      <-- essentially all of it is waiting for the lock
  - reserve: 4ms
  - db_write: 45ms
  - rpc_fanout_sequential: 127ms
```

The fix is to make the booth do the *minimum* behind the barrier. The only thing
that truly needs the lock is taking a ticket / assigning a sequence number
(≈ 4 ms). Stamping the ledger and phoning the offices can happen off to the
side, and the five phone calls can be made **at the same time** instead of one
after another. Add a parking lot with a fixed number of spaces (a bounded pool)
so we do not overwhelm the ledger, and let ambulances (safety-critical
overrides) jump the queue. Now the 30 cars flow through in a few hundred
milliseconds.

The second problem — duplicates — is solved with an **idempotency key**. Each
logical override carries a stable key (operator + robot + target). The first
submission for a key creates the command; any retry or double-click with the
same key gets the *same* command id back and creates nothing new.

> **Key idea.** Two independent wins from one change: (1) shrink the critical
> section + parallelize I/O to kill tail latency, and (2) idempotency keys to
> make retries safe. Both live behind toggles so we can A/B them.

## Code

Everything is a small, readable module. The important design choice is that the
*same* `submit()` method changes its control flow based on toggles in
`SimConfig`, so baseline and improved are genuinely the same code path.

**The cost model** (`sim/bottlenecks.py`) puts the modeled costs in one place —
locking, DB contention, RPC fan-out — so the service code is about *control
flow*, not magic numbers:

```python
async def db_write(cfg, concurrent_writers):
    # cost grows with concurrent writers -> models row-lock/pool contention
    penalty = cfg.db_contention_ms * max(0, concurrent_writers - 1)
    await _sleep_ms(cfg.db_write_ms + penalty, cfg)
```

**The service** (`sim/command_service.py`) has two branches. Baseline holds the
global lock across the whole path:

```python
async def _submit_big_lock(self, cmd, trace):
    async with trace.span("lock_wait"):
        await self._queue_lock.acquire()
    try:
        await bottlenecks.acquire_reserve(self.cfg)       # reserve
        await bottlenecks.db_write(self.cfg, ...)          # DB write (still locked)
        for _ in range(self.cfg.rpc_fanout):               # fan-out, one by one
            await bottlenecks.rpc_call(self.cfg)
    finally:
        self._queue_lock.release()
```

Improved holds the lock only for the reserve, then does the heavy work outside
it, with a concurrent fan-out and a bounded pool:

```python
async def _submit_short_lock(self, cmd, trace):
    async with trace.span("lock_wait"):
        await self._queue_lock.acquire()
    try:
        await bottlenecks.acquire_reserve(self.cfg)        # tiny critical section
    finally:
        self._queue_lock.release()

    async with self._db_pool:                              # backpressure
        await bottlenecks.db_write(self.cfg, ...)
    await asyncio.gather(                                   # fan-out concurrently
        *(bottlenecks.rpc_call(self.cfg) for _ in range(self.cfg.rpc_fanout))
    )
```

**Idempotency** (`sim/idempotency.py`) is a small async store. The first caller
for a key becomes the "winner" and creates the command; racing duplicates wait
on an `asyncio.Event` and reuse the winner's command id:

```python
is_winner, entry = await self._idem.begin(key)
if not is_winner:
    await entry.done.wait()
    return SubmissionResult(command_id=entry.command_id, deduplicated=True, ...)
```

**Observability** (`observability/`) records a latency sample per submission
(tagged by command type and priority), samples queue depth over time, and offers
a span tracer so the slowest submission can be rendered as the trace shown above.

**The load harness** (`loadtest/shift_change_loadtest.py`) models the shift
change honestly: each operator fires their whole burst of overrides
concurrently, a fraction are double-submitted (the double-click), and any
submission slower than the retry threshold is resubmitted with the same key.

**Dashboards** (`dashboards/`) ship a Grafana-style `dashboard.json` with three
alerts (route-override p95 > 1s, queue depth high, safety-critical p95 > 1s) and
a generator that renders the two PNG panels checked into
`dashboards/screenshots/`.

## Verification

Two things were verified: the *mechanism* (idempotency correctness) and the
*acceptance criteria* (SLOs).

**Automated tests** (`python -m unittest discover -s tests -v`, 11 tests, ~4.5s):

- `tests/test_idempotency.py` — sequential resubmits and 8-way concurrent
  duplicates both collapse to a single command id; distinct keys stay distinct;
  with dedupe off a resubmit *does* create a second command (proving the toggle
  matters); priority survives dedupe.
- `tests/test_slo.py` — runs both scenarios at `time_scale=1.0` and asserts the
  PRD acceptance criteria directly: baseline p95 > 1s and baseline duplicates >
  0 (reproduces the incident), improved p95 < 1s, improved p99 < 2s, improved
  duplicates == 0.

**End-to-end run** (`python run_simulation.py`) produced:

| Metric | Baseline | Improved |
| --- | --- | --- |
| p95 | 5.64s | 0.38s |
| p99 | 5.99s | 0.39s |
| duplicate commands | 22 | 0 |
| max queue depth | 34 | 34 |

### Manual QA, step by step

1. `python -m unittest discover -s tests -v` → expect `OK`, 11 tests.
2. `python run_simulation.py` → prints the before/after table and a
   `=== verdict ===` block; expect *baseline reproduces incident: True* and
   *improved meets SLOs: True*.
3. Open `docs/results/summary.md` and the two PNGs in
   `dashboards/screenshots/`.
4. Skim `docs/results/audit_baseline.jsonl` (look for repeated
   `idempotency_key` with different `command_id` → the duplicates) vs
   `audit_improved.jsonl` (same key → `decision: deduplicated`).

## Alternatives

Two orthogonal approaches were considered instead of "shrink the lock +
idempotency key."

**Alternative A — Fully async, fire-and-forget queue (accept, then process).**
Accept the command immediately, return, and process the DB write + fan-out on a
background worker pool.

| Pros | Cons |
| --- | --- |
| Lowest possible submit latency | Operator gets "accepted" before the route is truly committed |
| Naturally smooths bursts | Harder to give an honest "it's done" signal for a safety-adjacent action |
| Decouples submission from downstream health | Needs a durable queue + failure/retry semantics to not silently drop overrides |

**Alternative B — Client-side coalescing / debounce.** Stop duplicates at the UI
by disabling the button and debouncing retries, rather than server-side
idempotency.

| Pros | Cons |
| --- | --- |
| Cheapest to build; no server change | Does nothing for latency (the real complaint) |
| Fewer duplicate requests reach the server | Only as trustworthy as the client; a stale tab or API caller still duplicates |
| Good complement to the server fix | Not authoritative — safety-adjacent guarantees shouldn't live only in the UI |

The chosen approach fixes latency *and* makes the safety guarantee authoritative
on the server; Alternative B is worth keeping as a UX nicety on top.

## Suggested people to talk to

This repository was greenfield before this change — the only prior commit is the
initial scaffold by **mustelin-creator (mmustelin@makenotion.com)**, so there is
no deep authorship history to consult on these files. For domain context the
better conversations are:

- **The PRD / product owner for "Command queue latency during shift changes"** —
  to confirm the real p99 bound, the peak concurrency envelope, and which command
  types are genuinely *safety-critical* (these are open questions in the plan).
- **Whoever owns Jira ROBO-2891 / the FleetOps account** — to check the modeled
  bottleneck (global lock + sequential fan-out) matches the real hotspot before
  anyone invests in a production fix.

## Quiz

<details>
<summary>1. In the baseline, where does almost all of the 6-second latency go?</summary>

- **A. DB write** — no; the trace shows ~45 ms.
- **B. Waiting to acquire the global lock** — ✅ correct; `lock_wait` is ~5.8 s
  of the 6.0 s because every submission serializes behind one lock.
- **C. The RPC fan-out** — no; sequential fan-out is ~127 ms.
- **D. Idempotency bookkeeping** — no; dedupe is off in the baseline.
</details>

<details>
<summary>2. Why does shrinking the critical section help so much?</summary>

- **A. It makes each DB write faster** — no; per-op cost is basically unchanged.
- **B. It removes the need for a database** — no; the DB write still happens.
- **C. It lets submissions run concurrently instead of serializing** — ✅ the
  lock now protects only a ~4 ms reserve, so 30 bursts overlap instead of queuing.
- **D. It disables retries** — no; retries are a separate concern.
</details>

<details>
<summary>3. How does the idempotency store keep two *concurrent* duplicates from creating two commands?</summary>

- **A. It rejects the second request with an error** — no; it returns the same
  result, not an error.
- **B. The first caller "wins" and others await an `asyncio.Event`, then reuse
  the winner's command id** — ✅ correct.
- **C. It relies on the client disabling the button** — no; that's Alternative B.
- **D. It uses a database unique constraint** — not in this prototype (that would
  be a fine production implementation, though).
</details>

<details>
<summary>4. Why does the SLO test use `time_scale=1.0` instead of a scaled-down clock?</summary>

- **A. To make the test slower on purpose** — no.
- **B. Because the SLOs (1s, 2s) are absolute seconds, so the modeled time must
  be real time for the thresholds to mean anything** — ✅ correct.
- **C. Because idempotency only works at scale 1.0** — no; dedupe is
  time-independent.
- **D. matplotlib requires it** — no.
</details>

<details>
<summary>5. What does the bounded DB pool (`asyncio.Semaphore`) provide in the improved path?</summary>

- **A. Backpressure — it caps concurrent DB writes so a burst can't overwhelm the
  store, at the cost of a little contention** — ✅ correct.
- **B. It guarantees zero duplicates** — no; that's the idempotency store.
- **C. It makes RPC calls sequential** — no; the fan-out uses `asyncio.gather`.
- **D. It replaces the global lock entirely** — no; a tiny reserve lock remains.
</details>

_All metrics above are from a synthetic, sandboxed run and are directional, not
production measurements._
