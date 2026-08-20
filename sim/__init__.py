"""Sandbox simulation of the route-override command-submission path.

Nothing in this package touches real robots, real services, or live data. It is
a deterministic discrete-event model whose only purpose is to reproduce the
*shape* of the shift-change slowdown described in the PRD and to demonstrate
that an idempotency/dedupe layer plus reduced lock contention can bring p95
latency back under one second.
"""
