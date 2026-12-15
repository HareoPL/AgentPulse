"""Zdarzenia `READY_FOR_REVIEW` skrzynki Zarządcy: zapis po `QA PASS` i zamknięcie po odbiorze (AGP-180, D-26).

`install_review_events` (wołane w `create_server` przy podanym `db_path`) tworzy magazyn procesu z bazą serwera, zanim
ruszy demon i słuchacz QA, i podpina `record_ready_for_review` jako słuchacza `QA PASS` nadzoru QA. Późniejsze
wywołania bez magazynu — `close_review_events` z odbioru, budzik — dostają ten sam obiekt z `get_review_store()`.
Zdarzenie powstaje na każdym poziomie Zarządcy; budzik i `ap-answer review` działają tylko w `Z2`.
"""
from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from src.adapters.review_store import ReviewStore, get_review_store
from src.api.supervisor.escalation_events import install_escalation_events
from src.domain.supervisor_review import is_valid_review_id, new_review_id

logger = logging.getLogger("agentpulse.supervisor_review_events")

REVIEW_TOKEN_BYTES = 3
Clock = Callable[[], float]


class ReadyListenerTarget(Protocol):
    """Część `QASupervisor` używana przez podpięcie słuchacza `QA PASS`."""

    def set_ready_listener(self, fn: Callable[[str, str, str], None] | None) -> None: ...


def record_ready_for_review(
    repo: str, ticket: str, head: str, store: ReviewStore | None = None, clock: Clock = time.time,
) -> str:
    """Zdarzenie `READY_FOR_REVIEW` dla `(repo, ticket)` przy HEAD `head`; zwraca `id` albo `""` (ticket spoza wzorca)."""
    new_id = new_review_id(ticket, secrets.token_hex(REVIEW_TOKEN_BYTES))
    if not is_valid_review_id(new_id) or not head:
        logger.warning("Skrzynka Zarządcy: pominięto READY_FOR_REVIEW dla %s/%s (ticket albo HEAD spoza wzorca).", repo, ticket)
        return ""
    event_id = (store or get_review_store()).record_ready(repo, ticket, head, clock(), new_id)
    logger.info("Skrzynka Zarządcy: READY_FOR_REVIEW %s dla %s/%s @ %s.", event_id or "(błąd zapisu)", repo, ticket, head)
    return event_id


def close_review_events(repo: str, ticket: str, store: ReviewStore | None = None, clock: Clock = time.time) -> None:
    """Zamyka zdarzenie ticketu po odbiorze Właściciela (retencja 30 dni w magazynie)."""
    (store or get_review_store()).close(repo, ticket, clock())


def install_review_events(qa_supervisor: ReadyListenerTarget, db_path: str | Path) -> ReviewStore:
    """Magazyn procesu na bazie serwera i słuchacze `QA PASS` oraz eskalacji QA; zwraca magazyn review."""
    store = get_review_store(db_path=db_path)
    qa_supervisor.set_ready_listener(record_ready_for_review)
    if hasattr(qa_supervisor, "set_escalation_listener"):
        install_escalation_events(qa_supervisor, db_path)  # type: ignore[arg-type]
    return store
