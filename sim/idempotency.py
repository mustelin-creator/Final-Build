"""Idempotency / dedupe layer.

Operators retry route overrides when the UI feels slow, and double-clicks
happen. Without dedupe, each of those becomes a *separate* route command, which
is exactly how conflicting/duplicated commands reach the fleet. The PRD lists
idempotency as a hard requirement.

The store maps an idempotency key to the state of the first accepted
submission. A second submission carrying the same key is *collapsed*: it
returns the in-flight/first result instead of creating new work.

This is a synchronous, single-threaded store which is all the discrete-event
simulator needs. In a real service this would be backed by a shared datastore
with an atomic put-if-absent.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, Optional


class SubmissionState(Enum):
    IN_FLIGHT = "in_flight"
    COMPLETED = "completed"


@dataclass
class IdempotencyRecord:
    key: str
    state: SubmissionState
    first_seen_s: float
    command_id: Optional[str] = None


@dataclass
class RegisterResult:
    """Outcome of trying to register a submission by its idempotency key."""

    is_new: bool
    record: IdempotencyRecord


class IdempotencyStore:
    def __init__(self) -> None:
        self._records: Dict[str, IdempotencyRecord] = {}
        self.collapsed_count = 0

    def register(self, key: str, now_s: float) -> RegisterResult:
        """Register ``key`` if unseen; otherwise report a collapse.

        Returns ``is_new=True`` when this is the first time we have seen the
        key (the caller should do the real work). ``is_new=False`` means a
        duplicate/retry was collapsed onto the existing record.
        """
        existing = self._records.get(key)
        if existing is not None:
            self.collapsed_count += 1
            return RegisterResult(is_new=False, record=existing)
        record = IdempotencyRecord(
            key=key, state=SubmissionState.IN_FLIGHT, first_seen_s=now_s
        )
        self._records[key] = record
        return RegisterResult(is_new=True, record=record)

    def mark_completed(self, key: str, command_id: str) -> None:
        record = self._records.get(key)
        if record is not None:
            record.state = SubmissionState.COMPLETED
            record.command_id = command_id

    def has(self, key: str) -> bool:
        return key in self._records
