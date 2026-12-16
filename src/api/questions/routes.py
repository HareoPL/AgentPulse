"""Trasy HTTP pytań workerów (`/api/herdr/questions`, `/api/herdr/questions/answer`) (AGP-188, DZ-48)."""
from __future__ import annotations

from typing import Any

from src.api.server.config_routes import server_symbol
from src.terminal_bridge import is_herdr_available


def _deliver_human_answer(ticket: str, answer: str, buf: Any, q_id: str) -> dict[str, Any]:
    """Przekazuje odpowiedź człowieka przez `reply(allow_option=True)`; przy niedostarczeniu cofa do `pending_human`."""
    from src.herdr_agents import AgentResult, HerdrAgentChannel
    from src.herdr_client import HerdrClient

    hc = HerdrClient()
    pane_id = hc.resolve_pane_id(ticket)
    res = HerdrAgentChannel(hc).reply(pane_id, answer, allow_option=True) if pane_id else AgentResult(status="not_found")
    sent = res.status == "sent"
    if sent:
        msg = f"Odpowiedź przekazana do workera {ticket}."
    elif res.status == "needs_human":
        msg = f"Worker {ticket}: {res.error} — nic nie wpisano." if res.error else f"Okno zgody na narzędzie workera {ticket} przyjmuje tylko jednocyfrowy numer opcji — nic nie wpisano."
    else:
        msg = f"Odpowiedź zapisana w buforze, ale terminal {ticket} nie przyjął wejścia."
    if not sent and q_id:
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
        buf.mark_resolved_by_human(q_id, answer)
    handler._send_json(200, _deliver_human_answer(ticket, answer, buf, q_id))
