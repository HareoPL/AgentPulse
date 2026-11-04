"""Testy jednostkowe i integracyjne Web Terminala PTY oraz mostka WebSocket (AGP-027).

Weryfikuje:
- Poprawność i parzystość endpointu REST /api/terminal/status,
- Implementację protokołu WebSocket (RFC 6455) w czystym Pythonie (handshake, framing),
- Zarządzanie sesją PTY w Linuksie (openpty, fcntl.ioctl TIOCSWINSZ, kody ANSI, zamykanie),
- Bezpieczną obsługę poleceń JSON (resize, restart) oraz serwowanie widoku /terminal.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import threading
import time
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, patch

import jsonschema
import pytest

from src.server import create_server
from src.terminal_bridge import (
    TerminalBridgeManager,
    TerminalSession,
    compute_accept_key,
    get_default_shell,
    get_terminal_status,
    get_workspace_root,
    is_pty_available,
    read_websocket_frame,
    render_herder_dashboard,
    send_websocket_frame,
)

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"


@pytest.fixture
def terminal_server(tmp_path: Path):
    """Fixture uruchamiający testowy serwer HTTP/WebSocket w tle."""
    server = create_server(host="127.0.0.1", port=0, repo_root=ROOT, web_dir=ROOT / "web")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    server.shutdown()
    server.server_close()


def test_terminal_status_endpoint(terminal_server: str):
    """Weryfikuje odpowiedź HTTP GET /api/terminal/status ze schematem kontraktu."""
    url = f"{terminal_server}/api/terminal/status"
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        assert "application/json" in resp.headers.get("Content-Type", "")
        data = json.loads(resp.read().decode("utf-8"))

    assert data["status"] == "ok"
    assert "pty_available" in data
    assert isinstance(data["pty_available"], bool)
    assert "active_sessions" in data
    assert isinstance(data["active_sessions"], int)
    assert "platform" in data

    # Walidacja ze schematem JSON Schema
    schema_full = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    term_schema = schema_full["$defs"]["terminal_status_response"]
    jsonschema.validate(instance=data, schema=term_schema)


def test_terminal_status_direct():
    """Weryfikuje bezpośrednie wywołanie get_terminal_status()."""
    status = get_terminal_status()
    assert status["status"] == "ok"
    assert isinstance(status["pty_available"], bool)
    assert isinstance(status["active_sessions"], int)
    assert status["active_sessions"] >= 0
    assert status["platform"] == os.sys.platform
    assert "default_shell" in status
    assert "workspace_root" in status


def test_websocket_rfc6455_handshake_key():
    """Weryfikuje obliczanie nagłówka Sec-WebSocket-Accept wg wzorca z RFC 6455."""
    # Znany wektor testowy ze specyfikacji RFC 6455 Section 1.3
    sample_key = "dGhlIHNhbXBsZSBub25jZQ=="
    expected_accept = "s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    actual_accept = compute_accept_key(sample_key)
    assert actual_accept == expected_accept


def test_websocket_frame_encode_decode():
    """Weryfikuje kodowanie i dekodowanie ramek WebSocket (krótkie, średnie, maskowane)."""
    # 1. Tworzymy parę połączonych gniazd TCP (socketpair)
    s_server, s_client = socket.socketpair()
    try:
        # Serwer wysyła ramkę tekstową (unmasked)
        test_payload = "Witaj AgentPulse!".encode("utf-8")
        send_websocket_frame(s_server, 0x1, test_payload)

        # Klient odczytuje ramkę
        opcode, data = read_websocket_frame(s_client)
        assert opcode == 0x1
        assert data == test_payload

        # 2. Klient wysyła ramkę maskowaną do serwera (np. 150 bajtów payloadu)
        long_payload = b"X" * 150
        mask_key = b"\x01\x02\x03\x04"
        masked_data = bytes(b ^ mask_key[i % 4] for i, b in enumerate(long_payload))
        # FIN + text (0x81), MASK=1 + 126
        header = bytes([0x81, 0x80 | 126]) + struct.pack("!H", len(long_payload)) + mask_key
        s_client.sendall(header + masked_data)

        # Serwer odczytuje i odmaskowuje
        opcode, data = read_websocket_frame(s_server)
        assert opcode == 0x1
        assert data == long_payload
    finally:
        s_server.close()
        s_client.close()


def test_pty_session_mocked_linux_lifecycle():
    """Weryfikuje cykl życia PTYSession na zmockowanym środowisku Linux (openpty, ioctl, close)."""
    fake_master_fd = 42
    fake_slave_fd = 43

    mock_proc = MagicMock()
    mock_proc.poll.return_value = None

    mock_fcntl = MagicMock()
    mock_termios = MagicMock()
    mock_termios.TIOCSWINSZ = 0x5414
    mock_pty = MagicMock()
    mock_pty.openpty.return_value = (fake_master_fd, fake_slave_fd)

    with patch("src.terminal_bridge.is_pty_available", return_value=True), \
         patch("src.terminal_bridge.PTY_AVAILABLE", True), \
         patch("src.terminal_bridge.pty", mock_pty), \
         patch("src.terminal_bridge.fcntl", mock_fcntl), \
         patch("src.terminal_bridge.termios", mock_termios), \
         patch("subprocess.Popen", return_value=mock_proc), \
         patch("os.close") as mock_os_close, \
         patch("os.write") as mock_os_write:

        session = TerminalSession(cols=80, rows=24)
        session.start()

        # Sprawdzenie deskryptorów i procesu
        assert session.master_fd == fake_master_fd
        mock_pty.openpty.assert_called_once()
        mock_os_close.assert_called_with(fake_slave_fd)

        # Sprawdzenie zapisu
        session.write(b"ls -la\n")
        mock_os_write.assert_called_with(fake_master_fd, b"ls -la\n")

        # Sprawdzenie resize (ioctl TIOCSWINSZ)
        session.resize(cols=120, rows=40)
        expected_winsize = struct.pack("HHHH", 40, 120, 0, 0)
        mock_fcntl.ioctl.assert_called_with(fake_master_fd, mock_termios.TIOCSWINSZ, expected_winsize)

        # Sprawdzenie sprzątania i zamykania
        session.close()
        mock_proc.terminate.assert_called_once()
        mock_os_close.assert_called_with(fake_master_fd)
        assert session.master_fd is None


def test_pty_session_ansi_codes_preserved():
    """Weryfikuje, że kody ucieczki ANSI nie są modyfikowane ani obcinane w PTYSession."""
    ansi_test_output = b"\x1b[32mAgent Zarz\xc4\x85dca OK\x1b[0m\r\n"

    mock_proc = MagicMock()
    with patch("src.terminal_bridge.is_pty_available", return_value=False), \
         patch("subprocess.Popen", return_value=mock_proc):
        session = TerminalSession()
        session.proc = mock_proc
        mock_proc.stdout.read1.return_value = ansi_test_output

        data = session.read(4096)
        assert data == ansi_test_output
        assert b"\x1b[32m" in data
        assert b"\x1b[0m" in data


def test_terminal_bridge_manager_lifecycle():
    """Weryfikuje rejestrowanie i zliczanie aktywnych sesji w TerminalBridgeManager."""
    mgr = TerminalBridgeManager()
    assert mgr.get_active_sessions_count() == 0

    dummy_session = MagicMock()
    mgr.active_sessions["test_1"] = dummy_session
    assert mgr.get_active_sessions_count() == 1

    status = mgr.get_status()
    assert status["active_sessions"] == 1
    assert status["status"] == "ok"

    del mgr.active_sessions["test_1"]
    assert mgr.get_active_sessions_count() == 0


def test_terminal_http_view_and_offline_assets(terminal_server: str):
    """Weryfikuje, że GET /terminal serwuje stronę terminal.html bez odwołań do CDN."""
    url = f"{terminal_server}/terminal"
    with urllib.request.urlopen(url) as resp:
        assert resp.status == 200
        content = resp.read().decode("utf-8")

    assert "AgentPulse" in content
    assert "xterm" in content
    assert "/ws/terminal" in content
    # Weryfikacja Standardu 1.8.5 offline-first: zakaz CDN
    assert "cdn.jsdelivr.net" not in content
    assert "cdnjs.cloudflare.com" not in content
    assert "unpkg.com" not in content


def test_websocket_upgrade_handshake_integration(terminal_server: str):
    """Weryfikuje integracyjny handshake HTTP 101 Switching Protocols na porcie serwera."""
    host = terminal_server.replace("http://", "").split(":")[0]
    port = int(terminal_server.replace("http://", "").split(":")[1])

    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.connect((host, port))
    try:
        sample_key = "dGhlIHNhbXBsZSBub25jZQ=="
        req = (
            f"GET /ws/terminal HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {sample_key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"\r\n"
        )
        s.sendall(req.encode("utf-8"))

        resp = s.recv(1024).decode("utf-8", errors="replace")
        assert "101 Switching Protocols" in resp
        assert "Upgrade: websocket" in resp
        assert "Sec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=" in resp
    finally:
        s.close()


def test_herder_default_shell_command():
    """Weryfikuje, że domyślna powłoka terminala uruchamia Agenta Zarządcę z flagą --herder."""
    shell_cmd = get_default_shell()
    assert "--herder" in shell_cmd
    assert "src.terminal_bridge" in shell_cmd


def test_herder_dashboard_render_with_mocked_api():
    """Weryfikuje renderowanie ANSI pulpitu Agenta Zarządcy (Herder TUI) z zadanym stanem API."""
    mock_daemon = {
        "status": "ok",
        "mode": "auto",
        "global_pause": False,
        "poll_interval_sec": 5,
        "active_agents_count": 1,
    }
    mock_pulse = {
        "repositories": [{
            "name": "AgentPulse",
            "tasks": [
                {
                    "ticket": "AGP-027",
                    "title": "Konteneryzacja Docker Appliance",
                    "status": "READY_FOR_REVIEW",
                    "role": "devops-docker-engineer",
                },
                {
                    "ticket": "AGP-028",
                    "title": "Kolejne zadanie",
                    "status": "FENCED",
                    "is_blocked": False,
                },
            ],
        }],
    }

    def fake_api_call(endpoint: str, data: dict | None = None) -> dict:
        if "/api/daemon/status" in endpoint:
            return mock_daemon
        if "/api/pulse" in endpoint:
            return mock_pulse
        return {}

    with patch("src.terminal_bridge._herder_api_call", side_effect=fake_api_call):
        output = render_herder_dashboard()
        assert "AGENTPULSE HERDER — AGENT ZARZĄDCA" in output
        assert "Tryb: \x1b[1;33mAUTO\x1b[0m" in output
        assert "AGP-027" in output
        assert "READY_FOR_REVIEW" in output
        assert "AGP-028" in output
        assert "[4/bash]" in output
        assert "Bash" in output
