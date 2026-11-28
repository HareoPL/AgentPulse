"""Próby, cooldown i wyczerpanie prób nadzoru QA (AGP-098: podział `tests/test_qa_supervisor.py`).

Atrapy, fixture'y i pomocniki zostają w `tests/test_qa_supervisor.py`.
"""
from __future__ import annotations

import threading
from datetime import timedelta
from pathlib import Path
from typing import Any

from src.qa_dispatch_state import format_time
from tests.test_qa_handoff import build_repo, FakeChannel, FakeTabs, task_of, TICKET
from tests.test_qa_supervisor import FakeClock, Gate, make_deps, make_supervisor, make_task, poll
from tests.test_qa_supervisor import repo_dir  # noqa: F401,F811  fixture z pliku oryginalnego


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
