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

    # Pytanie z prefiksem promptu
    out2 = "Scanning files...\n? Wybierz model bazowy: (1) sonnet (2) opus"
    p2 = client.extract_question_prompt(out2)
    assert p2 is not None
    assert "Wybierz model" in p2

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
