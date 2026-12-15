"""Trasy eskalacji QA Agenta Zarządcy: diagnozy, odczyty i opcja A (AGP-222, D-09, D-26)."""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.escalation_store import (
    RESERVE_ALREADY, RESERVE_CLOSED, RESERVE_NOT_DIAGNOSED, RESERVE_OK, SAVE_CLOSED, SAVE_OK,
    EscalationStore, get_escalation_store,
)
from src.adapters.git.repo_state import find_task_branch
from src.adapters.qa_fix_order import (
    STATUS_DELIVERED, STATUS_READY, deliver_fix_order, find_fail_verdict_commit, prepare_fix_executor,
)
from src.adapters.supervisor_config import read_supervisor_level
from src.api.session_api import session_id_from_cookie
from src.api.signoff.draft import read_draft_facts
from src.domain.qa_report import extract_report_from_commit
from src.domain.signoff.draft import TICKET_RE
from src.domain.supervisor_escalation import (
    ESCALATION_CLOSED, ESCALATION_DIAGNOSED, OPTION_CATALOG, REASON_DELIVERY_FAILED, REASON_ESCALATION_CLOSED,
    REASON_ESCALATION_NOT_FOUND, REASON_EXECUTOR_UNAVAILABLE, REASON_FIX_ALREADY_SENT, REASON_HEAD_STALE,
    REASON_INVALID_DIAGNOSIS, REASON_INVALID_REQUEST, REASON_NOT_DIAGNOSED, REASON_REPORT_UNAVAILABLE,
    REASON_SESSION_REQUIRED, REASON_SUPERVISOR_LEVEL_Z1, REASON_TASK_NOT_ESCALATED, Diagnosis,
    build_escalation_fix_order, commit_footers, escalation_view, is_escalation_head_stale, is_fail_verdict,
    is_valid_escalation_id, parse_diagnosis_request,
)
from src.domain.supervisor_inbox import LEVEL_Z2
from src.git_runner import run_git_read
from src.qa_handoff import ReviewDeps, default_review_deps
from src.scanner import scan_tasks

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


FIX_ERRORS: dict[str, tuple[int, str]] = {
    REASON_SESSION_REQUIRED: (403, "Opcja A wymaga ważnej sesji przeglądarki Właściciela."),
    REASON_ESCALATION_NOT_FOUND: (404, "Nie ma takiego zdarzenia QA_FAILED."),
    REASON_ESCALATION_CLOSED: (409, "Zdarzenie QA_FAILED jest już zamknięte."),
    REASON_NOT_DIAGNOSED: (409, "Brak diagnozy Zarządcy — opcja A wymaga zapisanej diagnozy."),
    REASON_FIX_ALREADY_SENT: (409, "Zlecenie nowej rundy dla tej eskalacji zostało już wysłane."),
    REASON_HEAD_STALE: (409, "Na gałęzi są nowe commity po eskalacji — diagnoza może być nieaktualna."),
    REASON_TASK_NOT_ESCALATED: (409, "Zadanie nie jest już w stanie eskalowanego QA_FAILED dla tej rundy."),
    REASON_REPORT_UNAVAILABLE: (409, "Brak drzewa zadania, commita werdyktu FAIL albo raportu recenzenta."),
    REASON_EXECUTOR_UNAVAILABLE: (409, "Karta wykonawcy niedostępna."),
    REASON_DELIVERY_FAILED: (502, "Nie udało się dostarczyć zlecenia do karty wykonawcy."),
}
_RESERVE_REASON: dict[str, str] = {
    RESERVE_ALREADY: REASON_FIX_ALREADY_SENT, RESERVE_CLOSED: REASON_ESCALATION_CLOSED, RESERVE_NOT_DIAGNOSED: REASON_NOT_DIAGNOSED,
}


@dataclass(frozen=True)
class FixDeps:
    review_deps_factory: Callable[[], ReviewDeps] = default_review_deps
    scan_fn: Callable[[Path], list[dict[str, Any]]] = scan_tasks
    clock: Callable[[], float] = time.time


def _fix_refusal(reason: str, message: str | None = None) -> Response:
    code, default_msg = FIX_ERRORS[reason]
    return code, {"status": "error", "reason": reason, "message": message or default_msg}


def _has_valid_gui_session(handler: Any) -> bool:
    headers = getattr(handler, "headers", None)
    sid = session_id_from_cookie(headers.get("Cookie") if headers is not None else None)
    session_store = getattr(getattr(handler, "server", None), "session_store", None)
    return bool(sid) and session_store is not None and bool(session_store.is_valid(sid))


def _load_diagnosed_row(store: EscalationStore, event_id: str) -> tuple[dict[str, Any] | None, dict[str, str] | None, Response | None]:
    row = store.get(event_id) if is_valid_escalation_id(event_id) else None
    if row is None or row["state"] == ESCALATION_CLOSED:
        return None, None, _fix_refusal(REASON_ESCALATION_NOT_FOUND if row is None else REASON_ESCALATION_CLOSED)
    diagnosis = escalation_view(row, None)["diagnosis"]
    if row["state"] != ESCALATION_DIAGNOSED or diagnosis is None:
        return None, None, _fix_refusal(REASON_NOT_DIAGNOSED)
    return row, diagnosis, None


def _find_escalated_task(handler: Any, row: dict[str, Any], scan_fn: Callable[[Path], list[dict[str, Any]]]) -> tuple[Path | None, dict[str, Any] | None]:
    repo_path = handler._resolve_repo_path(str(row["repo"]))
    if not repo_path:
        return None, None
    repo, ticket, rnd = Path(repo_path), str(row["ticket"]), int(row["round"])
    for t in scan_fn(repo):
        if t.get("ticket") == ticket and t.get("status") == "QA_FAILED" and int(t.get("verification_round") or 0) == rnd:
            return repo, t
    return repo, None


def _read_fail_report(task: dict[str, Any], ticket: str) -> tuple[Path, str, str] | None:
    raw_wt = task.get("worktree_path")
    wt = Path(str(raw_wt)).resolve() if raw_wt else None
    if wt is None or not wt.is_dir():
        return None
    verdict = find_fail_verdict_commit(wt, ticket)
    report = extract_report_from_commit(verdict.body) if verdict is not None else None
    return (wt, verdict.sha, report) if verdict is not None and verdict.sha and report else None


def _resolve_escalated_report(
    handler: Any, row: dict[str, Any], scan_fn: Callable[[Path], list[dict[str, Any]]],
) -> tuple[tuple[Path, str, str] | None, Response | None]:
    repo, task = _find_escalated_task(handler, row, scan_fn)
    if repo is None or task is None:
        return None, _fix_refusal(REASON_TASK_NOT_ESCALATED)
    ticket = str(row["ticket"])
    branch_head = _branch_head(repo, find_task_branch(repo, ticket))
    if branch_head is None or is_escalation_head_stale(str(row["head"]), branch_head) is not False:
        return None, _fix_refusal(REASON_HEAD_STALE)
    target = _read_fail_report(task, ticket)
    return (target, None) if target is not None else (None, _fix_refusal(REASON_REPORT_UNAVAILABLE))


def _deliver_reserved_fix(
    store: EscalationStore, row: dict[str, Any], diagnosis: dict[str, str], target: tuple[Path, str, str], deps: FixDeps,
) -> Response:
    event_id, ticket, rnd = str(row["id"]), str(row["ticket"]), int(row["round"])
    wt, sha, report = target
    try:
        order = build_escalation_fix_order(ticket, rnd, sha, report, diagnosis)
        rdeps = deps.review_deps_factory()
        prep = prepare_fix_executor(rdeps.channel, rdeps.tabs, ticket, wt)
        if prep.status != STATUS_READY or not prep.pane_id:
            store.release_fix(event_id)
            return _fix_refusal(REASON_EXECUTOR_UNAVAILABLE, f"Karta wykonawcy {ticket} niedostępna — uruchom zadanie przyciskiem Realizuj, a diagnozę przekaż w czacie Centrum Decyzji.")
        if deliver_fix_order(rdeps.channel, wt, prep.pane_id, order).status != STATUS_DELIVERED:
            store.release_fix(event_id)
            return _fix_refusal(REASON_DELIVERY_FAILED)
        logger.info("Opcja A dostarczona dla %s/%s (%s, %s).", row["repo"], ticket, event_id, order.rel_path)
        return 200, {"status": "ok", "event_id": event_id, "ticket": ticket, "prompt_path": order.rel_path}
    except Exception as exc:
        logger.warning("Opcja A dla %s/%s (%s) zgłosiła wyjątek: %s", row["repo"], ticket, event_id, exc)
        store.release_fix(event_id)
        return _fix_refusal(REASON_DELIVERY_FAILED)


def handle_escalation_fix(handler: Any, event_id: str, deps: FixDeps | None = None) -> Response:
    """Logika `POST /api/supervisor/escalations/{event_id}/fix` (zwraca `(status_code, payload)`)."""
    if not _has_valid_gui_session(handler):
        return _fix_refusal(REASON_SESSION_REQUIRED)
    d, store = deps or FixDeps(), escalation_store_for(handler)
    row, diagnosis, err = _load_diagnosed_row(store, event_id)
    if err is not None:
        return err
    assert row is not None and diagnosis is not None
    target, err = _resolve_escalated_report(handler, row, d.scan_fn)
    if err is not None:
        return err
    assert target is not None
    reserved = store.reserve_fix(event_id, d.clock())
    if reserved != RESERVE_OK:
        return _fix_refusal(_RESERVE_REASON.get(reserved, REASON_ESCALATION_NOT_FOUND))
    return _deliver_reserved_fix(store, row, diagnosis, target, d)


def handle_escalation_fix_post(handler: Any, event_id: str, deps: FixDeps | None = None) -> None:
    code, payload = handle_escalation_fix(handler, event_id, deps)
    handler._send_json(code, payload)
