"""Testy jednostkowe klienta Herdr Socket API (src/herdr_client.py)."""
from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

from src.herdr_client import HerdrClient, HerdrSocketConfig, get_default_socket_path


def test_herdr_client_default_config() -> None:
    """Weryfikuje domyślną konfigurację klienta Herdr."""
    client = HerdrClient()
    assert client.config is not None
    assert isinstance(client.config.socket_path, str)
    assert client.config.timeout == 3.0


def test_extract_question_prompt_detection() -> None:
    """Weryfikuje heurystykę wykrywania pytań i promptów agentów CLI."""
    client = HerdrClient()

    # Brak wyjścia
    assert client.extract_question_prompt("") is None
    assert client.extract_question_prompt("   \n\n") is None

    # Typowe pytanie z końcowym pytajnikiem
    out1 = "Compiling... Done.\nRunning tests...\nCzy zainstalować pakiet requests? [y/N]"
    p1 = client.extract_question_prompt(out1)
    assert p1 is not None
    assert "Czy zainstalować" in p1

    # Lista opcji z nagłówkiem (AGP-058: ≥ 2 linie numerowane, także z kursorem ❯)
    out2 = "Scanning files...\nWybierz model bazowy:\n❯ 1. sonnet\n  2. opus"
    p2 = client.extract_question_prompt(out2)
    assert p2 == "Wybierz model bazowy:\n1. sonnet\n2. opus"

    # Brak pytania ⇒ None, a nie ostatnia linia ekranu (AGP-058)
    assert client.extract_question_prompt("Scanning files...\n  ⏵⏵ auto mode on (shift+tab to cycle)") is None

    # Kody ANSI w wyjściu
    ansi_out = "\x1b[32mOK\x1b[0m\n\x1b[1mDo you want to proceed?\x1b[0m"
    p3 = client.extract_question_prompt(ansi_out)
    assert p3 is not None
    assert "Do you want to proceed?" in p3


def test_herdr_client_list_terminals_mocked() -> None:
    """Weryfikuje parsowanie listy terminali przez gniazdo i fallback CLI."""
    client = HerdrClient(HerdrSocketConfig(socket_path="/non/existent/sock"))

    # Mock subprocess.run dla fallbacku hc ls
    fake_payload = json.dumps({
        "terminals": [
            {"name": "supervisor", "state": "working"},
            {"name": "AGP-027", "state": "blocked"},
            {"name": "AGP-029", "state": "idle"}
        ]
    })

    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout=fake_payload)
        terminals = client.list_terminals()
        assert len(terminals) == 3
        assert terminals[0]["name"] == "supervisor"

        blocked = client.get_blocked_terminals()
        assert len(blocked) == 1
        assert blocked[0]["name"] == "AGP-027"


def test_herdr_client_send_terminal_input_mocked() -> None:
    """Weryfikuje wstrzykiwanie tekstu odpowiedzi do stdin workera."""
    client = HerdrClient(HerdrSocketConfig(socket_path="/non/existent/sock"))

    with patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout="")
        ok = client.send_terminal_input("AGP-029", "tak")
        assert ok is True
        mock_run.assert_called()
        # Sprawdzenie czy dodano \n
        call_args = mock_run.call_args[0][0]
        assert "tak\n" in call_args


def test_agp108_herdr_client_never_calls_legacy_terminals_methods() -> None:
    """Usunięte ścieżki `terminals.*`: bez gniazda klient schodzi wprost do `hc`, bez `terminals.*`."""
    client = HerdrClient(HerdrSocketConfig(socket_path="/non/existent/sock"))

    with patch.object(client, "is_socket_available", return_value=False), \
         patch.object(client, "send_socket_request", return_value=None) as mock_sock, \
         patch("subprocess.run", return_value=MagicMock(returncode=1, stdout="")):
        assert client.list_terminals() == []
        assert client.get_terminal("AGP-108") is None
        assert client.read_terminal_output("AGP-108") == ""
        assert client.send_terminal_input("AGP-108", "echo ok") is False

    called_methods = [call.args[0] for call in mock_sock.call_args_list]
    assert not any(m.startswith("terminals.") for m in called_methods)


def test_herdr_client_socket_api_v22_snapshot_and_tabs() -> None:
    """Weryfikuje obsługę natywnego protokołu Herdr Socket API v22 (session.snapshot, tab/pane resolution)."""
    client = HerdrClient(HerdrSocketConfig(socket_path="/fake/herdr.sock"))

    fake_snapshot = {
        "id": "req-1",
        "result": {
            "type": "session_snapshot",
            "snapshot": {
                "version": "0.9.5",
                "protocol": 22,
                "focused_workspace_id": "w1",
                "focused_tab_id": "w1:t2",
                "focused_pane_id": "w1:p2",
                "workspaces": [{"workspace_id": "w1", "label": "AgentPulse", "focused": True}],
                "tabs": [
                    {"tab_id": "w1:t1", "workspace_id": "w1", "label": "supervisor", "focused": False, "pane_count": 1, "agent_status": "idle"},
                    {"tab_id": "w1:t2", "workspace_id": "w1", "label": "AGP-029", "focused": True, "pane_count": 1, "agent_status": "blocked"},
                ],
                "panes": [
                    {"pane_id": "w1:p1", "tab_id": "w1:t1", "workspace_id": "w1", "cwd": "/workspace", "focused": True, "agent_status": "idle"},
                    {"pane_id": "w1:p2", "tab_id": "w1:t2", "workspace_id": "w1", "cwd": "/workspace/.worktrees/wt", "focused": True, "agent_status": "blocked"},
                ],
                "agents": [],
            },
        },
    }

    with patch.object(client, "is_socket_available", return_value=True), \
         patch.object(client, "send_socket_request", return_value=fake_snapshot):
        terms = client.list_terminals()
        assert len(terms) == 2
        assert terms[0]["id"] == "w1:t1"
        assert terms[0]["name"] == "supervisor"
        assert terms[0]["workspace_id"] == "w1"  # AGP-061: przestrzeń karty z `tabs[].workspace_id`
        assert terms[0]["active"] is False
        assert terms[1]["id"] == "w1:t2"
        assert terms[1]["name"] == "AGP-029"
        assert terms[1]["state"] == "blocked"
        assert terms[1]["active"] is True

        assert client.resolve_tab_id("supervisor") == "w1:t1"
        assert client.resolve_tab_id("AGP-029") == "w1:t2"
        assert client.resolve_pane_id("AGP-029") == "w1:p2"


def test_herdr_client_agent_methods() -> None:
    """Weryfikuje metody agent_* w HerdrClient (AGP-083, Krok 0)."""
    client = HerdrClient(HerdrSocketConfig(socket_path="/fake/herdr.sock"))

    with patch.object(client, "send_socket_request") as mock_req:
        mock_req.return_value = {"id": "req-1", "result": {"type": "agent_list", "agents": []}}
        res_list = client.agent_list()
        mock_req.assert_called_with("agent.list", {})
        assert res_list is not None

        mock_req.return_value = {"id": "req-1", "result": {"type": "agent_info", "agent": {"pane_id": "p1"}}}
        res_get = client.agent_get("reviewer")
        mock_req.assert_called_with("agent.get", {"target": "reviewer"})
        assert res_get is not None

        mock_req.return_value = {"id": "req-1", "result": {"type": "agent_prompted"}}
        client.agent_prompt("reviewer", "do work")
        mock_req.assert_called_with("agent.prompt", {"target": "reviewer", "text": "do work"})

        client.agent_prompt("reviewer", "do work", wait={"until": ["done"], "timeout_ms": 5000})
        mock_req.assert_called_with(
            "agent.prompt",
            {"target": "reviewer", "text": "do work", "wait": {"until": ["done"], "timeout_ms": 5000}},
        )

        mock_req.return_value = {"id": "req-1", "result": {"type": "agent_info"}}
        client.agent_wait("reviewer")
        mock_req.assert_called_with("agent.wait", {"target": "reviewer"})

        client.agent_wait("reviewer", until=["done", "blocked"], timeout_ms=10000)
        mock_req.assert_called_with("agent.wait", {"target": "reviewer", "until": ["done", "blocked"], "timeout_ms": 10000})

        mock_req.return_value = {"id": "req-1", "result": {"type": "pane_read", "read": {"text": "hello"}}}
        client.agent_read("reviewer")
        mock_req.assert_called_with(
            "agent.read",
            {"target": "reviewer", "source": "recent", "format": "text", "strip_ansi": True},
        )

        client.agent_read("reviewer", source="visible", lines=50, format="ansi", strip_ansi=False)
        mock_req.assert_called_with(
            "agent.read",
            {"target": "reviewer", "source": "visible", "format": "ansi", "strip_ansi": False, "lines": 50},
        )

        mock_req.return_value = {"id": "req-1", "result": {"type": "ok"}}
        client.agent_send_keys("reviewer", ["down", "enter"])
        mock_req.assert_called_with("agent.send_keys", {"target": "reviewer", "keys": ["down", "enter"]})
