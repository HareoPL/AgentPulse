"""Testy AGP-059: limit „Max agentów” per repozytorium z jednego źródła konfiguracji.

Wyrocznia: reguła demona `TaskDaemon._get_repo_config` (implementacja referencyjna, test parzystości (j)),
plik zapisywany przez GUI (`resolve_apcfg_path(<przestrzeń>, "daemon_control.json")`, `POST /api/daemon/control`)
oraz snapshot `session.snapshot` Herdr Socket API v22 (`tabs[].tab_id/label`, `panes[].tab_id/cwd`).
Pomiar źródłowy (2026-11-07, `ca111fc`): jedyna karta AGP-039 z AgentPulse blokowała start MR-011 (409 „(1/1)”).
Herdr na atrapie gniazda, git na prawdziwych repozytoriach tymczasowych.
"""
from __future__ import annotations

import json
import logging
import subprocess
from pathlib import Path
from typing import Any

import pytest

import src.herdr_client as herdr_client_mod
import src.herdr_ops as herdr_ops_mod
import src.herdr_supervisor as herdr_supervisor_mod
import src.launcher as launcher_mod
import src.terminal_bridge as bridge
from src.agent_limits import effective_repo_config, get_repo_agent_limit, list_repo_workers, worker_repo
from src.daemon import TaskDaemon
from src.git_ops import find_task_branch
from src.launcher import TaskBlockedError, launch_agent_cli

AP, MR = "AgentPulse", "monthly_report"


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _make_repo(ws: Path, name: str, tickets: tuple[str, ...]) -> Path:
    repo = ws / name
    (repo / "docs" / "tasks").mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    for ticket in tickets:
        (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
            f"# {ticket} — Test limitu\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n",
            encoding="utf-8",
        )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): ploty\n\nRefs: AGP-001")
    return repo


class FakeHerdr:
    """Atrapa klienta Herdr: snapshot w pamięci, `tab.create` dopisuje kartę, `pane.close` bez skutku."""

    def __init__(self) -> None:
        self.tabs: list[dict[str, Any]] = []
        self.panes: list[dict[str, Any]] = []
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def add(self, label: str, cwd: str) -> None:
        tab_id = f"t{len(self.tabs) + 1}"
        self.tabs.append({"tab_id": tab_id, "label": label})
        self.panes.append({"pane_id": f"{tab_id}:p", "tab_id": tab_id, "cwd": cwd, "foreground_cwd": cwd})

    def is_socket_available(self) -> bool:
        return True

    def get_snapshot(self) -> dict[str, Any]:
        return {"tabs": [dict(t) for t in self.tabs], "panes": [dict(p) for p in self.panes], "agents": []}

    def resolve_tab_id(self, name_or_id: str) -> str | None:
        return next((t["tab_id"] for t in self.tabs if t["label"].lower() == name_or_id.lower()), None)

    def send_terminal_input(self, name: str, text: str) -> bool:
        return True

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        params = params or {}
        self.requests.append((method, params))
        if method == "tab.create":
            self.add(params["label"], params["cwd"])
            return {"id": req_id, "result": {"tab_id": self.tabs[-1]["tab_id"], "root_pane": {"pane_id": self.panes[-1]["pane_id"]}}}
        if method == "tab.rename":
            next(t for t in self.tabs if t["tab_id"] == params["tab_id"])["label"] = params["label"]
        return {"id": req_id, "result": {}}

    def created(self) -> list[str]:
        return [p["label"] for m, p in self.requests if m == "tab.create"]


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "workspace"
    _make_repo(root, AP, ("AGP-039", "AGP-040"))
    _make_repo(root, MR, ("MR-010", "MR-011", "MR-012"))
    (root / ".apcfg").mkdir()
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(root))
    return root


@pytest.fixture
def herdr(monkeypatch: pytest.MonkeyPatch) -> FakeHerdr:
    client = FakeHerdr()
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_supervisor_mod, "ensure_herdr_supervisor", lambda workspace=None: True)
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: client)
    monkeypatch.setattr(launcher_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(launcher_mod, "is_tmux_available", lambda: False)
    bridge._PANE_TAB_LABELS.clear()
    return client


def _control(ws: Path, repositories: dict[str, Any]) -> None:
    (ws / ".apcfg" / "daemon_control.json").write_text(json.dumps({"mode": "manual", "repositories": repositories}), encoding="utf-8")


def _wt(ws: Path, repo: str, ticket: str) -> str:
    return f"{ws.as_posix()}/.worktrees/{repo}-{ticket}"


# (a) karta AgentPulse nie zajmuje miejsca monthly_report
def test_a_other_repository_tab_does_not_block_launch(ws: Path, herdr: FakeHerdr) -> None:
    herdr.add("AGP-039", _wt(ws, AP, "AGP-039"))
    _control(ws, {})

    result = launch_agent_cli(ws / MR, "MR-011", ai_tool="agy")

    assert result["status"] == "ok"
    assert herdr.created() == ["MR-011"]


# (b) karta tego samego repozytorium przy limicie 1 -> 409 agent_limit z etykietą, bez gałęzi i worktree
def test_b_same_repository_tab_blocks_with_labels(ws: Path, herdr: FakeHerdr) -> None:
    herdr.add("MR-010", _wt(ws, MR, "MR-010"))
    _control(ws, {})

    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(ws / MR, "MR-011", ai_tool="agy")

    assert exc.value.reason == "agent_limit"
    assert "(1/1)" in str(exc.value) and "MR-010" in str(exc.value) and MR in str(exc.value)
    assert find_task_branch(ws / MR, "MR-011") is None
    assert not Path(_wt(ws, MR, "MR-011")).exists()
    assert herdr.created() == []


# (c) limit 2 (worktree): jedna karta MR + dwie AgentPulse -> start MR przechodzi
def test_c_repository_limit_counts_only_its_own_tabs(ws: Path, herdr: FakeHerdr) -> None:
    herdr.add("MR-010", _wt(ws, MR, "MR-010"))
    herdr.add("AGP-039", _wt(ws, AP, "AGP-039"))
    herdr.add("AGP-040", _wt(ws, AP, "AGP-040"))
    _control(ws, {MR: {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 2}})

    assert launch_agent_cli(ws / MR, "MR-011", ai_tool="agy")["status"] == "ok"
    assert herdr.created() == ["MR-011"]


# (d) supervisor, planner, git-NNNN nie liczą się do żadnego repozytorium
def test_d_system_and_git_tabs_never_count(ws: Path, herdr: FakeHerdr) -> None:
    herdr.add("supervisor", ws.as_posix())
    herdr.add("planner", f"{ws.as_posix()}/secound-brain")
    herdr.add("git-0001", (ws / MR).as_posix())

    assert list_repo_workers(ws / MR) == []
    assert list_repo_workers(ws / AP) == []


# (e) herdr_open_worker bezpośrednio: ten sam wynik co launcher dla (a) i (b)
def test_e_open_worker_uses_repository_counter(ws: Path, herdr: FakeHerdr) -> None:
    _control(ws, {})
    herdr.add("AGP-039", _wt(ws, AP, "AGP-039"))
    assert bridge.herdr_open_worker("MR-011", _wt(ws, MR, "MR-011"), "agy") is True
    assert herdr.created() == ["MR-011"]

    assert bridge.herdr_open_worker("MR-012", _wt(ws, MR, "MR-012"), "agy") is False
    assert herdr.created() == ["MR-011"]


# (f) karta bez kafla w .worktrees/: płot rozstrzyga repozytorium; brak płotu -> do obu + ostrzeżenie
def test_f_tab_without_worktree_resolved_by_fence(ws: Path, herdr: FakeHerdr, caplog: pytest.LogCaptureFixture) -> None:
    herdr.add("MR-012", ws.as_posix())
    assert list_repo_workers(ws / MR) == ["MR-012"]
    assert list_repo_workers(ws / AP) == []

    herdr.add("XY-001", ws.as_posix())
    with caplog.at_level(logging.WARNING, logger="agentpulse.agent_limits"):
        assert list_repo_workers(ws / MR) == ["MR-012", "XY-001"]
        assert list_repo_workers(ws / AP) == ["XY-001"]
    assert any("XY-001" in r.getMessage() for r in caplog.records)


# (g) kafel w usuniętym worktree „ (deleted)” -> przypisany do monthly_report
def test_g_deleted_worktree_tab_assigned_to_base_repository(ws: Path, herdr: FakeHerdr) -> None:
    deleted = f"{_wt(ws, MR, 'MR-010')} (deleted)"
    assert worker_repo({"label": "MR-010", "worktree": deleted}, ws) == (ws / MR).resolve()

    herdr.add("MR-010", deleted)
    assert list_repo_workers(ws / MR) == ["MR-010"]
    assert list_repo_workers(ws / AP) == []


# (h) synchronizacja worktree: limit i licznik per repozytorium -> karta tylko dla monthly_report
def test_h_sync_opens_tabs_per_repository_limit(ws: Path, herdr: FakeHerdr) -> None:
    _control(ws, {AP: {"execution_mode": "sequential", "max_concurrent_agents": 1}, MR: {"execution_mode": "sequential"}})
    herdr.add("AGP-039", _wt(ws, AP, "AGP-039"))
    for name in (f"{AP}-AGP-040", f"{MR}-MR-011"):
        (ws / ".worktrees" / name).mkdir(parents=True)

    assert bridge.sync_active_worktrees_to_herdr(ws) == 1
    assert herdr.created() == ["MR-011"]


# (i) stary <repo>/daemon_control.json obok .apcfg -> wygrywa .apcfg (plik GUI)
def test_i_apcfg_control_file_wins_over_repository_file(ws: Path) -> None:
    (ws / AP / "daemon_control.json").write_text(
        json.dumps({"repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 3}}}), encoding="utf-8"
    )
    _control(ws, {AP: {"execution_mode": "worktree", "max_concurrent_agents": 2}})

    assert get_repo_agent_limit(ws / AP) == 2
    assert get_repo_agent_limit(_wt(ws, AP, "AGP-040")) == 2
    assert bridge.get_max_concurrent_agents_limit(ws / AP) == 2


PARITY_CASES: list[dict[str, Any]] = [
    {"repositories": {MR: {"execution_mode": "worktree", "max_concurrent_agents": 2}}},
    {"repositories": {"default": {"execution_mode": "worktree", "max_concurrent_agents": 4}}},
    {"repositories": {}},
    {"repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 3}}},
    {"repositories": {MR: {"execution_mode": "sequential", "max_concurrent_agents": 3}}},
    {"repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 3}, "default": {"enabled": False}}},
    {},
]


# (j) parzystość z demonem: ta sama efektywna konfiguracja; wpis tylko dla AgentPulse -> monthly_report = 1
@pytest.mark.parametrize("ctrl", PARITY_CASES)
@pytest.mark.parametrize("repo_name", [AP, MR])
def test_j_effective_config_matches_daemon(ctrl: dict[str, Any], repo_name: str) -> None:
    daemon = TaskDaemon(target_repos=[], dry_run=True)
    assert effective_repo_config(ctrl, repo_name) == daemon._get_repo_config(ctrl, repo_name)


def test_j_entry_for_other_repository_gives_default_limit(ws: Path) -> None:
    _control(ws, {AP: {"execution_mode": "worktree", "max_concurrent_agents": 3}})

    assert get_repo_agent_limit(ws / MR) == 1
    assert get_repo_agent_limit(ws / AP) == 3

    _control(ws, {MR: {"execution_mode": "sequential", "max_concurrent_agents": 3}})
    assert get_repo_agent_limit(ws / MR) == 1
