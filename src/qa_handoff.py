"""Jedna próba przekazania zadania recenzentowi QA w Herdr (AGP-051, AGP-092, D-09, D-15, D-16).

Moduł wykonuje wyłącznie mechanikę próby (karta `<TICKET>-qa`, `claude --agent <rola>`, zlecenie, czuwanie,
werdykt, commit); decyzje „kiedy próbować” i stan trwały należą do `qa_supervisor` / `qa_dispatch_state`.

- Agenci Herdr adresowani wyłącznie po `pane_id` (etykieta karty daje `agent_not_found`); recenzent tylko-do-odczytu (D-09).
- Brak linii werdyktu ⇒ `no_verdict` bez commita; karta pracującego recenzenta nie jest zamykana po limicie czasu.
- Odpowiedź o limicie konta narzędzia (AGP-137) ⇒ `limit` z czasem resetu; decyzję o czekaniu podejmuje nadzór.
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from src import herdr_layout, herdr_spaces
from src.agent_command import AgentCommandBuilder, in_task_dir
from src.agent_trust import trust_task_dir
from src.domain.qa_head import HEAD_CHANGED, WORKTREE_DIRTY, with_reviewed_head
from src.git_ops import detect_base_branch, head_short_sha
from src.git_runner import git_output, repo_write_lock, run_git_read, run_git_write
from src.herdr_agents import AgentChannel, AgentResult, HerdrAgentChannel
from src.io_utils import atomic_write_text
from src.launcher import resolve_agent_file
from src.prompts import (
    DEFAULT_DIFF_MAX_CHARS, REVIEW_END_MARKER, build_reviewer_prompt, new_verdict_nonce, parse_verdict,
)
from src.scan_cache import invalidate as invalidate_scan_cache
from src.scanner import scan_tasks

logger = logging.getLogger("agentpulse.qa_handoff")

SUPPORTED_REVIEWER_TOOL = "claude"
SCREEN_LINES = 200
START_POLL_S = 1.0
BLOCKED_POLL_S = 5.0
BRANCH_TYPES = "feat|fix|refactor|perf|test|docs|build|ci|chore"
AGENTPULSE_EXCLUDE_ENTRY = ".agentpulse/"
PROMPT_REL_DIR = Path(".agentpulse") / "prompts"

STATUS_PASS, STATUS_FAIL, STATUS_FAILED, STATUS_CONFIG_ERROR, STATUS_RUNNING = "pass", "fail", "failed", "config_error", "running"
STATUS_LIMIT = "limit"
LIMIT_ERROR_PREFIX = "usage_limit"

# Funkcja limitu (AGP-137): (odczyt ekranu, `agent_session`) ⇒ `None` albo (czas resetu ISO | `None`, rodzaj limitu).
LimitFn = Callable[[str, str | None], tuple[str | None, str] | None]


class QuestionStorePort(Protocol):
    """Port bufora/magazynu pytań zgłaszanych przez agentów."""

    def add_or_update(self, ticket: str, worker_name: str, question: str, raw_output: str = "") -> Any: ...


class TabPort(Protocol):
    """Port kart Herdr potrzebny próbie: utworzenie karty, polecenie, snapshot i zamknięcie."""

    def open_tab(self, label: str, cwd: Path) -> dict[str, Any] | None: ...
    def send_command(self, pane_id: str, command: str) -> bool: ...
    def snapshot(self) -> dict[str, Any] | None: ...
    def close_tab(self, tab_id: str) -> bool: ...
    def close_pane(self, pane_id: str) -> bool: ...


class HerdrTabPort:
    """Adapter `TabPort` na kliencie gniazda Herdr."""

    def __init__(self, client: Any) -> None:
        self._client = client

    def open_tab(self, label: str, cwd: Path) -> dict[str, Any] | None:
        space = herdr_spaces.space_label_for_repo(cwd)
        return herdr_spaces.open_tab_in_space(self._client, label, cwd, space, focus=False)

    def send_command(self, pane_id: str, command: str) -> bool:
        return bool(self._client.send_terminal_input(pane_id, command))

    def snapshot(self) -> dict[str, Any] | None:
        return self._client.get_snapshot()

    def close_tab(self, tab_id: str) -> bool:
        return self._close("tab.close", {"tab_id": tab_id})

    def close_pane(self, pane_id: str) -> bool:
        return self._close("pane.close", {"pane_id": pane_id})

    def _close(self, method: str, params: dict[str, str]) -> bool:
        return bool((self._client.send_socket_request(method, params) or {}).get("result"))


def _number(cfg: Mapping[str, Any], key: str, default: float, cast: type) -> Any:
    try:
        value = cast(cfg.get(key, default))
    except (TypeError, ValueError):
        logger.warning("Niepoprawna wartość %s=%r w agentpulse.json — przyjęto %s.", key, cfg.get(key), default)
        return cast(default)
    return value if value > 0 else cast(default)


@dataclass(frozen=True)
class QAConfig:
    """Parametry recenzji z opcjonalnych kluczy `qa_*` w `agentpulse.json` (stałe domyślne, AGP-092)."""

    tool: str = SUPPORTED_REVIEWER_TOOL
    max_attempts: int = 3
    retry_cooldown_s: float = 300.0
    start_timeout_s: float = 120.0
    review_timeout_s: float = 1800.0
    diff_max_chars: int = DEFAULT_DIFF_MAX_CHARS

    @classmethod
    def from_mapping(cls, cfg: Mapping[str, Any] | None) -> QAConfig:
        cfg = cfg or {}
        return cls(
            tool=str(cfg.get("qa_reviewer_tool") or SUPPORTED_REVIEWER_TOOL).strip().lower(),
            max_attempts=_number(cfg, "qa_max_attempts", 3, int),
            retry_cooldown_s=_number(cfg, "qa_retry_cooldown_s", 300.0, float),
            start_timeout_s=_number(cfg, "qa_start_timeout_s", 120.0, float),
            review_timeout_s=_number(cfg, "qa_review_timeout_s", 1800.0, float),
            diff_max_chars=_number(cfg, "qa_diff_max_chars", DEFAULT_DIFF_MAX_CHARS, int),
        )


@dataclass(frozen=True)
class AttemptOutcome:
    """Wynik jednej próby: `pass`/`fail` (werdykt zapisany), `failed`, `config_error`, `running` albo `limit` (AGP-137)."""

    status: str
    error: str = ""
    verdict: str | None = None
    commit_hash: str | None = None
    reset_at: str | None = None
    limit_kind: str = ""


def default_git_commit(worktree_dir: Path, commit_msg: str) -> str:
    """Tworzy pusty commit ze stopkami weryfikacji na gałęzi zadania w worktree."""
    res = run_git_write(worktree_dir, ["commit", "--allow-empty", "-m", commit_msg])
    if res.returncode != 0:
        raise RuntimeError(f"Błąd tworzenia commita weryfikacji w {worktree_dir}:\n{git_output(res)}")
    return head_short_sha(worktree_dir)


def default_verdict_commit_msg(
    ticket: str, verdict: str, role: str, screen: str = "", nonce: str | None = None
) -> str:
    """Domyślna treść commita werdyktu (same stopki, bez raportu recenzenta)."""
    _ = screen, nonce
    return (
        f"docs(qa): werdykt weryfikacji zadania {ticket} ({verdict})\n\n"
        f"Etap: weryfikacja\nWeryfikacja: {verdict}\nRecenzent: {role}\nRefs: {ticket}"
    )


def default_limit_fn(screen: str, session_id: str | None) -> tuple[str | None, str] | None:
    """Domyślna funkcja limitu: bez rozpoznawania (nadzór wstrzykuje rozpoznanie z domeny, AGP-137)."""
    _ = screen, session_id
    return None


def review_order_rel_path(ticket: str) -> str:
    """Ścieżka pliku pełnego zlecenia recenzji względem worktree (`.agentpulse/prompts/<T>-qa.md`)."""
    return (PROMPT_REL_DIR / f"{ticket}-qa.md").as_posix()


@dataclass
class ReviewDeps:
    """Zależności próby wstrzykiwane przez porty (DIP); domyślne implementacje ładowane leniwie."""

    channel: AgentChannel
    tabs: TabPort
    question_store: QuestionStorePort | None = None
    commit_fn: Callable[[Path, str], str] = default_git_commit
    commit_msg_fn: Callable[[str, str, str, str, str | None], str] = default_verdict_commit_msg
    trust_fn: Callable[[str, Path, Path, str], Any] = trust_task_dir
    profile_fn: Callable[[Path, str], tuple[str, str]] = resolve_agent_file
    scan_fn: Callable[[Path], list[dict[str, Any]]] = scan_tasks
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    limit_fn: LimitFn = default_limit_fn


def default_review_deps() -> ReviewDeps:
    """Zależności produkcyjne: kanał agentów i karty na gnieździe Herdr."""
    from src.herdr_client import HerdrClient

    return ReviewDeps(channel=HerdrAgentChannel(client := HerdrClient()), tabs=HerdrTabPort(client))


def _git_text(worktree: Path, args: list[str]) -> str:
    res = run_git_read(worktree, args)
    return res.stdout.strip() if res.returncode == 0 and res.stdout else ""


def _read_task_fence(repo: Path, worktree: Path, ticket: str) -> str:
    for root in (worktree, repo):
        candidate = root / "docs" / "tasks" / f"{ticket}.md"
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8")
            except OSError as exc:
                logger.debug("Błąd odczytu płotu %s: %s", candidate, exc)
    return ""


def _failed(code: str, message: str) -> AttemptOutcome:
    return AttemptOutcome(STATUS_FAILED, f"{code}: {message}")


def _config_error(code: str, message: str) -> AttemptOutcome:
    return AttemptOutcome(STATUS_CONFIG_ERROR, f"{code}: {message}")


def _ensure_agentpulse_exclude(worktree: Path) -> None:
    """Dopisuje `.agentpulse/` raz do `info/exclude` we wspólnym katalogu gita drzewa zadania."""
    common_raw = _git_text(worktree, ["rev-parse", "--path-format=absolute", "--git-common-dir"])
    if not common_raw:
        logger.warning("Nie ustalono wspólnego katalogu gita dla %s — pomijam info/exclude.", worktree)
        return
    common_dir = Path(common_raw)
    if not common_dir.is_absolute():
        common_dir = (worktree / common_dir).resolve()
    exclude_path = common_dir / "info" / "exclude"
    with repo_write_lock(worktree):
        existing = exclude_path.read_text(encoding="utf-8") if exclude_path.is_file() else ""
        entries = {line.strip() for line in existing.splitlines()}
        if AGENTPULSE_EXCLUDE_ENTRY in entries or ".agentpulse" in entries:
            return
        prefix = existing if (not existing or existing.endswith("\n")) else f"{existing}\n"
        atomic_write_text(exclude_path, f"{prefix}{AGENTPULSE_EXCLUDE_ENTRY}\n")


def _prepare_review_order(worktree: Path, ticket: str, role: str, full_prompt: str, nonce: str) -> str:
    """Zapisuje pełny prompt recenzji atomowo w worktree i buduje krótkie zlecenie z `REVIEW_END_MARKER`."""
    _ensure_agentpulse_exclude(worktree)
    rel_path = review_order_rel_path(ticket)
    content = full_prompt if full_prompt.endswith("\n") else f"{full_prompt}\n"
    atomic_write_text(worktree / rel_path, content)
    return (
        f"Weryfikujesz zadanie {ticket} jako niezależny Recenzent ({role}) w trybie TYLKO DO ODCZYTU.\n"
        f"Przeczytaj narzędziem Read plik `{rel_path}` w bieżącym katalogu roboczym "
        f"i wykonaj dokładnie wszystkie zawarte w nim instrukcje oraz kryteria weryfikacji "
        f"(ostatnia linia odpowiedzi: słowo WERDYKT, łącznik, kod próby `{nonce}`, dwukropek, spacja i jedno ze słów PASS albo FAIL).\n"
        f"{REVIEW_END_MARKER}"
    )


class ReviewRun:
    """Przebieg jednej próby dla jednego zadania: `start` (nowy recenzent), `watch` (adopcja) albo `finish` (ekran)."""

    def __init__(
        self, repo_path: Path | str, task: Mapping[str, Any], deps: ReviewDeps, cfg: QAConfig,
        report: Callable[..., None], nonce: str | None = None,
    ) -> None:
        self.repo = Path(repo_path).resolve()
        self.deps, self.cfg, self.report = deps, cfg, report
        self.ticket = str(task.get("ticket", "")).strip()
        self.role = str(task.get("verifier_role") or "")
        self.round = int(task.get("verification_round", 0) or 0)
        raw = task.get("worktree_path")
        self.worktree: Path | None = Path(str(raw)).resolve() if raw else None
        self.nonce = nonce
        self.reviewed_head: str | None = None

    def _branch_ok(self, worktree: Path) -> bool:
        return bool(re.fullmatch(rf"(?:{BRANCH_TYPES})/{re.escape(self.ticket)}(?:-.*)?", _git_text(worktree, ["rev-parse", "--abbrev-ref", "HEAD"])))

    def _preconditions(self) -> tuple[AttemptOutcome | None, str]:
        if self.cfg.tool != SUPPORTED_REVIEWER_TOOL:
            return _config_error("unsupported_tool", f"nieobsługiwane narzędzie recenzenta: {self.cfg.tool}"), ""
        wt = self.worktree
        if wt is None or not wt.is_dir():
            return _config_error("no_worktree", "zadanie nie ma katalogu worktree (worktree_path)"), ""
        if not self._branch_ok(wt):
            return _config_error("branch_mismatch", f"HEAD to {_git_text(wt, ["rev-parse", "--abbrev-ref", "HEAD"])!r}, a nie gałąź zadania {self.ticket}"), ""
        role, _rel = self.deps.profile_fn(self.repo, self.role)
        profile = wt / ".claude" / "agents" / f"{role}.md"
        if not profile.is_file():
            return _config_error("missing_profile", f"brak profilu recenzenta w worktree: {profile}"), ""
        trust = self.deps.trust_fn(self.cfg.tool, wt, self.repo, self.ticket)
        if getattr(trust, "warning", None):
            return _config_error("trust_warning", str(trust.warning)), ""
        _ensure_agentpulse_exclude(wt)
        if _git_text(wt, ["status", "--porcelain"]):
            return _config_error(WORKTREE_DIRTY, "worktree ma niezatwierdzone zmiany — recenzja wstrzymana"), ""
        return None, role

    def _prompt(self, wt: Path, nonce: str) -> str:
        base = detect_base_branch(wt)
        diff = _git_text(wt, ["diff", f"{base}...HEAD"]) or _git_text(wt, ["diff", "HEAD~1"])
        return build_reviewer_prompt(
            _read_task_fence(self.repo, wt, self.ticket), self.ticket, diff, self.role,
            commit_log=_git_text(wt, ["log", "--reverse", "--format=commit %h%n%B", f"{base}..HEAD"]),
            diff_stat=_git_text(wt, ["diff", "--stat", f"{base}...HEAD"]), diff_max_chars=self.cfg.diff_max_chars,
            nonce=nonce,
        )

    def start(self) -> AttemptOutcome:
        """Nowy recenzent: karta `<TICKET>-qa`, `claude --agent`, okno startowe, zlecenie i czuwanie."""
        err, role = self._preconditions()
        if err is not None or self.worktree is None:
            return err or _config_error("no_worktree", "brak worktree")
        nonce = new_verdict_nonce()
        self.nonce = nonce
        self.reviewed_head = _git_text(self.worktree, ["rev-parse", "HEAD"]) or None
        prompt = self._prompt(self.worktree, nonce)
        command = in_task_dir(AgentCommandBuilder(self.cfg.tool).with_agent_profile(role).build_worker_cli_command(), self.worktree)
        label = f"{self.ticket}{herdr_layout.QA_LABEL_SUFFIX}"
        self.report(state="starting", last_error=None, nonce=nonce, reviewed_head=self.reviewed_head)
        opened = self.deps.tabs.open_tab(label, self.worktree)
        pane_id = herdr_spaces.root_pane_id(opened)
        if not opened or not pane_id:
            return _failed("open_failed", f"Herdr nie utworzył karty {label}")
        terminal_id = (opened.get("root_pane") or {}).get("terminal_id")
        self.report(pane_id=pane_id, tab_id=str((opened.get("tab") or {}).get("tab_id") or ""), terminal_id=terminal_id)
        if not self.deps.tabs.send_command(pane_id, command):
            return _failed("open_failed", f"nie wysłano polecenia {command!r} do panelu {pane_id}")
        not_started = self._await_start(pane_id)
        if not_started is not None:
            return not_started
        order = _prepare_review_order(self.worktree, self.ticket, role, prompt, nonce)
        self.report(state="running", reviewer_status="working")
        deadline = self.deps.clock() + self.cfg.review_timeout_s
        res = self.deps.channel.delegate(pane_id, order, until=("done", "blocked"), timeout_s=self.cfg.review_timeout_s)
        return self._supervise(pane_id, res, deadline)

    def _report_start_ids(self, info: Any) -> None:
        if info is None:
            return
        reported: dict[str, Any] = {}
        if info.terminal_id:
            reported["terminal_id"] = info.terminal_id
        if info.session_id:
            reported["agent_session"] = info.session_id
        if reported:
            self.report(**reported)

    def _await_start(self, pane_id: str) -> AttemptOutcome | None:
        deadline = self.deps.clock() + self.cfg.start_timeout_s
        while True:
            info = self.deps.channel.get(pane_id)
            self._report_start_ids(info)
            if info is not None and (info.agent or "").lower() == self.cfg.tool and info.status == "idle":
                return None
            if self.deps.clock() >= deadline:
                screen = "\n".join(self.deps.channel.read(pane_id, lines=20).splitlines()[-20:])
                return _failed("reviewer_not_started", f"{self.cfg.tool} nie wystartował w {self.cfg.start_timeout_s:.0f} s:\n{screen}")
            self.deps.sleep(START_POLL_S)

    def resume(self, pane_id: str, order: str) -> AttemptOutcome:
        """Wznowienie po resecie limitu konta w tej samej karcie: krótkie zlecenie i czuwanie jak w `start` (AGP-137)."""
        self.report(state="running", reviewer_status="working")
        deadline = self.deps.clock() + self.cfg.review_timeout_s
        res = self.deps.channel.delegate(pane_id, order, until=("done", "blocked"), timeout_s=self.cfg.review_timeout_s)
        return self._supervise(pane_id, res, deadline)

    def watch(self, pane_id: str) -> AttemptOutcome:
        """Adopcja żywego recenzenta (po restarcie): czuwanie bez ponownego promptu."""
        deadline = self.deps.clock() + self.cfg.review_timeout_s
        res = self.deps.channel.await_state(pane_id, until=("done", "blocked"), timeout_s=self.cfg.review_timeout_s)
        return self._supervise(pane_id, res, deadline)

    def _supervise(self, pane_id: str, res: AgentResult, deadline: float) -> AttemptOutcome:
        asked = ""
        while True:
            if res.status == "blocked":
                question = (res.output or self.deps.channel.read(pane_id, lines=SCREEN_LINES)).strip()
                if question != asked:
                    self.register_question(question)
                    self.report(state="blocked", reviewer_status="blocked")
                    asked = question
                if self.deps.clock() >= deadline:
                    return self._on_timeout(pane_id)
                self.deps.sleep(BLOCKED_POLL_S)
                res = self.deps.channel.await_state(pane_id, until=("done", "blocked"), timeout_s=max(deadline - self.deps.clock(), 0.0))
                continue
            if asked:
                self.report(state="running", reviewer_status="working")
            if res.status == "done":
                return self.finish(pane_id)
            if res.status == "timeout":
                return self._on_timeout(pane_id)
            code = "reviewer_missing" if res.status in ("not_found", "replaced") else "reviewer_error"
            return _failed(code, f"{res.status}: {res.error or 'brak szczegółów'}")

    def register_question(self, question: str) -> None:
        """Pytanie recenzenta trafia do bufora raz na treść (bufor deduplikuje)."""
        store = self.deps.question_store
        if store is None:
            from src.question_buffer import get_question_buffer

            store = get_question_buffer()
        store.add_or_update(ticket=self.ticket, worker_name=f"{self.ticket}{herdr_layout.QA_LABEL_SUFFIX}", question=question, raw_output=question)

    def _on_timeout(self, pane_id: str) -> AttemptOutcome:
        info = self.deps.channel.get(pane_id)
        if info is None:
            return _failed("reviewer_missing", f"panel {pane_id} nie istnieje po upływie limitu czasu recenzji")
        if info.status in ("working", "blocked"):
            self.report(state="blocked" if info.status == "blocked" else "running", reviewer_status=info.status)
            return AttemptOutcome(STATUS_RUNNING)
        return self.finish(pane_id)

    def finish(self, pane_id: str) -> AttemptOutcome:
        """Werdykt z ekranu recenzenta i pusty commit weryfikacji (D-09); karta zamykana po udanym commicie."""
        if self.nonce is None:
            logger.warning("Brak kodu próby (nonce) dla recenzji %s — czytam werdykt w dawnym formacie.", self.ticket)
        screen = self.deps.channel.read(pane_id, lines=SCREEN_LINES)
        verdict = parse_verdict(screen, self.nonce)
        if verdict is None:
            limit = self._usage_limit(pane_id, screen)
            if limit is not None:
                return limit
            msg = (
                "brak linii WERDYKT z kodem tej próby w ekranie recenzenta (po znaczniku końca zlecenia, a bez znacznika — w całym odczycie)"
                if self.nonce is not None
                else "brak linii WERDYKT w ekranie recenzenta (po znaczniku końca zlecenia, a bez znacznika — w całym odczycie)"
            )
            return _failed("no_verdict", msg)
        guard = self._guard_or_close(pane_id)
        if guard is not None or self.worktree is None:
            return guard or _config_error("no_worktree", "brak worktree")
        message = self._verdict_message(verdict, screen)
        try:
            commit_hash = self.deps.commit_fn(self.worktree, message)
        except Exception as exc:
            logger.error("Błąd zapisu commita weryfikacji dla %s: %s", self.ticket, exc)
            return _failed("commit_failed", str(exc))
        self._close_card(pane_id)
        invalidate_scan_cache(self.repo)
        return AttemptOutcome(STATUS_PASS if verdict == "PASS" else STATUS_FAIL, verdict=verdict, commit_hash=commit_hash)

    def _usage_limit(self, pane_id: str, screen: str) -> AttemptOutcome | None:
        """Odpowiedź o limicie konta zamiast werdyktu ⇒ `limit` z czasem resetu (opis bez treści ekranu)."""
        if self.deps.limit_fn is default_limit_fn:
            return None
        info = self.deps.channel.get(pane_id)
        found = self.deps.limit_fn(screen, info.session_id if info is not None else None)
        if found is None:
            return None
        reset_at, kind = found
        label = f"{self.cfg.tool} {kind}".strip()
        when = f"reset {reset_at}" if reset_at else "czas resetu nieznany"
        return AttemptOutcome(STATUS_LIMIT, f"{LIMIT_ERROR_PREFIX}: {label} — {when}", reset_at=reset_at, limit_kind=kind)

    def _guard_or_close(self, pane_id: str) -> AttemptOutcome | None:
        """Strażnik zapisu; nieaktualna recenzja (`head_changed`, `worktree_dirty`) zamyka kartę recenzenta (AGP-182)."""
        guard = self._commit_guard()
        if guard is not None and guard.error.startswith((HEAD_CHANGED, WORKTREE_DIRTY)):
            self._close_card(pane_id)
        return guard

    def _verdict_message(self, verdict: str, screen: str) -> str:
        message = self.deps.commit_msg_fn(self.ticket, verdict, self.role, screen, self.nonce)
        return with_reviewed_head(message, self.reviewed_head) if self.reviewed_head else message

    def _commit_guard(self) -> AttemptOutcome | None:
        invalidate_scan_cache(self.repo)
        task = next((t for t in self.deps.scan_fn(self.repo) if t.get("ticket") == self.ticket), None)
        if task is None or task.get("status") != "IN_VERIFICATION" or int(task.get("verification_round", 0) or 0) != self.round:
            return _config_error("state_changed", f"zadanie {self.ticket} nie jest już w tej samej rundzie IN_VERIFICATION")
        wt = self.worktree
        if wt is None or not self._branch_ok(wt):
            return _config_error("branch_mismatch", f"HEAD nie jest gałęzią zadania {self.ticket}")
        if _git_text(wt, ["status", "--porcelain"]):
            return _config_error(WORKTREE_DIRTY, "worktree ma niezatwierdzone zmiany — commit werdyktu wstrzymany")
        return self._head_guard(wt)

    def _head_guard(self, wt: Path) -> AttemptOutcome | None:
        """AGP-182: werdykt tylko dla ocenionego commita; rekord sprzed zmiany (bez SHA) ⇒ ostrzeżenie i zapis jak dawniej."""
        if self.reviewed_head is None:
            logger.warning("Brak SHA ocenionego commita dla recenzji %s — zapis werdyktu bez sprawdzenia HEAD.", self.ticket)
            return None
        head = _git_text(wt, ["rev-parse", "HEAD"])
        if head != self.reviewed_head:
            return _config_error(HEAD_CHANGED, f"HEAD {head[:12] or '?'} różni się od ocenionego {self.reviewed_head[:12]} — nowa recenzja")
        return None

    def _close_card(self, pane_id: str) -> None:
        """Karta z jednym kafelkiem ⇒ `tab.close`; z kilkoma (po `herdr_arrange_layout`) ⇒ `pane.close` samego recenzenta."""
        panes = [p for p in (self.deps.tabs.snapshot() or {}).get("panes", []) if isinstance(p, dict)]
        mine = next((p for p in panes if str(p.get("pane_id")) == pane_id), None)
        if mine is None:
            return
        tab_id = str(mine.get("tab_id") or "")
        alone = sum(1 for p in panes if str(p.get("tab_id")) == tab_id) == 1
        if not (self.deps.tabs.close_tab(tab_id) if alone else self.deps.tabs.close_pane(pane_id)):
            logger.warning("Nie zamknięto karty/panelu recenzenta %s dla %s.", pane_id, self.ticket)
