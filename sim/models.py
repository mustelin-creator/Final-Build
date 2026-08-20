"""Core data types for the command-submission simulation.

These are deliberately small, immutable-ish dataclasses. They stand in for the
real command envelope that an operator would submit when overriding a robot's
route during a shift change.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional


class Priority(str, Enum):
    """Command priority tier.

    ``SAFETY_CRITICAL`` commands (e.g. an emergency stop or a re-route away from
    a human) must not be starved behind a backlog of routine overrides. The
    improved service uses this to give safety-critical work a scheduling edge.
    """

    SAFETY_CRITICAL = "safety_critical"
    NORMAL = "normal"


@dataclass(frozen=True)
class RouteOverride:
    """A single route-override command submitted by an operator."""

    operator_id: str
    robot_id: str
    target_zone: str
    priority: Priority = Priority.NORMAL
    # A client-generated idempotency key. Retries of the *same* logical action
    # reuse the same key so the server can collapse duplicates. If the caller
    # does not supply one, we derive a stable key from the command's identity.
    idempotency_key: Optional[str] = None

    def key(self) -> str:
        if self.idempotency_key is not None:
            return self.idempotency_key
        raw = f"{self.operator_id}:{self.robot_id}:{self.target_zone}".encode()
        return "auto-" + hashlib.sha1(raw).hexdigest()[:16]

    @property
    def command_type(self) -> str:
        return "route_override"


@dataclass
class SubmissionResult:
    """The outcome of a single submission attempt."""

    command_id: str
    idempotency_key: str
    latency_s: float
    deduplicated: bool
    priority: Priority
    attempt: int = 1


@dataclass
class OperatorReport:
    """What one simulated operator experienced across the shift change."""

    operator_id: str
    results: list = field(default_factory=list)
    retries: int = 0
