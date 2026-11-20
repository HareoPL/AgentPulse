"""Testy startu Planisty w karcie Herdr `planner` (AGP-045, wyrocznia a–b)."""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

from src import herdr_ops, planner_launch
from src.planner_launch import (
    PLANNER_STARTING_S,
    PLANNER_TAB,
    PlannerBusyError,
    PlannerTerminalUnavailableError,
    launch_planner_cli,
    planner_tab_idle_pane,
)


@pytest.fixture(autouse=True)
def _reset_recent_launches(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(planner_launch, "_RECENT_LAUNCHES", {})


@pytest.fixture()
def planner_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    sb = tmp_path / "secound-brain"
    repo = tmp_path / "AgentPulse"
    sb.mkdir()
    repo.mkdir()
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/local/bin/{cmd}" if cmd in ("claude", "agy") else None)
    return sb, repo


class FakeHerdrClient:
    """Atrapa `PlannerHerdrClient` z konfigurowalną migawką, `pane.process_info` i zapisem wywołań."""

    def __init__(
        self,
        *,
        workspaces: list[dict[str, Any]] | None = None,
        tabs: list[dict[str, Any]] | None = None,
        panes: list[dict[str, Any]] | None = None,
        process_info: dict[str, Any] | None = None,
        create_result: Any = "auto",
    ) -> None:
        self.workspaces = list(workspaces) if workspaces is not None else [{"workspace_id": "ws-sup", "label": "Supervisor"}]
        self.tabs = list(tabs or [])
        self.panes = list(panes or [])
        self.process_info = dict(process_info or {})
        self.create_result = create_result
        self.send_ok = True
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.inputs: list[tuple[str, str]] = []
        self.on_snapshot: Any = None
        self._counter = 0

    def get_snapshot(self) -> dict[str, Any]:
        snap = {"workspaces": list(self.workspaces), "tabs": list(self.tabs), "panes": list(self.panes)}
        if self.on_snapshot is not None:
            self.on_snapshot()
        return snap

    def send_socket_request(
        self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1"
    ) -> dict[str, Any] | None:
        payload = dict(params or {})
        self.requests.append((method, payload))
        if method == "pane.process_info":
            return self.process_info.get(str(payload.get("pane_id") or ""))
        if method == "tab.focus":
            return {"result": {"focused": True}}
        if method == "tab.create":
            return self._handle_tab_create(payload)
        return {"result": {}}

    def _handle_tab_create(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        if self.create_result != "auto":
            return self.create_result
        self._counter += 1
        tid = f"t-new-{self._counter}"
        pid = f"p-new-{self._counter}"
        ws_id = str(payload.get("workspace_id") or "ws-sup")
        self.tabs.append({"tab_id": tid, "label": payload.get("label", ""), "workspace_id": ws_id})
        self.panes.append({"pane_id": pid, "tab_id": tid, "workspace_id": ws_id, "agent": None})
        self.process_info[pid] = {"result": {"process_info": {"foreground_processes": [{"name": "bash"}]}}}
        return {"result": {"tab": {"tab_id": tid, "label": payload.get("label", "")}, "root_pane": {"pane_id": pid}}}

    def send_terminal_input(self, name: str, text: str) -> bool:
        self.inputs.append((name, text))
        return self.send_ok


def _proc_resp(fg: list[dict[str, Any]]) -> dict[str, Any]:
    return {"result": {"process_info": {"foreground_processes": fg}}}


def test_creates_planner_tab_in_supervisor_and_sends_claude_command(planner_env: tuple[Path, Path]) -> None:
    sb, repo = planner_env
    fake = FakeHerdrClient()

    res = launch_planner_cli(
        ticket="AGP-045", ai_tool="claude", repo_name="AgentPulse", repo_key="AGP",
        second_brain_dir=sb, target_repo_path=repo, client=fake,
    )

    assert res["status"] == "ok" and res["verified"] is True
    assert res["tab"] == PLANNER_TAB and res["pane_id"] == "p-new-1" and res["reused_tab"] is False
    creates = [p for m, p in fake.requests if m == "tab.create"]
    assert creates == [{"label": "planner", "cwd": str(sb), "focus": True, "workspace_id": "ws-sup"}]
    assert len(fake.inputs) == 1
    sent_pane, sent_cmd = fake.inputs[0]
    assert sent_pane == "p-new-1" and sent_cmd == res["command_line"]
    assert f"cd '{sb.as_posix()}'" in sent_cmd
    assert "PLANISTA Second Brain (claude) — kontener bez Dockera; jedna sesja Planisty naraz" in sent_cmd
    assert "claude " in sent_cmd and "--agent" not in sent_cmd
    assert shlex.split(sent_cmd.split(" && ", 3)[-1])[-1] == res["prompt"]
    assert res["command"][0] == "claude" and "--agent" not in res["command"]
    assert (sb / "docs" / "plans" / ".last_planner_prompt.md").is_file()
    assert (repo / "docs" / "plans" / ".last_planner_prompt.md").is_file()


@pytest.mark.parametrize(
    ("panes", "proc_map"),
    [
        ([{"pane_id": "p1", "tab_id": "t1", "agent": None}], {"p1": _proc_resp([{"name": "claude"}])}),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": None}], {"p1": _proc_resp([])}),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": "claude"}], {"p1": _proc_resp([])}),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": "claude"}], {"p1": _proc_resp([{"name": "bash"}])}),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": None}], {"p1": None}),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": None}], {"p1": {"result": {}}}),
        (
            [{"pane_id": "p1", "tab_id": "t1", "agent": None}, {"pane_id": "p2", "tab_id": "t1", "agent": None}],
            {"p1": _proc_resp([{"name": "bash"}]), "p2": _proc_resp([{"name": "claude"}])},
        ),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": None}], {"p1": _proc_resp([{"name": "python3"}])}),
        ([{"pane_id": "p1", "tab_id": "t1", "agent": None}], {"p1": _proc_resp([{"name": ""}])}),
    ],
    ids=[
        "claude_fg", "empty_fg", "agent_claude_empty_fg", "agent_claude_bash_fg",
        "no_process_info", "missing_fg_field", "second_pane_claude", "other_process", "empty_proc_name",
    ],
)
def test_busy_planner_tab_focuses_without_input(
    planner_env: tuple[Path, Path], panes: list[dict[str, Any]], proc_map: dict[str, Any]
) -> None:
    sb, repo = planner_env
    fake = FakeHerdrClient(
        tabs=[{"tab_id": "t1", "label": "planner", "workspace_id": "ws-sup"}],
        panes=panes,
        process_info=proc_map,
    )

    with pytest.raises(PlannerBusyError) as exc_info:
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)

    assert exc_info.value.reason == "planner_busy"
    expected_backup = str(sb / "docs" / "plans" / ".last_planner_prompt.md")
    assert exc_info.value.saved_to == expected_backup and expected_backup in str(exc_info.value)
    assert Path(expected_backup).is_file()
    assert ("tab.focus", {"tab_id": "t1"}) in fake.requests
    assert fake.inputs == []
    assert not any(m == "tab.create" for m, _ in fake.requests)


@pytest.mark.parametrize("shell_name", ["bash", "sh", "zsh"])
def test_idle_planner_tab_is_reused_without_tab_create(planner_env: tuple[Path, Path], shell_name: str) -> None:
    sb, repo = planner_env
    fake = FakeHerdrClient(
        tabs=[{"tab_id": "t-idle", "label": "planner", "workspace_id": "ws-sup"}],
        panes=[
            {"pane_id": "p-a", "tab_id": "t-idle", "agent": None},
            {"pane_id": "p-b", "tab_id": "t-idle", "agent": ""},
        ],
        process_info={"p-a": _proc_resp([{"name": shell_name}]), "p-b": _proc_resp([{"name": "bash"}])},
    )

    res = launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)

    assert res["reused_tab"] is True and res["pane_id"] == "p-a"
    assert ("tab.focus", {"tab_id": "t-idle"}) in fake.requests
    assert not any(m == "tab.create" for m, _ in fake.requests)
    assert len(fake.inputs) == 1 and fake.inputs[0][0] == "p-a"


def test_prefers_planner_tab_in_supervisor_space(planner_env: tuple[Path, Path]) -> None:
    sb, repo = planner_env
    fake = FakeHerdrClient(
        workspaces=[{"workspace_id": "ws-other", "label": "Other"}, {"workspace_id": "ws-sup", "label": "Supervisor"}],
        tabs=[
            {"tab_id": "t-other", "label": "planner", "workspace_id": "ws-other"},
            {"tab_id": "t-sup", "label": "planner", "workspace_id": "ws-sup"},
        ],
        panes=[
            {"pane_id": "p-other", "tab_id": "t-other", "agent": None},
            {"pane_id": "p-sup", "tab_id": "t-sup", "agent": None},
        ],
        process_info={"p-other": _proc_resp([{"name": "bash"}]), "p-sup": _proc_resp([{"name": "bash"}])},
    )

    res = launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)
    assert res["pane_id"] == "p-sup" and ("tab.focus", {"tab_id": "t-sup"}) in fake.requests


def test_recent_launch_window_treats_pane_busy_for_30s(
    planner_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    sb, repo = planner_env
    clock = [1000.0]
    monkeypatch.setattr(planner_launch.time, "monotonic", lambda: clock[0])
    fake = FakeHerdrClient(
        tabs=[{"tab_id": "t1", "label": "planner", "workspace_id": "ws-sup"}],
        panes=[{"pane_id": "p1", "tab_id": "t1", "agent": None}],
        process_info={"p1": _proc_resp([{"name": "bash"}])},
    )

    res1 = launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)
    assert res1["reused_tab"] is True and len(fake.inputs) == 1

    clock[0] = 1000.0 + PLANNER_STARTING_S - 1.0
    assert planner_tab_idle_pane(fake, fake.get_snapshot(), "t1") is None
    with pytest.raises(PlannerBusyError):
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)
    assert len(fake.inputs) == 1

    clock[0] = 1000.0 + PLANNER_STARTING_S + 1.0
    res2 = launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)
    assert res2["reused_tab"] is True and len(fake.inputs) == 2


def test_concurrent_launches_serialize_under_planner_lock(planner_env: tuple[Path, Path]) -> None:
    sb, repo = planner_env
    first_entered = threading.Event()
    second_entered = threading.Event()
    first_tid: list[int] = []

    def sync_snapshot() -> None:
        tid = threading.get_ident()
        if not first_tid:
            first_tid.append(tid)
            first_entered.set()
            second_entered.wait(timeout=0.4)
        elif tid != first_tid[0]:
            second_entered.set()

    fake = FakeHerdrClient()
    fake.on_snapshot = sync_snapshot
    outcomes: list[Any] = []

    def worker(wait_first: bool) -> None:
        if wait_first:
            first_entered.wait(timeout=2.0)
        try:
            outcomes.append(launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake))
        except Exception as exc:
            outcomes.append(exc)

    t1 = threading.Thread(target=worker, args=(False,))
    t2 = threading.Thread(target=worker, args=(True,))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(outcomes) == 2
    assert sum(isinstance(o, dict) and o.get("status") == "ok" for o in outcomes) == 1
    assert sum(isinstance(o, PlannerBusyError) for o in outcomes) == 1
    assert sum(m == "tab.create" for m, _ in fake.requests) == 1
    assert len(fake.inputs) == 1


def test_missing_supervisor_space_raises_unavailable_without_tab_create(planner_env: tuple[Path, Path]) -> None:
    sb, repo = planner_env
    fake = FakeHerdrClient(workspaces=[{"workspace_id": "ws-1", "label": "AgentPulse"}])

    with pytest.raises(PlannerTerminalUnavailableError) as exc_info:
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)

    assert exc_info.value.reason == "terminal_unavailable"
    assert "Supervisor" in str(exc_info.value)
    assert not any(m in ("tab.create", "workspace.create") for m, _ in fake.requests)


def test_failed_tab_creation_or_missing_pane_raises_unavailable(planner_env: tuple[Path, Path]) -> None:
    sb, repo = planner_env
    fake_none = FakeHerdrClient(create_result=None)
    with pytest.raises(PlannerTerminalUnavailableError):
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake_none)

    fake_no_pane = FakeHerdrClient(create_result={"result": {"tab": {"tab_id": "t1"}, "root_pane": {}}})
    with pytest.raises(PlannerTerminalUnavailableError):
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake_no_pane)


def test_live_client_guard_returns_none_under_pytest_without_herdr_calls(
    planner_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    sb, repo = planner_env
    called: list[str] = []
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_planner_launch.py::guard")
    monkeypatch.setattr(herdr_ops, "is_herdr_available", lambda: called.append("avail") or True)
    monkeypatch.setattr(herdr_ops, "get_herdr_bin", lambda: called.append("bin") or "herdr")

    assert planner_launch._live_client() is None
    assert called == []

    with pytest.raises(PlannerTerminalUnavailableError):
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo)
    assert called == []


def test_dry_run_skips_herdr_and_backup_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    sb = tmp_path / "sb"
    repo = tmp_path / "repo"
    sb.mkdir()
    repo.mkdir()
    called: list[str] = []
    monkeypatch.setattr(planner_launch, "_live_client", lambda: called.append("live") or None)

    res = launch_planner_cli(
        ticket="AGP-045", ai_tool="claude", model="haiku", mode="plan",
        repo_name="AgentPulse", repo_key="AGP", second_brain_dir=sb, target_repo_path=repo, dry_run=True,
    )

    assert res["status"] == "ok" and res["tab"] == "planner" and called == []
    assert isinstance(res["command"], list) and res["command"][0] == "claude"
    assert "--model" in res["command"] and "haiku" in res["command"]
    assert "--permission-mode" in res["command"] and "plan" in res["command"]
    assert "--agent" not in res["command"] and "--agent" not in res["command_line"]
    assert "PLANISTA Second Brain (claude)" in res["command_line"]
    assert shlex.split(res["command_line"].split(" && ", 3)[-1])[-1] == res["prompt"]
    assert not (sb / "docs" / "plans" / ".last_planner_prompt.md").exists()
    assert not (repo / "docs" / "plans" / ".last_planner_prompt.md").exists()


def test_failed_send_terminal_input_raises_unavailable_without_starting_window(planner_env: tuple[Path, Path]) -> None:
    sb, repo = planner_env
    fake = FakeHerdrClient()
    fake.send_ok = False

    with pytest.raises(PlannerTerminalUnavailableError):
        launch_planner_cli(ticket="AGP-045", ai_tool="claude", second_brain_dir=sb, target_repo_path=repo, client=fake)
    assert planner_launch._RECENT_LAUNCHES == {}


def test_gui_launch_planner_for_task_body_and_409_handling() -> None:
    node_bin = shutil.which("node")
    assert node_bin, "Brak node w PATH"
    js_path = Path(__file__).resolve().parents[1] / "web" / "app_launch.js"
    harness = f"""
const fs = require('fs');
const vm = require('vm');
const alerts = []; const calls = []; let pulseCount = 0; let nextResp = null;
const ctx = {{
  console: {{ error: () => {{}} }},
  alert: (m) => alerts.push(m),
  fetchPulse: () => {{ pulseCount += 1; }},
  jsonStringify: JSON.stringify,
  fetch: async (url, opts) => {{
    calls.push({{ url, body: JSON.parse(opts.body) }});
    return {{ ok: nextResp.status < 400, status: nextResp.status, json: async () => nextResp.data }};
  }},
}};
vm.runInNewContext(fs.readFileSync({json.dumps(str(js_path))}, 'utf8'), ctx);
(async () => {{
  nextResp = {{ status: 200, data: {{ status: 'ok', message: 'Start OK' }} }};
  await ctx.launchPlannerForTask('AgentPulse', 'AGP-045');
  nextResp = {{ status: 409, data: {{ status: 'error', reason: 'planner_busy', message: 'Karta zajeta' }} }};
  await ctx.launchPlannerForTask('AgentPulse', 'AGP-045');
  nextResp = {{ status: 503, data: {{ status: 'error', reason: 'terminal_unavailable', message: 'Brak Herdr' }} }};
  await ctx.launchPlannerForTask('AgentPulse', 'AGP-045');
  process.stdout.write(JSON.stringify({{ calls, alerts, pulseCount }}));
}})();
"""
    proc = subprocess.run([node_bin, "-e", harness], capture_output=True, text=True, check=True, timeout=15)
    out = json.loads(proc.stdout)
    assert all(c["body"] == {"ticket": "AGP-045"} for c in out["calls"])
    assert out["alerts"] == ["Start OK", "Karta zajeta", "Błąd uruchamiania planera: Brak Herdr"]
    assert out["pulseCount"] == 1
