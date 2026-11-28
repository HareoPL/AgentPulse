"""Testy nadzoru przekazania zadania recenzentowi QA (src/qa_supervisor.py, AGP-092, D-16).

Wyrocznia (atrapy kanału, kart, zegara i funkcji recenzji; bez prawdziwego Herdr):
(a) `poll` nie blokuje, gdy recenzja czeka na zdarzenie; (b) `allow_auto=False` ⇒ brak nowej próby, `request` działa;
(c) druga `poll` i `request` w trakcie próby ⇒ brak duplikatu, `already_running`;
(d) nieudana próba ⇒ `cooldown`, `attempts=1`, `last_error`; (e) trzy próby ⇒ `exhausted`, `force` ⇒ nowa próba;
(i) nowy `QASupervisor` z plikiem stanu: żywy `working` ⇒ adopcja bez promptu, brak panelu / inny `terminal_id` ⇒ `cooldown`;
(j) `QA_FAILED` ⇒ `awaiting_fix` / `escalated`, `request` ⇒ odrzucenie z tymi powodami.
"""
from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from src.herdr_agents import AgentInfo, AgentResult
from src.qa_dispatch_state import format_time, QADispatchStore
from src.qa_handoff import AttemptOutcome, ReviewDeps
from src.qa_supervisor import _to_outcome, QASupervisor
from tests.test_qa_handoff import (
    build_repo,
    FakeChannel,
    FakeMono,
    FakeTabs,
    head,
    NONCE,
    PANE,
    ROLE,
    run_git,
    TAB,
    TICKET,
)


class FakeClock:
    """Zegar `datetime` przesuwany ręcznie (cooldown bez czekania)."""

    def __init__(self) -> None:
        self.now = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def make_task(status: str = "IN_VERIFICATION", rnd: int = 1, worktree: str | None = "/wt", ticket: str = TICKET) -> dict[str, Any]:
    return {"ticket": ticket, "status": status, "verification_round": rnd, "verifier_role": ROLE, "worktree_path": worktree}


def make_supervisor(tmp_path: Path, *, review_fn: Any = None, deps: ReviewDeps | None = None, clock: FakeClock | None = None,
                    cfg: dict[str, Any] | None = None, scan: Any = None) -> QASupervisor:
    return QASupervisor(
        tmp_path / "qa_dispatch.json", config_provider=lambda: cfg or {}, review_fn=review_fn, scan_fn=scan,
        deps_factory=(lambda: deps) if deps is not None else None, clock=clock or FakeClock(),
    )


def make_deps(channel: FakeChannel, tabs: FakeTabs) -> ReviewDeps:
    mono = FakeMono()
    return ReviewDeps(channel=channel, tabs=tabs, trust_fn=lambda *_a: type("T", (), {"warning": None})(),
                      profile_fn=lambda r, role: (role, f".claude/agents/{role}.md"), clock=mono, sleep=mono.sleep)


class Gate:
    """Funkcja recenzji czekająca na zdarzenie (próba „w toku”)."""

    def __init__(self, result: Any = None) -> None:
        self.release = threading.Event()
        self.started = threading.Event()
        self.calls = 0
        self.result = result if result is not None else {"status": "ok", "verdict": "PASS"}

    def __call__(self, **_kw: Any) -> Any:
        self.calls += 1
        self.started.set()
        assert self.release.wait(10.0), "bramka nie została zwolniona"
        return self.result


def poll(sup: QASupervisor, repo: Path, tasks: list[dict[str, Any]], *, auto: bool = True) -> list[dict[str, Any]]:
    return sup.poll(repo, tasks, allow_auto=auto)


@pytest.fixture
def repo_dir(tmp_path: Path) -> Path:
    path = tmp_path / "Repo"
    path.mkdir()
    return path


# ---------------------------------------------------------------- (a) (b) (c)


# ---------------------------------------------------------------- (d) (e)


# ---------------------------------------------------------------- (i) adopcja po restarcie

def seed_running_record(path: Path, repo: str, **extra: Any) -> None:
    store = QADispatchStore(path / "qa_dispatch.json")
    store.update(repo, TICKET, round=1, state="running", attempts=1, pane_id=PANE, terminal_id="term-1", tab_id=TAB, **extra)


# ---------------------------------------------------------------- (j) QA_FAILED

def test_j_qa_failed_round_1_awaits_fix_round_2_escalates(tmp_path: Path, repo_dir: Path) -> None:
    gate = Gate()
    sup = make_supervisor(tmp_path, review_fn=gate, scan=lambda _r: [make_task("QA_FAILED", 1)])
    assert poll(sup, repo_dir, [make_task("QA_FAILED", 1)]) == [] and gate.calls == 0
    assert sup.store.get(repo_dir.name, TICKET)["state"] == "awaiting_fix"
    res = sup.request(repo_dir, TICKET)
    assert not res.accepted and res.reason == "awaiting_fix" and res.state == "awaiting_fix"

    other = tmp_path / "round2"
    other.mkdir()
    sup2 = make_supervisor(other, review_fn=gate, scan=lambda _r: [make_task("QA_FAILED", 2)])
    assert poll(sup2, repo_dir, [make_task("QA_FAILED", 2)]) == [] and gate.calls == 0
    assert sup2.store.get(repo_dir.name, TICKET)["state"] == "escalated"
    res2 = sup2.request(repo_dir, TICKET)
    assert not res2.accepted and res2.reason == "escalated"


def test_new_round_resets_record_and_allows_attempt(tmp_path: Path, repo_dir: Path) -> None:
    gate = Gate()
    gate.release.set()
    sup = make_supervisor(tmp_path, review_fn=gate)
    sup.store.update(repo_dir.name, TICKET, round=1, state="awaiting_fix", attempts=0)
    assert len(poll(sup, repo_dir, [make_task("IN_VERIFICATION", 2)])) == 1 and sup.wait_idle(10.0)
    assert gate.calls == 1


@pytest.mark.parametrize("status", ["READY_FOR_REVIEW", "CLOSED", "IN_PROGRESS"])
def test_record_removed_when_task_leaves_verification(tmp_path: Path, repo_dir: Path, status: str) -> None:
    sup = make_supervisor(tmp_path, review_fn=Gate())
    sup.store.update(repo_dir.name, TICKET, round=1, state="cooldown", attempts=1)
    poll(sup, repo_dir, [make_task(status)])
    assert sup.store.get(repo_dir.name, TICKET) is None


def test_tasks_without_reviewer_are_ignored(tmp_path: Path, repo_dir: Path) -> None:
    gate = Gate()
    sup = make_supervisor(tmp_path, review_fn=gate)
    solo = {**make_task(), "verifier_role": None}
    assert poll(sup, repo_dir, [solo]) == [] and gate.calls == 0
    assert sup.request(repo_dir, TICKET).reason == "not_found"


def test_request_rejects_unknown_no_reviewer_and_wrong_status(tmp_path: Path, repo_dir: Path) -> None:
    tasks = [{**make_task(ticket="AGP-300"), "verifier_role": None}, make_task("READY_FOR_REVIEW")]
    sup = make_supervisor(tmp_path, review_fn=Gate(), scan=lambda _r: tasks)
    assert sup.request(repo_dir, "AGP-999").reason == "not_found"
    assert sup.request(repo_dir, "AGP-300").reason == "no_reviewer"
    invalid = sup.request(repo_dir, TICKET)
    assert invalid.reason == "invalid_state" and invalid.state == "READY_FOR_REVIEW"


# ---------------------------------------------------------------- snapshot / cleanup / pulse ETag (o3)

def test_o3_snapshot_is_stable_between_polls_without_changes(tmp_path: Path, repo_dir: Path) -> None:
    clock = FakeClock()
    sup = make_supervisor(tmp_path, review_fn=Gate(), clock=clock)
    sup.store.update(repo_dir.name, TICKET, round=1, state="cooldown", attempts=1, last_error="x", next_retry_at=format_time(clock.now + timedelta(hours=1)))
    first = sup.snapshot(repo_dir.name)
    for _ in range(2):
        clock.advance(20)
        poll(sup, repo_dir, [make_task()])
    assert sup.snapshot(repo_dir.name) == first
    snap = first[TICKET]
    assert snap["state"] == "cooldown" and snap["max_attempts"] == 3 and set(snap) == {
        "state", "round", "attempts", "max_attempts", "reviewer_status", "last_error", "next_retry_at", "started_at", "updated_at"}


def test_is_active_follows_state_not_only_running_job(tmp_path: Path, repo_dir: Path) -> None:
    sup = make_supervisor(tmp_path, review_fn=Gate())
    assert not sup.is_active(repo_dir.name, TICKET)
    for state, active in (("running", True), ("blocked", True), ("cooldown", False), ("exhausted", False), ("awaiting_fix", False)):
        sup.store.update(repo_dir.name, TICKET, round=1, state=state)
        assert sup.is_active(repo_dir.name, TICKET) is active, state


def test_to_outcome_normalises_injected_review_results() -> None:
    assert _to_outcome({"status": "ok", "verdict": "PASS"}).status == "pass"
    assert _to_outcome({"status": "fail", "verdict": "FAIL"}).status == "fail"
    assert _to_outcome(type("R", (), {"status": "pass", "verdict": "PASS"})()).status == "pass"
    failed = _to_outcome({"status": "error", "message": "boom"})
    assert failed.status == "failed" and failed.error == "boom"
    assert _to_outcome(AttemptOutcome("running")).status == "running"


# ---------------------------------------------------------------- AGP-100 (zlecenie poprawki po FAIL)

EXEC_PANE = "w1:p1"
EXEC_TAB = "w1:t1"


class FixFakeChannel(FakeChannel):
    """Podklasa `FakeChannel` obsługująca `list_agents` i `until=("working", "done", "blocked")` dla zlecenia poprawki."""

    def __init__(
        self,
        *,
        agents: list[AgentInfo] | None = None,
        infos: list[AgentInfo | None] | None = None,
        delegate: list[AgentResult] | None = None,
        screen: str = "",
    ) -> None:
        super().__init__(screen=screen, infos=infos, delegate=delegate or [AgentResult("working")])
        self._agents = list(agents or [])
        self.until_calls: list[tuple[str, ...]] = []

    def list_agents(self) -> list[AgentInfo]:
        self.calls.append(("list_agents", ""))
        return list(self._agents)

    def delegate(self, target: str, text: str, *, until: Any = (), timeout_s: float = 60.0) -> AgentResult:
        self.calls.append(("delegate", target))
        self.prompts.append(text)
        self.until_calls.append(tuple(until))
        return self._next(self._delegate)


class FixFakeTabs(FakeTabs):
    """Podklasa `FakeTabs` zwracająca migawkę z kartą wykonawcy `TICKET` oraz panelami."""

    def __init__(self, *, label: str = TICKET, pane_id: str = EXEC_PANE, tab_id: str = EXEC_TAB, cwd: str = "") -> None:
        super().__init__()
        self.snap_data: dict[str, Any] | None = {
            "tabs": [{"tab_id": tab_id, "label": label}],
            "panes": [{"pane_id": pane_id, "tab_id": tab_id, "cwd": cwd}],
        }

    def snapshot(self) -> dict[str, Any] | None:
        return self.snap_data


def build_qa_failed_repo(root: Path, *, with_report: bool = True) -> Path:
    """Tworzy repozytorium z commitem werdyktu FAIL (z raportem albo bez raportu — sprzed AGP-100)."""
    from src.domain.qa_report import build_verdict_commit_message

    repo = build_repo(root)
    report = f"Ustalenie P1: brak testu krawędziowego.\nWERDYKT-{NONCE}: FAIL" if with_report else ""
    msg = build_verdict_commit_message(TICKET, "FAIL", ROLE, report)
    run_git(repo, "commit", "--allow-empty", "-m", msg)
    return repo


def make_exec_agent(cwd: Path, *, status: str = "idle", seq: int | None = 4, tool: str = "claude") -> AgentInfo:
    return AgentInfo(pane_id=EXEC_PANE, status=status, agent=tool, tab_id=EXEC_TAB, cwd=str(cwd), completion_seq=seq)


# ---------------------------------------------------------------- AGP-137 (limit konta narzędzia)

import calendar  # noqa: E402 — import sekcji AGP-137 dopisanej na końcu pliku

from tests.test_qa_handoff import FakeMono as _Mono  # noqa: E402

SESS = "sess-137"
EXEC_SESS = "exec-sess-137"
RESET_AT = datetime(2026, 11, 13, 13, 0, 0, tzinfo=timezone.utc)
LIMIT_LINE = "You've hit your 5-hour limit · resets 1pm (UTC)"
CONTINUE_LINE = "Your claude.ai usage limit has reset. Continue the task you were working on when the limit was reached."


def limit_rec(reset: datetime = RESET_AT) -> dict[str, Any]:
    """Rekord limitu w kształcie z transkryptu `claude` (wartości fikcyjne)."""
    epoch = calendar.timegm(reset.utctimetuple())
    return {"type": "assistant", "error": "rate_limit", "isApiErrorMessage": True,
            "quotaLimits": {"status": "rejected", "resetsAt": epoch, "rateLimitType": "five_hour"}}


def continuation_rec() -> dict[str, Any]:
    return {"type": "user", "message": {"content": CONTINUE_LINE}}


class ReaderSpy:
    """Atrapa odczytu transkryptu po `agent_session` (bez dysku)."""

    def __init__(self, records: list[dict[str, Any]] | None) -> None:
        self.records = records
        self.calls: list[str] = []

    def __call__(self, session_id: str) -> list[dict[str, Any]] | None:
        self.calls.append(session_id)
        return self.records


class ScriptedChannel(FakeChannel):
    """`FakeChannel`, w którym każde `delegate` może zmienić ekran i transkrypt (odpowiedź na zlecenie)."""

    def __init__(self, *, after_delegate: list[tuple[str, list[dict[str, Any]]]], reader: ReaderSpy, **kw: Any) -> None:
        super().__init__(**kw)
        self.after_delegate = list(after_delegate)
        self.reader = reader

    def delegate(self, target: str, text: str, *, until: Any = (), timeout_s: float = 60.0) -> AgentResult:
        res = super().delegate(target, text, until=until, timeout_s=timeout_s)
        if self.after_delegate:
            self.screen, self.reader.records = self.after_delegate.pop(0)
        return res


def limit_supervisor(state_dir: Path, deps: ReviewDeps, clock: FakeClock, reader: ReaderSpy) -> QASupervisor:
    return QASupervisor(state_dir / "qa_dispatch.json", config_provider=dict, deps_factory=lambda: deps, clock=clock,
                        transcript_reader=reader)


def seed_limit_wait(path: Path, repo: str, clock: FakeClock, *, until: datetime, resends: int = 0) -> None:
    store = QADispatchStore(path / "qa_dispatch.json")
    store.update(repo, TICKET, round=1, state="limit_wait", attempts=0, pane_id=PANE, terminal_id="term-1", tab_id=TAB,
                 nonce=NONCE, limit_until=format_time(until), limit_resends=resends, next_retry_at=format_time(clock.now))


def _assert_limit_wait_recorded(sup: QASupervisor, repo: Path, reader: ReaderSpy, before: str) -> None:
    """Po limicie: ta sama karta, `limit_wait` bez próby, termin = reset, brak commitu werdyktu."""
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "limit_wait" and rec["attempts"] == 0, "limit nie jest liczony jako próba"
    assert rec["pane_id"] == PANE and rec["nonce"] and rec["next_retry_at"] == format_time(RESET_AT)
    assert rec["limit_until"] == format_time(RESET_AT) and reader.calls == [SESS]
    assert "13:00" in rec["last_error"] and head(repo) == before
    snap = sup.snapshot(repo.name)[TICKET]
    assert snap["state"] == "limit_wait" and "limit_until" not in snap and "limit_resends" not in snap
    assert sup.is_active(repo.name, TICKET)


def exec_agent_with_session(cwd: Path, *, tool: str = "claude", session: str | None = EXEC_SESS, status: str = "idle") -> AgentInfo:
    return AgentInfo(pane_id=EXEC_PANE, status=status, agent=tool, tab_id=EXEC_TAB, cwd=str(cwd), completion_seq=4, session_id=session)


class FixScriptedChannel(FixFakeChannel):
    """`FixFakeChannel`, w którym każde `delegate` może zmienić transkrypt wykonawcy."""

    def __init__(self, *, after_delegate: list[list[dict[str, Any]]], reader: ReaderSpy, **kw: Any) -> None:
        super().__init__(**kw)
        self.after_delegate = list(after_delegate)
        self.reader = reader

    def delegate(self, target: str, text: str, *, until: Any = (), timeout_s: float = 60.0) -> AgentResult:
        res = super().delegate(target, text, until=until, timeout_s=timeout_s)
        if self.after_delegate:
            self.reader.records = self.after_delegate.pop(0)
        return res


def fix_limit_setup(tmp_path: Path, reader: ReaderSpy, after: list[list[dict[str, Any]]], agent: AgentInfo | None = None
                    ) -> tuple[QASupervisor, FixScriptedChannel, _Mono, FakeClock, Path]:
    repo = build_qa_failed_repo(tmp_path / "Repo")
    exec_ag = agent or exec_agent_with_session(repo)
    channel = FixScriptedChannel(agents=[exec_ag], infos=[exec_ag], delegate=[AgentResult("working")], after_delegate=after, reader=reader)
    mono = _Mono()
    deps = ReviewDeps(channel=channel, tabs=FixFakeTabs(cwd=str(repo)), clock=mono, sleep=mono.sleep)
    clock = FakeClock()
    return limit_supervisor(tmp_path, deps, clock, reader), channel, mono, clock, repo
