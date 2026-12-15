"""Trasy eskalacji QA Agenta Zarządcy: `POST /api/supervisor/diagnoses`, `GET /api/supervisor/escalations`
oraz `GET /api/supervisor/escalations/{repo_id}/{ticket}` (AGP-222, D-09, D-26)."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.adapters.escalation_store import SAVE_CLOSED, SAVE_OK, EscalationStore, get_escalation_store
from src.adapters.git.repo_state import find_task_branch
from src.adapters.supervisor_config import read_supervisor_level
from src.api.signoff.draft import read_draft_facts
from src.domain.qa_report import extract_report_from_commit
from src.domain.signoff.draft import TICKET_RE
from src.domain.supervisor_escalation import (
    ESCALATION_CLOSED,
    OPTION_CATALOG,
    REASON_ESCALATION_CLOSED,
    REASON_ESCALATION_NOT_FOUND,
    REASON_INVALID_DIAGNOSIS,
    REASON_INVALID_REQUEST,
    REASON_SUPERVISOR_LEVEL_Z1,
    Diagnosis,
    commit_footers,
    escalation_view,
    is_fail_verdict,
    parse_diagnosis_request,
)
from src.domain.supervisor_inbox import LEVEL_Z2
from src.git_runner import run_git_read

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


def _branch_head(repo: Path, branch: str | None) -> str | None:
    if not branch:
        return None
    res = run_git_read(repo, ["rev-parse", branch])
    return (res.stdout or "").strip() or None if res.returncode == 0 else None


def _task_branch_head(handler: Any, repo_id: str, ticket: str) -> str | None:
    resolve = getattr(handler, "_resolve_repo_path", None)
    repo_path = resolve(repo_id) if callable(resolve) else None
    if not repo_path:
        return None
    repo = Path(repo_path)
    return _branch_head(repo, find_task_branch(repo, ticket))


def handle_escalations_get(handler: Any, clock: Callable[[], float] = time.time) -> None:
    """`GET /api/supervisor/escalations` dla Centrum Decyzji (każdy poziom, tylko odczyt)."""
    now = clock()
    store = escalation_store_for(handler)
    items = [
        escalation_view(row, _task_branch_head(handler, str(row["repo"]), str(row["ticket"])), now=now)
        for row in store.list_open()
    ]
    options = [{"key": key, "text": text} for key, text in OPTION_CATALOG]
    handler._send_json(200, {"status": "ok", "options": options, "escalations": items})


def _facts_payload(
    facts: Any, ticket: str, open_row: dict[str, Any] | None, head: str | None, now: float,
) -> dict[str, Any]:
    event = escalation_view(open_row, head, now=now) if open_row is not None else None
    reports = [{"sha": c.sha, "report": extract_report_from_commit(c.body) or ""} for c in facts.commits if is_fail_verdict(c.body, ticket)]
    commits = [{"sha": c.sha, "subject": c.subject, "footers": [[k, v] for k, v in commit_footers(c.body)]} for c in facts.commits]
    return {"status": "ok", "event": event, "reports": reports, "commits": commits, "numstat": [list(n) for n in facts.numstat]}


def handle_escalation_facts_get(
    handler: Any, repo_id: str, ticket: str, clock: Callable[[], float] = time.time,
) -> None:
    """`GET /api/supervisor/escalations/{repo_id}/{ticket}` dla `ap-read escalation`."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    if not TICKET_RE.match(ticket):
        handler._send_json(404, {"status": "error", "message": f"Nieprawidłowy identyfikator zadania '{ticket}'."})
        return
    repo = Path(repo_path)
    facts = read_draft_facts(repo, ticket)
    if facts.branch is None:
        handler._send_json(404, {"status": "error", "message": f"Brak gałęzi zadania '{ticket}' w '{repo.name}'."})
        return
    head = _branch_head(repo, facts.branch)
    open_row = next((r for r in escalation_store_for(handler).list_open() if r["repo"] == repo.name and r["ticket"] == ticket), None)
    handler._send_json(200, _facts_payload(facts, ticket, open_row, head, clock()))
