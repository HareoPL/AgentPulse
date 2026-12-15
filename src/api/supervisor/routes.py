"""Trasy `/api/supervisor/*` Agenta Zarządcy: `GET /api/supervisor/inbox` — skrzynka zdarzeń Z2 (AGP-048),
`POST /api/supervisor/answers` — odpowiedź Zarządcy z cytatem albo eskalacja (AGP-185, `answers.py`),
`POST /api/supervisor/reviews` — szkic odbioru Zarządcy dla zdarzenia `READY_FOR_REVIEW` (AGP-180, `reviews.py`).

Dyspozytor `handle_supervisor` jest zarejestrowany w fasadzie `src/server.py` dla `GET` i `POST`. Skrzynka tylko
czyta bufor pytań i magazyn zdarzeń `READY_FOR_REVIEW` (bez Herdr).
"""
from __future__ import annotations

import time
from typing import Any

from src.adapters.review_store import ReviewStore, get_review_store
from src.adapters.supervisor_config import read_supervisor_level
from src.api.supervisor.answers import handle_answers_post
from src.api.supervisor.escalations import handle_diagnoses_post
from src.api.supervisor.reviews import handle_reviews_post, review_store_for
from src.domain.supervisor_inbox import build_inbox_payload
from src.domain.supervisor_review import build_review_events
from src.question_buffer import QuestionBuffer, get_question_buffer
from src.question_store import STATE_PENDING_SUPERVISOR

SUPERVISOR_API_PREFIX = "/api/supervisor/"
SUPERVISOR_INBOX_PATH = "/api/supervisor/inbox"
SUPERVISOR_ANSWERS_PATH = "/api/supervisor/answers"
SUPERVISOR_REVIEWS_PATH = "/api/supervisor/reviews"
SUPERVISOR_DIAGNOSES_PATH = "/api/supervisor/diagnoses"


def inbox_payload(buf: QuestionBuffer, level: str, now: float, reviews: ReviewStore | None = None) -> dict[str, Any]:
    """Odpowiedź skrzynki: pytania `PENDING_SUPERVISOR` i zdarzenia `READY_FOR_REVIEW` (`$defs/supervisor_inbox_response`)."""
    store = reviews if reviews is not None else get_review_store()
    review_events = build_review_events(store.pending(now), now)
    return build_inbox_payload(level, buf.items_in_state(STATE_PENDING_SUPERVISOR), now, review_events)


def _handle_inbox_get(handler: Any) -> None:
    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    level = read_supervisor_level(handler.repo_root)
    handler._send_json(200, inbox_payload(buf, level, time.time(), review_store_for(handler)))


def handle_supervisor(handler: Any, method: str, path: str) -> bool:
    """Dyspozytor ścieżek `/api/supervisor/*`; nieobsłużona ścieżka albo metoda ⇒ `False`."""
    if not path.startswith(SUPERVISOR_API_PREFIX):
        return False
    norm = path.rstrip("/")
    if method == "GET" and norm == SUPERVISOR_INBOX_PATH:
        _handle_inbox_get(handler)
        return True
    if method == "POST" and norm == SUPERVISOR_ANSWERS_PATH:
        handle_answers_post(handler)
        return True
    if method == "POST" and norm == SUPERVISOR_REVIEWS_PATH:
        handle_reviews_post(handler)
        return True
    if method == "POST" and norm == SUPERVISOR_DIAGNOSES_PATH:
        handle_diagnoses_post(handler)
        return True
    return False
