from datetime import timedelta

from albie import clock, pending
from albie.pending import PendingStore


def test_take_is_once_only():
    store = PendingStore()
    p = store.add("receipt", object())
    assert store.take(p.draft_id) is p and store.take(p.draft_id) is None


def test_drafts_expire_after_24h(monkeypatch):
    store = PendingStore()
    p = store.add("receipt", object())
    store.start_edit(1, p.draft_id)
    later = clock.now() + timedelta(hours=24, minutes=1)
    monkeypatch.setattr(pending.clock, "now", lambda: later)
    assert store.get(p.draft_id) is None and store.editing(1) is None
