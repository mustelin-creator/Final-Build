"""A minimal span tracer so a slow submission can be diagnosed after the fact.

A :class:`Trace` is a tree of spans with wall-clock durations. The service opens
spans around each stage (``lock_wait``, ``reserve``, ``db_write``,
``rpc_fanout`` ...). After a run we can dump the trace of, say, the slowest
baseline submission and *see* where the time went -- which is exactly what an
on-call engineer needs during an incident.
"""

from __future__ import annotations

import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class Span:
    name: str
    start: float
    end: Optional[float] = None
    children: List["Span"] = field(default_factory=list)

    @property
    def duration_ms(self) -> float:
        if self.end is None:
            return 0.0
        return (self.end - self.start) * 1000.0


@dataclass
class Trace:
    trace_id: str
    root: Span
    _stack: List[Span] = field(default_factory=list)

    @classmethod
    def start(cls, trace_id: str) -> "Trace":
        root = Span(name="submit", start=time.perf_counter())
        t = cls(trace_id=trace_id, root=root)
        t._stack.append(root)
        return t

    @asynccontextmanager
    async def span(self, name: str):
        s = Span(name=name, start=time.perf_counter())
        self._stack[-1].children.append(s)
        self._stack.append(s)
        try:
            yield s
        finally:
            s.end = time.perf_counter()
            self._stack.pop()

    def finish(self) -> "Trace":
        self.root.end = time.perf_counter()
        return self

    def render(self) -> str:
        lines: List[str] = [f"trace {self.trace_id} (total {self.root.duration_ms:.0f}ms)"]

        def walk(span: Span, depth: int) -> None:
            indent = "  " * depth
            lines.append(f"{indent}- {span.name}: {span.duration_ms:.0f}ms")
            for child in span.children:
                walk(child, depth + 1)

        for child in self.root.children:
            walk(child, 1)
        return "\n".join(lines)
