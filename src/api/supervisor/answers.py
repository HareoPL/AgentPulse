"""`POST /api/supervisor/answers` — odpowiedź Agenta Zarządcy na pytanie workera z cytatem albo eskalacja (AGP-185).

Kolejność sprawdzeń, każda odmowa bez zmiany stanu pytania i bez dostarczenia: poziom `Z1` ⇒ 403, kształt ciała
⇒ 400, brak pytania ⇒ 404, stan ≠ `PENDING_SUPERVISOR` ⇒ 409, cytat ⇒ 400. Odpowiedź: atomowe przejęcie
`PENDING_SUPERVISOR` ⇒ `SUPERVISOR_ANSWERING`, sprawdzenie najnowszego pytania workera, numeru opcji z listą opcji
pytania (AGP-223) i karty `blocked`, jedno `reply(allow_option=False, require_blocked=True)`; wynik zapisywany
wyłącznie ze stanu `SUPERVISOR_ANSWERING` (odpowiedź Właściciela z GUI w trakcie dostarczania nie jest nadpisywana).
Eskalacja: przejęcie `PENDING_SUPERVISOR` ⇒ `PENDING_HUMAN` z opcjami.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from src import herdr_ops, planner_consultant
from src.adapters.citation_files import CITATION_REASONS, check_citation
from src.adapters.supervisor_config import read_supervisor_level
from src.domain.question_windows import question_option_numbers
from src.domain.supervisor_answers import (
    REQUEST_REASONS,
    SupervisorAnswer,
    SupervisorEscalation,
    answer_payload,
    delivery_text,
    escalation_payload,
    option_number_error,
    parse_answer_request,
)
from src.domain.supervisor_inbox import LEVEL_Z2, WORKER_NOT_WAITING_REASON
from src.herdr_agents import HerdrAgentChannel
from src.herdr_client import HerdrClient
from src.question_buffer import QuestionBuffer, get_question_buffer
from src.question_store import (
    STATE_PENDING_HUMAN,
    STATE_PENDING_SUPERVISOR,
    STATE_RESOLVED_BY_SUPERVISOR,
    STATE_SUPERVISOR_ANSWERING,
    QuestionItem,
)
from src.workspace_repos import workspace_monitored_repos

logger = logging.getLogger("agentpulse.supervisor_answers")

REASON_LEVEL_Z1 = "supervisor_level_z1"
REASON_QUESTION_NOT_FOUND = "question_not_found"
REASON_QUESTION_NOT_PENDING = "question_not_pending"
SERVICE_REASONS: tuple[str, ...] = (REASON_LEVEL_Z1, REASON_QUESTION_NOT_FOUND, REASON_QUESTION_NOT_PENDING)
ANSWER_REASONS: tuple[str, ...] = (*REQUEST_REASONS, *SERVICE_REASONS, *CITATION_REASONS)

REASON_HTTP_STATUS: dict[str, int] = {
    **{reason: 400 for reason in (*REQUEST_REASONS, *CITATION_REASONS)},
    REASON_LEVEL_Z1: 403,
    REASON_QUESTION_NOT_FOUND: 404,
    REASON_QUESTION_NOT_PENDING: 409,
}
REASON_MESSAGES: dict[str, str] = {
    "invalid_request": "Wymagane: question_id (q-<TICKET>-<hex>) i action answer albo escalate.",
    "citation_missing": "Odpowiedź wymaga cytatu <ścieżka pliku .md>#<Nagłówek H2>.",
    "invalid_answer": "Tekst pusty, za długi, ze znakiem sterującym albo zaczynający się od / lub ! (opcje eskalacji także od # i @).",
    "invalid_options": "Eskalacja wymaga 2–3 opcji \"A) …\", \"B) …\", \"C) …\" po kolei i litery zalecanej spośród nich.",
    REASON_LEVEL_Z1: "Zarządca na poziomie Z1 nie odpowiada workerom.",
    REASON_QUESTION_NOT_FOUND: "Nie ma takiego pytania w buforze AgentPulse.",
    REASON_QUESTION_NOT_PENDING: "Pytanie nie czeka już na Zarządcę.",
    "citation_path_invalid": "Ścieżka cytatu musi być względna, .md, bez .. i ~, w monitorowanym repozytorium.",
    "citation_file_not_found": "Plik cytatu nie istnieje albo ma ponad 2 MB.",
    "citation_heading_not_found": "Plik cytatu nie ma nagłówka H2 o tej treści.",
}
NEWER_QUESTION_REASON = "worker zadał nowsze pytanie"
OWNER_ANSWERED_MESSAGE = "W trakcie dostarczania Właściciel odpowiedział z GUI — zapisano odpowiedź Właściciela."

Response = tuple[int, dict[str, Any]]
OptionReplyFn = Callable[[str, str], str]


class WorkerHerdrPort(Protocol):
    """Część klienta Herdr potrzebna do dostarczenia (strukturalnie `src.herdr_client.HerdrClient`)."""

    def get_blocked_terminals(self) -> list[dict[str, Any]]: ...

    def resolve_pane_id(self, name_or_id: str | None = None) -> str | None: ...


class ReplyResult(Protocol):
    status: str
    error: str | None


class ReplyChannel(Protocol):
    """Kanał odpowiedzi do karty agenta (strukturalnie `src.herdr_agents.HerdrAgentChannel`)."""

    def reply(self, target: str, text: str, *, allow_option: bool = False, require_blocked: bool = False) -> ReplyResult: ...


@dataclass
class AnswerService:
    """Obsługa ciała `POST /api/supervisor/answers` dla ustalonego poziomu, bufora, przestrzeni i kanału."""

    buf: QuestionBuffer
    level: str
    ws: Path
    roots: Callable[[], Sequence[Path]]
    herdr: WorkerHerdrPort
    channel: ReplyChannel
    option_reply: OptionReplyFn

    def handle(self, body: Any) -> Response:
        if self.level != LEVEL_Z2:
            return _refusal(REASON_LEVEL_Z1)
        parsed = parse_answer_request(body)
        if isinstance(parsed, str):
            return _refusal(parsed)
        item = self.buf.get_item(parsed.question_id)
        if item is None:
            return _refusal(REASON_QUESTION_NOT_FOUND)
        if item.state != STATE_PENDING_SUPERVISOR:
            return _refusal(REASON_QUESTION_NOT_PENDING)
        if isinstance(parsed, SupervisorEscalation):
            return self._escalate(parsed)
        citation_error = check_citation(self.ws, parsed.citation_path, parsed.citation_heading, self.roots())
        if citation_error is not None:
            return _refusal(citation_error)
        return self._answer(item, parsed)

    def _escalate(self, req: SupervisorEscalation) -> Response:
        reason = f"Zarządca: brak odpowiedzi w faktach — wybierz opcję (zalecana {req.recommended})"
        payload = escalation_payload(req.options, req.recommended)
        if not self.buf.record_supervisor_outcome(
            req.question_id, STATE_PENDING_SUPERVISOR, STATE_PENDING_HUMAN, payload, escalation=reason,
        ):
            return _refusal(REASON_QUESTION_NOT_PENDING)
        logger.info("Zarządca eskalował pytanie %s do Właściciela (zalecana %s).", req.question_id, req.recommended)
        return 200, {"status": "ok", "escalated": True}

    def _answer(self, item: QuestionItem, req: SupervisorAnswer) -> Response:
        if not self.buf.claim_for_consultation(
            req.question_id, from_states=(STATE_PENDING_SUPERVISOR,), to_state=STATE_SUPERVISOR_ANSWERING,
        ):
            return _refusal(REASON_QUESTION_NOT_PENDING)
        if self.buf.is_latest_active_question(req.question_id):
            opt_nums = question_option_numbers(item.question)
            failure = option_number_error(req.answer, opt_nums)
            if failure is None:
                text = delivery_text(req.answer, req.citation, self.option_reply(item.question, req.answer), opt_nums)
                failure = self.deliver_to_worker(item, text)
        else:
            failure = NEWER_QUESTION_REASON
        if failure is None:
            return self._record_delivered(req)
        return self._record_undelivered(req, failure)

    def deliver_to_worker(self, item: QuestionItem, text: str) -> str | None:
        """`None` po dostarczeniu do karty `blocked`; inaczej powód niedostarczenia (bez `reply`, gdy karta nie czeka)."""
        try:
            blocked = {str(term.get("name", "")) for term in self.herdr.get_blocked_terminals()}
            if item.worker_name not in blocked:
                return WORKER_NOT_WAITING_REASON
            pane_id = self.herdr.resolve_pane_id(item.worker_name)
            if not pane_id:
                return f"nie znaleziono panelu karty {item.worker_name}"
            res = self.channel.reply(pane_id, text, allow_option=False, require_blocked=True)
        except Exception as exc:
            logger.warning("Dostarczenie odpowiedzi Zarządcy na %s przerwane: %s", item.id, exc)
            return f"błąd kanału ({type(exc).__name__})"
        if res.status == "sent":
            return None
        if res.status == "not_blocked":
            return WORKER_NOT_WAITING_REASON
        if res.status == "needs_human":
            return res.error or "okno wymaga decyzji człowieka"
        return "agent zajęty" if res.status == "busy" else f"błąd kanału ({res.status})"

    def _record_delivered(self, req: SupervisorAnswer) -> Response:
        payload = answer_payload(req.citation, req.answer)
        if self.buf.record_supervisor_outcome(
            req.question_id, STATE_SUPERVISOR_ANSWERING, STATE_RESOLVED_BY_SUPERVISOR, payload,
        ):
            logger.info("Odpowiedź Zarządcy na %s dostarczona (źródło %s).", req.question_id, req.citation)
            return 200, {"status": "ok", "delivered": True}
        return 200, {"status": "ok", "delivered": True, "message": OWNER_ANSWERED_MESSAGE}

    def _record_undelivered(self, req: SupervisorAnswer, failure: str) -> Response:
        escalation = f"{failure} — propozycja Zarządcy: {req.answer}"
        recorded = self.buf.record_supervisor_outcome(
            req.question_id, STATE_SUPERVISOR_ANSWERING, STATE_PENDING_HUMAN, answer_payload(req.citation),
            escalation=escalation,
        )
        message = f"Odpowiedź niedostarczona ({failure}) — pytanie przekazane Właścicielowi z propozycją."
        if not recorded:
            message = f"Odpowiedź niedostarczona ({failure}) — Właściciel odpowiedział już z GUI."
        return 200, {"status": "warning", "delivered": False, "message": message}


def _refusal(reason: str) -> Response:
    return REASON_HTTP_STATUS[reason], {"status": "error", "reason": reason, "message": REASON_MESSAGES[reason]}


def handle_answers_post(handler: Any) -> None:
    """`POST /api/supervisor/answers`: poziom jak `GET /api/supervisor/inbox`, `ws` z `get_workspace_root()`."""
    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    ws = herdr_ops.get_workspace_root()
    hc = HerdrClient()
    service = AnswerService(
        buf=buf,
        level=read_supervisor_level(handler.repo_root),
        ws=ws,
        roots=lambda: workspace_monitored_repos(ws, max_age_s=0),
        herdr=hc,
        channel=HerdrAgentChannel(hc),
        option_reply=planner_consultant.option_reply,
    )
    code, payload = service.handle(handler._read_json_body())
    handler._send_json(code, payload)
