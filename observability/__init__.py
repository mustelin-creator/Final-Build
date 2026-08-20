"""Observability helpers for the command-queue latency sandbox.

This package provides two small, dependency-free building blocks:

* ``metrics`` - latency percentiles, queue-depth samples and throughput.
* ``tracing`` - lightweight spans that model the command-submission path.

Everything here operates on *virtual* (simulated) time produced by the
discrete-event simulator in :mod:`sim`, so results are deterministic and
reproducible from a seed. Nothing in this package talks to a real metrics
backend, tracer, or network.
"""
