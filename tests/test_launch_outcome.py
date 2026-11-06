"""Testy AGP-034: „Realizuj zadanie” zgłasza sukces tylko wtedy, gdy terminal agenta naprawdę powstał.

Wyrocznia: kontrakt `launch-agent` w `contracts/pulse-api.json` (409 `agent_limit` / zależności,
503 `terminal_unavailable`, `$defs/launch_agent_error_response`). Herdr i tmux są na atrapach,
git działa naprawdę na repozytoriach tymczasowych, okna terminala blokuje strażnik z `tests/conftest.py`.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import src.launcher as launcher_mod
import src.terminal_bridge as bridge_mod
from src.git_ops import find_task_branch, resolve_base_repo
from src.launcher import TaskBlockedError, TerminalUnavailableError, launch_agent_cli
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP z repozytorium AGP-001

TICKET = "AGP-901"
SCHEMA = json.loads((Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
ERROR_SCHEMA = {**SCHEMA["$defs"]["launch_agent_error_response"], "$defs": SCHEMA["$defs"]}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _make_repo(parent: Path, name: str = "AgentPulse", ticket: str = TICKET) -> Path:
    repo = parent / name
    (repo / "docs" / "tasks").mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Test wyniku uruchomienia\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): {ticket}\n\nRefs: AGP-001")
    return repo


def _worktree(repo: Path, ticket: str = TICKET) -> Path:
    return repo.parent / ".worktrees" / f"{repo.name}-{ticket}"


@pytest.fixture
def herdr(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Atrapa Herdr widziana przez launcher: limit, liczba aktywnych kart i wynik otwarcia karty."""
    state: dict[str, Any] = {"limit": 3, "active": 0, "opened": True, "calls": []}
    monkeypatch.setattr(launcher_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(launcher_mod, "is_tmux_available", lambda: False)
    monkeypatch.setattr(launcher_mod, "get_max_concurrent_agents_limit", lambda repo=None: state["limit"])
    monkeypatch.setattr(launcher_mod, "count_active_herdr_workers", lambda exclude_ticket=None: state["active"])

    def fake_open(**kwargs: Any) -> bool:
        state["calls"].append(kwargs)
        return state["opened"]

    monkeypatch.setattr(launcher_mod, "herdr_open_worker", fake_open)
    return state


# (a) limit 1/1 -> TaskBlockedError(agent_limit), brak worktree i gałęzi
def test_a_agent_limit_blocks_before_branch_and_worktree(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr.update(limit=1, active=1)

    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.reason == "agent_limit"
    assert "(1/1)" in str(exc.value) and "AgentPulse" in str(exc.value)
    assert not _worktree(repo).exists()
    assert find_task_branch(repo, TICKET) is None
    assert herdr["calls"] == []


# (b) herdr_open_worker False z innej przyczyny -> TerminalUnavailableError, wycofanie miejsca pracy
def test_b_terminal_failure_rolls_back_created_workspace(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.reason == "terminal_unavailable"
    assert exc.value.rollback == {"worktree_removed": True, "branch_deleted": True}
    assert len(herdr["calls"]) == 1
    assert not _worktree(repo).exists()
    assert find_task_branch(repo, TICKET) is None
    assert TICKET not in _git(repo, "worktree", "list")


def test_b_branch_mode_failure_returns_to_previous_branch(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError):
        launch_agent_cli(repo, TICKET, ai_tool="agy", use_worktree=False)

    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert find_task_branch(repo, TICKET) is None


# (c) istniejąca gałąź z commitem ticketu + porażka terminala -> gałąź i commit nienaruszone
def test_c_preexisting_branch_with_commit_is_never_deleted(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    branch = f"feat/{TICKET}-praca-agenta"
    _git(repo, "checkout", "-b", branch)
    (repo / "praca.txt").write_text("praca agenta\n", encoding="utf-8")
    _git(repo, "add", "praca.txt")
    _git(repo, "commit", "-m", f"feat({TICKET}): praca\n\nRefs: {TICKET}")
    work_commit = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.rollback["branch_deleted"] is False
    assert find_task_branch(repo, TICKET) == branch
    assert _git(repo, "rev-parse", branch) == work_commit


def test_c_preexisting_worktree_is_never_removed(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree(repo)
    _git(repo, "worktree", "add", "-b", f"feat/{TICKET}-x", str(wt), "main")
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.rollback == {"worktree_removed": False, "branch_deleted": False}
    assert (wt / ".git").is_file()


# (d) limit liczony dla repozytorium bazowego, nie ścieżki worktree
def test_d_limit_resolved_for_base_repository_from_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "workspace"
    repo = _make_repo(ws)
    (repo / "daemon_control.json").write_text(
        json.dumps({"repositories": {"AgentPulse": {"execution_mode": "worktree", "max_concurrent_agents": 3}}}), encoding="utf-8"
    )
    (ws / ".apcfg").mkdir()
    (ws / ".apcfg" / "daemon_control.json").write_text(json.dumps({"repositories": {}}), encoding="utf-8")
    wt = _worktree(repo)
    _git(repo, "worktree", "add", "-b", f"feat/{TICKET}-x", str(wt), "main")
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws))
    monkeypatch.chdir(ws)

    assert resolve_base_repo(wt) == repo.resolve()
    assert bridge_mod.get_max_concurrent_agents_limit(wt) == 3
    assert bridge_mod.get_max_concurrent_agents_limit(repo) == 3


# (e) sukces Herdr -> status ok, worktree zostaje
def test_e_herdr_success_keeps_worktree(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)

    result = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert result["status"] == "ok" and result["herdr_pane"] is True
    assert (_worktree(repo) / ".git").is_file()
    assert herdr["calls"][0]["max_agents"] == 3


# Warstwa HTTP: 409 / 503 zgodne ze schematem kontraktu
def _post_launch(url: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(f"{url}/api/tasks/AgentPulse/AGP-001/launch-agent", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_http_409_agent_limit_and_503_terminal_unavailable(test_server: dict[str, Any], herdr: dict[str, Any]) -> None:  # noqa: F811
    repo = test_server["repo_path"]
    herdr.update(limit=1, active=1)
    code, body = _post_launch(test_server["url"])
    assert code == 409 and body["reason"] == "agent_limit" and body["is_blocked"] is True
    jsonschema.validate(body, ERROR_SCHEMA)
    assert find_task_branch(repo, "AGP-001") is None

    herdr.update(limit=3, active=0, opened=False)
    code, body = _post_launch(test_server["url"])
    assert code == 503 and body["reason"] == "terminal_unavailable"
    assert body["rollback"] == {"worktree_removed": True, "branch_deleted": True}
    jsonschema.validate(body, ERROR_SCHEMA)
    assert find_task_branch(repo, "AGP-001") is None
    assert not _worktree(repo, "AGP-001").exists()
