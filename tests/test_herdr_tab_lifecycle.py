"""Testy AGP-039: cykl życia kart Herdr — kto jest workerem, sufiks „ (deleted)”, karta po worktree, zamiatanie.

Wyrocznia: snapshot `session.snapshot` Herdr Socket API v22 (pola `tabs[].tab_id/label`, `panes[].tab_id/cwd/
foreground_cwd`) oraz zachowanie jądra Linux, które po usunięciu katalogu dopisuje do `cwd` procesu „ (deleted)”
(zgłoszenie Właściciela 2026-11-06: karta `monthly_report-MR-010 (deleted)`). Herdr na atrapie gniazda.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import src.herdr_client as herdr_client_mod
import src.herdr_ops as herdr_ops_mod
import src.terminal_bridge as bridge

WT_DELETED = "/workspace/.worktrees/repo-MR-010 (deleted)"


class FakeHerdr:
    """Atrapa klienta Herdr: snapshot w pamięci, zapis wysłanych metod RPC."""

    def __init__(self, tabs: list[dict[str, Any]], panes: list[dict[str, Any]]) -> None:
        self.tabs = tabs
        self.panes = panes
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def is_socket_available(self) -> bool:
        return True

    def get_snapshot(self) -> dict[str, Any]:
        return {"tabs": [dict(t) for t in self.tabs], "panes": [dict(p) for p in self.panes], "agents": []}

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        params = params or {}
        self.requests.append((method, params))
        if method == "tab.rename":
            next(t for t in self.tabs if t["tab_id"] == params["tab_id"])["label"] = params["label"]
        if method == "tab.create":
            tab_id = f"t{len(self.tabs) + 1}"
            self.tabs.append(_tab(tab_id, params["label"]))
            self.panes.append(_pane(tab_id, params["cwd"]))
            return {"id": req_id, "result": {"tab_id": tab_id, "root_pane": {"pane_id": f"{tab_id}:p"}}}
        if method == "tab.close":
            self.tabs = [t for t in self.tabs if t["tab_id"] != params["tab_id"]]
            self.panes = [p for p in self.panes if p["tab_id"] != params["tab_id"]]
        return {"id": req_id, "result": {}}

    def send_terminal_input(self, name: str, text: str) -> bool:
        self.requests.append(("pane.send_input", {"pane_id": name, "text": text}))
        return True

    def methods(self, name: str) -> list[dict[str, Any]]:
        return [p for m, p in self.requests if m == name]


def _tab(tab_id: str, label: str) -> dict[str, Any]:
    return {"tab_id": tab_id, "label": label}


def _pane(tab_id: str, cwd: str) -> dict[str, Any]:
    return {"pane_id": f"{tab_id}:p", "tab_id": tab_id, "cwd": cwd, "foreground_cwd": cwd}


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeHerdr:
    client = FakeHerdr(
        tabs=[_tab("t1", "supervisor"), _tab("t2", "planner"), _tab("t3", "git-0001"), _tab("t4", "repo-MR-010 (deleted)")],
        panes=[_pane("t1", "/workspace"), _pane("t2", "/workspace/secound-brain"), _pane("t3", "/workspace/repo"), _pane("t4", WT_DELETED)],
    )
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: client)
    bridge._PANE_TAB_LABELS.clear()
    return client


# (a) kafel z `cwd` „… (deleted)” jest workerem, a etykieta nie dostaje „(deleted)”
def test_deleted_worktree_tab_is_worker_and_label_is_repaired(fake: FakeHerdr) -> None:
    assert bridge.list_active_herdr_workers() == ["MR-010"]
    assert bridge.count_active_herdr_workers() == 1
    renames = fake.methods("tab.rename")
    assert renames == [{"tab_id": "t4", "label": "MR-010"}]
    assert all("(deleted)" not in r["label"] for r in renames)


# (b) supervisor, planner i git-NNNN nie są workerami
def test_system_and_git_tabs_are_not_workers(fake: FakeHerdr) -> None:
    fake.tabs = fake.tabs[:3]
    fake.panes = fake.panes[:3]
    assert bridge.list_active_herdr_workers() == []
    assert not bridge.is_worker_tab("supervisor", [_pane("x", "/workspace/.worktrees/repo-MR-010")])
    assert not bridge.is_worker_tab("git-0001", [_pane("x", "/workspace/repo")])
    assert bridge.is_worker_tab("AGP-039", [_pane("x", "/workspace")])
    assert bridge.is_worker_tab("AGP-039-qa", [])


# (c) find_worker_tab znajduje kartę po `cwd` mimo błędnej etykiety
def test_find_worker_tab_by_worktree_cwd_despite_wrong_label(fake: FakeHerdr) -> None:
    fake.tabs[3]["label"] = "terminal-4"
    snap = fake.get_snapshot()
    assert bridge.find_worker_tab(snap, "MR-010", "/workspace/.worktrees/repo-MR-010") == "t4"
    assert bridge.find_worker_tab(snap, "MR-010", WT_DELETED) == "t4"
    assert bridge.find_worker_tab(snap, "MR-011", "/workspace/.worktrees/repo-MR-011") is None
    fake.tabs.append(_tab("t5", "AGP-050"))
    fake.panes.append(_pane("t5", "/workspace/AgentPulse"))
    assert bridge.find_worker_tab(fake.get_snapshot(), "AGP-050", "/workspace/.worktrees/AgentPulse-AGP-050") == "t5"


def test_close_task_tab_closes_only_matching_worker(fake: FakeHerdr) -> None:
    assert bridge.herdr_close_task_tab("MR-010", "/workspace/.worktrees/repo-MR-010") is True
    assert fake.methods("tab.close") == [{"tab_id": "t4"}]
    assert bridge.HerdrTaskTerminalPort().close_task_terminal("MR-010", Path("/workspace/.worktrees/repo-MR-010")) is True
    assert fake.methods("tab.close") == [{"tab_id": "t4"}]


# (d) zamiatanie zamyka kartę zadania CLOSED, nie zamyka supervisor ani git-0001
def test_sweep_closes_closed_and_orphan_workers_only(fake: FakeHerdr, tmp_path: Path) -> None:
    live_wt = tmp_path / ".worktrees" / "Repo-AGP-060"
    live_wt.mkdir(parents=True)
    other_wt = tmp_path / ".worktrees" / "Repo-AGP-061"
    other_wt.mkdir(parents=True)
    fake.tabs += [_tab("t5", "AGP-060"), _tab("t6", "AGP-061")]
    fake.panes += [_pane("t5", live_wt.as_posix()), _pane("t6", other_wt.as_posix())]

    closed = bridge.sweep_orphan_worker_tabs(lambda ticket: ticket == "AGP-060", client=fake)

    assert sorted(closed) == ["AGP-060", "repo-MR-010 (deleted)"]
    assert {p["tab_id"] for p in fake.methods("tab.close")} == {"t4", "t5"}
    assert {t["label"] for t in fake.tabs} == {"supervisor", "planner", "git-0001", "AGP-061"}


# (o) konfiguracja Herdr w HOME użytkownika, także gdy istnieje /root
def test_herdr_config_written_under_home_even_if_root_exists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(herdr_ops_mod, "_ensure_git_bash_environment", lambda: "/bin/bash")
    real_is_dir = Path.is_dir
    monkeypatch.setattr(Path, "is_dir", lambda self: True if self.as_posix() == "/root" else real_is_dir(self))

    bridge._ensure_herdr_config_file()

    cfg = tmp_path / ".config" / "herdr" / "config.toml"
    assert cfg.is_file()
    assert "onboarding = false" in cfg.read_text(encoding="utf-8")


# (p) bez HERDR_SOCKET_PATH domyślny socket wynika z Path.home()
def test_default_socket_follows_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HERDR_SOCKET_PATH", raising=False)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert herdr_client_mod.get_default_socket_path() == str(tmp_path / ".config" / "herdr" / "herdr.sock")
    assert herdr_client_mod.HerdrSocketConfig().socket_path == str(tmp_path / ".config" / "herdr" / "herdr.sock")
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/tmp/inny.sock")
    assert herdr_client_mod.get_default_socket_path() == "/tmp/inny.sock"


def test_no_hardcoded_root_paths_outside_home_branch() -> None:
    src = Path(__file__).resolve().parent.parent / "src"
    hits = [
        f"{f.name}:{n}"
        for f in sorted(src.glob("*.py"))
        for n, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
        if '"/root' in line and "Path.home()" not in line
    ]
    assert hits == []


# AGP-066 (g): po restarcie karta zadania wraca także z `<produkt>/.worktrees/` repozytorium zagnieżdżonego
def test_sync_reopens_tab_for_nested_product_worktree(fake: FakeHerdr, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "ws"
    for repo in ("AgentPulse", "prod/prod_fw"):
        (ws / repo / ".git").mkdir(parents=True)
    wt = ws / "prod" / ".worktrees" / "prod_fw-PFW-001"
    wt.mkdir(parents=True)
    (ws / ".apcfg").mkdir()
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws))
    fake.tabs, fake.panes = [_tab("t1", "supervisor")], [_pane("t1", str(ws))]

    assert bridge.sync_active_worktrees_to_herdr(ws) == 1
    created = fake.methods("tab.create")
    assert [(c["label"], c["cwd"]) for c in created] == [("PFW-001", str(wt.resolve()))]
