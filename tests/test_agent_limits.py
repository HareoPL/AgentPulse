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
import src.herdr_workers as herdr_workers
import src.launcher as launcher_mod
import src.terminal_bridge as bridge
from src import workspace_repos
from src.agent_limits import can_start, effective_repo_config, get_repo_agent_limit, get_repo_execution_mode, list_repo_workers, worker_repo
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


# AGP-066 (f): karta bez kafla z płotem `prod/prod_fw/docs/tasks/PFW-001.md` liczona do repozytorium zagnieżdżonego
def test_agp066_tab_without_worktree_resolved_by_nested_fence(ws: Path, herdr: FakeHerdr) -> None:
    nested = _make_repo(ws, "prod/prod_fw", ("PFW-001",))
    workspace_repos.clear_cache()
    assert worker_repo({"label": "PFW-001"}, ws) == nested.resolve()

    herdr.add("PFW-001", ws.as_posix())
    assert list_repo_workers(nested) == ["PFW-001"]
    assert list_repo_workers(ws / MR) == []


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


class SpacesClient:
    """Atrapa Herdr z przestrzeniami (AGP-061): snapshot z `workspaces[].label` i `tabs[].workspace_id`."""

    def __init__(self, ws: Path) -> None:
        self.snap: dict[str, Any] = {
            "workspaces": [{"workspace_id": "w1", "label": "Supervisor"}, {"workspace_id": "w2", "label": AP}, {"workspace_id": "w3", "label": MR}],
            "tabs": [
                {"tab_id": "w1:t1", "workspace_id": "w1", "label": "supervisor"},
                {"tab_id": "w3:t2", "workspace_id": "w3", "label": "MR-012"},
            ],
            "panes": [
                {"pane_id": "w1:p1", "tab_id": "w1:t1", "workspace_id": "w1", "cwd": str(ws)},
                {"pane_id": "w3:p2", "tab_id": "w3:t2", "workspace_id": "w3", "cwd": str(ws / MR)},
            ],
            "agents": [],
        }

    def get_snapshot(self) -> dict[str, Any]:
        return self.snap

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        return {"id": req_id, "result": {}}


# (k) AGP-061 (i): repozytorium po przestrzeni karty — bez kafla w .worktrees/ i przy płocie MR-012 w obu repozytoriach
def test_k_worker_repo_resolved_by_space_despite_duplicate_fence(ws: Path, caplog: pytest.LogCaptureFixture) -> None:
    (ws / AP / "docs" / "tasks" / "MR-012.md").write_text("# MR-012\n", encoding="utf-8")
    client = SpacesClient(ws)
    _control(ws, {AP: {"execution_mode": "sequential"}, MR: {"execution_mode": "sequential"}})

    assert list_repo_workers(ws / MR, client=client) == ["MR-012"]
    assert list_repo_workers(ws / AP, client=client) == []
    assert worker_repo({"label": "MR-012", "space": MR}, ws) == (ws / MR).resolve()
    with caplog.at_level(logging.WARNING, logger="agentpulse.agent_limits"):
        assert worker_repo({"label": "MR-012", "space": "Supervisor"}, ws) is None
    assert "2 repozytoriach" in caplog.text


def test_k_worktree_of_other_repository_wins_over_legacy_space(ws: Path) -> None:
    (ws / ".worktrees" / f"{MR}-MR-011").mkdir(parents=True)
    worker = {"label": "MR-011", "space": AP, "worktree": _wt(ws, MR, "MR-011")}
    assert worker_repo(worker, ws) == (ws / MR).resolve()


# (l) AGP-061 (j): łatka na modułach docelowych (nie na fasadzie) zmienia wynik snapshot_workers
def test_l_snapshot_workers_uses_target_modules(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.herdr_layout as herdr_layout_mod
    import src.herdr_workers as herdr_workers_mod
    from src.agent_limits import snapshot_workers

    client = SpacesClient(ws)
    sentinel = [{"tab_id": "w9:t9", "label": "AGP-999", "ticket": "AGP-999", "worktree": "", "space": AP}]
    monkeypatch.setattr(herdr_workers_mod, "_live_herdr_client", lambda: client)
    monkeypatch.setattr(herdr_layout_mod, "repair_herdr_tab_labels", lambda c: None)
    monkeypatch.setattr(herdr_layout_mod, "worker_tabs_from_snapshot", lambda snap: list(sentinel))
    assert snapshot_workers() == sentinel

    monkeypatch.setattr(herdr_workers_mod, "_live_herdr_client", lambda: None)
    monkeypatch.setattr(herdr_layout_mod, "herdr_list_terminals", lambda: [{"name": "AGP-998", "cwd": str(ws)}])
    assert [w["label"] for w in snapshot_workers()] == ["AGP-998"]


# (m) AGP-074: tryb repozytorium z tej samej reguły co limit — repozytorium bazowe także dla ścieżki worktree
@pytest.mark.parametrize(
    ("entry", "mode", "limit"),
    [(None, "sequential", 1), ({"execution_mode": "worktree", "max_concurrent_agents": 3}, "worktree", 3),
     ({"execution_mode": "SEQUENTIAL", "max_concurrent_agents": 3}, "sequential", 1)],
)
def test_m_execution_mode_follows_limit_rule(ws: Path, entry: dict[str, Any] | None, mode: str, limit: int) -> None:
    _control(ws, {AP: entry} if entry else {})
    wt = ws / ".worktrees" / f"{AP}-AGP-040"
    _git(ws / AP, "worktree", "add", "-b", "feat/AGP-040-x", str(wt), "main")

    assert get_repo_execution_mode(ws / AP) == mode == get_repo_execution_mode(wt)
    assert get_repo_agent_limit(ws / AP) == limit


# --- AGP-079: rezerwacje miejsc w limicie (LaunchSlots), treść 409 i pole agent_slots -------------------------
from src.agent_limits import RESERVATION_TTL_S, LaunchSlots, agent_limit_message, agent_slots  # noqa: E402


class FakeClock:
    """Wstrzykiwany zegar monotoniczny rezerwacji (bez realnego czekania)."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_agp079_reservation_counts_other_tickets_of_same_base_repo(tmp_path: Path) -> None:
    ap, mr = tmp_path / AP, tmp_path / MR
    ap.mkdir()
    mr.mkdir()
    slots = LaunchSlots(clock=FakeClock())
    first = slots.try_reserve(ap, "AGP-901", 2, lambda: [])
    assert first.reservation is not None
    assert slots.try_reserve(mr, "MR-001", 1, lambda: []).reservation is not None, "rezerwacja innego repozytorium nie liczy się"
    second = slots.try_reserve(ap, "AGP-902", 2, lambda: ["AGP-900"])
    assert second.reservation is None and second.cards == ["AGP-900"] and second.starting == ["AGP-901"]

    slots.release(first.reservation)
    assert slots.try_reserve(ap, "AGP-902", 2, lambda: ["AGP-900"]).reservation is not None


# (c) rezerwacja starsza niż 120 s (wstrzyknięty zegar) nie blokuje i daje WARNING z ticketem i wiekiem
def test_agp079_c_expired_reservation_does_not_block_and_warns(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo = tmp_path / AP
    repo.mkdir()
    clock = FakeClock()
    slots = LaunchSlots(clock=clock)
    assert RESERVATION_TTL_S == 120.0
    assert slots.try_reserve(repo, "AGP-901", 1, lambda: []).reservation is not None

    clock.now += RESERVATION_TTL_S
    assert slots.try_reserve(repo, "AGP-902", 1, lambda: []).reservation is None, "równo 120 s — jeszcze się liczy"

    clock.now += 1.0
    with caplog.at_level(logging.WARNING, logger="agentpulse.agent_limits"):
        check = slots.try_reserve(repo, "AGP-902", 1, lambda: [])
    assert check.reservation is not None and check.starting == []
    assert any("AGP-901" in r.getMessage() and "121 s" in r.getMessage() for r in caplog.records if r.levelno == logging.WARNING)


def test_agp079_agent_limit_message_mentions_starting_launches() -> None:
    assert "(1/1) dla AgentPulse: AGP-900 —" in agent_limit_message(AP, ["AGP-900"], 1)
    msg = agent_limit_message(AP, ["AGP-080"], 2, ["AGP-081"])
    assert "(2/2, w tym 1 uruchamiane: AGP-081) dla AgentPulse: AGP-080, AGP-081 —" in msg


def test_agp079_agent_slots_counts_cards_and_reservations(ws: Path) -> None:
    repo = ws / AP
    (ws / ".apcfg").mkdir(exist_ok=True)
    control = {"repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 3}}}
    slots = LaunchSlots(clock=FakeClock())
    workers = [{"label": "AGP-901", "ticket": "AGP-901", "space": AP, "worktree": ""}, {"label": "git-0001", "space": AP}]
    assert slots.try_reserve(repo, "AGP-902", 3, lambda: []).reservation is not None
    assert slots.try_reserve(repo, "AGP-901", 3, lambda: []).reservation is not None  # karta już jest — liczy się raz

    assert agent_slots(repo, control, workers, slots) == {"limit": 3, "used": 1, "starting": 1}
    assert agent_slots(repo, {}, [], slots) == {"limit": 1, "used": 0, "starting": 2}
    assert agent_slots(repo, control, None, slots) is None, "Herdr niedostępny ⇒ null"


def _control_full(ws: Path, config: dict[str, Any]) -> None:
    data = {"mode": "manual", **config}
    (ws / ".apcfg" / "daemon_control.json").write_text(json.dumps(data), encoding="utf-8")


def _setup_product_limits(ws: Path, product_id: str = "prod_x", repos: tuple[str, ...] = (AP, MR)) -> None:
    sb = ws / "secound-brain"
    pdir = sb / "01_Projects" / product_id
    pdir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": "1.0.0",
        "product": product_id,
        "title": "Produkt X",
        "layout": "flat",
        "root": None,
        "repos": [{"name": r, "key": r[:3].upper(), "domain": "CORE"} for r in repos],
        "contracts": [],
        "epics": [],
        "sprints": [],
    }
    (pdir / "product.json").write_text(json.dumps(manifest), encoding="utf-8")
    workspace_repos.clear_cache()


# AGP-072 Wyrocznia (f): WIP produktu 2 → trzecia karta w innym repozytorium produktu dostaje 409 agent_limit z poziomem „produkt”
def test_agp072_f_product_wip_exceeded_blocks_with_level_produkt(ws: Path, herdr: FakeHerdr, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_product_limits(ws, "prod_x", (AP, MR))
    _control_full(ws, {
        "products": {"prod_x": {"enabled": True, "max_concurrent_agents": 2}},
        "repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 5}, MR: {"execution_mode": "worktree", "max_concurrent_agents": 5}},
    })
    herdr.add("AGP-001", _wt(ws, AP, "AGP-001"))
    herdr.add("AGP-002", _wt(ws, AP, "AGP-002"))
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_workers, "_live_herdr_client", lambda: herdr)

    decision = can_start(ws / MR, ticket="MR-001", client=herdr)
    assert decision.allowed is False
    assert decision.level == "produkt"
    assert decision.product_limit == 2
    assert "produkt" in decision.message.lower()

    with pytest.raises(TaskBlockedError) as exc_info:
        launcher_mod.reserve_launch_slot(ws / MR, "MR-001")
    assert exc_info.value.reason == "agent_limit"
    assert "produkt" in str(exc_info.value).lower()


# AGP-072 Wyrocznia (g): limit repozytorium 1 przy WIP 3 → druga karta w tym repozytorium dostaje 409 z poziomem „repozytorium”, a start w innym przechodzi
def test_agp072_g_repo_limit_blocks_with_level_repozytorium_while_other_repo_passes(ws: Path, herdr: FakeHerdr) -> None:
    _setup_product_limits(ws, "prod_x", (AP, MR))
    _control_full(ws, {
        "products": {"prod_x": {"enabled": True, "max_concurrent_agents": 3}},
        "repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 1}, MR: {"execution_mode": "worktree", "max_concurrent_agents": 5}},
    })
    herdr.add("AGP-001", _wt(ws, AP, "AGP-001"))

    dec_ap = can_start(ws / AP, ticket="AGP-002", client=herdr)
    assert dec_ap.allowed is False
    assert dec_ap.level == "repozytorium"
    assert dec_ap.repo_limit == 1

    dec_mr = can_start(ws / MR, ticket="MR-001", client=herdr)
    assert dec_mr.allowed is True


# AGP-072 Wyrocznia (h): brak wpisu products → zachowanie jak dziś
def test_agp072_h_absence_of_products_entry_preserves_legacy_repo_limits(ws: Path, herdr: FakeHerdr) -> None:
    _setup_product_limits(ws, "prod_x", (AP, MR))
    _control_full(ws, {
        "repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 2}, MR: {"execution_mode": "worktree", "max_concurrent_agents": 2}},
    })
    herdr.add("AGP-001", _wt(ws, AP, "AGP-001"))
    herdr.add("AGP-002", _wt(ws, AP, "AGP-002"))

    assert can_start(ws / AP, ticket="AGP-003", client=herdr).allowed is False
    assert can_start(ws / MR, ticket="MR-001", client=herdr).allowed is True


# AGP-072 Wyrocznia (i): ta sama decyzja w launcherze, _herdr_open_worker_locked, sync_active_worktrees_to_herdr i demonie
def test_agp072_i_same_decision_across_launcher_workers_sync_and_daemon(ws: Path, herdr: FakeHerdr, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_product_limits(ws, "prod_x", (AP, MR))
    _control_full(ws, {
        "products": {"prod_x": {"enabled": True, "max_concurrent_agents": 1}},
        "repositories": {AP: {"execution_mode": "worktree", "max_concurrent_agents": 5}, MR: {"execution_mode": "worktree", "max_concurrent_agents": 5}},
    })
    herdr.add("AGP-001", _wt(ws, AP, "AGP-001"))
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_workers, "_live_herdr_client", lambda: herdr)

    # 1. can_start
    dec = can_start(ws / MR, ticket="MR-001", client=herdr)
    assert dec.allowed is False
    assert dec.level == "produkt"

    # 2. launcher
    with pytest.raises(TaskBlockedError) as exc:
        launcher_mod.reserve_launch_slot(ws / MR, "MR-001")
    assert exc.value.reason == "agent_limit"
    assert "produkt" in str(exc.value).lower()

    # 3. _herdr_open_worker_locked / herdr_open_worker
    wt_mr = ws / ".worktrees" / f"{MR}-MR-001"
    wt_mr.mkdir(parents=True, exist_ok=True)
    assert herdr_workers.herdr_open_worker("MR-001", wt_mr) is False

    # 4. sync_active_worktrees_to_herdr
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: herdr)
    monkeypatch.setattr(herdr_supervisor_mod, "ensure_herdr_supervisor", lambda *a, **k: True)
    assert herdr_supervisor_mod.sync_active_worktrees_to_herdr(ws) == 0


# AGP-092 (m): karty `<TICKET>` i `<TICKET>-qa` zajmują jeden slot limitu (repozytorium)
def test_agp092_m_executor_and_reviewer_cards_share_one_slot(ws: Path, herdr: FakeHerdr, monkeypatch: pytest.MonkeyPatch) -> None:
    _control(ws, {AP: {"execution_mode": "worktree", "max_concurrent_agents": 2}})
    herdr.add("AGP-039", _wt(ws, AP, "AGP-039"))
    herdr.add("AGP-039-qa", _wt(ws, AP, "AGP-039"))
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_workers, "_live_herdr_client", lambda: herdr)

    assert list_repo_workers(ws / AP, client=herdr) == ["AGP-039"]
    decision = can_start(ws / AP, ticket="AGP-040", client=herdr)
    assert decision.allowed is True, "dwie karty jednego zadania to 1/2, nie 2/2"


def test_agp092_m_second_task_still_counts_and_qa_start_excludes_own_executor(ws: Path, herdr: FakeHerdr, monkeypatch: pytest.MonkeyPatch) -> None:
    _control(ws, {})
    herdr.add("AGP-039", _wt(ws, AP, "AGP-039"))
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_workers, "_live_herdr_client", lambda: herdr)

    assert can_start(ws / AP, ticket="AGP-040", client=herdr).allowed is False, "inne zadanie przy limicie 1 nadal blokuje"
    assert can_start(ws / AP, ticket="AGP-039-qa", client=herdr).allowed is True, "karta -qa nie liczy własnej karty wykonawcy"
    assert can_start(ws / AP, ticket="AGP-039", client=herdr).allowed is True
