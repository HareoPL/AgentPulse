"""Testy gotowości startowej agenta wykonawczego, API, demona i liczników pulsu (AGP-139, D-28)."""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

import src.herdr_client as herdr_client_mod
import src.herdr_ops as herdr_ops_mod
import src.launcher as launcher_mod
from src.agent_limits import LaunchSlots
from src.daemon import TaskDaemon, save_daemon_control
from src.fence_parser import _fallback_status, parse_task_file
from src.git_ops import find_task_branch
from src.launcher import TaskBlockedError, launch_agent_cli
from src.scan_cache import invalidate
from tests.test_herdr_tab_lifecycle import CLAUDE_FG, ProcessHerdr
from tests.test_server import test_server  # noqa: F401


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _init_repo(parent: Path, name: str = "Repo") -> Path:
    repo = parent / name
    (repo / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "commit", "--allow-empty", "-m", "chore: init")
    return repo


def _write_fence(
    repo: Path,
    ticket: str,
    role_line: str = "> **Rola:** python-backend-developer",
    allowed_path: str = "src/",
) -> Path:
    task_file = repo / "docs" / "tasks" / f"{ticket}.md"
    task_file.write_text(
        f"# {ticket} — Zadanie testowe\n\n{role_line}\n> **Wymaga:** brak\n\n"
        f"## Cel\nCel\n\n## Dozwolone ścieżki\n- `{allowed_path}`\n",
        encoding="utf-8",
    )
    return task_file


def _worktree(repo: Path, ticket: str) -> Path:
    return repo.parent / ".worktrees" / f"{repo.name}-{ticket}"


def test_launch_cli_draft_commit_and_modified_fence(tmp_path: Path) -> None:
    """Płot bez commita ⇒ odmowa `fence_not_committed` bez gałęzi/worktree; po commicie ⇒ start; edycja ⇒ odmowa."""
    repo = _init_repo(tmp_path)
    fence = _write_fence(repo, "AGP-501")

    with pytest.raises(TaskBlockedError) as exc_uncommitted:
        launch_agent_cli(repo, "AGP-501", dry_run=True)
    assert exc_uncommitted.value.reason == "fence_not_committed"
    assert find_task_branch(repo, "AGP-501") is None
    assert not _worktree(repo, "AGP-501").exists()

    _git(repo, "add", "docs/tasks/AGP-501.md")
    _git(repo, "commit", "-m", "docs(tasks): AGP-501\n\nRefs: AGP-001")
    invalidate(repo)

    res = launch_agent_cli(repo, "AGP-501", dry_run=True)
    assert res["status"] == "ok"

    fence.write_text(fence.read_text(encoding="utf-8") + "\n# dopisek lokalny\n", encoding="utf-8")
    invalidate(repo)
    with pytest.raises(TaskBlockedError) as exc_modified:
        launch_agent_cli(repo, "AGP-501", dry_run=True)
    assert exc_modified.value.reason == "fence_not_committed"


def test_launch_cli_pipeline_states_allowed_and_refused(tmp_path: Path) -> None:
    """`READY_FOR_REVIEW` i `IN_VERIFICATION` ⇒ `task_not_launchable`; `IN_PROGRESS` i `QA_FAILED` ⇒ start."""
    repo = _init_repo(tmp_path)
    _write_fence(repo, "AGP-502", "> **Rola:** python-backend-developer", allowed_path="src/a\\.py")
    _write_fence(
        repo,
        "AGP-503",
        "> **Rola:** python-backend-developer ➔ contract-fence-reviewer",
        allowed_path="src/b\\.py",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): AGP-502, AGP-503\n\nRefs: AGP-001")

    # AGP-502 (bez recenzenta) z commitem implementacyjnym => READY_FOR_REVIEW
    (repo / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    _git(repo, "add", "src/a.py")
    _git(repo, "commit", "-m", "feat: impl AGP-502\n\nRefs: AGP-502")
    invalidate(repo)

    with pytest.raises(TaskBlockedError) as exc_rfr:
        launch_agent_cli(repo, "AGP-502", dry_run=True)
    assert exc_rfr.value.reason == "task_not_launchable"

    # AGP-503 (z recenzentem) z commitem bez Etap: => IN_PROGRESS (dozwolony ponowny start)
    (repo / "src" / "b.py").write_text("B = 1\n", encoding="utf-8")
    _git(repo, "add", "src/b.py")
    _git(repo, "commit", "-m", "feat: impl AGP-503\n\nRefs: AGP-503")
    invalidate(repo)
    assert launch_agent_cli(repo, "AGP-503", dry_run=True)["status"] == "ok"

    # AGP-503 z Etap: implementacja-gotowa => IN_VERIFICATION (odmowa)
    (repo / "src" / "b.py").write_text("B = 2\n", encoding="utf-8")
    _git(repo, "add", "src/b.py")
    _git(repo, "commit", "-m", "feat: ready AGP-503\n\nEtap: implementacja-gotowa\nRefs: AGP-503")
    invalidate(repo)
    with pytest.raises(TaskBlockedError) as exc_ver:
        launch_agent_cli(repo, "AGP-503", dry_run=True)
    assert exc_ver.value.reason == "task_not_launchable"

    # AGP-503 po werdykcie FAIL => QA_FAILED (dozwolony ponowny start wykonawcy)
    _git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        "test: fail\n\nWeryfikacja: FAIL\nRecenzent: contract-fence-reviewer\nRefs: AGP-503",
    )
    invalidate(repo)
    assert launch_agent_cli(repo, "AGP-503", dry_run=True)["status"] == "ok"


def test_fallback_status_in_repo_without_git_returns_fenced(tmp_path: Path) -> None:
    """`_fallback_status` i `parse_task_file` w katalogu bez `.git` dają `FENCED` i `fence_committed: True`."""
    repo = tmp_path / "NoGitRepo"
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    (repo / "docs" / "plans" / "backlog.md").write_text("# Backlog\n", encoding="utf-8")
    fence = _write_fence(repo, "AGP-504")

    status, rounds = _fallback_status(repo, "AGP-504", False, None)
    assert status == "FENCED" and rounds == 0
    parsed = parse_task_file(fence, repo_path=repo)
    assert parsed["status"] == "FENCED" and parsed["fence_committed"] is True


def test_http_launch_agent_draft_returns_409_and_pulse_summary_counts_draft_in_open_tasks(
    test_server: dict[str, Any],  # noqa: F811
) -> None:
    """POST launch-agent dla `DRAFT` ⇒ 409 `fence_not_committed`; `/api/pulse` liczy `DRAFT` w `open_tasks`, nie w `active_fences`."""
    from src.db import open_db, save_repository_scan
    from src.scanner import scan_tasks

    repo = test_server["repo_path"]
    draft_fence = _write_fence(repo, "AGP-505")
    try:
        invalidate(repo)
        conn = open_db(repo / "test_server.db")
        save_repository_scan(
            conn,
            {
                "name": "AgentPulse",
                "path": repo.as_posix(),
                "branch": "main",
                "clean": False,
                "last_sync": "2026-11-18T18:00:00Z",
                "trailers_summary": {"oracle_count": 1, "mutation_count": 1, "bench_count": 0, "missing_trailers": 0},
                "tasks": scan_tasks(repo),
                "contracts": [],
            },
        )
        conn.close()

        with urllib.request.urlopen(f"{test_server['url']}/api/pulse") as resp:
            pulse = json.loads(resp.read().decode("utf-8"))
        assert pulse["summary"]["active_fences"] == 1 and pulse["summary"]["open_tasks"] == 2

        req = urllib.request.Request(
            f"{test_server['url']}/api/tasks/AgentPulse/AGP-505/launch-agent",
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req)
        assert exc_info.value.code == 409
        body = json.loads(exc_info.value.read().decode("utf-8"))
        assert body["status"] == "error" and body["reason"] == "fence_not_committed" and body["is_blocked"] is True
    finally:
        if draft_fence.exists():
            draft_fence.unlink()
        invalidate(repo)


def test_daemon_parallel_worktree_skips_uncommitted_fence_until_committed(tmp_path: Path) -> None:
    """Demon w trybie `auto` + `worktree` (`max_concurrent_agents: 3`) pomija płot bez commita i startuje go po commicie."""
    repo = _init_repo(tmp_path, name="DaemonRepo")
    _write_fence(repo, "AGP-506")

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                repo.name: {
                    "enabled": True,
                    "execution_mode": "worktree",
                    "max_concurrent_agents": 3,
                }
            },
        },
        control_file,
    )

    dispatched: list[dict[str, Any]] = []
    daemon = TaskDaemon(
        target_repos=[repo],
        control_file=control_file,
        launcher_func=lambda **kw: dispatched.append(kw) or {"status": "ok", "ticket": kw.get("ticket")},
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    invalidate(repo)
    daemon.tick()
    assert dispatched == []
    with pytest.raises(TaskBlockedError) as exc_uncommitted:
        launch_agent_cli(repo, "AGP-506", use_worktree=True, dry_run=True)
    assert exc_uncommitted.value.reason == "fence_not_committed"

    _git(repo, "add", "docs/tasks/AGP-506.md")
    _git(repo, "commit", "-m", "docs(tasks): AGP-506\n\nRefs: AGP-001")
    invalidate(repo)

    daemon.tick()
    assert len(dispatched) == 1 and dispatched[0]["ticket"] == "AGP-506"


def test_refusal_happens_before_herdr_tab_focus_without_dry_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bez `dry_run` na atrapie `ProcessHerdr` z działającą kartą: `READY_FOR_REVIEW` i `DRAFT` odrzucane przed `tab.focus`."""
    repo = _init_repo(tmp_path, name="FocusRepo")
    _write_fence(repo, "AGP-507")  # zostanie READY_FOR_REVIEW
    _git(repo, "add", "docs/tasks/AGP-507.md")
    _git(repo, "commit", "-m", "docs(tasks): AGP-507\n\nRefs: AGP-001")
    (repo / "src" / "x.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", "src/x.py")
    _git(repo, "commit", "-m", "feat: impl AGP-507\n\nRefs: AGP-507")

    _write_fence(repo, "AGP-508")  # pozostaje DRAFT (bez commita)
    invalidate(repo)

    server = ProcessHerdr()
    monkeypatch.setattr(launcher_mod, "LAUNCH_SLOTS", LaunchSlots())
    monkeypatch.setattr(launcher_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(launcher_mod, "is_tmux_available", lambda: False)
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: server)

    space_id = server.add_space(repo.name)
    for ticket in ("AGP-507", "AGP-508"):
        _tab_id, pane_id = server.add_tab(space_id, ticket, str(_worktree(repo, ticket)))
        server.foreground[pane_id] = CLAUDE_FG

    with pytest.raises(TaskBlockedError) as exc_rfr:
        launch_agent_cli(repo, "AGP-507", ai_tool="claude", dry_run=False)
    assert exc_rfr.value.reason == "task_not_launchable"

    with pytest.raises(TaskBlockedError) as exc_draft:
        launch_agent_cli(repo, "AGP-508", ai_tool="claude", dry_run=False)
    assert exc_draft.value.reason == "fence_not_committed"

    assert server.requested("tab.focus") == []
    assert not _worktree(repo, "AGP-507").exists()
    assert not _worktree(repo, "AGP-508").exists()
