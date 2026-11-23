"""Testy AGP-141: start serwera Herdr (`ensure_herdr_server`), czekanie na wznowienie sesji Zarządcy,
wątek `HerdrStartup` i zamek `_SUPERVISOR_LOCK`.
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
from pathlib import Path
from typing import Any

import pytest

import src.herdr_client as herdr_client_mod
import src.herdr_layout as herdr_layout_mod
import src.herdr_ops as herdr_ops_mod
import src.herdr_spaces as herdr_spaces_mod
import src.herdr_supervisor as herdr_supervisor


class _SocketSeqClient:
    """Atrapa klienta Herdr zwracająca kolejne wartości `is_socket_available()`."""

    def __init__(self, seq: list[bool]) -> None:
        self._seq = list(seq)
        self.checks = 0

    def is_socket_available(self) -> bool:
        self.checks += 1
        return self._seq.pop(0) if len(self._seq) > 1 else (self._seq[0] if self._seq else False)


class _SettleClient:
    """Atrapa klienta Herdr z sekwencją snapshotów (`panes[].agent`) i `pane.process_info`."""

    def __init__(self, fg_seq: list[list[dict[str, Any]]], agent_seq: list[str | None] | None = None, *, include_agent_key: bool = True) -> None:
        self._fg_seq = list(fg_seq)
        self._agent_seq = list(agent_seq) if agent_seq is not None else []
        self._include_agent_key = include_agent_key

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        if method == "pane.process_info":
            fg = self._fg_seq.pop(0) if len(self._fg_seq) > 1 else (self._fg_seq[0] if self._fg_seq else [])
            return {"result": {"process_info": {"foreground_processes": fg}}}
        return {"result": {}}

    def get_snapshot(self) -> dict[str, Any]:
        pane: dict[str, Any] = {"pane_id": "w1:p1", "tab_id": "w1:t1"}
        if self._include_agent_key:
            pane["agent"] = self._agent_seq.pop(0) if len(self._agent_seq) > 1 else (self._agent_seq[0] if self._agent_seq else None)
        return {"panes": [pane]}


class _SupervisorFakeHerdr:
    """Atrapa klienta Herdr do testów pełnego `ensure_herdr_supervisor` (wznowienie i wyścig wątków)."""

    def __init__(
        self,
        fg_seq: list[list[dict[str, Any]]],
        agent_seq: list[str | None],
        *,
        snapshot_gate: threading.Event | None = None,
        snapshot_entered: threading.Event | None = None,
    ) -> None:
        self._fg_seq, self._agent_seq = list(fg_seq), list(agent_seq)
        self._snapshot_gate, self._snapshot_entered = snapshot_gate, snapshot_entered
        self._lock = threading.Lock()
        self.active_pane, self.active_tab, self.replaced = "w1:p1", "w1:t1", False
        self.requests: list[tuple[str, dict[str, Any]]] = []
        self.inputs: list[tuple[str, str]] = []

    def is_socket_available(self) -> bool:
        return True

    def get_snapshot(self) -> dict[str, Any]:
        if self._snapshot_entered is not None:
            self._snapshot_entered.set()
        if self._snapshot_gate is not None:
            self._snapshot_gate.wait(timeout=5.0)
        with self._lock:
            agent: str | None = "claude" if self.replaced else (
                self._agent_seq.pop(0) if len(self._agent_seq) > 1 else (self._agent_seq[0] if self._agent_seq else None)
            )
            pane: dict[str, Any] = {"pane_id": self.active_pane, "tab_id": self.active_tab, "workspace_id": "w1"}
            if agent is not None:
                pane["agent"] = agent
            return {
                "workspaces": [{"workspace_id": "w1", "label": herdr_spaces_mod.SUPERVISOR_SPACE}],
                "tabs": [{"tab_id": self.active_tab, "label": "supervisor", "workspace_id": "w1"}],
                "panes": [pane],
            }

    def resolve_tab_id(self, name: str) -> str | None:
        with self._lock:
            return self.active_tab if name == "supervisor" else None

    def resolve_pane_id(self, name: str | None = None) -> str | None:
        with self._lock:
            return self.active_pane if name in (None, "supervisor") else None

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        payload = dict(params or {})
        with self._lock:
            self.requests.append((method, payload))
            if method == "pane.process_info":
                fg = [{"name": "claude", "cmdline": "claude --model opus"}] if self.replaced else (
                    self._fg_seq.pop(0) if len(self._fg_seq) > 1 else (self._fg_seq[0] if self._fg_seq else [])
                )
                return {"result": {"process_info": {"foreground_processes": fg}}}
            if method == "tab.create":
                idx = sum(1 for m, _ in self.requests if m == "tab.create") + 1
                self.active_tab, self.active_pane, self.replaced = f"w1:t{idx}", f"w1:p{idx}", True
                return {"result": {"tab_id": self.active_tab, "root_pane": {"pane_id": self.active_pane}}}
            return {"result": {}}

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        return ""

    def send_terminal_input(self, name: str, text: str) -> bool:
        with self._lock:
            self.inputs.append((name, text))
        return True

    def methods(self) -> list[str]:
        with self._lock:
            return [m for m, _ in self.requests]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Środowisko `ensure_herdr_server` z podmienionym zegarem, `sleep`, `Popen` i stanem przerwy."""
    clock = [100.0]
    sleeps: list[float] = []
    popens: list[tuple[list[str], dict[str, Any]]] = []
    popen_exc: list[Exception | None] = [None]

    def fake_popen(cmd: list[str], **kwargs: Any) -> object:
        popens.append((list(cmd), kwargs))
        if popen_exc[0] is not None:
            raise popen_exc[0]
        return object()

    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(herdr_ops_mod, "get_workspace_root", lambda: tmp_path)
    monkeypatch.setattr(herdr_supervisor.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(herdr_supervisor.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(herdr_supervisor.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(herdr_supervisor, "_HERDR_SERVER_FAILED_AT", [])
    return {"ws": tmp_path, "clock": clock, "sleeps": sleeps, "popens": popens, "popen_exc": popen_exc}


# (s1) gniazdo dostępne ⇒ True, 0 Popen
def test_s1_socket_already_available_returns_true_without_popen(env: dict[str, Any]) -> None:
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([True]), workspace=env["ws"]) is True
    assert env["popens"] == [] and env["sleeps"] == []


# (s2) gniazdo pojawia się po Popen ⇒ True, dokładnie jedno ["herdr", "server"]
def test_s2_socket_becomes_available_after_popen(env: dict[str, Any]) -> None:
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False, False, True]), workspace=env["ws"]) is True
    assert [cmd for cmd, _ in env["popens"]] == [["herdr", "server"]]
    assert len(env["sleeps"]) == 2


# (s3) gniazdo nigdy niedostępne ⇒ False po int(HERDR_SERVER_START_TIMEOUT_S / 0.1) sprawdzeniach
def test_s3_socket_never_available_times_out_after_expected_checks(env: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    client = _SocketSeqClient([False])
    expected_checks = int(herdr_supervisor.HERDR_SERVER_START_TIMEOUT_S / 0.1)
    with caplog.at_level(logging.WARNING):
        assert herdr_supervisor.ensure_herdr_server(client=client, workspace=env["ws"]) is False
    assert [cmd for cmd, _ in env["popens"]] == [["herdr", "server"]]
    assert len(env["sleeps"]) == expected_checks and client.checks == 1 + expected_checks
    assert len(herdr_supervisor._HERDR_SERVER_FAILED_AT) == 1
    assert any(r.levelno == logging.WARNING for r in caplog.records)


# (s4) druga próba w oknie 30 s ⇒ False bez Popen; po 31 s ⇒ nowy Popen
def test_s4_backoff_blocks_within_30s_and_retries_after_31s(env: dict[str, Any]) -> None:
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False]), workspace=env["ws"]) is False
    assert len(env["popens"]) == 1
    env["clock"][0] += 10.0
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False]), workspace=env["ws"]) is False
    assert len(env["popens"]) == 1
    env["clock"][0] += 21.0
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False, True]), workspace=env["ws"]) is True
    assert len(env["popens"]) == 2 and herdr_supervisor._HERDR_SERVER_FAILED_AT == []


# (s5) w oknie przerwy gniazdo staje się dostępne ⇒ True i przerwa wyczyszczona
def test_s5_socket_available_during_backoff_returns_true_and_clears_backoff(env: dict[str, Any]) -> None:
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False]), workspace=env["ws"]) is False
    assert len(herdr_supervisor._HERDR_SERVER_FAILED_AT) == 1
    env["clock"][0] += 5.0
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([True]), workspace=env["ws"]) is True
    assert herdr_supervisor._HERDR_SERVER_FAILED_AT == [] and len(env["popens"]) == 1


# (s6) Popen rzuca OSError ⇒ False i przerwa
def test_s6_popen_oserror_returns_false_and_sets_backoff(env: dict[str, Any], caplog: pytest.LogCaptureFixture) -> None:
    env["popen_exc"][0] = OSError("brak uprawnień")
    with caplog.at_level(logging.WARNING):
        assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False]), workspace=env["ws"]) is False
    assert len(herdr_supervisor._HERDR_SERVER_FAILED_AT) == 1
    assert any(r.levelno == logging.WARNING for r in caplog.records)
    env["popen_exc"][0] = None
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False]), workspace=env["ws"]) is False
    assert len(env["popens"]) == 1


# (s7) bez Herdr albo z hc ⇒ True, 0 Popen
@pytest.mark.parametrize("available, bin_name", [(False, "herdr"), (True, "hc")])
def test_s7_without_herdr_or_with_hc_returns_true_without_popen(
    env: dict[str, Any], monkeypatch: pytest.MonkeyPatch, available: bool, bin_name: str
) -> None:
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: available)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: bin_name)
    assert herdr_supervisor.ensure_herdr_server(client=_SocketSeqClient([False]), workspace=env["ws"]) is True
    assert env["popens"] == []


# (s8) agent = "agy", pierwszy plan pusty, potem agy ⇒ zwraca pierwszy plan z agy po czekaniu
def test_s8_settled_foreground_waits_for_resumed_agy(env: dict[str, Any]) -> None:
    client = _SettleClient(fg_seq=[[], [], [{"name": "agy", "cmdline": "agy --conversation 1"}]], agent_seq=["agy", "agy", "agy"])
    fg = herdr_supervisor._settled_supervisor_foreground(client, "w1:p1")
    assert herdr_supervisor.detect_agent_tool(fg) == "agy" and len(env["sleeps"]) == 2


# (s9) agent = "claude", pierwszy plan bash, potem agent = None ⇒ zwraca bash (nieudane wznowienie)
def test_s9_settled_foreground_returns_bash_when_agent_clears(env: dict[str, Any]) -> None:
    client = _SettleClient(fg_seq=[[{"name": "bash"}], [{"name": "bash"}], [{"name": "bash"}]], agent_seq=["claude", None])
    assert herdr_supervisor._settled_supervisor_foreground(client, "w1:p1") == [{"name": "bash"}]
    assert len(env["sleeps"]) == 1


# (s10) brak pola agent, pierwszy plan pusty ⇒ zwraca od razu, 0 × time.sleep
def test_s10_settled_foreground_returns_immediately_without_agent_field(env: dict[str, Any]) -> None:
    client = _SettleClient(fg_seq=[[]], include_agent_key=False)
    assert herdr_supervisor._settled_supervisor_foreground(client, "w1:p1") == [] and env["sleeps"] == []


# (s11) agent niezmiennie "agy" bez procesu ⇒ koniec po int(SUPERVISOR_SETTLE_TIMEOUT_S / 0.1) sprawdzeniach
def test_s11_settled_foreground_stops_after_timeout_checks(env: dict[str, Any]) -> None:
    client = _SettleClient(fg_seq=[[]], agent_seq=["agy"])
    assert herdr_supervisor._settled_supervisor_foreground(client, "w1:p1") == []
    assert len(env["sleeps"]) == int(herdr_supervisor.SUPERVISOR_SETTLE_TIMEOUT_S / 0.1)


def _setup_supervisor_env(ws: Path, monkeypatch: pytest.MonkeyPatch, client: _SupervisorFakeHerdr, tool: str, model: str) -> None:
    (ws / ".apcfg").mkdir(exist_ok=True)
    cfg = {"default_ai_tool": tool, "default_model": model, "effort": "high", "agent_mode": "accept-edits"}
    (ws / ".apcfg" / "agentpulse.json").write_text(json.dumps(cfg), encoding="utf-8")
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws))
    monkeypatch.delenv("AGENTPULSE_SUPERVISOR_AGENT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("agy", "claude") else None)
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(herdr_ops_mod, "get_workspace_root", lambda: ws)
    monkeypatch.setattr(herdr_supervisor, "cleanup_orphaned_herdr_panes", lambda c=None: 0)
    monkeypatch.setattr(herdr_layout_mod, "repair_herdr_tab_labels", lambda c: None)
    monkeypatch.setattr(herdr_supervisor, "sync_active_worktrees_to_herdr", lambda workspace=None: 0)
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: client)
    monkeypatch.setattr(herdr_supervisor, "_SUPERVISOR_BOOTSTRAPPED_PANES", set())


# (s12) ensure_herdr_supervisor z wznawianym agy przy active = claude ⇒ tab.create + pane.close, polecenie claude Z1 tylko do nowego
def test_s12_ensure_supervisor_replaces_resumed_agy_when_active_is_claude(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client = _SupervisorFakeHerdr(fg_seq=[[], [], [{"name": "agy", "cmdline": "agy --conversation 1"}]], agent_seq=["agy"] * 5)
    _setup_supervisor_env(env["ws"], monkeypatch, client, "claude", "opus")
    assert herdr_supervisor.ensure_herdr_supervisor(env["ws"]) is True
    assert "tab.create" in client.methods() and ("pane.close", {"pane_id": "w1:p1"}) in client.requests
    assert len(client.inputs) == 1 and client.inputs[0][0] == "w1:p2"
    assert "claude --agent supervisor 'POZIOM: Z1" in client.inputs[0][1]
    assert "--model" not in client.inputs[0][1]


# (s13) AGP-123: także przy active = agy wznawiany agy jest zastępowany przez claude (Zarządca Z1 zawsze na claude)
def test_s13_ensure_supervisor_keeps_resumed_agy_when_active_is_agy(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    client = _SupervisorFakeHerdr(fg_seq=[[], [], [{"name": "agy", "cmdline": "agy --conversation 1"}]], agent_seq=["agy"] * 5)
    _setup_supervisor_env(env["ws"], monkeypatch, client, "agy", "gemini-4-neon-high")
    assert herdr_supervisor.ensure_herdr_supervisor(env["ws"]) is True
    assert "tab.create" in client.methods() and ("pane.close", {"pane_id": "w1:p1"}) in client.requests
    assert len(client.inputs) == 1 and client.inputs[0][0] == "w1:p2"
    assert "claude --agent supervisor 'POZIOM: Z1" in client.inputs[0][1]


# (s14) start_herdr_runtime_in_background ⇒ wątek HerdrStartup, daemon=True, jedno wywołanie ensure_herdr_supervisor()
def test_s14_start_herdr_runtime_in_background_runs_daemon_thread_once(monkeypatch: pytest.MonkeyPatch) -> None:
    called: list[tuple[tuple[Any, ...], dict[str, Any]]] = []
    monkeypatch.setattr(herdr_supervisor, "ensure_herdr_supervisor", lambda *a, **k: called.append((a, k)) or True)
    thread = herdr_supervisor.start_herdr_runtime_in_background()
    thread.join(timeout=5.0)
    assert thread.name == "HerdrStartup" and thread.daemon is True and not thread.is_alive() and called == [((), {})]


# (s15) ensure_herdr_supervisor rzuca ⇒ wyjątek tylko w logu (caplog), wątek kończy się
def test_s15_start_herdr_runtime_in_background_logs_exception(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    unhandled: list[Any] = []
    monkeypatch.setattr(threading, "excepthook", lambda args: unhandled.append(args))
    monkeypatch.setattr(herdr_supervisor, "ensure_herdr_supervisor", lambda: (_ for _ in ()).throw(RuntimeError("awaria startu herdr")))
    with caplog.at_level(logging.ERROR):
        thread = herdr_supervisor.start_herdr_runtime_in_background()
        thread.join(timeout=5.0)
    assert not thread.is_alive() and unhandled == []
    assert any(r.levelno == logging.ERROR and "awaria startu herdr" in r.getMessage() + str(r.exc_info) for r in caplog.records)


# (s16) dwa wątki wołają ensure_herdr_supervisor naraz z barierą w get_snapshot ⇒ dokładnie jedno tab.create i jedno polecenie claude
def test_s16_concurrent_ensure_supervisor_replaces_only_once(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    entered, gate = threading.Event(), threading.Event()
    client = _SupervisorFakeHerdr(
        fg_seq=[[{"name": "agy", "cmdline": "agy --conversation 1"}]], agent_seq=["agy"], snapshot_gate=gate, snapshot_entered=entered
    )
    _setup_supervisor_env(env["ws"], monkeypatch, client, "claude", "opus")
    results: list[bool] = []
    t1 = threading.Thread(target=lambda: results.append(herdr_supervisor.ensure_herdr_supervisor(env["ws"])))
    t2 = threading.Thread(target=lambda: results.append(herdr_supervisor.ensure_herdr_supervisor(env["ws"])))
    t1.start()
    assert entered.wait(timeout=5.0)
    t2.start()
    threading.Event().wait(0.05)
    gate.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert results == [True, True] and client.methods().count("tab.create") == 1
    assert len(client.inputs) == 1 and "claude --agent supervisor 'POZIOM: Z1" in client.inputs[0][1]


# (s17) panel już w _SUPERVISOR_BOOTSTRAPPED_PANES albo agent = "codex", pusty pierwszy plan ⇒ 0 × time.sleep
def test_s17_bootstrapped_pane_and_other_cli_do_not_wait(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    assert herdr_supervisor._settled_supervisor_foreground(_SettleClient(fg_seq=[[]], agent_seq=["codex"]), "w1:p1") == []
    assert env["sleeps"] == []
    sup_client = _SupervisorFakeHerdr(fg_seq=[[]], agent_seq=["agy"])
    _setup_supervisor_env(env["ws"], monkeypatch, sup_client, "claude", "opus")
    monkeypatch.setattr(herdr_supervisor, "_SUPERVISOR_BOOTSTRAPPED_PANES", {"w1:p1", "__worktrees_synced__"})
    assert herdr_supervisor.ensure_herdr_supervisor(env["ws"]) is True
    assert env["sleeps"] == [] and sup_client.inputs == []


# (s18) _spawn_herdr_server z gniazdem po Popen ⇒ _SUPERVISOR_BOOTSTRAPPED_PANES pusty
def test_s18_spawn_herdr_server_clears_bootstrapped_panes_when_socket_opens(env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(herdr_supervisor, "_SUPERVISOR_BOOTSTRAPPED_PANES", {"w5:pQ", "__worktrees_synced__"})
    assert herdr_supervisor._spawn_herdr_server(_SocketSeqClient([False, True]), env["ws"]) is True
    assert herdr_supervisor._SUPERVISOR_BOOTSTRAPPED_PANES == set()
