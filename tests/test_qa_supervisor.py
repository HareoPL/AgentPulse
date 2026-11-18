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
from src.qa_dispatch_state import QADispatchStore, format_time
from src.qa_handoff import AttemptOutcome, ReviewDeps
from src.qa_supervisor import QASupervisor, _to_outcome
from src.scanner import scan_tasks
from tests.test_qa_handoff import NONCE, PANE, ROLE, TAB, TICKET, FakeChannel, FakeMono, FakeTabs, build_repo, head, idle_info, reply, run_git, task_of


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

def test_a_poll_returns_immediately_while_review_waits(tmp_path: Path, repo_dir: Path) -> None:
    gate = Gate()
    sup = make_supervisor(tmp_path, review_fn=gate)
    started = threading.Event()
    result: list[Any] = []

    def run() -> None:
        result.append(poll(sup, repo_dir, [make_task()]))
        started.set()

    threading.Thread(target=run, daemon=True).start()
    assert started.wait(1.0), "(a) poll musi wrócić w < 1 s, choć recenzja czeka na zdarzenie"
    assert gate.started.wait(5.0) and len(result[0]) == 1 and result[0][0]["action"] == "qa_review"
    gate.release.set()
    assert sup.wait_idle(10.0)
    assert sup.store.get(repo_dir.name, TICKET) is None, "udana recenzja usuwa wpis stanu"


def test_b_allow_auto_false_starts_nothing_but_request_does(tmp_path: Path, repo_dir: Path) -> None:
    gate = Gate()
    gate.release.set()
    sup = make_supervisor(tmp_path, review_fn=gate, scan=lambda _r: [make_task()])
    assert poll(sup, repo_dir, [make_task()], auto=False) == [] and gate.calls == 0
    res = sup.request(repo_dir, TICKET)
    assert res.accepted and res.attempt == 1
    assert sup.wait_idle(10.0) and gate.calls == 1


def test_c_second_poll_and_request_during_attempt_do_not_duplicate(tmp_path: Path, repo_dir: Path) -> None:
    gate = Gate()
    sup = make_supervisor(tmp_path, review_fn=gate, scan=lambda _r: [make_task()])
    assert len(poll(sup, repo_dir, [make_task()])) == 1
    assert gate.started.wait(5.0)
    assert poll(sup, repo_dir, [make_task()]) == []
    res = sup.request(repo_dir, TICKET)
    assert not res.accepted and res.reason == "already_running"
    assert sup.is_running(repo_dir.name, TICKET) and sup.is_active(repo_dir.name, TICKET)
    gate.release.set()
    assert sup.wait_idle(10.0) and gate.calls == 1


# ---------------------------------------------------------------- (d) (e)

def test_missing_worktree_is_config_error_without_any_herdr_call(tmp_path: Path, repo_dir: Path) -> None:
    tabs = FakeTabs()
    tabs.open_result = None
    channel = FakeChannel()
    sup = make_supervisor(tmp_path, deps=make_deps(channel, tabs), clock=FakeClock())
    task = make_task(worktree=None)
    assert len(poll(sup, repo_dir, [task])) == 1 and sup.wait_idle(10.0)
    rec = sup.store.get(repo_dir.name, TICKET)
    assert rec is not None and rec["state"] == "config_error" and rec["attempts"] == 1 and rec["last_error"]
    assert channel.calls == [] and tabs.opened == []


def test_d_open_failure_with_real_worktree_is_cooldown(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    tabs = FakeTabs()
    tabs.open_result = None
    clock = FakeClock()
    sup = make_supervisor(tmp_path, deps=make_deps(FakeChannel(), tabs), clock=clock)
    assert len(poll(sup, repo, [task_of(repo)])) == 1 and sup.wait_idle(20.0)
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "cooldown" and rec["attempts"] == 1 and rec["last_error"].startswith("open_failed")
    assert rec["next_retry_at"] == format_time(clock.now + timedelta(seconds=300))
    assert poll(sup, repo, [task_of(repo)]) == [], "w cooldownie brak nowej próby"


def test_e_three_failures_exhaust_then_force_restarts(tmp_path: Path, repo_dir: Path) -> None:
    calls: list[int] = []

    def failing(**_kw: Any) -> dict[str, Any]:
        calls.append(1)
        return {"status": "error", "message": "recenzent padł"}

    clock = FakeClock()
    sup = make_supervisor(tmp_path, review_fn=failing, clock=clock, scan=lambda _r: [make_task()])
    for expected in (1, 2, 3):
        assert len(poll(sup, repo_dir, [make_task()])) == 1 and sup.wait_idle(10.0)
        assert sup.store.get(repo_dir.name, TICKET)["attempts"] == expected
        clock.advance(301)
    rec = sup.store.get(repo_dir.name, TICKET)
    assert rec["state"] == "exhausted" and rec["next_retry_at"] is None and rec["last_error"] == "recenzent padł"
    for _ in range(10):
        clock.advance(3600)
        assert poll(sup, repo_dir, [make_task()]) == []
    assert len(calls) == 3
    rejected = sup.request(repo_dir, TICKET)
    assert not rejected.accepted and rejected.reason == "exhausted"
    forced = sup.request(repo_dir, TICKET, force=True)
    assert forced.accepted and sup.wait_idle(10.0) and len(calls) == 4


def test_cooldown_blocks_auto_but_not_manual_request(tmp_path: Path, repo_dir: Path) -> None:
    calls: list[int] = []

    def failing(**_kw: Any) -> dict[str, Any]:
        calls.append(1)
        return {"status": "error", "message": "x"}

    clock = FakeClock()
    sup = make_supervisor(tmp_path, review_fn=failing, clock=clock, scan=lambda _r: [make_task()])
    poll(sup, repo_dir, [make_task()])
    assert sup.wait_idle(10.0) and len(calls) == 1
    clock.advance(10)
    assert poll(sup, repo_dir, [make_task()]) == [] and len(calls) == 1
    assert sup.request(repo_dir, TICKET).accepted and sup.wait_idle(10.0) and len(calls) == 2
    clock.advance(301)
    assert len(poll(sup, repo_dir, [make_task()])) == 1


# ---------------------------------------------------------------- (i) adopcja po restarcie

def seed_running_record(path: Path, repo: str, **extra: Any) -> None:
    store = QADispatchStore(path / "qa_dispatch.json")
    store.update(repo, TICKET, round=1, state="running", attempts=1, pane_id=PANE, terminal_id="term-1", tab_id=TAB, **extra)


def test_i_restart_adopts_working_reviewer_without_prompt(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    seed_running_record(tmp_path, repo.name, nonce=NONCE)
    channel = FakeChannel(infos=[idle_info("working", cwd=str(repo))], screen=reply(f"WERDYKT-{NONCE}: PASS"), await_=[AgentResult("done")])
    tabs = FakeTabs()
    sup = make_supervisor(tmp_path, deps=make_deps(channel, tabs))
    entries = poll(sup, repo, [task_of(repo)])
    assert len(entries) == 1 and entries[0]["launch_result"]["mode"] == "watch"
    assert sup.wait_idle(20.0)
    assert channel.prompts == [] and tabs.opened == [], "adopcja nie zleca drugi raz"
    assert next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)["status"] == "READY_FOR_REVIEW"
    assert {t for _m, t in channel.calls} == {PANE}


@pytest.mark.parametrize("info", [None, idle_info("working", terminal_id="inny-terminal")])
def test_i_missing_panel_or_other_terminal_counts_failed_attempt(tmp_path: Path, info: AgentInfo | None) -> None:
    seed_running_record(tmp_path, "Repo")
    channel, tabs = FakeChannel(infos=[info]), FakeTabs()
    sup = make_supervisor(tmp_path, deps=make_deps(channel, tabs), clock=FakeClock())
    assert poll(sup, tmp_path / "Repo", [make_task()]) == []
    rec = sup.store.get("Repo", TICKET)
    assert rec["state"] == "cooldown" and rec["attempts"] == 2 and rec["last_error"].startswith("reviewer_missing")
    assert rec["pane_id"] is None and channel.prompts == []


def test_unreachable_herdr_does_not_burn_an_attempt(tmp_path: Path) -> None:
    seed_running_record(tmp_path, "Repo")
    tabs = FakeTabs()
    tabs.snapshot = lambda: None  # type: ignore[method-assign]
    sup = make_supervisor(tmp_path, deps=make_deps(FakeChannel(infos=[None]), tabs))
    assert poll(sup, tmp_path / "Repo", [make_task()]) == []
    rec = sup.store.get("Repo", TICKET)
    assert rec["state"] == "running" and rec["attempts"] == 1


def test_idle_reviewer_with_verdict_on_screen_is_finished(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    seed_running_record(tmp_path, repo.name, nonce=NONCE)
    channel = FakeChannel(infos=[idle_info("idle", cwd=str(repo))], screen=reply(f"WERDYKT-{NONCE}: FAIL"))
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FakeTabs()))
    entries = poll(sup, repo, [task_of(repo)])
    assert entries[0]["launch_result"]["mode"] == "finish" and sup.wait_idle(20.0)
    assert "Weryfikacja: FAIL" in run_git(repo, "log", "-n", "1", "--pretty=format:%B")
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "awaiting_fix" and rec["attempts"] == 0 and rec["pane_id"] is None and rec["nonce"] is None


def test_idle_reviewer_without_verdict_is_failed_attempt_no_commit(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    seed_running_record(tmp_path, repo.name)
    before = head(repo)
    sup = make_supervisor(tmp_path, deps=make_deps(FakeChannel(infos=[idle_info("idle", cwd=str(repo))], screen=reply()), FakeTabs()))
    poll(sup, repo, [task_of(repo)])
    assert sup.wait_idle(20.0) and head(repo) == before
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "cooldown" and rec["last_error"].startswith("no_verdict")


def test_blocked_reviewer_registers_question_once_and_no_new_prompt(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.question_buffer import QuestionBuffer, reset_global_question_buffer

    reset_global_question_buffer()
    buffer = QuestionBuffer()
    monkeypatch.setattr("src.question_buffer.get_question_buffer", lambda *a, **k: buffer)
    seed_running_record(tmp_path, "Repo")
    channel = FakeChannel(infos=[idle_info("blocked")], screen="Czy kontynuować? (y/n)")
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FakeTabs()))
    for _ in range(3):
        assert poll(sup, tmp_path / "Repo", [make_task()]) == []
    assert len(buffer._items) == 1 and channel.prompts == []
    rec = sup.store.get("Repo", TICKET)
    assert rec["state"] == "blocked" and rec["reviewer_status"] == "blocked"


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


def test_agp108_adoption_compares_agent_session_only_when_both_known(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    seed_running_record(tmp_path, repo.name, agent_session="sess-1")
    sup_diff = make_supervisor(tmp_path, deps=make_deps(FakeChannel(infos=[idle_info("working", cwd=str(repo), session_id="sess-2")]), FakeTabs()), clock=FakeClock())
    assert poll(sup_diff, repo, [task_of(repo)]) == []
    rec = sup_diff.store.get(repo.name, TICKET)
    assert rec["state"] == "cooldown" and rec["last_error"].startswith("reviewer_missing") and rec["agent_session"] is None

    null_dir = tmp_path / "null_case"
    null_dir.mkdir()
    seed_running_record(null_dir, repo.name, agent_session="sess-1", nonce=NONCE)
    sup_null = make_supervisor(null_dir, deps=make_deps(FakeChannel(infos=[idle_info("working", cwd=str(repo), session_id=None)], screen=reply(f"WERDYKT-{NONCE}: PASS"), await_=[AgentResult("done")]), FakeTabs()))
    entries = poll(sup_null, repo, [task_of(repo)])
    assert len(entries) == 1 and entries[0]["launch_result"]["mode"] == "watch"
    assert "agent_session" not in sup_null.snapshot(repo.name)[TICKET]
    assert sup_null.wait_idle(20.0)


def test_agp109_adoption_uses_record_nonce_and_rejects_foreign_nonce(tmp_path: Path) -> None:
    repo_fin = build_repo(tmp_path / "RepoFin")
    before_fin = head(repo_fin)
    fin_dir = tmp_path / "fin"
    fin_dir.mkdir()
    seed_running_record(fin_dir, repo_fin.name, nonce=NONCE)
    sup_fin = make_supervisor(
        fin_dir, deps=make_deps(FakeChannel(infos=[idle_info("idle", cwd=str(repo_fin))], screen=reply("WERDYKT: PASS", "WERDYKT-deadbeef: PASS")), FakeTabs()),
    )
    assert poll(sup_fin, repo_fin, [task_of(repo_fin)])[0]["launch_result"]["mode"] == "finish"
    assert sup_fin.wait_idle(20.0) and head(repo_fin) == before_fin
    rec_fin = sup_fin.store.get(repo_fin.name, TICKET)
    assert rec_fin["state"] == "cooldown" and rec_fin["last_error"].startswith("no_verdict")
    assert NONCE not in rec_fin["last_error"] and "deadbeef" not in rec_fin["last_error"] and rec_fin["nonce"] is None

    repo_watch = build_repo(tmp_path / "RepoWatch")
    before_watch = head(repo_watch)
    watch_dir = tmp_path / "watch"
    watch_dir.mkdir()
    seed_running_record(watch_dir, repo_watch.name, nonce=NONCE)
    sup_watch = make_supervisor(
        watch_dir,
        deps=make_deps(
            FakeChannel(infos=[idle_info("working", cwd=str(repo_watch))], screen=reply("WERDYKT: PASS", "WERDYKT-deadbeef: PASS"), await_=[AgentResult("done")]),
            FakeTabs(),
        ),
    )
    assert poll(sup_watch, repo_watch, [task_of(repo_watch)])[0]["launch_result"]["mode"] == "watch"
    assert sup_watch.wait_idle(20.0) and head(repo_watch) == before_watch
    rec_watch = sup_watch.store.get(repo_watch.name, TICKET)
    assert rec_watch["state"] == "cooldown" and rec_watch["last_error"].startswith("no_verdict")
    assert NONCE not in rec_watch["last_error"] and rec_watch["nonce"] is None


def test_agp109_adoption_without_nonce_accepts_legacy_verdict_with_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo = build_repo(tmp_path / "Repo")
    seed_running_record(tmp_path, repo.name)
    channel = FakeChannel(infos=[idle_info("idle", cwd=str(repo))], screen=reply("WERDYKT: PASS", nonce=None))
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FakeTabs()))
    with caplog.at_level("WARNING"):
        assert poll(sup, repo, [task_of(repo)])[0]["launch_result"]["mode"] == "finish"
        assert sup.wait_idle(20.0)
    assert next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)["status"] == "READY_FOR_REVIEW"
    assert any("nonce" in rec.message.lower() for rec in caplog.records)


def test_agp109_snapshot_excludes_nonce_and_qa_failed_clears_it(tmp_path: Path, repo_dir: Path) -> None:
    sup = make_supervisor(tmp_path, review_fn=Gate())
    sup.store.update(repo_dir.name, TICKET, round=1, state="running", attempts=1, pane_id=PANE, nonce=NONCE)
    snap = sup.snapshot(repo_dir.name)[TICKET]
    assert set(snap) == {
        "state", "round", "attempts", "max_attempts", "reviewer_status", "last_error", "next_retry_at", "started_at", "updated_at",
    }
    assert NONCE not in repr(snap)
    poll(sup, repo_dir, [make_task("QA_FAILED", 1)])
    rec = sup.store.get(repo_dir.name, TICKET)
    assert rec["state"] == "awaiting_fix" and rec["nonce"] is None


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


def test_agp100_delivered_once_across_two_polls_and_snapshot_unchanged(tmp_path: Path) -> None:
    repo = build_qa_failed_repo(tmp_path / "Repo")
    exec_ag = make_exec_agent(repo)
    channel = FixFakeChannel(agents=[exec_ag], infos=[exec_ag], delegate=[AgentResult("working")])
    tabs = FixFakeTabs(cwd=str(repo))
    sup = make_supervisor(tmp_path, deps=make_deps(channel, tabs))
    task = make_task("QA_FAILED", 1, worktree=str(repo))

    assert poll(sup, repo, [task]) == [] and sup.wait_idle(10.0)
    assert poll(sup, repo, [task]) == [] and sup.wait_idle(10.0)
    assert len(channel.prompts) == 1
    assert channel.until_calls == [("working", "done", "blocked")]
    rec = sup.store.get(repo.name, TICKET)
    assert rec is not None and rec["state"] == "awaiting_fix" and rec["fix_state"] == "delivered"
    assert rec["last_error"] is None and rec["fix_commit"]
    assert (repo / f".agentpulse/prompts/{TICKET}-fix-r1.md").is_file()
    snap = sup.snapshot(repo.name)[TICKET]
    assert set(snap) == {
        "state", "round", "attempts", "max_attempts", "reviewer_status", "last_error", "next_retry_at", "started_at", "updated_at",
    }


def test_agp100_busy_retries_next_poll_without_counting_attempt_and_no_executor_logs_once(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = build_qa_failed_repo(tmp_path / "Repo")
    exec_ag = make_exec_agent(repo)
    channel = FixFakeChannel(
        agents=[exec_ag],
        infos=[exec_ag],
        delegate=[AgentResult("busy", error="Agent is working"), AgentResult("working")],
    )
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FixFakeTabs(cwd=str(repo))))
    task = make_task("QA_FAILED", 1, worktree=str(repo))

    poll(sup, repo, [task])
    assert sup.wait_idle(10.0)
    rec1 = sup.store.get(repo.name, TICKET)
    assert rec1 is not None and rec1["fix_state"] is None and rec1["fix_attempts"] == 0 and rec1["fix_last"] == "busy"

    poll(sup, repo, [task])
    assert sup.wait_idle(10.0)
    rec2 = sup.store.get(repo.name, TICKET)
    assert rec2 is not None and rec2["fix_state"] == "delivered" and rec2["fix_attempts"] == 0

    no_exec_dir = tmp_path / "no_exec"
    no_exec_dir.mkdir()
    sup_ne = make_supervisor(no_exec_dir, deps=make_deps(FixFakeChannel(agents=[]), FixFakeTabs(cwd=str(repo))))
    caplog.clear()
    with caplog.at_level("WARNING"):
        for _ in range(3):
            poll(sup_ne, repo, [task])
            assert sup_ne.wait_idle(10.0)
    ne_logs = [r for r in caplog.records if "no_executor" in r.message]
    assert len(ne_logs) == 1


def test_agp100_unconfirmed_counts_attempts_respects_cooldown_and_gives_up(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    repo = build_qa_failed_repo(tmp_path / "Repo")
    exec_ag = make_exec_agent(repo)
    channel = FixFakeChannel(agents=[exec_ag], infos=[exec_ag], delegate=[AgentResult("timeout")])
    clock = FakeClock()
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FixFakeTabs(cwd=str(repo))), clock=clock)
    task = make_task("QA_FAILED", 1, worktree=str(repo))

    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 1
    rec1 = sup.store.get(repo.name, TICKET)
    assert rec1 is not None and rec1["fix_attempts"] == 1 and rec1["fix_state"] is None

    clock.advance(60)
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 1, "przed upływem cooldownu brak wysyłki"

    for expected_prompts in (2, 3):
        clock.advance(301)
        with caplog.at_level("ERROR"):
            poll(sup, repo, [task])
            assert sup.wait_idle(10.0)
        assert len(channel.prompts) == expected_prompts

    rec_end = sup.store.get(repo.name, TICKET)
    assert rec_end is not None and rec_end["fix_state"] == "gave_up" and rec_end["fix_attempts"] == 3
    assert any("zlecenie poprawki nie dotarło — wymagany Właściciel" in r.message for r in caplog.records)
    clock.advance(1000)
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 3


def test_agp100_restart_with_sending_changed_seq_marks_delivered_and_same_seq_resends(tmp_path: Path) -> None:
    repo = build_qa_failed_repo(tmp_path / "Repo")
    task = make_task("QA_FAILED", 1, worktree=str(repo))

    dir_changed = tmp_path / "changed"
    dir_changed.mkdir()
    QADispatchStore(dir_changed / "qa_dispatch.json").update(
        repo.name, TICKET, round=1, state="awaiting_fix", fix_state="sending", fix_pane_id=EXEC_PANE, fix_seq=4,
    )
    ch_changed = FixFakeChannel(agents=[make_exec_agent(repo, seq=5)], infos=[make_exec_agent(repo, seq=5)])
    sup_changed = make_supervisor(dir_changed, deps=make_deps(ch_changed, FixFakeTabs(cwd=str(repo))))
    poll(sup_changed, repo, [task])
    assert sup_changed.wait_idle(10.0)
    assert ch_changed.prompts == []
    assert sup_changed.store.get(repo.name, TICKET)["fix_state"] == "delivered"

    dir_same = tmp_path / "same"
    dir_same.mkdir()
    QADispatchStore(dir_same / "qa_dispatch.json").update(
        repo.name, TICKET, round=1, state="awaiting_fix", fix_state="sending", fix_pane_id=EXEC_PANE, fix_seq=4,
    )
    ch_same = FixFakeChannel(
        agents=[make_exec_agent(repo, seq=4)],
        infos=[make_exec_agent(repo, seq=4)],
        delegate=[AgentResult("working")],
    )
    sup_same = make_supervisor(dir_same, deps=make_deps(ch_same, FixFakeTabs(cwd=str(repo))))
    poll(sup_same, repo, [task])
    assert sup_same.wait_idle(10.0)
    rec_same = sup_same.store.get(repo.name, TICKET)
    assert len(ch_same.prompts) == 1 and rec_same["fix_state"] == "delivered" and rec_same["fix_attempts"] == 1


def test_agp100_skips_on_round2_allow_auto_false_review_fn_no_report_and_apply_fail(tmp_path: Path) -> None:
    repo = build_qa_failed_repo(tmp_path / "Repo")
    exec_ag = make_exec_agent(repo)
    channel = FixFakeChannel(agents=[exec_ag], infos=[exec_ag])
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FixFakeTabs(cwd=str(repo))))

    poll(sup, repo, [make_task("QA_FAILED", 1, worktree=str(repo))], auto=False)
    assert sup.wait_idle(10.0) and channel.calls == []

    poll(sup, repo, [make_task("QA_FAILED", 2, worktree=str(repo))], auto=True)
    assert sup.wait_idle(10.0) and channel.calls == []
    assert sup.store.get(repo.name, TICKET)["state"] == "escalated"

    sup_fn = make_supervisor(tmp_path / "fn", review_fn=Gate(), deps=make_deps(channel, FixFakeTabs(cwd=str(repo))))
    (tmp_path / "fn").mkdir(exist_ok=True)
    poll(sup_fn, repo, [make_task("QA_FAILED", 1, worktree=str(repo))], auto=True)
    assert sup_fn.wait_idle(10.0) and channel.calls == []

    sup._apply(repo.name, make_task("IN_VERIFICATION", 1, worktree=str(repo)), AttemptOutcome("fail", verdict="FAIL"))
    assert channel.calls == []


def test_agp100_no_report_avoids_herdr_and_new_round_in_verification_clears_fix_fields(tmp_path: Path) -> None:
    repo_legacy = build_qa_failed_repo(tmp_path / "RepoLegacy", with_report=False)
    channel = FixFakeChannel(agents=[make_exec_agent(repo_legacy)], infos=[make_exec_agent(repo_legacy)])
    sup = make_supervisor(tmp_path, deps=make_deps(channel, FixFakeTabs(cwd=str(repo_legacy))))
    task = make_task("QA_FAILED", 1, worktree=str(repo_legacy))

    poll(sup, repo_legacy, [task])
    assert sup.wait_idle(10.0)
    rec = sup.store.get(repo_legacy.name, TICKET)
    assert rec is not None and rec["fix_state"] == "no_report" and channel.calls == []
    poll(sup, repo_legacy, [task])
    assert sup.wait_idle(10.0) and channel.calls == []

    poll(sup, repo_legacy, [make_task("IN_VERIFICATION", 2, worktree=str(repo_legacy))], auto=False)
    rec_r2 = sup.store.get(repo_legacy.name, TICKET)
    assert rec_r2 is None or rec_r2.get("fix_state") is None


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


def test_agp137_limit_waits_in_same_card_then_grace_then_one_resume_commits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.qa_handoff.new_verdict_nonce", lambda: NONCE)
    repo = build_repo(tmp_path / "Repo")
    before = head(repo)
    clock = FakeClock()
    reader = ReaderSpy(None)
    verdict = reply(LIMIT_LINE, CONTINUE_LINE, f"WERDYKT-{NONCE}: PASS")
    channel = ScriptedChannel(
        infos=[idle_info("idle", cwd=str(repo), session_id=SESS)], screen="",
        after_delegate=[(reply(LIMIT_LINE), [limit_rec()]), (verdict, [limit_rec(), continuation_rec()])], reader=reader,
    )
    tabs = FakeTabs()
    sup = limit_supervisor(tmp_path, make_deps(channel, tabs), clock, reader)

    assert len(poll(sup, repo, [task_of(repo)])) == 1 and sup.wait_idle(20.0)
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "limit_wait" and rec["attempts"] == 0, "limit nie jest liczony jako próba"
    assert rec["pane_id"] == PANE and rec["nonce"] and rec["next_retry_at"] == format_time(RESET_AT)
    assert rec["limit_until"] == format_time(RESET_AT) and reader.calls == [SESS]
    assert "13:00" in rec["last_error"] and head(repo) == before
    snap = sup.snapshot(repo.name)[TICKET]
    assert snap["state"] == "limit_wait" and "limit_until" not in snap and "limit_resends" not in snap
    assert sup.is_active(repo.name, TICKET)

    clock.advance(1800)
    assert poll(sup, repo, [task_of(repo)]) == [] and len(channel.prompts) == 1, "przed resetem nadzór nic nie zleca"

    clock.now = RESET_AT + timedelta(seconds=60)
    assert poll(sup, repo, [task_of(repo)])[0]["launch_result"]["mode"] == "finish" and sup.wait_idle(20.0)
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "limit_wait" and rec["next_retry_at"] == format_time(clock.now + timedelta(seconds=30))
    assert len(channel.prompts) == 1, "idle w oknie łaski — bez wznowienia"

    clock.now = RESET_AT + timedelta(seconds=200)
    poll(sup, repo, [task_of(repo)])
    assert sup.wait_idle(20.0)
    assert len(channel.prompts) == 2 and channel.prompts[1].startswith("Limit konta się odnowił")
    assert len(tabs.opened) == 1, "wznowienie w tej samej karcie, bez nowej karty"
    assert next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)["status"] == "READY_FOR_REVIEW"
    assert sup.store.get(repo.name, TICKET) is None


def test_agp137_after_reset_working_reviewer_is_watched_and_commits(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    clock = FakeClock()
    clock.now = RESET_AT + timedelta(seconds=70)
    seed_limit_wait(tmp_path, repo.name, clock, until=RESET_AT)
    channel = FakeChannel(infos=[idle_info("working", cwd=str(repo), session_id=SESS)],
                          screen=reply(LIMIT_LINE, CONTINUE_LINE, f"WERDYKT-{NONCE}: PASS"), await_=[AgentResult("done")])
    tabs = FakeTabs()
    sup = limit_supervisor(tmp_path, make_deps(channel, tabs), clock, ReaderSpy([limit_rec(), continuation_rec()]))
    assert poll(sup, repo, [task_of(repo)])[0]["launch_result"]["mode"] == "watch" and sup.wait_idle(20.0)
    assert channel.prompts == [] and tabs.opened == []
    assert next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)["status"] == "READY_FOR_REVIEW"


def test_agp137_no_verdict_after_resume_is_cooldown_with_attempt_and_cleared_limit(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    clock = FakeClock()
    clock.now = RESET_AT + timedelta(seconds=400)
    seed_limit_wait(tmp_path, repo.name, clock, until=RESET_AT)
    reader = ReaderSpy([limit_rec(), continuation_rec()])
    channel = FakeChannel(infos=[idle_info("idle", cwd=str(repo), session_id=SESS)], screen=reply("Przerwana analiza"))
    sup = limit_supervisor(tmp_path, make_deps(channel, FakeTabs()), clock, reader)
    poll(sup, repo, [task_of(repo)])
    assert sup.wait_idle(20.0)
    assert len(channel.prompts) == 1, "najwyżej jedno wznowienie na jedno oczekiwanie"
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "cooldown" and rec["attempts"] == 1 and rec["last_error"].startswith("no_verdict")
    assert rec["limit_until"] is None and rec["limit_resends"] == 0


def test_agp137_new_limit_after_resume_waits_again(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    clock = FakeClock()
    clock.now = RESET_AT + timedelta(seconds=400)
    seed_limit_wait(tmp_path, repo.name, clock, until=RESET_AT)
    reader = ReaderSpy([limit_rec(), continuation_rec()])
    later = RESET_AT + timedelta(hours=5)
    channel = ScriptedChannel(infos=[idle_info("idle", cwd=str(repo), session_id=SESS)], screen=reply("Przerwana analiza"),
                              after_delegate=[(reply(LIMIT_LINE), [limit_rec(later)])], reader=reader)
    sup = limit_supervisor(tmp_path, make_deps(channel, FakeTabs()), clock, reader)
    poll(sup, repo, [task_of(repo)])
    assert sup.wait_idle(20.0) and len(channel.prompts) == 1
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "limit_wait" and rec["attempts"] == 0 and rec["next_retry_at"] == format_time(later)
    assert rec["limit_until"] == format_time(later) and rec["limit_resends"] == 0 and rec["pane_id"] == PANE


def test_agp137_screen_fallback_when_no_transcript(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    clock = FakeClock()
    store = QADispatchStore(tmp_path / "qa_dispatch.json")
    store.update(repo.name, TICKET, round=1, state="running", attempts=1, pane_id=PANE, terminal_id="term-1", tab_id=TAB, nonce=NONCE)
    channel = FakeChannel(infos=[idle_info("idle", cwd=str(repo), session_id=SESS)], screen=reply(LIMIT_LINE))
    sup = limit_supervisor(tmp_path, make_deps(channel, FakeTabs()), clock, ReaderSpy(None))
    poll(sup, repo, [task_of(repo)])
    assert sup.wait_idle(20.0)
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "limit_wait" and rec["attempts"] == 1 and rec["next_retry_at"] == format_time(RESET_AT)


def test_agp137_is_active_in_limit_wait(tmp_path: Path, repo_dir: Path) -> None:
    sup = make_supervisor(tmp_path, review_fn=Gate())
    sup.store.update(repo_dir.name, TICKET, round=1, state="limit_wait", limit_until="2026-11-13T13:00:00Z", limit_resends=0)
    assert sup.is_active(repo_dir.name, TICKET) is True
    assert set(sup.snapshot(repo_dir.name)[TICKET]) == {
        "state", "round", "attempts", "max_attempts", "reviewer_status", "last_error", "next_retry_at", "started_at", "updated_at",
    }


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


def test_agp137_fix_order_limit_waits_then_continuation_is_delivered_without_resend(tmp_path: Path) -> None:
    reader = ReaderSpy(None)
    sup, channel, mono, clock, repo = fix_limit_setup(tmp_path, reader, [[{"type": "user"}, limit_rec()]])
    task = make_task("QA_FAILED", 1, worktree=str(repo))
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 1
    rec = sup.store.get(repo.name, TICKET)
    assert rec["fix_state"] == "limit_wait" and rec["fix_attempts"] == 0 and rec["fix_seq"] == 4
    assert rec["fix_retry_at"] == format_time(RESET_AT + timedelta(seconds=180))
    assert mono.now == 15.0 and reader.calls == [EXEC_SESS]

    clock.now = RESET_AT + timedelta(seconds=60)
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 1 and sup.store.get(repo.name, TICKET)["fix_state"] == "limit_wait"

    reader.records = [limit_rec(), continuation_rec()]
    clock.now = RESET_AT + timedelta(seconds=181)
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0)
    assert len(channel.prompts) == 1 and sup.store.get(repo.name, TICKET)["fix_state"] == "delivered"


def test_agp137_fix_order_limit_without_continuation_resends_once(tmp_path: Path) -> None:
    reader = ReaderSpy(None)
    sup, channel, _mono, clock, repo = fix_limit_setup(
        tmp_path, reader, [[limit_rec()], [limit_rec(), {"type": "user"}, {"type": "assistant", "message": {}}]],
    )
    task = make_task("QA_FAILED", 1, worktree=str(repo))
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and sup.store.get(repo.name, TICKET)["fix_state"] == "limit_wait"
    clock.now = RESET_AT + timedelta(seconds=181)
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0)
    assert len(channel.prompts) == 2 and channel.prompts[0] == channel.prompts[1], "jedno ponowne dostarczenie tego samego zlecenia"
    rec = sup.store.get(repo.name, TICKET)
    assert rec["fix_state"] == "delivered" and rec["fix_attempts"] == 0
    poll(sup, repo, [task])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 2


@pytest.mark.parametrize(("tool", "session"), [("agy", EXEC_SESS), ("claude", None)])
def test_agp137_fix_order_agy_or_no_session_skips_limit_check(tmp_path: Path, tool: str, session: str | None) -> None:
    reader = ReaderSpy([limit_rec()])
    repo_root = tmp_path / "Repo"
    agent = exec_agent_with_session(repo_root, tool=tool, session=session)
    sup, channel, mono, _clock, repo = fix_limit_setup(tmp_path, reader, [], agent=agent)
    poll(sup, repo, [make_task("QA_FAILED", 1, worktree=str(repo))])
    assert sup.wait_idle(10.0) and len(channel.prompts) == 1
    assert sup.store.get(repo.name, TICKET)["fix_state"] == "delivered"
    assert reader.calls == [] and mono.now == 0.0, "bez odczytu transkryptu i bez czekania"
