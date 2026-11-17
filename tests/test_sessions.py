"""Testy magazynu sesji w pamięci procesu (`src/domain/sessions.py`, D-19, AGP-104)."""
from __future__ import annotations

import threading

from src.domain.sessions import SessionStore


def test_created_session_is_valid_until_revoked() -> None:
    store = SessionStore()
    sid = store.create()
    assert store.is_valid(sid)
    store.revoke(sid)
    assert not store.is_valid(sid)


def test_unknown_and_empty_ids_are_invalid() -> None:
    store = SessionStore()
    store.create()
    assert not store.is_valid("")
    assert not store.is_valid("nieznana-sesja")
    store.revoke("nieznana-sesja")


def test_ids_are_random_urlsafe_and_independent() -> None:
    store = SessionStore()
    first, second = store.create(), store.create()
    assert first != second
    assert len(first) >= 43 and all(c.isalnum() or c in "-_" for c in first)
    store.revoke(first)
    assert store.is_valid(second)


def test_separate_stores_do_not_share_sessions() -> None:
    sid = SessionStore().create()
    assert not SessionStore().is_valid(sid)


def test_concurrent_create_keeps_every_session() -> None:
    store = SessionStore()
    created: list[str] = []
    lock = threading.Lock()

    def worker() -> None:
        for _ in range(50):
            sid = store.create()
            with lock:
                created.append(sid)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(created)) == 400
    assert all(store.is_valid(sid) for sid in created)
