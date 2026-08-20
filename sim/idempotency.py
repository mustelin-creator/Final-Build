"""Idempotency / dedupe layer for command submission.

The incident report notes that when submissions are slow, operators retry. With
no dedupe, each retry creates a *new* route command -- that is how you end up
with duplicated or conflicting routing commands, which is the safety-adjacent
risk in the PRD.

The fix is a classic idempotency key. The first submission for a given key
"wins" and creates the command; any submission that arrives while the first is
still in flight, or after it has completed, gets the *same* command id back and
does not create a second command.

This store is safe under ``asyncio`` concurrency: an ``asyncio.Lock`` guards the
bookkeeping, and in-flight keys are tracked with an ``asyncio.Event`` so racing
duplicates wait for the winner instead of both creating commands.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Dict


@dataclass
class _Entry:
    command_id: str | None = None
    done: asyncio.Event = field(default_factory=asyncio.Event)


class IdempotencyStore:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._entries: Dict[str, _Entry] = {}
        self.created = 0
        self.deduplicated = 0

    async def begin(self, key: str) -> tuple[bool, _Entry]:
        """Try to claim ``key``.

        Returns ``(is_winner, entry)``. The winner must create the command and
        then call :meth:`complete`. A non-winner should await ``entry.done`` and
        reuse ``entry.command_id``.
        """
        async with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                entry = _Entry()
                self._entries[key] = entry
                self.created += 1
                return True, entry
            self.deduplicated += 1
            return False, entry

    async def complete(self, key: str, command_id: str) -> None:
        async with self._lock:
            entry = self._entries[key]
            entry.command_id = command_id
        entry.done.set()

    def snapshot(self) -> dict:
        return {"created": self.created, "deduplicated": self.deduplicated}
