"""Drafts waiting for a Confirm tap. In memory only: a restart drops them (by design).

A draft belongs to the whole bot, not one chat: either allowed user can tap Confirm.
`take` removes the draft in one step, so a double tap can never commit twice.
"""

import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from albie import clock

EXPIRY = timedelta(hours=24)


@dataclass
class Pending:
    draft_id: str
    kind: str  # "receipt" for now; sale/purchase/adjustment arrive in M4
    payload: Any
    created: datetime = field(default_factory=clock.now)


class PendingStore:
    def __init__(self) -> None:
        self._drafts: dict[str, Pending] = {}
        self._editing: dict[int, str] = {}  # user_id -> draft_id awaiting an edit reply

    def _purge(self) -> None:
        cutoff = clock.now() - EXPIRY
        for draft_id in [d for d, p in self._drafts.items() if p.created < cutoff]:
            del self._drafts[draft_id]
        self._editing = {u: d for u, d in self._editing.items() if d in self._drafts}

    def add(self, kind: str, payload: Any) -> Pending:
        self._purge()
        pending = Pending(secrets.token_hex(4), kind, payload)
        self._drafts[pending.draft_id] = pending
        return pending

    def get(self, draft_id: str) -> Pending | None:
        self._purge()
        return self._drafts.get(draft_id)

    def take(self, draft_id: str) -> Pending | None:
        self._purge()
        return self._drafts.pop(draft_id, None)

    def restore(self, pending: Pending) -> None:
        """Put a taken draft back, e.g. when the Sheet write failed."""
        self._drafts[pending.draft_id] = pending

    def start_edit(self, user_id: int, draft_id: str) -> None:
        self._editing[user_id] = draft_id

    def editing(self, user_id: int) -> str | None:
        self._purge()
        return self._editing.get(user_id)

    def stop_edit(self, user_id: int) -> None:
        self._editing.pop(user_id, None)
