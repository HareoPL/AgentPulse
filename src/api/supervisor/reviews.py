"""`POST /api/supervisor/reviews` — szkic czterech pól odbioru od Zarządcy dla zdarzenia `READY_FOR_REVIEW` (AGP-180).

Kolejność sprawdzeń, każda odmowa bez zmiany magazynu: poziom `Z1` ⇒ 403, kształt ciała ⇒ 400, brak zdarzenia ⇒
404, zdarzenie `CLOSED` ⇒ 409. Sukces nadpisuje szkic ticketu (jeden aktualny szkic) i oznacza go HEAD-em zdarzenia.
Szkic trafia wyłącznie do magazynu — do pliku płotu i pól okna odbioru wstawia go Właściciel w GUI (reguła 8, D-13).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from src.adapters.review_store import SAVE_CLOSED, SAVE_OK, ReviewStore, get_review_store
from src.adapters.supervisor_config import read_supervisor_level
from src.domain.supervisor_inbox import LEVEL_Z2
from src.domain.supervisor_review import (
    REASON_INVALID_REQUEST,
    REASON_INVALID_REVIEW,
    REASON_REVIEW_CLOSED,
    REASON_REVIEW_NOT_FOUND,
    REASON_SUPERVISOR_LEVEL_Z1,
    REVIEW_CLOSED,
    ReviewDraft,
    parse_review_request,
)

logger = logging.getLogger("agentpulse.supervisor_reviews")

Response = tuple[int, dict[str, Any]]

REASON_HTTP_STATUS: dict[str, int] = {
    REASON_INVALID_REQUEST: 400,
    REASON_INVALID_REVIEW: 400,
    REASON_SUPERVISOR_LEVEL_Z1: 403,
    REASON_REVIEW_NOT_FOUND: 404,
    REASON_REVIEW_CLOSED: 409,
}
REASON_MESSAGES: dict[str, str] = {
    REASON_INVALID_REQUEST: "Wymagane: event_id (r-<TICKET>-<hex>) i obiekt fields z polami zmieniono, zmierzono, "
                            "nie_uruchomiono, co_by_to_obaliło.",
    REASON_INVALID_REVIEW: "Pole szkicu puste, nie-tekstowe, ponad 4000 znaków albo ze znakiem sterującym innym niż nowa linia.",
    REASON_SUPERVISOR_LEVEL_Z1: "Zarządca na poziomie Z1 nie przygotowuje szkiców odbioru.",
    REASON_REVIEW_NOT_FOUND: "Nie ma takiego zdarzenia READY_FOR_REVIEW (albo zastąpiło je zdarzenie nowszego commitu).",
    REASON_REVIEW_CLOSED: "Zadanie zostało już odebrane — szkic nie jest potrzebny.",
}


def review_store_for(handler: Any) -> ReviewStore:
    """Magazyn zdarzeń serwera: `db_path` handlera, gdy podany (atrapy handlerów w testach mogą go nie mieć)."""
    db_path = getattr(handler, "db_path", None)
    return get_review_store(db_path=db_path) if db_path else get_review_store()


def _refusal(reason: str) -> Response:
    return REASON_HTTP_STATUS[reason], {"status": "error", "reason": reason, "message": REASON_MESSAGES[reason]}


def handle_review(store: ReviewStore, level: str, body: Any, clock: Callable[[], float] = time.time) -> Response:
    """Kod HTTP i odpowiedź `$defs/supervisor_review_response` dla ciała żądania."""
    if level != LEVEL_Z2:
        return _refusal(REASON_SUPERVISOR_LEVEL_Z1)
    parsed = parse_review_request(body)
    if not isinstance(parsed, ReviewDraft):
        return _refusal(parsed)
    row = store.get(parsed.event_id)
    if row is None:
        return _refusal(REASON_REVIEW_NOT_FOUND)
    if row["state"] == REVIEW_CLOSED:
        return _refusal(REASON_REVIEW_CLOSED)
    result = store.save_draft(parsed.event_id, parsed.fields, clock())
    if result != SAVE_OK:
        return _refusal(REASON_REVIEW_CLOSED if result == SAVE_CLOSED else REASON_REVIEW_NOT_FOUND)
    logger.info("Szkic odbioru Zarządcy zapisany dla %s/%s (%s).", row["repo"], row["ticket"], parsed.event_id)
    return 200, {"status": "ok", "event_id": parsed.event_id, "ticket": row["ticket"], "draft_head": row["head"]}


def handle_reviews_post(handler: Any) -> None:
    """`POST /api/supervisor/reviews`: poziom jak `GET /api/supervisor/inbox`."""
    level = read_supervisor_level(handler.repo_root)
    code, payload = handle_review(review_store_for(handler), level, handler._read_json_body())
    handler._send_json(code, payload)
