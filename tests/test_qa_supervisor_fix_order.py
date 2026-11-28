"""Dostarczanie poprawek wykonawcy po `QA_FAILED` (AGP-100; AGP-098: podział `tests/test_qa_supervisor.py`).

Atrapy, fixture'y i pomocniki zostają w `tests/test_qa_supervisor.py`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.herdr_agents import AgentResult
from src.qa_dispatch_state import QADispatchStore
from src.qa_handoff import AttemptOutcome
from tests.test_qa_handoff import TICKET
from tests.test_qa_supervisor import (
    build_qa_failed_repo,
    EXEC_PANE,
    FakeClock,
    FixFakeChannel,
    FixFakeTabs,
    Gate,
    make_deps,
    make_exec_agent,
    make_supervisor,
    make_task,
    poll,
)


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
