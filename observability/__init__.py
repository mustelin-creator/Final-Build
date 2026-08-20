"""Observability package for the command-submission prototype.

Two small, dependency-free building blocks:

* :mod:`observability.metrics` -- latency percentiles, queue depth, throughput.
* :mod:`observability.tracing` -- per-stage spans so a slow submission can be
  diagnosed after the fact.

In production these would be your metrics backend (Prometheus/OTel) and a
tracing system (OpenTelemetry/Jaeger). Here they are just enough to prove the
observability acceptance criteria in the PRD.
"""
