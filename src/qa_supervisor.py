"""Nadzór przekazania zadania wielorolowego recenzentowi QA (AGP-092, D-16).

`QASupervisor` (jedna instancja na proces) decyduje w każdym cyklu demona, co zrobić z zadaniem `IN_VERIFICATION`
z recenzentem: zlecić próbę w wątku roboczym, adoptować żywego recenzenta po restarcie, zapisać werdykt z ekranu
albo odczekać cooldown. `poll` nie blokuje cyklu (tylko decyzje i `submit`); mechanikę próby wykonuje `qa_handoff`.

- tryb `manual` blokuje wyłącznie start nowych ticketów — dokończenie potoku działa w obu trybach (D-16);
- `allow_auto=False` (pauza globalna, `auto_qa_handoff: false`) aktualizuje stan, ale nie startuje prób;
- maks. `qa_max_attempts` prób na rundę, potem `exhausted` aż do `request(force=True)`;
- `QA_FAILED` nie uruchamia recenzenta: runda 1 ⇒ `awaiting_fix`, runda ≥ 2 ⇒ `escalated` (D-09);
- limit konta narzędzia (AGP-137) ⇒ `limit_wait` w tej samej karcie bez liczenia próby, po resecie okno łaski
  i najwyżej jedno wznowienie zlecenia w tym samym zadaniu puli.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Mapping
from concurrent.futures import Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from src.adapters.claude_transcript import read_session_records
from src.adapters.qa_fix_order import STATUS_READY, deliver_fix_order, find_fail_verdict_commit, prepare_fix_executor
from src.domain.qa_head import is_stale_error, stale_record_fields
from src.domain.qa_report import (
    FIX_STATE_DELIVERED, FIX_STATE_LIMIT_WAIT, FIX_STATE_NO_REPORT, FIX_STATE_SENDING, STEP_RUN, FixTransition,
    apply_fix_outcome, build_fix_order, build_verdict_commit_from_screen, check_sending_recovery,
    decide_after_fix_limit, decide_fix_step, extract_report_from_commit, fix_limit_wait_transition,
    qa_failed_record_fields,
)
from src.domain.supervisor_escalation import EscalationListener
from src.domain.usage_limit import (
    ACTION_FAIL, ACTION_RESUME, ACTION_WAIT, UsageLimit, build_resume_order, decide_limit_step, limit_from_records,
    limit_from_screen,
)
from src.qa_dispatch_state import (
    ACTIVE_STATES, STATE_AWAITING_FIX, STATE_BLOCKED, STATE_CONFIG_ERROR, STATE_COOLDOWN, STATE_ESCALATED,
    STATE_EXHAUSTED, STATE_QUEUED, STATE_RUNNING, QADispatchStore, format_time, parse_time, utc_now,
)
from src.qa_handoff import (
    STATUS_CONFIG_ERROR, STATUS_FAIL, STATUS_FAILED, STATUS_LIMIT, STATUS_PASS, STATUS_RUNNING, AttemptOutcome,
    QAConfig, ReviewDeps, ReviewRun, default_limit_fn, default_review_deps, default_verdict_commit_msg,
    review_order_rel_path,
)
from src.scan_cache import invalidate as invalidate_scan_cache

logger = logging.getLogger("agentpulse.qa_supervisor")

MAX_ROUNDS = 2
REJECT_NOT_FOUND, REJECT_NO_REVIEWER = "not_found", "no_reviewer"
REJECT_RUNNING, REJECT_INVALID = "already_running", "invalid_state"
REJECT_AWAITING_FIX, REJECT_ESCALATED, REJECT_EXHAUSTED = STATE_AWAITING_FIX, STATE_ESCALATED, STATE_EXHAUSTED
NO_STATE = "none"
COMMIT_FAILED_PREFIX = "commit_failed"  # werdykt jest na ekranie recenzenta: kolejna próba czyta go ponownie, nie zleca od nowa
NO_VERDICT_PREFIX = "no_verdict:"
EXECUTOR_LIMIT_CHECK_DELAY_S = 15.0  # odpowiedź o limicie przychodzi ok. 1 s po zleceniu (pomiar Planisty 2026-11-18)
LIMIT_CHECK_TOOL = "claude"  # format limitu `agy` nieznany (DZ-17)
CLEARED_LIMIT = {"limit_until": None, "limit_resends": 0}
TranscriptReader = Callable[[str], list[dict[str, Any]] | None]
NO_READY_LISTENER: Callable[[str, str, str], None] = lambda *_args: None  # AGP-180: brak słuchacza QA PASS


@dataclass(frozen=True)
class SubmitResult:
    """Odpowiedź `request`: przyjęcie do wykonania (`accepted`) albo odrzucenie z `reason` (409/400/404)."""

    accepted: bool
    state: str = NO_STATE
    attempt: int = 0
    reason: str | None = None
    message: str = ""


def _same_dir(a: str | None, b: str | None) -> bool:
    return str(a or "").replace("\\", "/").rstrip("/") == str(b or "").replace("\\", "/").rstrip("/")


def _is_foreign_reviewer(info: Any, task: dict[str, Any], rec: dict[str, Any]) -> bool:
    """True, gdy panel ma inny `terminal_id`, `agent_session` (gdy oba znane) albo `cwd` niż zapisany recenzent."""
    if rec.get("terminal_id") and info.terminal_id and info.terminal_id != rec["terminal_id"]:
        return True
    if rec.get("agent_session") and info.session_id and info.session_id != rec["agent_session"]:
        return True
    return bool(task.get("worktree_path") and info.cwd and not _same_dir(info.cwd, task["worktree_path"]))


def _to_outcome(result: Any) -> AttemptOutcome:
    """Wynik wstrzykniętej funkcji jednej próby (`qa_reviewer_func`) sprowadzony do `AttemptOutcome`."""
    if isinstance(result, AttemptOutcome):
        return result
    get = result.get if isinstance(result, dict) else (lambda k, d=None: getattr(result, k, d))
    status, verdict = str(get("status") or ""), get("verdict")
    if status == STATUS_FAIL or str(verdict).upper() == "FAIL":
        return AttemptOutcome(STATUS_FAIL, verdict="FAIL")
    if status in (STATUS_PASS, "ok"):
        return AttemptOutcome(STATUS_PASS, verdict="PASS")
    return AttemptOutcome(STATUS_FAILED, str(get("message") or get("error") or f"status={status or 'brak'}"))


def _is_limit_or_no_verdict(outcome: AttemptOutcome) -> bool:
    return outcome.status == STATUS_LIMIT or (outcome.status == STATUS_FAILED and outcome.error.startswith(NO_VERDICT_PREFIX))


_SNAPSHOT_KEYS = ("state", "round", "attempts", "reviewer_status", "last_error", "next_retry_at", "started_at", "updated_at")


def _snapshot_entry(rec: Mapping[str, Any], max_attempts: int) -> dict[str, Any]:
    """Wpis `$defs/qa_dispatch`; `reviewed_head` (AGP-182) tylko przy znanym SHA ocenionego commita."""
    entry = {**{k: rec.get(k) for k in _SNAPSHOT_KEYS}, "max_attempts": max_attempts}
    if rec.get("reviewed_head") is not None:
        entry["reviewed_head"] = rec["reviewed_head"]
    return entry


def _limit_of(outcome: AttemptOutcome) -> UsageLimit | None:
    if outcome.status != STATUS_LIMIT:
        return None
    return UsageLimit(parse_time(outcome.reset_at), outcome.limit_kind)


class QASupervisor:
    """Rejestr prób recenzji w toku, stan trwały i reguły decyzji (jedna instancja na proces)."""

    def __init__(
        self,
        state_path: Path | str,
        *,
        config_provider: Callable[[], Mapping[str, Any]] | None = None,
        deps_factory: Callable[[], ReviewDeps] | None = None,
        review_fn: Callable[..., Any] | None = None,
        scan_fn: Callable[[Path], list[dict[str, Any]]] | None = None,
        clock: Callable[[], datetime] = utc_now,
        max_workers: int = 2,
        transcript_reader: TranscriptReader = read_session_records,
    ) -> None:
        self._clock = clock
        self._transcript_reader = transcript_reader
        self.store = QADispatchStore(state_path, clock=clock)
        self._config_provider = config_provider or (lambda: {})
        self._deps_factory = deps_factory or default_review_deps
        self._review_fn = review_fn
        self._scan_fn = scan_fn
        self._deps: ReviewDeps | None = None
        self._lock = threading.Lock()
        self._deps_lock = threading.Lock()
        self._jobs: dict[tuple[str, str], Future[None]] = {}
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="qa-supervisor")
        self._verdict_listener: Callable[[Path], None] | None = None
        self._ready_listener: Callable[[str, str, str], None] = NO_READY_LISTENER
        self._escalation_listener: EscalationListener | None = None

    def set_verdict_listener(self, fn: Callable[[Path], None] | None) -> None:
        """Słuchacz werdyktu PASS/FAIL (AGP-052): wołany z `repo_path` przed `_apply`, np. odświeżenie SQLite pulsu."""
        self._verdict_listener = fn

    def set_ready_listener(self, fn: Callable[[str, str, str], None] | None) -> None:
        """Słuchacz `QA PASS` (AGP-180): `(repo, ticket, commit_hash)` w `_apply`; bez SHA ⇒ bez wywołania, wyjątek ⇒ log."""
        self._ready_listener = fn if fn is not None else NO_READY_LISTENER

    def set_escalation_listener(self, fn: EscalationListener | None) -> None:
        self._escalation_listener = fn

    def _notify_escalation(self, method: str, *args: Any) -> None:
        if self._escalation_listener is None:
            return
        try:
            getattr(self._escalation_listener, method)(*args)
        except Exception as exc:
            logger.warning("Nadzór QA: słuchacz eskalacji %s zgłosił błąd: %s", method, exc)

    @property
    def verdict_listener(self) -> Callable[[Path], None] | None:
        return self._verdict_listener

    def _notify_verdict(self, repo_path: Path, ticket: str) -> None:
        """Puls nie może zobaczyć `IN_VERIFICATION` bez wpisu nadzoru, więc baza odświeża się przed `_apply`."""
        listener = self._verdict_listener
        if listener is None:
            return
        try:
            listener(repo_path)
        except Exception as exc:
            logger.warning("Nadzór QA [%s]: słuchacz werdyktu %s zgłosił błąd: %s", repo_path.name, ticket, exc)

    def config(self) -> QAConfig:
        return QAConfig.from_mapping(self._config_provider())

    def _get_deps(self) -> ReviewDeps:
        with self._deps_lock:
            if self._deps is None:
                deps = self._deps_factory()
                if deps.commit_msg_fn is default_verdict_commit_msg:
                    deps.commit_msg_fn = build_verdict_commit_from_screen
                if deps.limit_fn is default_limit_fn:
                    deps.limit_fn = self._detect_limit
                self._deps = deps
            return self._deps

    def _detect_limit(self, screen: str, session_id: str | None) -> tuple[str | None, str] | None:
        """Limit z transkryptu sesji (gdy plik jest), inaczej z ekranu; czas resetu jako znacznik ISO UTC."""
        records = self._transcript_reader(session_id) if session_id else None
        limit = limit_from_records(records) if records is not None else limit_from_screen(screen, self._clock())
        if limit is None:
            return None
        return (format_time(limit.reset_at) if limit.reset_at else None), limit.kind

    def _scan(self, repo_path: Path) -> list[dict[str, Any]]:
        if self._scan_fn is not None:
            return self._scan_fn(repo_path)
        from src.scanner import scan_tasks

        return scan_tasks(repo_path)

    def is_running(self, repo: str, ticket: str) -> bool:
        with self._lock:
            job = self._jobs.get((repo, ticket))
            return job is not None and not job.done()

    def is_active(self, repo: str, ticket: str) -> bool:
        """Czy trwa albo może trwać recenzja zadania (cleanup-worktree musi ją uszanować)."""
        rec = self.store.get(repo, ticket)
        return self.is_running(repo, ticket) or (rec is not None and rec.get("state") in ACTIVE_STATES)

    def wait_idle(self, timeout_s: float = 10.0) -> bool:
        """Czeka na zakończenie prób w toku (testy i zamknięcie procesu)."""
        with self._lock:
            pending = [j for j in self._jobs.values() if not j.done()]
        return not wait(pending, timeout=timeout_s).not_done

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)

    def snapshot(self, repo: str) -> dict[str, dict[str, Any]]:
        """Stan nadzoru per ticket do `GET /api/pulse` (`$defs/qa_dispatch`)."""
        max_attempts = self.config().max_attempts
        return {t: _snapshot_entry(rec, max_attempts) for t, rec in self.store.for_repo(repo).items()}

    def poll(self, repo_path: Path, tasks: list[dict[str, Any]], *, allow_auto: bool) -> list[dict[str, Any]]:
        """Jeden przebieg decyzji dla zadań z recenzentem; zwraca wpisy `dispatched_history` dla zleconych prób."""
        entries: list[dict[str, Any]] = []
        for task in tasks:
            if not task.get("verifier_role") or self.is_running(repo_path.name, str(task["ticket"])):
                continue
            try:
                entry = self._poll_task(repo_path, task, allow_auto)
            except Exception:
                logger.exception("Nadzór QA [%s]: błąd obsługi %s.", repo_path.name, task.get("ticket"))
                continue
            if entry is not None:
                entries.append(entry)
        return entries

    def _poll_task(self, repo_path: Path, task: dict[str, Any], allow_auto: bool) -> dict[str, Any] | None:
        repo, ticket, status = repo_path.name, str(task["ticket"]), task.get("status")
        if status == "IN_VERIFICATION":
            self._notify_escalation("round_started", repo, ticket, int(task.get("verification_round", 0) or 0))
            return self._on_in_verification(repo_path, task, allow_new=allow_auto, manual=False)
        if status == "QA_FAILED":
            self._on_qa_failed(repo_path, task, allow_auto)
        else:
            self.store.delete(repo, ticket)
        return None

    def _on_qa_failed(self, repo_path: Path, task: dict[str, Any], allow_auto: bool) -> None:
        repo, ticket = repo_path.name, str(task["ticket"])
        rnd = int(task.get("verification_round", 0) or 0)
        prev = self.store.get(repo, ticket)
        rec = self.store.update(repo, ticket, **qa_failed_record_fields(prev, rnd, MAX_ROUNDS))
        if rec.get("state") == STATE_ESCALATED:
            self._notify_escalation("escalated", repo, ticket, rnd, task.get("worktree_path"))
        step = decide_fix_step(
            rec, rnd, allow_auto, self._review_fn is not None, self.config().max_attempts, self._clock(),
        )
        if step != STEP_RUN:
            return
        key = (repo, ticket)
        with self._lock:
            if key in self._jobs and not self._jobs[key].done():
                return
            self._jobs[key] = self._executor.submit(self._run_fix_job, repo_path, task, rnd)

    def _run_fix_job(self, repo_path: Path, task: dict[str, Any], rnd: int) -> None:
        repo, ticket = repo_path.name, str(task["ticket"])
        try:
            self._execute_fix_step(repo_path, task, rnd)
        except Exception as exc:
            logger.exception("Nadzór QA [%s]: nieoczekiwany błąd zlecenia poprawki %s.", repo, ticket)
            self._apply_fix_transition(repo, ticket, rnd, f"error: {exc}")
        finally:
            with self._lock:
                self._jobs.pop((repo, ticket), None)

    def _recover_sending_fix(self, repo: str, ticket: str, rnd: int, rec: dict[str, Any]) -> bool:
        """Obsługuje stan `sending` po restarcie: `False` gdy zakończono (`delivered`/`gave_up`), `True` gdy ponowić."""
        pane_id = str(rec.get("fix_pane_id") or "")
        info = self._get_deps().channel.get(pane_id) if pane_id else None
        decision = check_sending_recovery(rec, info.status if info else None, info.completion_seq if info else None)
        if decision == FIX_STATE_DELIVERED:
            tool = str((info.agent if info else None) or "unknown")
            self._apply_fix_transition(repo, ticket, rnd, FIX_STATE_DELIVERED, pane_id=pane_id, tool=tool)
            return False
        attempts = int(rec.get("fix_attempts") or 0) + 1
        if attempts >= self.config().max_attempts:
            self._apply_fix_transition(repo, ticket, rnd, "unconfirmed: przerwane wysyłanie przed restartem")
            return False
        self.store.update(repo, ticket, fix_state=None, fix_attempts=attempts)
        return True

    def _resolve_fix_report(self, task: dict[str, Any], ticket: str) -> tuple[Path | None, str | None, str | None]:
        raw_wt = task.get("worktree_path")
        wt = Path(str(raw_wt)).resolve() if raw_wt else None
        verdict_commit = find_fail_verdict_commit(wt, ticket) if wt is not None and wt.is_dir() else None
        if verdict_commit is None:
            return wt, None, None
        return wt, verdict_commit.sha, extract_report_from_commit(verdict_commit.body)

    def _execute_fix_step(self, repo_path: Path, task: dict[str, Any], rnd: int) -> None:
        repo, ticket = repo_path.name, str(task["ticket"])
        rec = self.store.get(repo, ticket) or {}
        if rec.get("fix_state") == FIX_STATE_SENDING and not self._recover_sending_fix(repo, ticket, rnd, rec):
            return
        if rec.get("fix_state") == FIX_STATE_LIMIT_WAIT and self._fix_continued_after_limit(rec):
            self._apply_fix_transition(repo, ticket, rnd, FIX_STATE_DELIVERED, pane_id=rec.get("fix_pane_id"), tool=LIMIT_CHECK_TOOL)
            return
        wt, sha, report = self._resolve_fix_report(task, ticket)
        if wt is None or not sha or not report:
            self._apply_fix_transition(repo, ticket, rnd, FIX_STATE_NO_REPORT, commit_sha=sha)
            return
        self._deliver_fix_to_herdr(repo, ticket, rnd, wt, sha, report)

    def _deliver_fix_to_herdr(
        self, repo: str, ticket: str, rnd: int, wt: Path, *order_parts: str,
    ) -> None:
        commit_sha, report = order_parts[0], order_parts[1]
        deps = self._get_deps()
        prep = prepare_fix_executor(deps.channel, deps.tabs, ticket, wt)
        if prep.status != STATUS_READY or not prep.pane_id:
            self._apply_fix_transition(repo, ticket, rnd, prep.status, commit_sha=commit_sha)
            return
        self.store.update(
            repo, ticket, fix_state=FIX_STATE_SENDING, fix_pane_id=prep.pane_id,
            fix_seq=prep.completion_seq, fix_commit=commit_sha,
        )
        order = build_fix_order(ticket, rnd, commit_sha, report)
        delivery = deliver_fix_order(deps.channel, wt, prep.pane_id, order)
        outcome = f"{delivery.status}: {delivery.detail}" if delivery.detail and delivery.status == "error" else delivery.status
        meta = {"pane_id": prep.pane_id, "tool": prep.tool or "", "commit_sha": commit_sha}
        limited = self._executor_limit(repo, ticket, prep.pane_id) if outcome == FIX_STATE_DELIVERED and prep.tool == LIMIT_CHECK_TOOL else None
        if limited is not None:
            self._store_fix_transition(repo, ticket, rnd, limited, **meta)
            return
        self._apply_fix_transition(repo, ticket, rnd, outcome, **meta)

    def _executor_session(self, pane_id: str) -> tuple[Any, list[dict[str, Any]] | None]:
        """Stan panelu wykonawcy i rekordy transkryptu jego sesji (`None`, gdy narzędzie inne niż `claude` albo brak sesji)."""
        info = self._get_deps().channel.get(pane_id) if pane_id else None
        if info is None or (info.agent or "").lower() != LIMIT_CHECK_TOOL or not info.session_id:
            return info, None
        return info, self._transcript_reader(info.session_id)

    def _executor_limit(self, repo: str, ticket: str, pane_id: str) -> FixTransition | None:
        """Po `delivered`: 15 s przez `ReviewDeps.sleep`, potem transkrypt sesji wykonawcy; limit ⇒ przejście `limit_wait`."""
        info = self._get_deps().channel.get(pane_id)
        if info is None or (info.agent or "").lower() != LIMIT_CHECK_TOOL or not info.session_id:
            return None
        self._get_deps().sleep(EXECUTOR_LIMIT_CHECK_DELAY_S)
        info, records = self._executor_session(pane_id)
        limit = limit_from_records(records) if records is not None else None
        if limit is None:
            return None
        cfg = self.config()
        seq = info.completion_seq if info is not None else None
        return fix_limit_wait_transition(self.store.get(repo, ticket), limit.reset_at, seq, self._clock(), cfg.retry_cooldown_s)

    def _fix_continued_after_limit(self, rec: dict[str, Any]) -> bool:
        """Po `fix_retry_at`: kontynuacja wykonawcy (bez wysyłki) albo `False` = jedno ponowne dostarczenie zlecenia."""
        info, records = self._executor_session(str(rec.get("fix_pane_id") or ""))
        last_is_limit = records is not None and limit_from_records(records) is not None
        decision = decide_after_fix_limit(
            info.status if info is not None else None, info.completion_seq if info is not None else None,
            rec.get("fix_seq"), last_is_limit,
        )
        return decision == FIX_STATE_DELIVERED

    def _apply_fix_transition(self, repo: str, ticket: str, rnd: int, outcome: str, **meta: Any) -> None:
        cfg = self.config()
        rec = self.store.get(repo, ticket)
        trans = apply_fix_outcome(rec, outcome, self._clock(), cfg.retry_cooldown_s, cfg.max_attempts)
        self._store_fix_transition(repo, ticket, rnd, trans, **meta)

    def _store_fix_transition(self, repo: str, ticket: str, rnd: int, trans: FixTransition, **meta: Any) -> None:
        fields = dict(trans.fields)
        if meta.get("commit_sha") is not None:
            fields["fix_commit"] = meta["commit_sha"]
        self.store.update(repo, ticket, **fields)
        if trans.log_level == "info":
            logger.info(
                "Nadzór QA [%s]: dostarczono zlecenie poprawki %s (runda %d, panel %s, narzędzie %s).",
                repo, ticket, rnd, meta.get("pane_id") or "", meta.get("tool") or "",
            )
        elif trans.log_level == "error":
            logger.error("Nadzór QA [%s]: %s (runda %d) — %s", repo, ticket, rnd, trans.message)
        elif trans.log_level == "warning":
            logger.warning("Nadzór QA [%s]: %s (runda %d) — %s", repo, ticket, rnd, trans.message)

    def request(self, repo_path: Path | str, ticket: str, *, force: bool = False) -> SubmitResult:
        """Ręczne żądanie recenzji (`POST /verify`): działa w `manual` i przy pauzie, odrzuca duplikat i stany bez recenzenta."""
        path = Path(repo_path)
        task = next((t for t in self._scan(path) if t.get("ticket") == ticket), None)
        if task is None:
            return SubmitResult(False, reason=REJECT_NOT_FOUND, message=f"Zadanie '{ticket}' nie zostało znalezione.")
        if not task.get("verifier_role"):
            return SubmitResult(False, reason=REJECT_NO_REVIEWER, message=f"Zadanie '{ticket}' nie wymaga weryfikacji (brak verifier_role).")
        rec = self.store.get(path.name, ticket) or {}
        state = str(rec.get("state") or NO_STATE)
        status, rnd = task.get("status"), int(task.get("verification_round", 0) or 0)
        if self.is_running(path.name, ticket):
            return SubmitResult(False, state, reason=REJECT_RUNNING, message="Recenzja tego zadania jest już w toku.")
        if status == "QA_FAILED":
            reason = REJECT_ESCALATED if rnd >= MAX_ROUNDS else REJECT_AWAITING_FIX
            msg = "Limit 2 rund QA — wymagana interwencja człowieka." if reason == REJECT_ESCALATED else "Poprawkę wykonuje wykonawca; nowa runda zacznie się jego commitem."
            return SubmitResult(False, reason, reason=reason, message=msg)
        if status != "IN_VERIFICATION":
            return SubmitResult(False, str(status), reason=REJECT_INVALID, message=f"Zadanie ma status {status}, a recenzja wymaga IN_VERIFICATION.")
        if force and rec:
            self.store.update(path.name, ticket, state=STATE_QUEUED, attempts=0, next_retry_at=None, last_error=None)
        elif state == STATE_EXHAUSTED:
            return SubmitResult(False, state, reason=REJECT_EXHAUSTED, message="Wyczerpano próby recenzji — użyj force.")
        self._on_in_verification(path, task, allow_new=True, manual=True)
        after = self.store.get(path.name, ticket) or {}
        return SubmitResult(True, str(after.get("state") or STATE_QUEUED), int(after.get("attempts", 0)) + 1)

    def _on_in_verification(self, repo_path: Path, task: dict[str, Any], *, allow_new: bool, manual: bool) -> dict[str, Any] | None:
        repo, ticket = repo_path.name, str(task["ticket"])
        rnd = int(task.get("verification_round", 0) or 0)
        rec = self.store.get(repo, ticket)
        if rec is not None and (int(rec.get("round") or 0) != rnd or rec.get("state") in (STATE_AWAITING_FIX, STATE_ESCALATED)):
            self.store.delete(repo, ticket)
            rec = None
        if rec is not None and rec.get("state") == STATE_EXHAUSTED:
            return None
        retry_at = parse_time(rec.get("next_retry_at")) if rec else None
        if retry_at is not None and self._clock() < retry_at and not manual:
            return None
        if rec is not None and rec.get("pane_id"):
            return self._inspect(repo_path, task, rec)
        attempts = int(rec.get("attempts", 0)) if rec else 0
        if attempts >= self.config().max_attempts:
            self.store.update(repo, ticket, round=rnd, state=STATE_EXHAUSTED, next_retry_at=None)
            return None
        return self._submit(repo_path, task, "start", attempts) if allow_new else None

    def _inspect(self, repo_path: Path, task: dict[str, Any], rec: dict[str, Any]) -> dict[str, Any] | None:
        """Zapisany recenzent: adopcja (working), pytanie (blocked), werdykt z ekranu (idle/done) albo brak (missing)."""
        repo, ticket, pane_id = repo_path.name, str(task["ticket"]), str(rec["pane_id"])
        deps = self._get_deps()
        info = deps.channel.get(pane_id)
        if info is None and deps.tabs.snapshot() is None:
            logger.warning("Nadzór QA [%s]: Herdr nieosiągalny — pomijam sprawdzenie recenzenta %s.", repo, ticket)
            return None
        if info is None or _is_foreign_reviewer(info, task, rec):
            self._record_failure(repo, task, "reviewer_missing: panel recenzenta nie istnieje albo należy do innej sesji Herdr", clear_pane=True)
            return None
        self.store.update(repo, ticket, reviewer_status=info.status)
        if info.status == "working":
            self.store.update(repo, ticket, state=STATE_RUNNING)
            return self._submit(repo_path, task, "watch", int(rec.get("attempts", 0)), pane_id)
        if info.status == "blocked":
            if rec.get("state") != STATE_BLOCKED:
                ReviewRun(repo_path, task, deps, self.config(), lambda **_: None).register_question(deps.channel.read(pane_id, lines=200))
            self.store.update(repo, ticket, state=STATE_BLOCKED)
            return None
        return self._submit(repo_path, task, "finish", int(rec.get("attempts", 0)), pane_id)

    def _submit(self, repo_path: Path, task: dict[str, Any], mode: str, attempts: int, pane_id: str | None = None) -> dict[str, Any] | None:
        repo, ticket = repo_path.name, str(task["ticket"])
        key = (repo, ticket)
        with self._lock:
            if key in self._jobs and not self._jobs[key].done():
                return None
            fields: dict[str, Any] = {"round": int(task.get("verification_round", 0) or 0), "last_error": None, "next_retry_at": None}
            if mode == "start":
                fields.update(state=STATE_QUEUED, attempts=attempts, started_at=format_time(self._clock()), **CLEARED_LIMIT)
            self.store.update(repo, ticket, **fields)
            self._jobs[key] = self._executor.submit(self._run_job, repo_path, task, mode, pane_id)
        return {
            "ticket": ticket, "repo": repo, "action": "qa_review", "role": task.get("verifier_role"), "use_worktree": True,
            "timestamp": format_time(self._clock()), "launch_result": {"mode": mode, "state": STATE_QUEUED, "attempt": attempts + 1},
        }

    def _run_job(self, repo_path: Path, task: dict[str, Any], mode: str, pane_id: str | None) -> None:
        repo, ticket = repo_path.name, str(task["ticket"])
        rnd = int(task.get("verification_round", 0) or 0)

        def report(**fields: Any) -> None:
            self.store.update(repo, ticket, round=rnd, **fields)

        try:
            if self._review_fn is not None:
                report(state=STATE_RUNNING)
                outcome: AttemptOutcome | None = _to_outcome(self._review_fn(repo_path=repo_path, task_data=task))
                invalidate_scan_cache(repo_path)
            else:
                run = self._make_run(repo_path, task, mode, report)
                outcome = run.start() if mode == "start" else (run.watch(pane_id or "") if mode == "watch" else run.finish(pane_id or ""))
                outcome = self._settle_limit(repo, ticket, run, outcome)
        except Exception as exc:
            logger.exception("Nadzór QA [%s]: nieoczekiwany błąd próby %s.", repo, ticket)
            outcome = AttemptOutcome(STATUS_FAILED, f"unexpected_error: {exc}")
        try:
            if outcome is None:
                return
            if outcome.status in (STATUS_PASS, STATUS_FAIL):
                self._notify_verdict(repo_path, ticket)
            self._apply(repo, task, outcome)
        finally:
            with self._lock:
                self._jobs.pop((repo, ticket), None)

    def _make_run(self, repo_path: Path, task: dict[str, Any], mode: str, report: Callable[..., None]) -> ReviewRun:
        """`ReviewRun` z `nonce` i `reviewed_head` z rekordu dla `watch`/`finish` (AGP-182); `start` ustala je sam."""
        rec = (self.store.get(repo_path.name, str(task["ticket"])) or {}) if mode != "start" else {}
        run = ReviewRun(repo_path, task, self._get_deps(), self.config(), report, nonce=rec.get("nonce"))
        run.reviewed_head = rec.get("reviewed_head")
        return run

    def _settle_limit(self, repo: str, ticket: str, run: ReviewRun, outcome: AttemptOutcome) -> AttemptOutcome | None:
        """Decyzje limitu konta w tym samym zadaniu puli: `None` = rekord zapisany (czekanie), inaczej wynik do `_apply`."""
        for _round in range(2):
            if not _is_limit_or_no_verdict(outcome):
                return outcome
            cfg, now = self.config(), self._clock()
            rec = self.store.get(repo, ticket) or {}
            decision = decide_limit_step(rec, _limit_of(outcome), now, cfg.retry_cooldown_s)
            if decision.action == ACTION_FAIL:
                return outcome
            if decision.action != ACTION_RESUME:
                self.store.update(repo, ticket, **decision.fields)
                if decision.action == ACTION_WAIT and decision.is_new_limit:
                    logger.warning("Nadzór QA [%s]: %s — recenzent czeka na reset limitu konta (%s), próba bez zmian.",
                                   repo, ticket, decision.fields.get("limit_until"))
                return None
            self.store.update(repo, ticket, **{**decision.fields, "limit_resends": 1})
            order = build_resume_order(ticket, review_order_rel_path(ticket), run.nonce)
            logger.info("Nadzór QA [%s]: %s — wznowienie recenzji po resecie limitu w tej samej karcie.", repo, ticket)
            outcome = run.resume(str(rec.get("pane_id") or ""), order)
        return outcome

    def _apply(self, repo: str, task: dict[str, Any], outcome: AttemptOutcome) -> None:
        ticket, rnd = str(task["ticket"]), int(task.get("verification_round", 0) or 0)
        if outcome.status == STATUS_PASS:
            try:
                if outcome.commit_hash:
                    self._ready_listener(repo, ticket, outcome.commit_hash)
            except Exception as exc:
                logger.warning("Nadzór QA [%s]: słuchacz QA PASS %s zgłosił błąd: %s", repo, ticket, exc)
            self.store.delete(repo, ticket)
        elif outcome.status == STATUS_FAIL:
            state = STATE_ESCALATED if rnd >= MAX_ROUNDS else STATE_AWAITING_FIX
            self.store.update(repo, ticket, round=rnd, state=state, attempts=0, last_error=None, pane_id=None, terminal_id=None, agent_session=None, tab_id=None, reviewer_status=None, nonce=None, reviewed_head=None, **CLEARED_LIMIT)
        elif is_stale_error(outcome.error):
            self._record_stale(repo, ticket, rnd, outcome.error)
        elif outcome.status != STATUS_RUNNING:
            keeps_card = outcome.status == STATUS_CONFIG_ERROR or outcome.error.startswith(COMMIT_FAILED_PREFIX)
            self._record_failure(repo, task, outcome.error, config_error=outcome.status == STATUS_CONFIG_ERROR, clear_pane=not keeps_card)

    def _record_failure(self, repo: str, task: dict[str, Any], error: str, *, config_error: bool = False, clear_pane: bool = False) -> None:
        """Próba nieudana: `attempts+1`, cooldown (albo `exhausted` po limicie prób); karta zostaje do oględzin."""
        ticket, rnd = str(task["ticket"]), int(task.get("verification_round", 0) or 0)
        cfg = self.config()
        attempts = int((self.store.get(repo, ticket) or {}).get("attempts", 0)) + 1
        exhausted = attempts >= cfg.max_attempts
        retry_at = None if exhausted else format_time(self._clock() + timedelta(seconds=cfg.retry_cooldown_s))
        fields: dict[str, Any] = {
            "round": rnd, "attempts": attempts, "last_error": error, "next_retry_at": retry_at,
            "state": STATE_EXHAUSTED if exhausted else (STATE_CONFIG_ERROR if config_error else STATE_COOLDOWN),
            **CLEARED_LIMIT,
        }
        if clear_pane:
            fields.update(pane_id=None, terminal_id=None, agent_session=None, tab_id=None, reviewer_status=None, nonce=None, reviewed_head=None)
        self.store.update(repo, ticket, **fields)
        logger.warning("Nadzór QA [%s]: próba %d/%d dla %s nieudana: %s", repo, attempts, cfg.max_attempts, ticket, error)

    def _record_stale(self, repo: str, ticket: str, rnd: int, error: str) -> None:
        """AGP-182: `head_changed` / `worktree_dirty` ⇒ `cooldown` bez liczenia próby (nigdy `exhausted`)."""
        fields = stale_record_fields(error, self._clock(), self.config().retry_cooldown_s)
        fields["next_retry_at"] = format_time(fields["next_retry_at"])
        self.store.update(repo, ticket, round=rnd, **fields, **CLEARED_LIMIT)
        logger.warning("Nadzór QA [%s]: recenzja %s nieaktualna, próba niezliczona: %s", repo, ticket, error)
