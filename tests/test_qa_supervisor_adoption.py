"""Adopcja działającego recenzenta, ekran z werdyktem i nonce (AGP-108, AGP-109; AGP-098: podział `tests/test_qa_supervisor.py`).

Atrapy, fixture'y i pomocniki zostają w `tests/test_qa_supervisor.py`.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.herdr_agents import AgentInfo, AgentResult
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
    run_git,
    task_of,
    TICKET,
)
from tests.test_qa_supervisor import (
    FakeClock,
    Gate,
    make_deps,
    make_supervisor,
    make_task,
    poll,
    seed_running_record,
)
from tests.test_qa_supervisor import repo_dir  # noqa: F401,F811  fixture z pliku oryginalnego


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
