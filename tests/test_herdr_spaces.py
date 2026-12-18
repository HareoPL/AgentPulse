"""Testy AGP-061: przestrzenie Herdr (Spaces) per repozytorium i przestrzeń `Supervisor`.

Wyrocznia: pomiar Herdr 0.9.5 / protocol 22 (2026-11-07, izolowany `herdr server`, wynik w `docs/CHANGELOG.md`):
`tab.create` przyjmuje `workspace_id` (nieznany ⇒ `workspace_not_found`), `workspace.create` tworzy przestrzeń
z kartą główną „1” i nie deduplikuje etykiet, `workspace.rename` istnieje, `session.snapshot` podaje
`tabs[].workspace_id` / `workspaces[].label`, `pane.move` → `new_workspace` zwraca `move_result.created_workspace`.
Atrapa `FakeHerdrServer` odtwarza te odpowiedzi; reszta logiki klienta (`HerdrClient`) jest prawdziwa.
"""
from __future__ import annotations

import json
import logging
import threading
from pathlib import Path
from typing import Any

import pytest

import src.herdr_client as herdr_client_mod
import src.herdr_ops as herdr_ops_mod
import src.herdr_supervisor as herdr_supervisor_mod
from src import herdr_layout, herdr_spaces, herdr_workers, workspace_repos
from src.agent_command import in_task_dir
from src.herdr_client import HerdrClient

AP, MR = "AgentPulse", "monthly_report"
# Górna granica czekania wątku na drugi wątek w teście wyścigu (ten sam stan końcowy przy każdym przeplocie).
RACE_BARRIER_TIMEOUT_S = 0.5


class FakeHerdrServer(HerdrClient):
    """Atrapa gniazda Herdr 0.9.5: stan sesji w pamięci, odpowiedzi w kształcie zmierzonym na prawdziwym serwerze."""

    def __init__(self) -> None:
        super().__init__(socket_path="/fake/herdr.sock")
        self.workspaces: list[dict[str, Any]] = []
        self.tabs: list[dict[str, Any]] = []
        self.panes: list[dict[str, Any]] = []
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.focused_ws: str | None = None
        self.fail_workspace_create = False
        self.rename_supported = True
        self.closed_spaces: set[str] = set()  # w snapshocie, ale zamknięte przed `tab.create` (wyścig)
        self.race_barrier: threading.Barrier | None = None  # wymusza przeplot dwóch odczytów snapshotu
        self._n = 0

    def _next(self) -> int:
        self._n += 1
        return self._n

    def add_space(self, label: str) -> str:
        ws_id = f"w{self._next()}"
        self.workspaces.append({"workspace_id": ws_id, "label": label})
        self.focused_ws = self.focused_ws or ws_id
        return ws_id

    def add_tab(self, ws_id: str, label: str, cwd: str) -> tuple[str, str]:
        n = self._next()
        tab_id, pane_id = f"{ws_id}:t{n}", f"{ws_id}:p{n}"
        self.tabs.append({"tab_id": tab_id, "workspace_id": ws_id, "label": label})
        self.panes.append({"pane_id": pane_id, "tab_id": tab_id, "workspace_id": ws_id, "cwd": cwd, "foreground_cwd": cwd})
        return tab_id, pane_id

    def is_socket_available(self) -> bool:
        return True

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        return ""

    def get_snapshot(self) -> dict[str, Any]:
        focused_tab = next((t["tab_id"] for t in self.tabs if t["workspace_id"] == self.focused_ws), None)
        snap = {
            "version": "0.9.5", "protocol": 22, "focused_workspace_id": self.focused_ws, "focused_tab_id": focused_tab,
            "workspaces": [dict(w) for w in self.workspaces], "tabs": [dict(t) for t in self.tabs],
            "panes": [dict(p) for p in self.panes], "agents": [],
        }
        if self.race_barrier is not None:
            # Stan odczytany PRZED barierą: bez blokady oba wątki trzymają ten sam stary snapshot.
            try:
                self.race_barrier.wait()
            except threading.BrokenBarrierError:
                pass  # drugi wątek czeka na `_SPACE_LOCK` — blokada działa, przeplot niemożliwy
        return snap

    def _tab_result(self, tab_id: str, pane_id: str) -> dict[str, Any]:
        tab = next(t for t in self.tabs if t["tab_id"] == tab_id)
        pane = next(p for p in self.panes if p["pane_id"] == pane_id)
        return {"tab": dict(tab), "root_pane": dict(pane)}

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        params = params or {}
        self.requests.append((method, params))
        handler = getattr(self, "_" + method.replace(".", "_"), None)
        result = handler(params) if handler else {"type": "ok"}
        return result if "error" in result else {"id": req_id, "result": result}

    def _session_snapshot(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"type": "session_snapshot", "snapshot": self.get_snapshot()}

    def _workspace_create(self, params: dict[str, Any]) -> dict[str, Any]:
        if self.fail_workspace_create:
            return {"error": {"code": "internal", "message": "workspace.create niedostępne"}}
        ws_id = self.add_space(str(params.get("label") or ""))
        tab_id, pane_id = self.add_tab(ws_id, "1", str(params.get("cwd") or ""))
        return {"type": "workspace_created", "workspace": dict(self.workspaces[-1]), **self._tab_result(tab_id, pane_id)}

    def _workspace_rename(self, params: dict[str, Any]) -> dict[str, Any]:
        if not self.rename_supported:
            return {"error": {"code": "unknown_method", "message": "workspace.rename"}}
        ws = next(w for w in self.workspaces if w["workspace_id"] == params["workspace_id"])
        ws["label"] = params["label"]
        return {"type": "workspace_info", "workspace": dict(ws)}

    def _tab_create(self, params: dict[str, Any]) -> dict[str, Any]:
        ws_id = params.get("workspace_id") or self.focused_ws
        if ws_id in self.closed_spaces or not any(w["workspace_id"] == ws_id for w in self.workspaces):
            return {"error": {"code": "workspace_not_found", "message": f"workspace {ws_id} not found"}}
        tab_id, pane_id = self.add_tab(str(ws_id), str(params.get("label") or ""), str(params.get("cwd") or ""))
        return {"type": "tab_created", **self._tab_result(tab_id, pane_id)}

    def _tab_rename(self, params: dict[str, Any]) -> dict[str, Any]:
        next(t for t in self.tabs if t["tab_id"] == params["tab_id"])["label"] = params["label"]
        return {"type": "tab_info"}

    def _workspace_focus(self, params: dict[str, Any]) -> dict[str, Any]:
        self.focused_ws = params.get("workspace_id")
        return {"type": "workspace_focused"}

    def _tab_focus(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"type": "tab_focused"}

    def _pane_move(self, params: dict[str, Any]) -> dict[str, Any]:
        dest = params["destination"]
        pane = next(p for p in self.panes if p["pane_id"] == params["pane_id"])
        old_tab = pane["tab_id"]
        if dest["type"] == "new_workspace":
            ws_id = self.add_space(str(dest.get("label") or ""))
            n = self._next()
            self.tabs.append({"tab_id": f"{ws_id}:t{n}", "workspace_id": ws_id, "label": str(dest.get("tab_label") or "1")})
            pane.update({"pane_id": f"{ws_id}:p{n}", "tab_id": f"{ws_id}:t{n}", "workspace_id": ws_id})
            created: dict[str, Any] | None = dict(self.workspaces[-1])
        elif dest["type"] == "new_tab":
            ws_id = str(dest.get("workspace_id") or self.focused_ws)
            n = self._next()
            self.tabs.append({"tab_id": f"{ws_id}:t{n}", "workspace_id": ws_id, "label": str(dest.get("label") or "")})
            pane.update({"tab_id": f"{ws_id}:t{n}", "workspace_id": ws_id})
            created = None
        else:
            target = next(t for t in self.tabs if t["tab_id"] == dest["tab_id"])
            pane.update({"tab_id": target["tab_id"], "workspace_id": target["workspace_id"]})
            created = None
        if not any(p["tab_id"] == old_tab for p in self.panes):
            self.tabs = [t for t in self.tabs if t["tab_id"] != old_tab]
        return {"type": "pane_move", "move_result": {"changed": True, "pane": dict(pane), "created_workspace": created}}

    def requested(self, method: str) -> list[dict[str, Any]]:
        return [p for m, p in self.requests if m == method]

    def space_of(self, tab_label: str) -> str:
        tab = next(t for t in self.tabs if t["label"] == tab_label)
        return next(w["label"] for w in self.workspaces if w["workspace_id"] == tab["workspace_id"])


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "workspace"
    for repo in (AP, MR):
        (root / repo / ".git").mkdir(parents=True)
    (root / ".apcfg").mkdir()
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(root))
    return root


@pytest.fixture
def herdr(monkeypatch: pytest.MonkeyPatch) -> FakeHerdrServer:
    server = FakeHerdrServer()
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: server)
    monkeypatch.setattr(herdr_supervisor_mod, "_resolve_supervisor_agent_cmd", lambda ws: "echo zarzadca")
    monkeypatch.setattr(herdr_supervisor_mod, "_SUPERVISOR_BOOTSTRAPPED_PANES", set())
    herdr_layout._PANE_TAB_LABELS.clear()
    return server


@pytest.fixture
def no_supervisor_start(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(herdr_supervisor_mod, "ensure_herdr_supervisor", lambda workspace=None: True)


def _session(herdr: FakeHerdrServer, ws: Path) -> dict[str, str]:
    """Sesja po AGP-061: Supervisor (supervisor, planner), AgentPulse (AGP-050), monthly_report (MR-011)."""
    sup, ap, mr = herdr.add_space(herdr_spaces.SUPERVISOR_SPACE), herdr.add_space(AP), herdr.add_space(MR)
    herdr.add_tab(sup, "supervisor", str(ws))
    herdr.add_tab(sup, "planner", str(ws / "secound-brain"))
    herdr.add_tab(ap, "AGP-050", f"{ws}/.worktrees/{AP}-AGP-050")
    herdr.add_tab(mr, "MR-011", f"{ws}/.worktrees/{MR}-MR-011")
    return {"sup": sup, "ap": ap, "mr": mr}


# (a) ensure_space tworzy przestrzeń, gdy jej nie ma
def test_a_ensure_space_creates_missing_space(herdr: FakeHerdrServer, ws: Path) -> None:
    ws_id = herdr_spaces.ensure_space(herdr, MR, ws / MR)
    assert ws_id and [w["label"] for w in herdr.workspaces] == [MR]
    assert herdr.requested("workspace.create") == [{"cwd": str(ws / MR), "label": MR, "focus": False}]


# (b) istniejąca przestrzeń ⇒ jej workspace_id, bez duplikatu (Herdr sam nie deduplikuje etykiet)
def test_b_ensure_space_returns_existing_without_duplicate(herdr: FakeHerdrServer, ws: Path) -> None:
    ids = _session(herdr, ws)
    assert herdr_spaces.ensure_space(herdr, MR, ws / MR) == ids["mr"]
    assert herdr.requested("workspace.create") == []
    assert [w["label"] for w in herdr.workspaces].count(MR) == 1


# (c) karta zadania w przestrzeni repozytorium bazowego, nigdy w Supervisor
def test_c_open_worker_uses_repository_space(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    _session(herdr, ws)
    for repo, ticket in ((MR, "MR-012"), (AP, "AGP-061")):
        wt = ws / ".worktrees" / f"{repo}-{ticket}"
        wt.mkdir(parents=True)
        assert herdr_workers.herdr_open_worker(ticket, wt, max_agents=5) is True
        assert herdr.space_of(ticket) == repo
    assert herdr.requested("workspace.create") == []
    assert all(c.get("workspace_id") for c in herdr.requested("tab.create"))


def test_c_first_task_of_repository_creates_its_space_and_adopts_root_tab(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    sup = herdr.add_space(herdr_spaces.SUPERVISOR_SPACE)
    herdr.add_tab(sup, "supervisor", str(ws))
    wt = ws / ".worktrees" / f"{MR}-MR-012"
    wt.mkdir(parents=True)

    assert herdr_workers.herdr_open_worker("MR-012", wt, command="echo start", max_agents=1) is True

    assert herdr.space_of("MR-012") == MR
    assert not any(t["label"] == "1" for t in herdr.tabs)
    assert herdr.requested("tab.create") == []
    assert ("pane.send_input", {"pane_id": herdr.panes[-1]["pane_id"], "text": in_task_dir("echo start", wt)}) in herdr.requests


# (d) synchronizacja worktree i Terminal Gita podają przestrzeń repozytorium
def test_d_sync_worktrees_and_git_terminal_use_repository_spaces(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    ids = _session(herdr, ws)
    for name in (f"{AP}-AGP-052", f"{MR}-MR-013"):
        (ws / ".worktrees" / name).mkdir(parents=True)
    (ws / ".apcfg" / "daemon_control.json").write_text(
        '{"repositories": {"default": {"execution_mode": "worktree", "max_concurrent_agents": 5}}}', encoding="utf-8"
    )

    assert herdr_supervisor_mod.sync_active_worktrees_to_herdr(ws) == 2
    assert herdr.space_of("AGP-052") == AP and herdr.space_of("MR-013") == MR

    out = herdr_workers.create_terminal_tab("git-0042")
    assert out["mode"] == "herdr" and herdr.space_of("git-0042") == AP
    assert {c["workspace_id"] for c in herdr.requested("tab.create")} == {ids["ap"], ids["mr"]}


# (e) pusta sesja ⇒ przestrzeń Supervisor (nie „AgentPulse”) z kartą supervisor i startem Zarządcy
def test_e_empty_session_creates_supervisor_space(herdr: FakeHerdrServer, ws: Path) -> None:
    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws) is True

    assert [c["label"] for c in herdr.requested("workspace.create")] == [herdr_spaces.SUPERVISOR_SPACE]
    assert herdr.space_of("supervisor") == herdr_spaces.SUPERVISOR_SPACE
    sup_pane = next(p["pane_id"] for p in herdr.panes if p["tab_id"] == herdr.tabs[0]["tab_id"])
    assert ("pane.send_input", {"pane_id": sup_pane, "text": "echo zarzadca"}) in herdr.requests


def test_e_legacy_agentpulse_space_with_only_supervisor_is_renamed(herdr: FakeHerdrServer, ws: Path) -> None:
    legacy = herdr.add_space(AP)
    herdr.add_tab(legacy, "supervisor", str(ws))
    herdr.add_tab(legacy, "planner", str(ws))

    herdr_supervisor_mod.ensure_herdr_supervisor(ws)

    assert herdr.requested("workspace.rename") == [{"workspace_id": legacy, "label": herdr_spaces.SUPERVISOR_SPACE}]
    assert herdr.requested("workspace.create") == [] and herdr.space_of("planner") == herdr_spaces.SUPERVISOR_SPACE


@pytest.mark.parametrize("rename_supported", [True, False])
def test_e_legacy_space_with_workers_moves_supervisor(herdr: FakeHerdrServer, ws: Path, rename_supported: bool) -> None:
    herdr.rename_supported = rename_supported
    legacy = herdr.add_space(AP)
    herdr.add_tab(legacy, "supervisor", str(ws))
    herdr.add_tab(legacy, "AGP-050", f"{ws}/.worktrees/{AP}-AGP-050")

    herdr_supervisor_mod.ensure_herdr_supervisor(ws)

    assert herdr.requested("workspace.rename") == []
    move = herdr.requested("pane.move")[0]
    assert move["destination"] == {"type": "new_workspace", "label": herdr_spaces.SUPERVISOR_SPACE, "tab_label": "supervisor"}
    assert herdr.space_of("supervisor") == herdr_spaces.SUPERVISOR_SPACE and herdr.space_of("AGP-050") == AP


def test_e_supervisor_replacement_lands_in_supervisor_space(herdr: FakeHerdrServer, ws: Path) -> None:
    ids = _session(herdr, ws)
    herdr.focused_ws = ids["mr"]
    assert herdr_supervisor_mod._replace_supervisor_pane(herdr, ws) == (True, "")
    new = herdr.requested("tab.create")[0]
    assert new["label"] == "supervisor" and new["workspace_id"] == ids["sup"]


# (f) Zarządca po etykiecie, gdy tabs[0] jest workerem innej przestrzeni; bez etykiety — brak zgadywania
def test_f_supervisor_found_by_label_not_position(herdr: FakeHerdrServer, ws: Path) -> None:
    mr = herdr.add_space(MR)
    herdr.add_tab(mr, "MR-011", f"{ws}/.worktrees/{MR}-MR-011")
    sup = herdr.add_space(herdr_spaces.SUPERVISOR_SPACE)
    sup_tab, sup_pane = herdr.add_tab(sup, "supervisor", str(ws))

    assert herdr.resolve_tab_id("supervisor") == sup_tab
    assert herdr.resolve_pane_id("supervisor") == sup_pane
    terms = herdr.list_terminals()
    assert [(t["name"], t["workspace_id"]) for t in terms] == [("MR-011", mr), ("supervisor", sup)]

    herdr.tabs[1]["label"] = "1"
    assert herdr.resolve_tab_id("supervisor") is None
    assert herdr.list_terminals()[0]["name"] == "MR-011"


def test_f_single_space_without_supervisor_label_has_no_supervisor(herdr: FakeHerdrServer, ws: Path) -> None:
    """AGP-238: jedna przestrzeń, karty `"1"` i `AGP-050` bez etykiety `supervisor` ⇒ brak Zarządcy z pozycji."""
    only = herdr.add_space("~")
    herdr.add_tab(only, "1", str(ws))
    herdr.add_tab(only, "AGP-050", f"{ws}/.worktrees/{AP}-AGP-050")
    assert herdr.resolve_tab_id("supervisor") is None
    assert [t["name"] for t in herdr.list_terminals()] == ["1", "AGP-050"]


def test_f_single_space_unlabelled_first_tab_named_by_tab_id(herdr: FakeHerdrServer, ws: Path) -> None:
    """AGP-238: pusta etykieta karty o indeksie 0 ⇒ nazwą jest `tab_id`, nie `supervisor`."""
    only = herdr.add_space("~")
    tab, _ = herdr.add_tab(only, "", str(ws))
    assert herdr.resolve_tab_id("supervisor") is None
    assert herdr.list_terminals()[0]["name"] == tab


def test_f_single_space_supervisor_label_still_recognised(herdr: FakeHerdrServer, ws: Path) -> None:
    """AGP-238: karta z etykietą `supervisor` w sesji z jedną przestrzenią nadal jest Zarządcą (także nie na indeksie 0)."""
    only = herdr.add_space("~")
    herdr.add_tab(only, "AGP-050", f"{ws}/.worktrees/{AP}-AGP-050")
    sup_tab, sup_pane = herdr.add_tab(only, "supervisor", str(ws))
    assert herdr.resolve_tab_id("supervisor") == sup_tab
    assert herdr.resolve_pane_id("supervisor") == sup_pane
    assert [t["name"] for t in herdr.list_terminals()] == ["AGP-050", "supervisor"]


# (g) układ w przestrzeni repozytorium nie rusza kafli Supervisor ani innych repozytoriów
@pytest.mark.parametrize("layout", ["gather-all", "main-vertical", "tiled", "disperse-tabs"])
def test_g_layout_stays_inside_focused_space(herdr: FakeHerdrServer, ws: Path, layout: str) -> None:
    ids = _session(herdr, ws)
    herdr.add_tab(ids["ap"], "AGP-051", f"{ws}/.worktrees/{AP}-AGP-051")
    herdr.focused_ws = ids["ap"]
    ap_panes = {p["pane_id"] for p in herdr.panes if p["workspace_id"] == ids["ap"]}
    ap_tabs = {t["tab_id"] for t in herdr.tabs if t["workspace_id"] == ids["ap"]}

    assert herdr_layout.herdr_arrange_layout(herdr, layout) is True

    moves = herdr.requested("pane.move")
    assert {m["pane_id"] for m in moves} <= ap_panes
    assert all(m["destination"].get("tab_id", next(iter(ap_tabs))) in ap_tabs for m in moves)
    assert all(m["destination"].get("workspace_id", ids["ap"]) == ids["ap"] for m in moves)
    assert herdr.space_of("supervisor") == herdr_spaces.SUPERVISOR_SPACE and herdr.space_of("MR-011") == MR
    if layout != "disperse-tabs":
        assert len(moves) >= 1


def test_g_supervisor_is_primary_pane_in_supervisor_space(herdr: FakeHerdrServer, ws: Path) -> None:
    ids = _session(herdr, ws)
    sup_pane = herdr.resolve_pane_id("supervisor")

    assert herdr_layout.herdr_arrange_layout(herdr, "gather-all") is True

    assert herdr.requested("pane.focus")[-1] == {"pane_id": sup_pane}
    assert {m["pane_id"] for m in herdr.requested("pane.move")} <= {p["pane_id"] for p in herdr.panes if p["workspace_id"] == ids["sup"]}


# (h) błąd workspace.create ⇒ karta w przestrzeni z fokusem i WARNING; start nie jest przerywany
def test_h_workspace_create_failure_degrades_to_focused_space(
    herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None, caplog: pytest.LogCaptureFixture
) -> None:
    sup = herdr.add_space(herdr_spaces.SUPERVISOR_SPACE)
    herdr.add_tab(sup, "supervisor", str(ws))
    herdr.fail_workspace_create = True
    wt = ws / ".worktrees" / f"{MR}-MR-012"
    wt.mkdir(parents=True)

    with caplog.at_level(logging.WARNING, logger="agentpulse.herdr_spaces"):
        assert herdr_workers.herdr_open_worker("MR-012", wt, max_agents=1) is True

    assert herdr.space_of("MR-012") == herdr_spaces.SUPERVISOR_SPACE
    assert herdr.requested("tab.create") == [{"label": "MR-012", "cwd": str(wt.resolve()), "focus": True}]
    assert any(r.levelno == logging.WARNING and MR in r.getMessage() for r in caplog.records)


def test_h_unknown_workspace_id_degrades_with_warning(herdr: FakeHerdrServer, ws: Path, caplog: pytest.LogCaptureFixture) -> None:
    sup = herdr.add_space(herdr_spaces.SUPERVISOR_SPACE)
    herdr.add_tab(sup, "supervisor", str(ws))
    herdr.workspaces.append({"workspace_id": "w99", "label": MR})
    herdr.closed_spaces.add("w99")

    with caplog.at_level(logging.WARNING, logger="agentpulse.herdr_spaces"):
        result = herdr_spaces.open_tab_in_space(herdr, "MR-012", ws / MR, MR, focus=False)

    assert result is not None and result["tab"]["workspace_id"] == sup
    assert any("workspace_not_found" in r.getMessage() for r in caplog.records)


def test_space_helpers_map_tabs_to_repositories(herdr: FakeHerdrServer, ws: Path) -> None:
    ids = _session(herdr, ws)
    snap = herdr.get_snapshot()
    mr_tab = next(t["tab_id"] for t in herdr.tabs if t["label"] == "MR-011")
    assert herdr_spaces.space_of_tab(snap, mr_tab) == ids["mr"]
    assert herdr_spaces.repo_for_space(snap, ids["mr"], ws) == (ws / MR).resolve()
    assert herdr_spaces.repo_for_space(snap, ids["sup"], ws) is None
    assert herdr_spaces.space_label_for_repo(ws / ".worktrees" / f"{MR}-MR-011") == MR


# AGP-061 poprawka (1): katalog Zarządcy z przestrzeni roboczej, nie ze ścieżki worktree podanej przez launcher
def test_supervisor_cwd_is_workspace_root_not_worktree_argument(herdr: FakeHerdrServer, ws: Path) -> None:
    wt = ws / ".worktrees" / f"{AP}-AGP-061"
    wt.mkdir(parents=True)

    assert herdr_supervisor_mod.ensure_herdr_supervisor(wt) is True

    created = {c["label"]: c["cwd"] for c in herdr.requested("workspace.create")}
    assert created[herdr_spaces.SUPERVISOR_SPACE] == str(ws.resolve())
    sup_tab = next(t for t in herdr.tabs if t["label"] == "supervisor")
    assert next(p["cwd"] for p in herdr.panes if p["tab_id"] == sup_tab["tab_id"]) == str(ws.resolve())
    assert herdr.space_of("supervisor") == herdr_spaces.SUPERVISOR_SPACE
    # karta zadania z synchronizacji worktree — w przestrzeni repozytorium, Zarządca nie przemianowany na ticket
    assert herdr.space_of("AGP-061") == AP and [t["label"] for t in herdr.tabs].count("AGP-061") == 1


# AGP-061 poprawka (2): dwa równoległe starty ⇒ jedno `workspace.create` (Herdr nie deduplikuje etykiet)
def test_parallel_ensure_space_creates_one_space(herdr: FakeHerdrServer, ws: Path) -> None:
    herdr.race_barrier = threading.Barrier(2, timeout=RACE_BARRIER_TIMEOUT_S)
    ids: list[str | None] = []
    threads = [threading.Thread(target=lambda: ids.append(herdr_spaces.ensure_space(herdr, MR, ws / MR))) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(herdr.requested("workspace.create")) == 1
    assert len(set(ids)) == 1 and ids[0] is not None


def test_parallel_open_tab_creates_one_space(herdr: FakeHerdrServer, ws: Path) -> None:
    sup = herdr.add_space(herdr_spaces.SUPERVISOR_SPACE)
    herdr.add_tab(sup, "supervisor", str(ws))
    herdr.race_barrier = threading.Barrier(2, timeout=RACE_BARRIER_TIMEOUT_S)
    threads = [
        threading.Thread(target=herdr_spaces.open_tab_in_space, args=(herdr, ticket, ws / MR, MR, False)) for ticket in ("MR-012", "MR-013")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert [c["label"] for c in herdr.requested("workspace.create")] == [MR]
    assert herdr.space_of("MR-012") == MR and herdr.space_of("MR-013") == MR


# AGP-061 poprawka (3): domyślna przestrzeń „~” z kartą „1” (pierwsze podłączenie TUI) przemianowana na Supervisor
def test_empty_default_space_is_renamed_to_supervisor(herdr: FakeHerdrServer, ws: Path) -> None:
    default = herdr.add_space("~")
    tab, _ = herdr.add_tab(default, "1", str(ws))

    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws) is True

    assert herdr.requested("workspace.create") == []
    assert herdr.requested("workspace.rename") == [{"workspace_id": default, "label": herdr_spaces.SUPERVISOR_SPACE}]
    assert [(t["tab_id"], t["label"]) for t in herdr.tabs] == [(tab, "supervisor")]


def test_empty_repository_space_is_not_taken_by_supervisor(herdr: FakeHerdrServer, ws: Path) -> None:
    repo_space = herdr.add_space(MR)
    herdr.add_tab(repo_space, "1", str(ws / MR))

    assert herdr_spaces.ensure_supervisor_space(herdr, ws) is not None

    assert herdr.requested("workspace.rename") == []
    assert [c["label"] for c in herdr.requested("workspace.create")] == [herdr_spaces.SUPERVISOR_SPACE]


# AGP-066 (e): przestrzeń Herdr `prod_fw` wskazuje repozytorium zagnieżdżone `<produkt>/<repo>`
def test_agp066_repo_for_label_finds_nested_repository(ws: Path) -> None:
    (ws / "prod" / "prod_fw" / ".git").mkdir(parents=True)
    workspace_repos.clear_cache()
    assert herdr_spaces.repo_for_label("prod_fw", ws) == (ws / "prod" / "prod_fw").resolve()
    assert herdr_spaces.repo_for_label(MR, ws) == (ws / MR).resolve()
    for rejected in ("prod", "prod/prod_fw", "prod\\prod_fw", ".worktrees", herdr_spaces.SUPERVISOR_SPACE):
        assert herdr_spaces.repo_for_label(rejected, ws) is None


# AGP-066 (g): karta worktree repozytorium zagnieżdżonego trafia do przestrzeni nazwanej jak repozytorium
def test_agp066_sync_opens_nested_worktree_in_repository_space(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    _session(herdr, ws)
    (ws / "prod" / "prod_fw" / ".git").mkdir(parents=True)
    (ws / "prod" / ".worktrees" / "prod_fw-PFW-001").mkdir(parents=True)
    workspace_repos.clear_cache()

    assert herdr_supervisor_mod.sync_active_worktrees_to_herdr(ws) == 1
    assert herdr.space_of("PFW-001") == "prod_fw"


def _setup_product(ws: Path, product_id: str = "moj_produkt", repos: tuple[str, ...] = ("repo_a", "repo_b")) -> Path:
    sb = ws / "secound-brain"
    pdir = sb / "01_Projects" / product_id
    pdir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0.0",
        "product": product_id,
        "title": "Produkt Testowy",
        "layout": "flat",
        "root": None,
        "repos": [{"name": r, "key": r.upper()[:3], "domain": "CORE"} for r in repos],
        "contracts": [],
        "epics": [],
        "sprints": [],
    }
    (pdir / "product.json").write_text(json.dumps(manifest), encoding="utf-8")
    for r in repos:
        (ws / r / ".git").mkdir(parents=True, exist_ok=True)
    workspace_repos.clear_cache()
    return pdir


# AGP-072 Wyrocznia (a): karty dwóch repozytoriów produktu w jednej przestrzeni produktu, bez duplikatu przestrzeni
def test_agp072_a_cards_of_product_repos_open_in_same_product_space(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    _setup_product(ws, "moj_produkt", ("repo_a", "repo_b"))
    _session(herdr, ws)

    wt_a = ws / ".worktrees" / "repo_a-RPA-001"
    wt_b = ws / ".worktrees" / "repo_b-RPB-001"
    wt_a.mkdir(parents=True)
    wt_b.mkdir(parents=True)

    assert herdr_workers.herdr_open_worker("RPA-001", wt_a, max_agents=5) is True
    assert herdr_workers.herdr_open_worker("RPB-001", wt_b, max_agents=5) is True

    assert herdr.space_of("RPA-001") == "moj_produkt"
    assert herdr.space_of("RPB-001") == "moj_produkt"
    prod_spaces = [w for w in herdr.workspaces if w["label"] == "moj_produkt"]
    assert len(prod_spaces) == 1


# AGP-072 Wyrocznia (b): repozytorium spoza produktu we własnej przestrzeni
def test_agp072_b_standalone_repo_opens_in_own_space(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    _setup_product(ws, "moj_produkt", ("repo_a", "repo_b"))
    (ws / "repo_standalone" / ".git").mkdir(parents=True)
    _session(herdr, ws)

    wt = ws / ".worktrees" / "repo_standalone-STA-001"
    wt.mkdir(parents=True)

    assert herdr_workers.herdr_open_worker("STA-001", wt, max_agents=5) is True
    assert herdr.space_of("STA-001") == "repo_standalone"


# AGP-072 Wyrocznia (c): przywracanie kart po restarcie do przestrzeni produktu (herdr_supervisor)
def test_agp072_c_sync_active_worktrees_restores_to_product_space(herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None) -> None:
    _setup_product(ws, "moj_produkt", ("repo_a", "repo_b"))
    _session(herdr, ws)

    (ws / ".worktrees" / "repo_a-RPA-010").mkdir(parents=True)
    (ws / ".worktrees" / "repo_b-RPB-020").mkdir(parents=True)
    (ws / ".apcfg" / "daemon_control.json").write_text(
        '{"repositories": {"default": {"execution_mode": "worktree", "max_concurrent_agents": 5}}}', encoding="utf-8"
    )

    assert herdr_supervisor_mod.sync_active_worktrees_to_herdr(ws) == 2
    assert herdr.space_of("RPA-010") == "moj_produkt"
    assert herdr.space_of("RPB-020") == "moj_produkt"


# AGP-072 Wyrocznia (d): Terminal Gita z nazwą repozytorium (git·repo_a) i ignorowanie przez workery
def test_agp072_d_git_terminal_label_contains_repo_and_ignored_by_workers(herdr: FakeHerdrServer, ws: Path) -> None:
    _setup_product(ws, "moj_produkt", ("repo_a", "repo_b"))
    _session(herdr, ws)

    out = herdr_workers.create_terminal_tab(repo=ws / "repo_a")
    assert out["status"] == "ok"
    assert out["name"] == "git·repo_a"
    assert herdr.space_of("git·repo_a") == "moj_produkt"

    from src.agent_limits import list_repo_workers
    assert "git·repo_a" not in list_repo_workers(ws / "repo_a", client=herdr)
    assert not herdr_layout.is_worker_tab("git·repo_a", [{"cwd": str(ws / "repo_a")}])


# AGP-072 Wyrocznia (e): worker_repo dla karty w przestrzeni produktu, z kaflem i bez
def test_agp072_e_worker_repo_in_product_space_with_and_without_tile(ws: Path) -> None:
    _setup_product(ws, "moj_produkt", ("repo_a", "repo_b"))
    from src.agent_limits import worker_repo

    # 1. Z kaflem worktree
    wt_a = ws / ".worktrees" / "repo_a-RPA-001"
    wt_a.mkdir(parents=True, exist_ok=True)
    card_with_tile = {"label": "RPA-001", "space": "moj_produkt", "worktree": str(wt_a)}
    assert worker_repo(card_with_tile, ws) == (ws / "repo_a").resolve()

    # 2. Bez kafla worktree — wyszukiwanie płotu w repozytoriach produktu
    (ws / "repo_b" / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    (ws / "repo_b" / "docs" / "tasks" / "RPB-005.md").write_text("# RPB-005\n", encoding="utf-8")
    card_without_tile = {"label": "RPB-005", "space": "moj_produkt", "worktree": ""}
    assert worker_repo(card_without_tile, ws) == (ws / "repo_b").resolve()


# AGP-087: Niezależne układy per przestrzeń Herdr Spaces i podsumowanie przestrzeni
def test_agp087_herdr_arrange_layout_explicit_workspace_id(herdr: FakeHerdrServer, ws: Path) -> None:
    """AGP-087 Wyrocznia (c): herdr_arrange_layout z jawnym workspace_id rusza wyłącznie kafle wskazanego space."""
    ids = _session(herdr, ws)
    herdr.add_tab(ids["ap"], "AGP-087", f"{ws}/.worktrees/{AP}-AGP-087")
    herdr.add_tab(ids["mr"], "MR-012", f"{ws}/.worktrees/{MR}-MR-012")
    # Fokus ustawiony na inną przestrzeń (monthly_report)
    herdr.focused_ws = ids["mr"]

    ap_panes = {p["pane_id"] for p in herdr.panes if p["workspace_id"] == ids["ap"]}
    mr_panes = {p["pane_id"] for p in herdr.panes if p["workspace_id"] == ids["mr"]}

    # Wywołanie układu ze wskazaniem ids["ap"]
    assert herdr_layout.herdr_arrange_layout(herdr, "tiled", workspace_id=ids["ap"]) is True

    moves = herdr.requested("pane.move")
    assert len(moves) >= 1
    moved_panes = {m["pane_id"] for m in moves}
    assert moved_panes <= ap_panes
    assert not (moved_panes & mr_panes)
    assert all(m["destination"].get("workspace_id", ids["ap"]) == ids["ap"] for m in moves)


def test_agp087_get_workspaces_summary(herdr: FakeHerdrServer, ws: Path) -> None:
    """AGP-087 Wyrocznia (a): get_workspaces_summary poprawnie wylicza stan per przestrzeń."""
    ids = _session(herdr, ws)
    herdr.focused_ws = ids["ap"]
    agents = [
        {"name": "supervisor", "workspace_id": ids["sup"], "space": herdr_spaces.SUPERVISOR_SPACE, "active": False, "pane_count": 1},
        {"name": "AGP-001", "workspace_id": ids["ap"], "space": AP, "active": True, "pane_count": 1},
        {"name": "MR-011", "workspace_id": ids["mr"], "space": MR, "active": False, "pane_count": 1},
    ]
    summary, active_ws = herdr_workers.get_workspaces_summary(agents, client=herdr)
    assert active_ws == ids["ap"]
    assert len(summary) >= 3

    ws_ap = next(w for w in summary if w["workspace_id"] == ids["ap"])
    assert ws_ap["label"] == AP
    assert ws_ap["active"] is True
    assert ws_ap["is_split"] is False
    assert ws_ap["agent_count"] == 1

    # Sprawdzenie fallbacku bez aktywnego klienta Herdr (brak snapshotu)
    class DummyNoSnapshotClient:
        def get_snapshot(self) -> None:
            return None

    fallback_summary, fallback_active = herdr_workers.get_workspaces_summary(agents, client=DummyNoSnapshotClient())
    assert fallback_active == "default"
    assert len(fallback_summary) == 1
    assert fallback_summary[0]["workspace_id"] == "default"


# AGP-128: polecenie z API w nowej karcie Herdr przez pane.send_input + pane.send_keys ["enter"] (bez submit)
def test_agp128_create_terminal_tab_with_workspace_id_submits_with_enter(
    herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None
) -> None:
    """AGP-128 Wyrocznia (i): ścieżka z workspace_id wysyła pane.send_input (bez submit), potem pane.send_keys enter."""
    ids = _session(herdr, ws)

    out = herdr_workers.create_terminal_tab("git-0128", command="echo x", workspace_id=ids["ap"])
    pid = out["pane_id"]

    assert out["status"] == "ok"
    assert out["workspace_id"] == ids["ap"]
    assert [(m, p) for m, p in herdr.requests if p.get("pane_id") == pid] == [
        ("pane.send_input", {"pane_id": pid, "text": "echo x"}),
        ("pane.send_keys", {"pane_id": pid, "keys": ["enter"]}),
    ]
    assert all("submit" not in p for _, p in herdr.requests)


def test_agp128_create_terminal_tab_without_workspace_id_submits_with_enter(
    herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None
) -> None:
    """AGP-128 Wyrocznia (ii): ścieżka open_tab_in_space wysyła pane.send_input (bez submit), potem pane.send_keys enter."""
    _session(herdr, ws)

    out = herdr_workers.create_terminal_tab("git-0128", command="echo x")
    pid = out["pane_id"]

    assert out["status"] == "ok"
    assert out["mode"] == "herdr"
    assert herdr.space_of("git-0128") == AP
    assert [(m, p) for m, p in herdr.requests if p.get("pane_id") == pid] == [
        ("pane.send_input", {"pane_id": pid, "text": "echo x"}),
        ("pane.send_keys", {"pane_id": pid, "keys": ["enter"]}),
    ]
    assert all("submit" not in p for _, p in herdr.requests)


def test_agp128_create_terminal_tab_without_command_sends_no_input(
    herdr: FakeHerdrServer, ws: Path, no_supervisor_start: None
) -> None:
    """AGP-128 Wyrocznia (iii): brak command nie wysyła żądań do panelu nowej karty (obie ścieżki)."""
    ids = _session(herdr, ws)

    out_ws = herdr_workers.create_terminal_tab("git-0128", workspace_id=ids["ap"])
    out_space = herdr_workers.create_terminal_tab("git-0128b")

    assert [(m, p) for m, p in herdr.requests if p.get("pane_id") == out_ws["pane_id"]] == []
    assert [(m, p) for m, p in herdr.requests if p.get("pane_id") == out_space["pane_id"]] == []
    assert all("submit" not in p for _, p in herdr.requests)
