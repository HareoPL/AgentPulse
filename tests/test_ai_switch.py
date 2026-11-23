"""Testy AGP-035: globalne przełączenie AI (agy / claude) z oczekiwaniem na zakończenie workerów.

Wyrocznia: kontrakt `ai_switch_status_response` i `reason: ai_switch_pending` w
`contracts/pulse-api.schema.json`. Herdr działa na atrapie (gniazdo, karty, `pane.process_info`),
git działa naprawdę na repozytoriach tymczasowych, okna terminala blokuje strażnik z `tests/conftest.py`.
"""
from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import src.herdr_client as herdr_client_mod
import src.herdr_layout as herdr_layout_mod
import src.herdr_ops as herdr_ops_mod
import src.herdr_supervisor as herdr_supervisor_mod
import src.server as srv
import src.terminal_bridge as bridge
from src.ai_switch import HERDR_NOT_READY, PENDING_REASON, AiSwitchService, launch_block_message, load_state
from src.cli_tool import load_ai_config
from src.daemon import TaskDaemon
from src.git_ops import find_task_branch
from src.launcher import TaskBlockedError, launch_agent_cli
from tests.test_launch_outcome import TICKET, _make_repo, _worktree
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP z repozytorium AGP-001

SCHEMA = json.loads((Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
STATUS_SCHEMA = {"$ref": "#/$defs/ai_switch_status_response", "$defs": SCHEMA["$defs"]}
ERROR_SCHEMA = {"$ref": "#/$defs/launch_agent_error_response", "$defs": SCHEMA["$defs"]}
AGY = {"default_ai_tool": "agy", "default_model": "gemini-3.8-flash-high", "agent_mode": "accept-edits", "effort": "high"}
CLAUDE = {**AGY, "default_ai_tool": "claude", "default_model": "opus"}
# AGP-055: wybór AI w `ai_runtime.json` obejmuje też effort i tryb.
CLAUDE_SEL = {"tool": "claude", "model": "opus", "effort": "high", "mode": "accept-edits"}


class FakePort:
    """Atrapa `SupervisorPort`: gotowość gniazda, lista kart workerów i wynik restartu Zarządcy."""

    def __init__(
        self,
        workers: list[str] | None = None,
        results: list[tuple[bool, str]] | None = None,
        ready: bool | list[bool] = True,
    ) -> None:
        self.workers = list(workers or [])
        self.results = list(results or [])
        self._ready = list(ready) if isinstance(ready, list) else ready
        self.restarts = 0
        self.list_calls = 0

    def ensure_ready(self) -> bool:
        if isinstance(self._ready, list):
            return self._ready.pop(0) if self._ready else True
        return bool(self._ready)

    def list_workers(self) -> list[str]:
        self.list_calls += 1
        return list(self.workers)

    def restart_supervisor(self) -> tuple[bool, str]:
        self.restarts += 1
        return self.results.pop(0) if self.results else (True, "")


class FakeHerdr:
    """Atrapa klienta Herdr Socket API z kartą `supervisor` (w1:t1 / w1:p1)."""

    def __init__(self, foreground: list[dict[str, Any]]) -> None:
        self.foreground = foreground
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.inputs: list[tuple[str, str]] = []

    def is_socket_available(self) -> bool:
        return True

    def get_snapshot(self) -> dict[str, Any]:
        return {"workspaces": [{"id": "w1"}], "tabs": [{"tab_id": "w1:t1", "label": "supervisor"}], "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}]}

    def resolve_tab_id(self, name: str) -> str:
        return "w1:t1"

    def resolve_pane_id(self, name: str | None = None) -> str:
        return "w1:p1"

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        self.requests.append((method, params or {}))
        if method == "pane.process_info":
            return {"result": {"process_info": {"foreground_processes": self.foreground}}}
        if method == "tab.create":
            return {"result": {"tab_id": "w1:t2", "root_pane": {"pane_id": "w1:p2"}}}
        return {"result": {}}

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        return ""

    def send_terminal_input(self, name: str, text: str) -> bool:
        self.inputs.append((name, text))
        return True

    def methods(self) -> list[str]:
        return [m for m, _ in self.requests]


def _write_config(ws: Path, cfg: dict[str, Any]) -> None:
    (ws / ".apcfg").mkdir(exist_ok=True)
    (ws / ".apcfg" / "agentpulse.json").write_text(json.dumps(cfg), encoding="utf-8")


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Przestrzeń robocza z `.apcfg/agentpulse.json` (agy), oboma CLI w PATH i bez zmiennej Zarządcy."""
    root = tmp_path / "workspace"
    root.mkdir()
    _write_config(root, AGY)
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(root))
    monkeypatch.delenv("AGENTPULSE_SUPERVISOR_AGENT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("agy", "claude") else None)
    return root


@pytest.fixture
def herdr(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Herdr na atrapie widziany przez terminal_bridge: gniazdo, karty workerów i procesy karty supervisor."""
    state: dict[str, Any] = {"terminals": [{"name": "supervisor"}], "client": FakeHerdr([{"name": "bash"}])}
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_layout_mod, "herdr_list_terminals", lambda: list(state["terminals"]))
    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(herdr_supervisor_mod, "cleanup_orphaned_herdr_panes", lambda client=None: 0)
    monkeypatch.setattr(herdr_layout_mod, "repair_herdr_tab_labels", lambda client: None)
    monkeypatch.setattr(herdr_supervisor_mod, "sync_active_worktrees_to_herdr", lambda workspace=None: 0)
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: state["client"])
    monkeypatch.setattr(herdr_supervisor_mod, "_SUPERVISOR_BOOTSTRAPPED_PANES", set())
    return state


# (a) zmiana narzędzia przy 0 workerach ⇒ restart Zarządcy poleceniem `claude --model opus …`, active zaktualizowane
def test_a_switch_with_no_workers_restarts_supervisor_on_new_cli(ws: Path, herdr: dict[str, Any]) -> None:
    service = AiSwitchService(ws, port=bridge.HerdrSupervisorPort(ws))
    _write_config(ws, CLAUDE)

    status = service.on_config_saved(AGY, CLAUDE)

    jsonschema.validate(status, STATUS_SCHEMA)
    assert status["state"] == "idle" and status["active"] == CLAUDE_SEL
    client: FakeHerdr = herdr["client"]
    assert client.methods() == ["tab.create", "pane.close"]
    assert client.requests[1][1] == {"pane_id": "w1:p1"}
    pane, command = client.inputs[-1]
    assert pane == "w1:p2"
    assert command.rsplit("&& ", 1)[1].startswith("claude --agent supervisor 'POZIOM: Z1\n")
    assert "--model" not in command and "--permission-mode" not in command
    assert launch_block_message(ws) is None


# (b) 1 worker ⇒ pending, brak restartu, launch_agent_cli → TaskBlockedError(ai_switch_pending)
def test_b_worker_keeps_switch_pending_and_blocks_new_launches(ws: Path, tmp_path: Path) -> None:
    port = FakePort(workers=["AGP-034"])
    service = AiSwitchService(ws, port=port)

    status = service.on_config_saved(AGY, CLAUDE)

    assert status["state"] == "pending" and status["waiting_for"] == ["AGP-034"]
    assert status["active"]["tool"] == "agy" and status["requested"] == CLAUDE_SEL
    assert port.restarts == 0
    assert status["message"] == "Trwa zmiana AI na claude/opus — czekam na zakończenie: AGP-034."

    repo = _make_repo(tmp_path / "repos")
    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="claude")
    assert exc.value.reason == PENDING_REASON and "AGP-034" in str(exc.value)
    assert not _worktree(repo).exists() and find_task_branch(repo, TICKET) is None

    # Planer i Konsultant w trakcie pending pracują na `active`.
    _write_config(ws, CLAUDE)
    assert load_ai_config(ws)["default_ai_tool"] == "agy"


# (c) worker znika ⇒ następny cykl Demona (tryb manual) przełącza
def test_c_daemon_tick_switches_after_worker_disappears(ws: Path, tmp_path: Path) -> None:
    port = FakePort(workers=["AGP-034"])
    service = AiSwitchService(ws, port=port)
    service.on_config_saved(AGY, CLAUDE)
    repo = _make_repo(tmp_path / "repos")
    control = tmp_path / "daemon_control.json"
    control.write_text(json.dumps({"mode": "manual"}), encoding="utf-8")
    daemon = TaskDaemon(target_repos=[repo], control_file=control, git_clean_checker=lambda p: True, dry_run=True, ai_switch=service)

    assert daemon.tick()["ai_switch"]["state"] == "pending"
    assert port.restarts == 0

    port.workers = []
    status = daemon.tick()

    assert status["ai_switch"]["state"] == "idle" and port.restarts == 1
    assert load_state(ws)["active"] == CLAUDE_SEL


def test_c_daemon_dispatch_blocked_while_pending(ws: Path, tmp_path: Path) -> None:
    service = AiSwitchService(ws, port=FakePort(workers=["AGP-034"]))
    service.on_config_saved(AGY, CLAUDE)
    repo = _make_repo(tmp_path / "repos")
    control = tmp_path / "daemon_control.json"
    control.write_text(json.dumps({"mode": "auto", "repositories": {"AgentPulse": {"execution_mode": "sequential"}}}), encoding="utf-8")
    launched: list[str] = []
    daemon = TaskDaemon(
        target_repos=[repo], control_file=control, git_clean_checker=lambda p: True, dry_run=True,
        launcher_func=lambda **kw: launched.append(kw["ticket"]) or {"status": "ok"}, ai_switch=service,
    )

    with pytest.raises(TaskBlockedError) as exc:
        daemon._dispatch_task(repo, {"ticket": TICKET, "title": "x"}, use_worktree=False)
    assert exc.value.reason == PENDING_REASON
    assert daemon.tick()["dispatched_tasks"] == [] and launched == []


# (d) powrót do starej wartości w pending ⇒ idle bez restartu
def test_d_reverting_setting_while_pending_cancels_switch(ws: Path) -> None:
    port = FakePort(workers=["AGP-034"])
    service = AiSwitchService(ws, port=port)
    service.on_config_saved(AGY, CLAUDE)

    status = service.on_config_saved(CLAUDE, AGY)

    assert status["state"] == "idle" and status["waiting_for"] == [] and port.restarts == 0
    assert status["active"]["tool"] == "agy"
    assert launch_block_message(ws) is None


# --- AGP-055: effort i tryb też należą do wyboru AI; restart Zarządcy tą samą ścieżką co zmiana narzędzia ---
# Wyrocznia: decyzja 9.9 i „Zachowanie po zmianie” p. 1 z płotu `docs/tasks/AGP-055.md`.

# (a) zmiana effort przy 0 workerach ⇒ restart Zarządcy z nowym `--effort` i `idle`
def test_agp055_a_effort_change_with_no_workers_restarts_supervisor(ws: Path, herdr: dict[str, Any]) -> None:
    service = AiSwitchService(ws, port=bridge.HerdrSupervisorPort(ws))
    _write_config(ws, {**CLAUDE, "effort": "low"})
    service.on_config_saved(AGY, CLAUDE)
    herdr["client"].inputs.clear()

    status = service.on_config_saved(CLAUDE, {**CLAUDE, "effort": "low"})

    jsonschema.validate(status, STATUS_SCHEMA)
    assert status["state"] == "idle" and status["active"] == {**CLAUDE_SEL, "effort": "low"}
    last_cmd = herdr["client"].inputs[-1][1]
    assert last_cmd.rsplit("&& ", 1)[1].startswith("claude --agent supervisor 'POZIOM: Z1\n")
    assert "--effort" not in last_cmd and "--permission-mode" not in last_cmd


# (b) zmiana trybu przy karcie workera ⇒ pending i 409 dla nowego startu, po zniknięciu workera restart
def test_agp055_b_mode_change_with_worker_pending_then_restart(ws: Path, tmp_path: Path) -> None:
    port = FakePort(workers=["AGP-034"])
    service = AiSwitchService(ws, port=port)

    status = service.on_config_saved(AGY, {**AGY, "agent_mode": "plan"})

    assert status["state"] == "pending" and status["waiting_for"] == ["AGP-034"] and port.restarts == 0
    assert status["active"]["mode"] == "accept-edits" and status["requested"]["mode"] == "plan"
    repo = _make_repo(tmp_path / "repos")
    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")
    assert exc.value.reason == PENDING_REASON
    port.workers = []

    status = service.try_switch()

    assert status["state"] == "idle" and port.restarts == 1 and status["active"]["mode"] == "plan"
    assert status["active"]["tool"] == "agy", "zmiana samego trybu nie przełącza narzędzia"


# (c) zapis bez zmian flag (inne pola konfiguracji) ⇒ brak restartu
def test_agp055_c_save_without_flag_change_does_not_restart(ws: Path) -> None:
    port = FakePort()
    status = AiSwitchService(ws, port=port).on_config_saved(AGY, {**AGY, "scan_interval_seconds": 30, "sandbox": True})
    assert status["state"] == "idle" and port.restarts == 0


def test_agp055_c_runtime_file_without_effort_and_mode_is_not_a_change(ws: Path) -> None:
    """Plik `ai_runtime.json` zapisany przed AGP-055 (tylko narzędzie i model) nie wywołuje restartu po aktualizacji."""
    (ws / ".apcfg" / "ai_runtime.json").write_text(json.dumps({
        "active": {"tool": "agy", "model": AGY["default_model"]}, "requested": {"tool": "agy", "model": AGY["default_model"]},
        "state": "idle", "requested_at": None, "waiting_for": [], "last_error": None,
    }), encoding="utf-8")
    port = FakePort()

    status = AiSwitchService(ws, port=port).on_config_saved(AGY, AGY)

    assert status["state"] == "idle" and port.restarts == 0
    assert status["active"] == {"tool": "agy", "model": AGY["default_model"], "effort": "high", "mode": "accept-edits"}


# (d) ręczny reset: restart Zarządcy przez port bez czekania na workerów, stan przełączenia bez zmian
def test_agp055_d_reset_supervisor_ignores_workers_and_keeps_state(ws: Path) -> None:
    port = FakePort(workers=["AGP-034"], results=[(True, ""), (False, "Gniazdo Herdr Socket API jest niedostępne.")])
    service = AiSwitchService(ws, port=port)

    assert service.reset_supervisor() == (True, "") and port.restarts == 1
    assert load_state(ws)["state"] == "idle"
    assert service.reset_supervisor() == (False, "Gniazdo Herdr Socket API jest niedostępne.")


# (e) karta supervisor z agy przy active = claude ⇒ zastąpiona; z claude ⇒ nietknięta
def test_e_resumed_agy_supervisor_is_replaced_when_active_is_claude(ws: Path, herdr: dict[str, Any]) -> None:
    _write_config(ws, CLAUDE)
    client = FakeHerdr([{"name": "bash"}, {"name": "agy", "cmdline": "agy --conversation 7f3a"}])
    herdr["client"] = client

    assert bridge.ensure_herdr_supervisor(ws) is True

    assert "tab.create" in client.methods() and ("pane.close", {"pane_id": "w1:p1"}) in client.requests
    assert client.inputs[-1][0] == "w1:p2"
    assert client.inputs[-1][1].rsplit("&& ", 1)[1].startswith("claude --agent supervisor 'POZIOM: Z1\n")


def test_e_matching_supervisor_is_left_untouched(ws: Path, herdr: dict[str, Any]) -> None:
    _write_config(ws, CLAUDE)
    client = FakeHerdr([{"name": "node", "cmdline": "node /usr/lib/node_modules/@anthropic-ai/claude-code/cli.js --model opus"}])
    herdr["client"] = client

    assert bridge.ensure_herdr_supervisor(ws) is True

    assert "tab.create" not in client.methods() and "pane.close" not in client.methods()
    assert client.inputs == []


def test_e_pending_switch_keeps_old_supervisor_until_workers_finish(ws: Path, herdr: dict[str, Any]) -> None:
    # AGP-123: Zarządca Z1 zawsze działa na `claude` — przełączenie AI nie zastępuje go `agy`,
    # a działające `agy` w karcie `supervisor` jest zastępowane przez `claude`.
    AiSwitchService(ws, port=FakePort(workers=["AGP-034"])).on_config_saved(AGY, CLAUDE)
    _write_config(ws, CLAUDE)
    client = FakeHerdr([{"name": "agy"}])
    herdr["client"] = client

    bridge.ensure_herdr_supervisor(ws)

    assert "tab.create" in client.methods()
    assert client.inputs[-1][1].rsplit("&& ", 1)[1].startswith("claude --agent supervisor 'POZIOM: Z1\n")


def test_e_detect_agent_tool_variants() -> None:
    assert bridge.detect_agent_tool([{"name": "bash"}, {"name": "agy", "cmdline": "agy --conversation 1"}]) == "agy"
    assert bridge.detect_agent_tool([{"name": "claude"}]) == "claude"
    assert bridge.detect_agent_tool([{"name": "node", "argv": ["node", "/x/claude-code/cli.js"]}]) == "claude"
    assert bridge.detect_agent_tool([{"name": "bash", "cmdline": "cat /root/.claude/settings.json"}]) is None
    assert bridge.detect_agent_tool([]) is None


# (f) porażka restartu ⇒ failed, blokada zostaje, retry ponawia
def test_f_restart_failure_marks_failed_keeps_block_and_retry_switches(ws: Path, tmp_path: Path) -> None:
    port = FakePort(results=[(False, "Herdr nie utworzył nowej karty Zarządcy.")])
    service = AiSwitchService(ws, port=port)

    status = service.on_config_saved(AGY, CLAUDE)

    jsonschema.validate(status, STATUS_SCHEMA)
    assert status["state"] == "failed" and status["last_error"] == "Herdr nie utworzył nowej karty Zarządcy."
    assert status["active"]["tool"] == "agy"
    assert service.try_switch()["state"] == "failed" and port.restarts == 1
    repo = _make_repo(tmp_path / "repos")
    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="claude")
    assert exc.value.reason == PENDING_REASON and "nieudana" in str(exc.value)

    retried = service.retry()

    assert retried["state"] == "idle" and port.restarts == 2
    assert retried["active"] == CLAUDE_SEL and retried["last_error"] is None


def test_f_interrupted_switching_state_is_resumed(ws: Path) -> None:
    port = FakePort(workers=["AGP-034"])
    service = AiSwitchService(ws, port=port)
    service.on_config_saved(AGY, CLAUDE)
    path = ws / ".apcfg" / "ai_runtime.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "state": "switching"}), encoding="utf-8")
    port.workers = []

    assert service.try_switch()["state"] == "idle" and port.restarts == 1


# Warstwa HTTP: GET /api/ai-switch, POST /api/config, 409 ai_switch_pending, POST /api/ai-switch/retry
def _request(url: str, method: str = "GET", body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_http_ai_switch_endpoints_and_409(test_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    url = test_server["url"]
    port = FakePort(workers=["AGP-034"], results=[(False, "brak gniazda")])
    monkeypatch.setattr(srv, "AiSwitchService", lambda root: AiSwitchService(root, port=port))

    code, body = _request(f"{url}/api/ai-switch")
    assert code == 200 and body["state"] == "idle"
    jsonschema.validate(body, STATUS_SCHEMA)

    code, body = _request(f"{url}/api/config", "POST", {"default_ai_tool": "claude", "default_model": "opus"})
    assert code == 200 and body["ai_switch"]["state"] == "pending"
    jsonschema.validate(body["ai_switch"], STATUS_SCHEMA)
    assert "czekam na zakończenie: AGP-034" in body["message"]

    code, body = _request(f"{url}/api/tasks/AgentPulse/AGP-001/launch-agent", "POST", {})
    assert code == 409 and body["reason"] == PENDING_REASON and body["is_blocked"] is True
    jsonschema.validate(body, ERROR_SCHEMA)
    assert find_task_branch(test_server["repo_path"], "AGP-001") is None

    port.workers = []
    code, body = _request(f"{url}/api/ai-switch")
    assert body["state"] == "pending"
    code, body = _request(f"{url}/api/ai-switch/retry", "POST", {})
    assert code == 200 and body["state"] == "failed" and body["last_error"] == "brak gniazda"
    code, body = _request(f"{url}/api/ai-switch/retry", "POST", {})
    assert code == 200 and body["state"] == "idle" and (body["active"]["tool"], body["active"]["model"]) == ("claude", "opus")
    jsonschema.validate(body, STATUS_SCHEMA)


# --- AGP-141: ensure_ready w try_switch i reset_supervisor (pending zamiast failed bez gniazda Herdr) ---
def test_agp141_t1_ensure_ready_false_keeps_pending_with_herdr_error(ws: Path) -> None:
    port = FakePort(workers=["AGP-034"], ready=False)
    service = AiSwitchService(ws, port=port)

    status = service.on_config_saved(AGY, CLAUDE)

    jsonschema.validate(status, STATUS_SCHEMA)
    assert status["state"] == "pending"
    assert status["last_error"] == HERDR_NOT_READY
    assert status["waiting_for"] == []
    assert port.restarts == 0 and port.list_calls == 0
    assert status["message"].startswith("Trwa zmiana AI na ") and HERDR_NOT_READY in status["message"]
    block = launch_block_message(ws)
    assert block is not None and block.startswith("Trwa zmiana AI na ") and HERDR_NOT_READY in block


def test_agp141_t2_next_try_switch_with_ensure_ready_true_clears_error_and_switches(ws: Path) -> None:
    port = FakePort(workers=["AGP-034"], ready=[False, True, True])
    service = AiSwitchService(ws, port=port)

    first = service.on_config_saved(AGY, CLAUDE)
    assert first["state"] == "pending" and first["last_error"] == HERDR_NOT_READY and port.restarts == 0

    with_worker = service.try_switch()
    jsonschema.validate(with_worker, STATUS_SCHEMA)
    assert with_worker["state"] == "pending"
    assert with_worker["last_error"] is None
    assert with_worker["waiting_for"] == ["AGP-034"]
    assert "czekam na zakończenie: AGP-034" in with_worker["message"]

    port.workers = []
    switched = service.try_switch()
    jsonschema.validate(switched, STATUS_SCHEMA)
    assert switched["state"] == "idle"
    assert switched["last_error"] is None
    assert switched["active"] == CLAUDE_SEL
    assert port.restarts == 1


def test_agp141_t3_interrupted_switching_with_ensure_ready_false_becomes_pending(ws: Path) -> None:
    port = FakePort(workers=["AGP-034"], ready=False)
    service = AiSwitchService(ws, port=port)
    service.on_config_saved(AGY, CLAUDE)
    path = ws / ".apcfg" / "ai_runtime.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "state": "switching"}), encoding="utf-8")

    status = service.try_switch()

    jsonschema.validate(status, STATUS_SCHEMA)
    assert status["state"] == "pending"
    assert status["last_error"] == HERDR_NOT_READY
    assert status["waiting_for"] == []
    assert port.restarts == 0 and port.list_calls == 0


def test_agp141_t4_reset_supervisor_with_ensure_ready_false_reports_error_without_restart(ws: Path) -> None:
    port = FakePort(ready=False)

    ok, error = AiSwitchService(ws, port=port).reset_supervisor()

    assert ok is False
    assert error.startswith("Gniazdo Herdr")
    assert error == "Gniazdo Herdr Socket API jest niedostępne — serwer Herdr nie wystartował."
    assert port.restarts == 0


def test_agp141_t5_herdr_supervisor_port_ensure_ready_delegates_to_ensure_herdr_server(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Path | str | None] = []
    monkeypatch.setattr(herdr_supervisor_mod, "ensure_herdr_server", lambda workspace=None, **kw: calls.append(workspace) or True)

    assert bridge.HerdrSupervisorPort(ws).ensure_ready() is True
    assert calls == [ws.resolve()]
