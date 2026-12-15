"""Trasy eskalacji QA Agenta Zarządcy: `POST /api/supervisor/diagnoses` (AGP-222, D-09, D-26)."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from src.adapters.escalation_store import SAVE_CLOSED, SAVE_OK, EscalationStore, get_escalation_store
from src.adapters.supervisor_config import read_supervisor_level
from src.domain.supervisor_escalation import (
    ESCALATION_CLOSED,
    REASON_ESCALATION_CLOSED,
    REASON_ESCALATION_NOT_FOUND,
    REASON_INVALID_DIAGNOSIS,
    REASON_INVALID_REQUEST,
    REASON_SUPERVISOR_LEVEL_Z1,
    Diagnosis,
    parse_diagnosis_request,
)
from src.domain.supervisor_inbox import LEVEL_Z2

logger = logging.getLogger("agentpulse.supervisor_escalations")

Response = tuple[int, dict[str, Any]]

DIAGNOSIS_HTTP_STATUS: dict[str, int] = {
    REASON_INVALID_REQUEST: 400,
    REASON_INVALID_DIAGNOSIS: 400,
    REASON_SUPERVISOR_LEVEL_Z1: 403,
    REASON_ESCALATION_NOT_FOUND: 404,
    REASON_ESCALATION_CLOSED: 409,
}
DIAGNOSIS_MESSAGES: dict[str, str] = {
    REASON_INVALID_REQUEST: "Wymagane: event_id (e-<TICKET>-<hex>) oraz pola option, cause, rationale.",
    REASON_INVALID_DIAGNOSIS: "Opcja spoza A/B/C albo pole tekstowe puste, ponad 4000 znaków lub ze znakiem sterującym.",
    REASON_SUPERVISOR_LEVEL_Z1: "Zarządca na poziomie Z1 nie zapisuje diagnoz eskalacji QA.",
    REASON_ESCALATION_NOT_FOUND: "Nie ma takiego zdarzenia QA_FAILED (albo zastąpiła je nowsza eskalacja).",
    REASON_ESCALATION_CLOSED: "Zdarzenie QA_FAILED jest już zamknięte.",
}


def escalation_store_for(handler: Any) -> EscalationStore:
    """Magazyn eskalacji serwera: `db_path` handlera, gdy podany."""
    db_path = getattr(handler, "db_path", None)
    return get_escalation_store(db_path=db_path) if db_path else get_escalation_store()


def _diag_refusal(reason: str) -> Response:
    return DIAGNOSIS_HTTP_STATUS[reason], {"status": "error", "reason": reason, "message": DIAGNOSIS_MESSAGES[reason]}


def handle_diagnosis(
    store: EscalationStore, level: str, body: Any, clock: Callable[[], float] = time.time,
) -> Response:
    """Kod HTTP i odpowiedź `$defs/supervisor_diagnosis_response` dla `POST /api/supervisor/diagnoses`."""
    if level != LEVEL_Z2:
        return _diag_refusal(REASON_SUPERVISOR_LEVEL_Z1)
    parsed = parse_diagnosis_request(body)
    if not isinstance(parsed, Diagnosis):
        return _diag_refusal(parsed)
    row = store.get(parsed.event_id)
    if row is None:
        return _diag_refusal(REASON_ESCALATION_NOT_FOUND)
    if row["state"] == ESCALATION_CLOSED:
        return _diag_refusal(REASON_ESCALATION_CLOSED)
    result = store.save_diagnosis(parsed.event_id, parsed.to_dict(), clock())
    if result != SAVE_OK:
        return _diag_refusal(REASON_ESCALATION_CLOSED if result == SAVE_CLOSED else REASON_ESCALATION_NOT_FOUND)
    logger.info("Diagnoza eskalacji QA zapisana dla %s/%s (%s, opcja %s).", row["repo"], row["ticket"], parsed.event_id, parsed.option)
    return 200, {"status": "ok", "event_id": parsed.event_id, "ticket": row["ticket"], "option": parsed.option}


def handle_diagnoses_post(handler: Any) -> None:
    """`POST /api/supervisor/diagnoses`: poziom jak `GET /api/supervisor/inbox`."""
    level = read_supervisor_level(handler.repo_root)
    code, payload = handle_diagnosis(escalation_store_for(handler), level, handler._read_json_body())
    handler._send_json(code, payload)
