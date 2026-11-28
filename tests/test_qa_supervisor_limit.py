"""Limit konta narzędzia: oczekiwanie w tej samej karcie i wznowienie (AGP-137; AGP-098: podział `tests/test_qa_supervisor.py`).

Atrapy, fixture'y i pomocniki zostają w `tests/test_qa_supervisor.py`.
"""
from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from src.herdr_agents import AgentResult
from src.qa_dispatch_state import format_time, QADispatchStore
from src.scanner import scan_tasks
from tests.test_qa_handoff import (
    build_repo,
    FakeChannel,
    FakeTabs,
    head,
    idle_info,
    NONCE,
    PANE,
    reply,
    TAB,
    task_of,
    TICKET,
)
from tests.test_qa_supervisor import (
    _assert_limit_wait_recorded,
    continuation_rec,
    CONTINUE_LINE,
    exec_agent_with_session,
    EXEC_SESS,
    FakeClock,
    fix_limit_setup,
    Gate,
    LIMIT_LINE,
    limit_rec,
    limit_supervisor,
    make_deps,
    make_supervisor,
    make_task,
    poll,
    ReaderSpy,
    RESET_AT,
    ScriptedChannel,
    seed_limit_wait,
    SESS,
)
from tests.test_qa_supervisor import repo_dir  # noqa: F401,F811  fixture z pliku oryginalnego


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
    _assert_limit_wait_recorded(sup, repo, reader, before)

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
