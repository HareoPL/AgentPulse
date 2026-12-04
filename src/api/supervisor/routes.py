"""Trasy `/api/supervisor/*` Agenta Zarządcy: `GET /api/supervisor/inbox` — skrzynka zdarzeń Z2 (AGP-048),
`POST /api/supervisor/answers` — odpowiedź Zarządcy z cytatem albo eskalacja (AGP-185, `answers.py`).

Dyspozytor `handle_supervisor` jest zarejestrowany w fasadzie `src/server.py` dla `GET` i `POST`. Skrzynka tylko
czyta bufor pytań (bez Herdr).
"""
from __future__ import annotations

import time
from typing import Any

from src.adapters.supervisor_config import read_supervisor_level
from src.api.supervisor.answers import handle_answers_post
from src.domain.supervisor_inbox import build_inbox_payload
from src.question_buffer import QuestionBuffer, get_question_buffer
from src.question_store import STATE_PENDING_SUPERVISOR

SUPERVISOR_API_PREFIX = "/api/supervisor/"
SUPERVISOR_INBOX_PATH = "/api/supervisor/inbox"
SUPERVISOR_ANSWERS_PATH = "/api/supervisor/answers"


def inbox_payload(buf: QuestionBuffer, level: str, now: float) -> dict[str, Any]:
    """Odpowiedź skrzynki z pytań `PENDING_SUPERVISOR` bufora (`$defs/supervisor_inbox_response`)."""
    return build_inbox_payload(level, buf.items_in_state(STATE_PENDING_SUPERVISOR), now)


def _handle_inbox_get(handler: Any) -> None:
    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    level = read_supervisor_level(handler.repo_root)
    handler._send_json(200, inbox_payload(buf, level, time.time()))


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
    return False
