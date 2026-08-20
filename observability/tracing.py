"""Minimal tracing model for the command-submission path.

A real system would emit OpenTelemetry spans to a collector. Here we model the
same *shape* with plain dataclasses so a reviewer can see, per command, how the
time was spent: waiting in the queue, checking idempotency, holding the lock,
writing to the (mock) DB, and fanning out the (mock) RPC.

Traces are keyed by a ``trace_id`` (one per command attempt) and can be
exported to JSON for "incident diagnosis" in the README/dashboards.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass
class Span:
    name: str
    start_s: float
    end_s: float
    attributes: Dict[str, object] = field(default_factory=dict)

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s

    def as_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "start_s": round(self.start_s, 4),
            "end_s": round(self.end_s, 4),
            "duration_s": round(self.duration_s, 4),
            "attributes": self.attributes,
        }


@dataclass
class Trace:
    trace_id: str
    operator_id: str
    command_type: str
    idempotency_key: str
    spans: List[Span] = field(default_factory=list)

    def add_span(
        self,
        name: str,
        start_s: float,
        end_s: float,
        attributes: Optional[Dict[str, object]] = None,
    ) -> None:
        self.spans.append(Span(name, start_s, end_s, attributes or {}))

    @property
    def total_latency_s(self) -> float:
        if not self.spans:
            return 0.0
        return max(s.end_s for s in self.spans) - min(s.start_s for s in self.spans)

    def as_dict(self) -> Dict[str, object]:
        return {
            "trace_id": self.trace_id,
            "operator_id": self.operator_id,
            "command_type": self.command_type,
            "idempotency_key": self.idempotency_key,
            "total_latency_s": round(self.total_latency_s, 4),
            "spans": [s.as_dict() for s in self.spans],
        }


class TraceCollector:
    """Collects traces during a run and can export the slowest ones."""

    def __init__(self) -> None:
        self._traces: List[Trace] = []

    def start_trace(
        self, trace_id: str, operator_id: str, command_type: str, idempotency_key: str
    ) -> Trace:
        trace = Trace(trace_id, operator_id, command_type, idempotency_key)
        self._traces.append(trace)
        return trace

    def all(self) -> List[Trace]:
        return list(self._traces)

    def slowest(self, n: int = 5) -> List[Trace]:
        return sorted(self._traces, key=lambda t: t.total_latency_s, reverse=True)[:n]

    def export_slowest(self, n: int = 5) -> List[Dict[str, object]]:
        return [t.as_dict() for t in self.slowest(n)]
