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


# AGP-092 (m): karta recenzenta `<TICKET>-qa` w worktree `<TICKET>` nie traci etykiety i nie myli się z kartą wykonawcy
WT_201 = "/workspace/.worktrees/repo-AGP-201"


def _two_cards(fake: FakeHerdr) -> None:
    fake.tabs += [_tab("t5", "AGP-201"), _tab("t6", "AGP-201-qa")]
    fake.panes += [_pane("t5", WT_201), _pane("t6", WT_201)]


def test_agp092_m_repair_keeps_qa_label(fake: FakeHerdr) -> None:
    _two_cards(fake)
    bridge.repair_herdr_tab_labels(fake)
    assert [t["label"] for t in fake.tabs if t["tab_id"] in ("t5", "t6")] == ["AGP-201", "AGP-201-qa"]
    assert all(r["tab_id"] not in ("t5", "t6") for r in fake.methods("tab.rename"))


def test_agp092_m_infer_pane_label_keeps_qa_label_also_after_merge(fake: FakeHerdr) -> None:
    import src.herdr_layout as layout

    _two_cards(fake)
    tabs_by_id = {t["tab_id"]: t for t in fake.tabs}
    counts = {t["tab_id"]: 1 for t in fake.tabs}
    qa_pane = next(p for p in fake.panes if p["tab_id"] == "t6")
    assert layout._infer_pane_label(qa_pane, tabs_by_id, counts) == "AGP-201-qa"
    assert layout._infer_pane_label(next(p for p in fake.panes if p["tab_id"] == "t5"), tabs_by_id, counts) == "AGP-201"
    # po `herdr_arrange_layout` kafel stoi w karcie o innej etykiecie, ale pamięć kafla pamięta `-qa`
    tabs_by_id["t6"] = _tab("t6", "supervisor")
    assert layout._infer_pane_label(qa_pane, tabs_by_id, counts) == "AGP-201-qa"


def test_agp092_m_find_worker_tab_does_not_mix_executor_and_reviewer_cards(fake: FakeHerdr) -> None:
    _two_cards(fake)
    snap = fake.get_snapshot()
    assert bridge.find_worker_tab(snap, "AGP-201", WT_201) == "t5"
    assert bridge.find_worker_tab(snap, "AGP-201-qa", WT_201) == "t6"
    only_qa = {"tabs": [_tab("t6", "AGP-201-qa")], "panes": [_pane("t6", WT_201)]}
    assert bridge.find_worker_tab(only_qa, "AGP-201", WT_201) is None, "relaunch wykonawcy nie trafia do karty recenzenta"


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


# --- AGP-080: start agenta trafia do karty zadania, a karta z bezczynną powłoką nie jest działającym agentem ---
#
# Wyrocznia: diagnoza SB-016 z płotu `docs/tasks/AGP-080.md` (2026-11-09): pierwsza w procesie synchronizacja kart
# otwierała dla startowanego worktree Terminal Gita z banerem, a start robił na nim tylko `tab.focus`. Atrapa
# `FakeHerdrServer` (AGP-061, kształt Herdr 0.9.5) dostaje `pane.process_info` w kształcie, który czyta Zarządca.

from src import herdr_spaces as herdr_spaces_mod  # noqa: E402
from src import herdr_workers as herdr_workers_mod  # noqa: E402
import src.herdr_supervisor as herdr_supervisor_mod  # noqa: E402
from src.agent_command import in_task_dir  # noqa: E402
from tests.test_herdr_spaces import AP, FakeHerdrServer, _setup_product  # noqa: E402

AGENT_CMD = "claude 'Zrealizuj zadanie AGP-801'"
CLAUDE_FG: list[dict[str, Any]] = [{"name": "node", "cmdline": ["node", "/usr/local/bin/claude"]}]
SYNC_MARK = "__worktrees_synced__"
BANNER = "TERMINAL GITA — WORKER TASKA"


class ProcessHerdr(FakeHerdrServer):
    """`FakeHerdrServer` + `pane.process_info`: panel bez wpisu w `foreground` ma na pierwszym planie samo `bash`."""

    def __init__(self) -> None:
        super().__init__()
        self.foreground: dict[str, list[dict[str, Any]]] = {}

    def _pane_process_info(self, params: dict[str, Any]) -> dict[str, Any]:
        fg = self.foreground.get(str(params.get("pane_id")), [{"name": "bash"}])
        return {"type": "process_info", "process_info": {"foreground_processes": fg}}

    def pane_of(self, label: str) -> str:
        tab_id = next(t["tab_id"] for t in self.tabs if t["label"] == label)
        return next(p["pane_id"] for p in self.panes if p["tab_id"] == tab_id)

    def inputs(self, pane_id: str) -> list[str]:
        return [p["text"] for p in self.requested("pane.send_input") if p["pane_id"] == pane_id]


@pytest.fixture
def ws80(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "workspace"
    (root / AP / ".git").mkdir(parents=True)
    (root / ".apcfg").mkdir()
    (root / ".apcfg" / "daemon_control.json").write_text(
        '{"repositories": {"default": {"execution_mode": "worktree", "max_concurrent_agents": 5}}}', encoding="utf-8"
    )
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(root))
    return root


@pytest.fixture
def srv(monkeypatch: pytest.MonkeyPatch, ws80: Path) -> ProcessHerdr:
    """Nowy proces serwera: znacznik synchronizacji wyczyszczony, w Herdr tylko karta Zarządcy."""
    server = ProcessHerdr()
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: server)
    monkeypatch.setattr(herdr_supervisor_mod, "_resolve_supervisor_agent_cmd", lambda ws: "echo zarzadca")
    monkeypatch.setattr(herdr_supervisor_mod, "_SUPERVISOR_BOOTSTRAPPED_PANES", set())
    bridge._PANE_TAB_LABELS.clear()
    sup = server.add_space(herdr_spaces_mod.SUPERVISOR_SPACE)
    server.add_tab(sup, "supervisor", str(ws80))
    return server


def _task_worktree(ws: Path, ticket: str) -> Path:
    wt = ws / ".worktrees" / f"{AP}-{ticket}"
    wt.mkdir(parents=True)
    return wt


# (a) SB-016: pierwszy start w nowym procesie, worktree już istnieje ⇒ polecenie agenta w karcie, bez banera
def test_agp080_a_first_launch_after_restart_sends_agent_not_git_banner(srv: ProcessHerdr, ws80: Path) -> None:
    wt = _task_worktree(ws80, "AGP-801")

    assert herdr_workers_mod.herdr_open_worker("AGP-801", wt, command=AGENT_CMD, max_agents=5) is True

    assert SYNC_MARK in herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES, "synchronizacja kart musiała się odbyć"
    assert [t["label"] for t in srv.tabs].count("AGP-801") == 1
    assert srv.inputs(srv.pane_of("AGP-801")) == [in_task_dir(AGENT_CMD, wt)]
    assert herdr_supervisor_mod._STARTING_WORKTREES == set(), "oznaczenie startu zwolnione po wyniku"


# (b) AGP-066 bez regresji: ten sam przebieg synchronizacji otwiera karty innych worktree bez karty
def test_agp080_b_sync_still_reopens_other_worktrees(srv: ProcessHerdr, ws80: Path) -> None:
    wt = _task_worktree(ws80, "AGP-801")
    _task_worktree(ws80, "AGP-802")

    assert herdr_workers_mod.herdr_open_worker("AGP-801", wt, command=AGENT_CMD, max_agents=5) is True

    other = srv.inputs(srv.pane_of("AGP-802"))
    assert len(other) == 1 and BANNER in other[0]
    assert srv.inputs(srv.pane_of("AGP-801")) == [in_task_dir(AGENT_CMD, wt)]
    assert herdr_supervisor_mod.sync_active_worktrees_to_herdr(ws80, skip_paths=[wt]) == 0


def test_agp080_b_sync_skip_paths_leaves_starting_worktree_without_tab(srv: ProcessHerdr, ws80: Path) -> None:
    wt = _task_worktree(ws80, "AGP-801")
    _task_worktree(ws80, "AGP-802")

    assert herdr_supervisor_mod.sync_active_worktrees_to_herdr(ws80, skip_paths=[wt]) == 1
    assert {t["label"] for t in srv.tabs} >= {"AGP-802"} and "AGP-801" not in {t["label"] for t in srv.tabs}


# (c) istniejąca karta z bezczynną powłoką ⇒ polecenie agenta do tej karty, bez drugiej karty
def test_agp080_c_idle_shell_tab_gets_agent_command(srv: ProcessHerdr, ws80: Path) -> None:
    wt = _task_worktree(ws80, "AGP-801")
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    tab_id, pane_id = srv.add_tab(srv.add_space(AP), "AGP-801", str(wt.resolve()))

    assert herdr_workers_mod.herdr_focus_task_tab("AGP-801", wt) is False, "bezczynna powłoka to nie działający agent"
    assert herdr_workers_mod.herdr_open_worker("AGP-801", wt, command=AGENT_CMD, max_agents=5) is True

    assert srv.requested("tab.create") == []
    assert srv.inputs(pane_id) == [in_task_dir(AGENT_CMD, wt)]
    assert srv.requested("tab.focus")[-1] == {"tab_id": tab_id}


# (d) karta z działającym agentem ⇒ tylko fokus, bez drugiego polecenia
def test_agp080_d_running_agent_tab_only_focus(srv: ProcessHerdr, ws80: Path) -> None:
    wt = _task_worktree(ws80, "AGP-801")
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    tab_id, pane_id = srv.add_tab(srv.add_space(AP), "AGP-801", str(wt.resolve()))
    srv.foreground[pane_id] = CLAUDE_FG

    assert herdr_workers_mod.herdr_focus_task_tab("AGP-801", wt) is True
    assert herdr_workers_mod.herdr_open_worker("AGP-801", wt, command=AGENT_CMD, max_agents=5) is True

    assert srv.inputs(pane_id) == []
    assert srv.requested("tab.create") == []
    assert srv.requested("tab.focus") == [{"tab_id": tab_id}, {"tab_id": tab_id}]


# (d) stan procesów nieznany (Herdr bez `process_info`) albo inny program na pierwszym planie ⇒ karty nie ruszamy
@pytest.mark.parametrize("foreground", [None, [{"name": "bash"}, {"name": "tig"}], [{"name": "vim"}]])
def test_agp080_d_unknown_or_busy_pane_is_not_idle(srv: ProcessHerdr, ws80: Path, foreground: Any) -> None:
    wt = _task_worktree(ws80, "AGP-801")
    tab_id, pane_id = srv.add_tab(srv.add_space(AP), "AGP-801", str(wt.resolve()))
    if foreground is None:
        srv._pane_process_info = lambda params: {"type": "ok"}  # type: ignore[method-assign]
    else:
        srv.foreground[pane_id] = foreground

    assert herdr_supervisor_mod.idle_shell_pane(srv, srv.get_snapshot(), tab_id) is None
    assert herdr_workers_mod.herdr_focus_task_tab("AGP-801", wt) is True


# (e) `/api/terminal/agents`: karta zadania z samą powłoką nie jest agentem, karta z agentem jest
def test_agp080_e_agents_list_skips_idle_worker_tabs(srv: ProcessHerdr, ws80: Path) -> None:
    space = srv.add_space(AP)
    _, idle_pane = srv.add_tab(space, "AGP-801", str(_task_worktree(ws80, "AGP-801").resolve()))
    _, busy_pane = srv.add_tab(space, "AGP-802", str(_task_worktree(ws80, "AGP-802").resolve()))
    srv.foreground[busy_pane] = CLAUDE_FG

    names = [a["name"] for a in bridge.get_active_agents_list()]

    assert "AGP-802" in names and "supervisor" in names
    assert "AGP-801" not in names


# AGP-199: pole `agent` wpisu listy — nazwa narzędzia z migawki dla karty z agentem, `None` dla karty z samą powłoką
# (karta spoza `.worktrees`, bo bezczynne karty workerów lista pomija); pozycje zgodne ze schematem kontraktu
def test_agp199_agents_list_names_agent_of_primary_pane(srv: ProcessHerdr, ws80: Path) -> None:
    import json

    import jsonschema

    schema_path = Path(__file__).resolve().parents[1] / "contracts" / "pulse-api.schema.json"
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    items = schema["$defs"]["terminal_agents_response"]["properties"]["agents"]["items"]
    item_schema = {**items, "$defs": schema["$defs"]}
    next(p for p in srv.panes if p["pane_id"] == srv.pane_of("supervisor"))["agent"] = "claude"
    srv.add_tab(srv.add_space(AP), "git·AgentPulse", str((ws80 / AP).resolve()))

    by_name = {a["name"]: a for a in bridge.get_active_agents_list()}

    assert by_name["supervisor"]["agent"] == "claude"
    assert "agent" in by_name["git·AgentPulse"] and by_name["git·AgentPulse"]["agent"] is None
    for item in by_name.values():
        jsonschema.validate(item, item_schema)


# AGP-116: przebieg startu AGP-118 — w Herdr brak przestrzeni produktu, więc karta główna nowej przestrzeni
# ma katalog przestrzeni (korzeń workspace), a nie drzewo zadania; katalog agenta ustala `cd` w poleceniu
def test_agp116_first_worker_in_new_space_starts_in_task_tree(srv: ProcessHerdr, ws80: Path) -> None:
    _setup_product(ws80, "ekosystem", (AP,))
    wt = _task_worktree(ws80, "AGP-801")

    assert herdr_workers_mod.herdr_open_worker("AGP-801", wt, command=AGENT_CMD) is True

    created = [c for c in srv.requested("workspace.create") if c["label"] == "ekosystem"]
    assert [c["cwd"] for c in created] == [str(ws80.resolve())]
    assert created[0]["cwd"] != str(wt.resolve()), "przyczyna: przestrzeń startuje poza drzewem zadania"
    assert [c for c in srv.requested("tab.create") if c["label"] == "AGP-801"] == []
    assert srv.inputs(srv.pane_of("AGP-801")) == [in_task_dir(AGENT_CMD, wt)]


# --- AGP-055: reset sesji Zarządcy, nowa sesja po nieudanym wznowieniu, ochrona kafla Zarządcy po etykiecie ---
#
# Wyrocznia: płot `docs/tasks/AGP-055.md` (decyzja 9.9, „Stan obecny” p. 2–4) i pomiar 2026-11-07 przy odbiorze AGP-038:
# `claude --resume <id>` dla sesji bez wiadomości kończy się „No conversation found”, a w karcie zostaje powłoka.

import json  # noqa: E402
import urllib.request  # noqa: E402

from tests.test_server import test_server  # noqa: E402,F401  fixture serwera HTTP

NO_CONVERSATION_SCREEN = "$ claude --resume 5d1c0f4e\nNo conversation found with session ID: 5d1c0f4e\n$ "


def _post(url: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _sup_pane(srv: ProcessHerdr) -> str:
    return srv.pane_of("supervisor")


def _closing_panes(srv: ProcessHerdr) -> None:
    """`pane.close` naprawdę zamyka kafel, a ostatni kafel zamyka kartę (kształt Herdr 0.9.5)."""

    def close(params: dict[str, Any]) -> dict[str, Any]:
        pane = next((p for p in srv.panes if p["pane_id"] == params.get("pane_id")), None)
        if pane is not None:
            srv.panes.remove(pane)
            if not any(p["tab_id"] == pane["tab_id"] for p in srv.panes):
                srv.tabs = [t for t in srv.tabs if t["tab_id"] != pane["tab_id"]]
        return {"type": "ok"}

    srv._pane_close = close  # type: ignore[attr-defined]


# (d) POST /api/herdr/supervisor/reset: nowa karta w `Supervisor` przed zamknięciem starej, worker nietknięty
def test_agp055_d_reset_endpoint_replaces_supervisor_and_leaves_workers(srv: ProcessHerdr, ws80: Path, test_server: dict[str, Any]) -> None:  # noqa: F811
    _closing_panes(srv)
    old_pane = _sup_pane(srv)
    _, worker_pane = srv.add_tab(srv.add_space(AP), "AGP-801", str(_task_worktree(ws80, "AGP-801").resolve()))
    srv.foreground[worker_pane] = CLAUDE_FG

    code, body = _post(f"{test_server['url']}/api/herdr/supervisor/reset")

    assert code == 200 and body["status"] == "ok"
    methods = [m for m, _ in srv.requests]
    assert methods.index("tab.create") < methods.index("pane.close"), "nowa karta powstaje przed zamknięciem starej"
    assert srv.requested("pane.close") == [{"pane_id": old_pane}]
    new_pane = _sup_pane(srv)
    assert new_pane != old_pane and srv.space_of("supervisor") == herdr_spaces_mod.SUPERVISOR_SPACE
    assert srv.inputs(new_pane) == ["echo zarzadca"]
    assert srv.inputs(worker_pane) == [] and srv.requested("tab.close") == []
    assert worker_pane in {p["pane_id"] for p in srv.panes}


def test_agp055_d_reset_endpoint_reports_herdr_failure(srv: ProcessHerdr, test_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.setattr(srv, "is_socket_available", lambda: False)
    monkeypatch.setattr(herdr_supervisor_mod.time, "sleep", lambda _s: None)

    code, body = _post(f"{test_server['url']}/api/herdr/supervisor/reset")

    assert code == 503 and body["status"] == "error" and "Gniazdo Herdr" in body["message"]


# (e) bezczynna powłoka z ekranem „No conversation found” (wiele linii) ⇒ polecenie startowe raz na kafel
def test_agp055_e_failed_resume_shell_gets_start_command_once(srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(srv, "read_terminal_output", lambda name, lines=25: NO_CONVERSATION_SCREEN)
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    assert len(NO_CONVERSATION_SCREEN.splitlines()) > 2

    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True

    assert srv.inputs(_sup_pane(srv)) == ["echo zarzadca"]


# (f) kafel z działającym claude w `<ws>/.apcfg/supervisor` nie dostaje polecenia ani zastąpienia (AGP-055, AGP-123)
def test_agp055_f_running_agent_supervisor_gets_no_command(
    srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(herdr_supervisor_mod, "_expected_supervisor_tool", lambda ws: "claude")
    monkeypatch.setattr(srv, "read_terminal_output", lambda name, lines=25: NO_CONVERSATION_SCREEN)
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    sup_dir = (ws80 / ".apcfg" / "supervisor").resolve().as_posix()
    pane_id = _sup_pane(srv)
    pane = next(p for p in srv.panes if p["pane_id"] == pane_id)
    pane["foreground_cwd"] = sup_dir
    srv.foreground[pane_id] = CLAUDE_FG

    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True

    assert srv.inputs(pane_id) == [] and srv.requested("tab.create") == []


# AGP-123 (d): claude w innym katalogu ⇒ zastąpiony, drugie wywołanie po zastąpieniu nie tworzy kolejnej karty
def test_agp123_d_running_claude_in_wrong_cwd_is_replaced_once(
    srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _closing_panes(srv)
    monkeypatch.setattr(herdr_supervisor_mod, "_expected_supervisor_tool", lambda ws: "claude")
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    sup_dir = (ws80 / ".apcfg" / "supervisor").resolve()
    sup_dir.mkdir(parents=True, exist_ok=True)
    old_pane = _sup_pane(srv)
    pane = next(p for p in srv.panes if p["pane_id"] == old_pane)
    pane["foreground_cwd"] = f"{(ws80 / 'secound-brain').resolve().as_posix()} (deleted)"
    srv.foreground[old_pane] = CLAUDE_FG

    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert len(srv.requested("tab.create")) == 1
    assert srv.requested("pane.close") == [{"pane_id": old_pane}]
    new_pane = _sup_pane(srv)
    assert new_pane != old_pane
    assert next(p for p in srv.panes if p["pane_id"] == new_pane)["foreground_cwd"] == sup_dir.as_posix()

    srv.foreground[new_pane] = CLAUDE_FG
    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert len(srv.requested("tab.create")) == 1


# AGP-123 (d): claude bez foreground_cwd i cwd ⇒ bez zmian; działający agy ⇒ zastąpiony
def test_agp123_d_running_claude_without_cwd_kept_and_agy_replaced(
    srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _closing_panes(srv)
    monkeypatch.setattr(herdr_supervisor_mod, "_expected_supervisor_tool", lambda ws: "claude")
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    pane_id = _sup_pane(srv)
    pane = next(p for p in srv.panes if p["pane_id"] == pane_id)
    pane.pop("foreground_cwd", None)
    pane["cwd"] = ""
    srv.foreground[pane_id] = CLAUDE_FG

    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert srv.requested("tab.create") == [] and srv.inputs(pane_id) == []

    srv.foreground[pane_id] = [{"name": "agy", "cmdline": "agy --conversation 7f3a"}]
    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert len(srv.requested("tab.create")) == 1 and srv.requested("pane.close") == [{"pane_id": pane_id}]


def test_agp123_d_empty_foreground_cwd_falls_back_to_pane_cwd(
    srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _closing_panes(srv)
    monkeypatch.setattr(herdr_supervisor_mod, "_expected_supervisor_tool", lambda ws: "claude")
    herdr_supervisor_mod._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    sup_dir = (ws80 / ".apcfg" / "supervisor").resolve()
    sup_dir.mkdir(parents=True, exist_ok=True)
    pane_id = _sup_pane(srv)
    pane = next(p for p in srv.panes if p["pane_id"] == pane_id)
    pane["foreground_cwd"] = ""
    pane["cwd"] = sup_dir.as_posix()
    srv.foreground[pane_id] = CLAUDE_FG

    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert srv.requested("tab.create") == []

    pane["cwd"] = ws80.resolve().as_posix()
    assert herdr_supervisor_mod.ensure_herdr_supervisor(ws80) is True
    assert len(srv.requested("tab.create")) == 1 and srv.requested("pane.close") == [{"pane_id": pane_id}]


# (g) sprzątanie chroni kafel Zarządcy po etykiecie, a nie kafel `idx == 0`
def test_agp055_g_cleanup_protects_supervisor_by_label_not_position(ws80: Path) -> None:
    client = ProcessHerdr()
    _, deleted_pane = client.add_tab(client.add_space(AP), "AGP-801", f"{ws80}/.worktrees/{AP}-AGP-801 (deleted)")
    _, stray_pane = client.add_tab(client.add_space("monthly_report"), "supervisor", "/tmp/pytest-of-root/pytest-3/x")
    _, sup_pane = client.add_tab(client.add_space(herdr_spaces_mod.SUPERVISOR_SPACE), "supervisor", "/tmp/pytest-of-root/pytest-3/ws")
    assert client.get_snapshot()["panes"][0]["pane_id"] == deleted_pane, "kafel z „(deleted)” jest pierwszy (idx == 0)"

    closed = herdr_supervisor_mod.cleanup_orphaned_herdr_panes(client)

    assert closed == 2
    assert {p["pane_id"] for p in client.requested("pane.close")} == {deleted_pane, stray_pane}
    assert sup_pane in {p["pane_id"] for p in client.panes}
