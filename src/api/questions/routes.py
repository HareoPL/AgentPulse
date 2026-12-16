"""Trasy HTTP pytań workerów (`/api/herdr/questions`, `/api/herdr/questions/answer`) (AGP-188, DZ-48)."""
from __future__ import annotations

import logging
from typing import Any

from src.api.server.config_routes import server_symbol
from src.domain.question_lifecycle import (
    CHANNEL_ERROR_MESSAGE,
    CLAIM_NOT_FOUND,
    CLAIM_NOT_PENDING,
    REASON_QUESTION_NOT_FOUND,
    REASON_QUESTION_NOT_PENDING,
)
from src.terminal_bridge import is_herdr_available

logger = logging.getLogger("agentpulse.questions.routes")


def _format_delivery_message(ticket: str, res: Any) -> str:
    if res.status == "sent":
        return f"Odpowiedź przekazana do workera {ticket}."
    if res.status == "needs_human":
        if res.error:
            return f"Worker {ticket}: {res.error} — nic nie wpisano."
        return f"Okno zgody na narzędzie workera {ticket} przyjmuje tylko jednocyfrowy numer opcji — nic nie wpisano."
    return f"Odpowiedź zapisana w buforze, ale terminal {ticket} nie przyjął wejścia."


def _deliver_human_answer(ticket: str, answer: str, buf: Any, q_id: str) -> dict[str, Any]:
    """Przekazuje odpowiedź człowieka przez `reply(allow_option=True)`; po sukcesie zamyka, przy porażce cofa do `PENDING_HUMAN`."""
    from src.herdr_agents import AgentResult, HerdrAgentChannel
    from src.herdr_client import HerdrClient

    try:
        hc = HerdrClient()
        pane_id = hc.resolve_pane_id(ticket)
        res = HerdrAgentChannel(hc).reply(pane_id, answer, allow_option=True) if pane_id else AgentResult(status="not_found")
    except Exception as exc:
        logger.warning("Błąd kanału Herdr przy dostarczaniu odpowiedzi człowieka dla %s (%s): %s", ticket, q_id or "-", exc)
        if q_id:
            buf.mark_escalated_to_human(q_id, reason=CHANNEL_ERROR_MESSAGE)
        return {
            "status": "warning",
            "ticket": ticket,
            "question_id": q_id,
            "sent_to_terminal": False,
            "message": CHANNEL_ERROR_MESSAGE,
        }

    sent = res.status == "sent"
    msg = _format_delivery_message(ticket, res)
    if q_id:
        if sent:
            buf.mark_resolved_by_human(q_id, answer)
        else:
            buf.mark_escalated_to_human(q_id, reason=msg)
    return {"status": "ok" if sent else "warning", "ticket": ticket, "question_id": q_id, "sent_to_terminal": sent, "message": msg}


def _handle_herdr_questions_get(handler: Any) -> None:
    from src.question_buffer import get_question_buffer

    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    summary = buf.get_grouped_summary()
    summary["status"] = "ok"
    summary["herdr_available"] = server_symbol("is_herdr_available", is_herdr_available)()
    handler._send_json(200, summary)


def _handle_herdr_questions_answer(handler: Any) -> None:
    body = handler._read_json_body()
    if not isinstance(body, dict):
        handler._send_json(400, {"status": "error", "message": "Niepoprawne ciało JSON"})
        return
    ticket = str(body.get("ticket", "")).strip()
    q_id = str(body.get("question_id", "")).strip()
    answer = str(body.get("answer", "")).strip()
    if not ticket or not answer:
        handler._send_json(400, {"status": "error", "message": "Wymagane pola: ticket oraz answer"})
        return
    from src.question_buffer import get_question_buffer

    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    if q_id:
        claim_status = buf.claim_for_human_answer(q_id, answer)
        if claim_status == CLAIM_NOT_FOUND:
            handler._send_json(404, {
                "status": "error",
                "reason": REASON_QUESTION_NOT_FOUND,
                "message": f"Pytanie '{q_id}' nie istnieje w buforze.",
            })
            return
        if claim_status == CLAIM_NOT_PENDING:
            handler._send_json(409, {
                "status": "error",
                "reason": REASON_QUESTION_NOT_PENDING,
                "message": f"Pytanie '{q_id}' nie czeka już na odpowiedź Właściciela (obsługiwane lub zakończone).",
            })
            return
    handler._send_json(200, _deliver_human_answer(ticket, answer, buf, q_id))
