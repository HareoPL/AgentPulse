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
from web_sources import local_assets, page_source

from src.server import create_server
from src.terminal_bridge import (
    TerminalBridgeManager,
    TerminalSession,
    build_herdr_start_command,
    build_tmux_start_command,
    compute_accept_key,
    ensure_herdr_supervisor,
    get_default_shell,
    get_terminal_status,
    get_workspace_root,
    herdr_close_worker,
    herdr_has_terminal,
    herdr_list_terminals,
    herdr_open_worker,
    is_herdr_available,
    is_pty_available,
    is_tmux_available,
    read_websocket_frame,
    render_herder_dashboard,
    send_websocket_frame,
    sync_herder_grid,
    tmux_close_worker_pane,
    tmux_enter_copy_mode,
    tmux_has_session,
    tmux_kill_current_pane,
    tmux_list_panes,
    tmux_open_worker_pane,
    tmux_select_layout,
    tmux_select_next_pane,
    tmux_split_window,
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

    with patch("src.pty_ws.is_pty_available", return_value=True), \
         patch("src.pty_ws.PTY_AVAILABLE", True), \
         patch("src.pty_ws.pty", mock_pty), \
         patch("src.pty_ws.fcntl", mock_fcntl), \
         patch("src.pty_ws.termios", mock_termios), \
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
    with patch("src.pty_ws.is_pty_available", return_value=False), \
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
        parts = [resp.read().decode("utf-8")]
    for asset in local_assets("terminal.html"):
        with urllib.request.urlopen(f"{terminal_server}/{asset}") as resp:
            assert resp.status == 200, f"GET /{asset} != 200"
            parts.append(resp.read().decode("utf-8"))
    content = "\n".join(parts)

    assert "AgentPulse" in content
    assert "xterm" in content
    assert "/ws/terminal" in content
    # Weryfikacja Standardu 1.8.5 offline-first: zakaz CDN
    assert "cdn.jsdelivr.net" not in content
    assert "cdnjs.cloudflare.com" not in content
    assert "unpkg.com" not in content


def test_websocket_upgrade_handshake_integration(terminal_server: str, _test_instance_session: str):
    """Weryfikuje integracyjny handshake HTTP 101 Switching Protocols na porcie serwera (sesja tokenem, AGP-104)."""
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
            f"Authorization: Bearer {_test_instance_session}\r\n"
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

    with patch("src.herder_tui._herder_api_call", side_effect=fake_api_call):
        output = render_herder_dashboard()
        assert "AGENTPULSE HERDER — AGENT ZARZĄDCA" in output
        assert "Tryb: \x1b[1;33mAUTO\x1b[0m" in output
        assert "AGP-027" in output
        assert "READY_FOR_REVIEW" in output
        assert "AGP-028" in output
        assert "[4/bash]" in output
        assert "Bash" in output


def test_agp104_herder_api_call_sends_instance_secret(
    terminal_server: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _test_instance_session: str
) -> None:
    """AGP-104 (e): pulpit Zarządcy wysyła `Authorization: Bearer` z `.apcfg/instance_token`; bez pliku `{}`."""
    from src.herder_tui import _herder_api_call

    urllib.request.install_opener(urllib.request.build_opener())  # bez nagłówka Bearer z tests/conftest.py
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setenv("AGENTPULSE_PORT", terminal_server.rsplit(":", 1)[1])
    token_file = tmp_path / ".apcfg" / "instance_token"

    assert _herder_api_call("/api/terminal/status") == {}

    token_file.parent.mkdir()
    token_file.write_text("zly-sekret-fikcyjny\n", encoding="utf-8")
    assert _herder_api_call("/api/terminal/status") == {}

    token_file.write_text(_test_instance_session + "\n", encoding="utf-8")
    data = _herder_api_call("/api/terminal/status")
    assert data["status"] == "ok" and "active_sessions" in data


def test_herder_dashboard_menu_has_grid_option():
    """Weryfikuje AGP-029: obecność opcji [5/grid] Siatka w menu pulpitu Herdera."""
    with patch("src.herder_tui._herder_api_call", return_value={}):
        output = render_herder_dashboard()
        assert "[5/grid]" in output
        assert "Siatka" in output


def test_tmux_conf_file_contents():
    """Weryfikuje AGP-029: obecność i konfigurację pliku docker/.tmux.conf."""
    conf_path = ROOT / "docker" / ".tmux.conf"
    assert conf_path.is_file(), "Plik docker/.tmux.conf musi istnieć!"
    content = conf_path.read_text(encoding="utf-8")

    # Wymagane dyrektywy Standardu i zadania
    assert "set -g mouse on" in content
    assert "bind -n M-Left select-pane -L" in content
    assert "bind -n M-Right select-pane -R" in content
    assert "bind -n M-Up select-pane -U" in content
    assert "bind -n M-Down select-pane -D" in content
    assert "bind -n M-z resize-pane -Z" in content
    assert "herder-grid" in content
    assert "#121721" in content
    assert "#38bdf8" in content
    assert "#4ade80" in content


def test_docker_compose_and_appliance_tmux_integration():
    """Weryfikuje AGP-029: docker/.tmux.conf jako systemowy /etc/tmux.conf (AGP-038: niezależnie od HOME)."""
    dockerfile = (ROOT / "docker" / "appliance.Dockerfile").read_text(encoding="utf-8")
    assert "tmux" in dockerfile
    assert "COPY docker/.tmux.conf /etc/tmux.conf" in dockerfile

    compose = (ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    assert ".tmux.conf:/etc/tmux.conf:ro" in compose
    assert "/root/" not in compose


def test_tmux_orchestration_command_generation():
    """Weryfikuje AGP-029: generowanie polecenia startowego sesji tmux herder-grid."""
    cmd = build_tmux_start_command("herder-grid")
    assert "tmux new-session" in cmd
    assert "-A" in cmd
    assert "-s herder-grid" in cmd
    assert "-n supervisor" in cmd
    assert "--herder" in cmd
    assert "src.terminal_bridge" in cmd

    custom_cmd = build_tmux_start_command("custom-grid")
    assert "-s custom-grid" in custom_cmd


def test_tmux_has_session_mocked():
    """Weryfikuje AGP-029: sprawdzanie obecności sesji tmux has-session."""
    mock_ok = MagicMock()
    mock_ok.returncode = 0
    mock_fail = MagicMock()
    mock_fail.returncode = 1

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("subprocess.run", return_value=mock_ok):
        assert tmux_has_session("herder-grid") is True

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("subprocess.run", return_value=mock_fail):
        assert tmux_has_session("herder-grid") is False

    with patch("src.tmux_ops.is_tmux_available", return_value=False):
        assert tmux_has_session("herder-grid") is False


def test_tmux_split_window_and_select_layout():
    """Weryfikuje AGP-029: procedurę split-window, nadanie tytułu i wybór siatki tiled."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        m = MagicMock()
        m.returncode = 0
        m.stdout = ""
        return m

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("src.tmux_ops.tmux_has_session", return_value=True), \
         patch("subprocess.run", side_effect=fake_run):

        ok = tmux_open_worker_pane("AGP-029", "/workspace/test-wt", "agy -i 'test'")
        assert ok is True

        # Sprawdzamy wywołanie split-window
        assert any(c[0] == "tmux" and c[1] == "split-window" and "-c" in c for c in calls)
        # Sprawdzamy nadanie tytułu kafelka
        assert any(c[0] == "tmux" and c[1] == "select-pane" and "AGP-029" in c for c in calls)
        # Sprawdzamy reorganizację do layoutu tiled
        assert any(c[0] == "tmux" and c[1] == "select-layout" and "tiled" in c for c in calls)


def test_tmux_select_layout_options():
    """Weryfikuje AGP-029: obsługę wariantów układów kafelków (tiled, horiz, vert, zoom)."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        m = MagicMock()
        m.returncode = 0
        return m

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("src.tmux_ops.tmux_has_session", return_value=True), \
         patch("subprocess.run", side_effect=fake_run):

        # 1. Tiled
        assert tmux_select_layout("tiled") is True
        assert calls[-1] == ["tmux", "select-layout", "-t", "herder-grid", "tiled"]

        # 2. Even horizontal
        assert tmux_select_layout("even-horizontal") is True
        assert calls[-1] == ["tmux", "select-layout", "-t", "herder-grid", "even-horizontal"]

        # 3. Even vertical
        assert tmux_select_layout("even-vertical") is True
        assert calls[-1] == ["tmux", "select-layout", "-t", "herder-grid", "even-vertical"]

        # 4. Zoom
        assert tmux_select_layout("zoom") is True
        assert calls[-1] == ["tmux", "resize-pane", "-t", "herder-grid", "-Z"]


def test_tmux_close_worker_pane():
    """Weryfikuje AGP-029: zamykanie kafelka na podstawie tytułu ticketa i reorganizację."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        m = MagicMock()
        m.returncode = 0
        if "list-panes" in cmd:
            m.stdout = "%1:supervisor\n%2:AGP-029\n%3:AGP-030\n"
        return m

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("src.tmux_ops.tmux_has_session", return_value=True), \
         patch("subprocess.run", side_effect=fake_run):

        ok = tmux_close_worker_pane("AGP-029")
        assert ok is True
        # Sprawdzamy, czy zamknięto właściwy identyfikator panelu %2
        assert any(c[0] == "tmux" and c[1] == "kill-pane" and "%2" in c for c in calls)
        # Sprawdzamy reorganizację do tiled
        assert any(c[0] == "tmux" and c[1] == "select-layout" and "tiled" in c for c in calls)


def test_tmux_list_panes_parsing():
    """Weryfikuje AGP-029: parsowanie listy paneli tmux w strukturę słownikową."""
    sample_stdout = "%1\t1\tsupervisor\t/workspace\t120\t35\n%2\t0\tAGP-029\t/workspace/.worktrees/wt\t60\t35\n"

    mock_res = MagicMock()
    mock_res.returncode = 0
    mock_res.stdout = sample_stdout

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("src.tmux_ops.tmux_has_session", return_value=True), \
         patch("subprocess.run", return_value=mock_res):

        panes = tmux_list_panes("herder-grid")
        assert len(panes) == 2
        assert panes[0]["pane_id"] == "%1"
        assert panes[0]["active"] is True
        assert panes[0]["title"] == "supervisor"
        assert panes[0]["width"] == 120
        assert panes[0]["height"] == 35

        assert panes[1]["pane_id"] == "%2"
        assert panes[1]["active"] is False
        assert panes[1]["title"] == "AGP-029"


def test_terminal_layout_and_grid_api_endpoints(terminal_server: str):
    """Weryfikuje AGP-029: endpointy POST /api/terminal/layout oraz GET /api/terminal/grid."""
    # 1. POST /api/terminal/layout
    url_layout = f"{terminal_server}/api/terminal/layout"
    req = urllib.request.Request(
        url_layout,
        data=json.dumps({"layout": "tiled"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert "layout" in data
        assert data["layout"] == "tiled"

    # 2. GET /api/terminal/grid
    url_grid = f"{terminal_server}/api/terminal/grid"
    req_grid = urllib.request.Request(url_grid)
    with urllib.request.urlopen(req_grid) as resp_grid:
        assert resp_grid.status == 200
        grid_data = json.loads(resp_grid.read().decode("utf-8"))
        assert grid_data["status"] == "ok"
        assert "tmux_available" in grid_data
        assert isinstance(grid_data["panes"], list)


def test_launch_agent_cli_with_tmux_pane(tmp_path: Path):
    """Weryfikuje AGP-029: uruchomienie Agenta z use_tmux=True otwiera kafelek w siatce herder-grid."""
    from src.launcher import launch_agent_cli

    # Inicjalizacja repozytorium testowego
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    (tasks_dir / "AGP-029.md").write_text("# AGP-029\n## Cel\nCel testu\n", encoding="utf-8")

    fake_opened = []

    def mock_open_pane(ticket, work_dir, command=None, session_name="herder-grid"):
        fake_opened.append((ticket, str(work_dir), command))
        return True

    with patch("src.launcher.is_tmux_available", return_value=True), \
         patch("src.launcher.tmux_has_session", return_value=True), \
         patch("src.launcher.tmux_open_worker_pane", side_effect=mock_open_pane), \
         patch("src.launcher.prepare_worktree", return_value=(tmp_path, "feat/AGP-029-test")):

        res = launch_agent_cli(tmp_path, "AGP-029", use_tmux=True, dry_run=False)
        assert res["status"] == "ok"
        assert res["tmux_pane"] is True
        assert "kafelek tmux" in res["message"]
        assert len(fake_opened) == 1
        assert fake_opened[0][0] == "AGP-029"


def test_tmux_pane_actions_helpers():
    """Weryfikuje AGP-029: helpery akcji kafelków (split_window, kill, next, copy_mode)."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        m = MagicMock()
        m.returncode = 0
        return m

    with patch("src.tmux_ops.is_tmux_available", return_value=True), \
         patch("src.tmux_ops.tmux_has_session", return_value=True), \
         patch("subprocess.run", side_effect=fake_run):

        # 1. Split horizontal (side by side)
        assert tmux_split_window("h") is True
        assert any(c[0] == "tmux" and c[1] == "split-window" and "-h" in c for c in calls)

        # 2. Split vertical (top/bottom)
        assert tmux_split_window("v") is True
        assert any(c[0] == "tmux" and c[1] == "split-window" and "-v" in c for c in calls)

        # 3. Kill pane
        assert tmux_kill_current_pane() is True
        assert any(c[0] == "tmux" and c[1] == "kill-pane" for c in calls)

        # 4. Select next pane
        assert tmux_select_next_pane() is True
        assert any(c[0] == "tmux" and c[1] == "select-pane" and ":.+" in c for c in calls)

        # 5. Copy mode
        assert tmux_enter_copy_mode() is True
        assert any(c[0] == "tmux" and c[1] == "copy-mode" for c in calls)


def test_terminal_pane_action_api_endpoint(terminal_server: str):
    """Weryfikuje AGP-029: endpoint POST /api/terminal/pane/action."""
    url = f"{terminal_server}/api/terminal/pane/action"
    req = urllib.request.Request(
        url,
        data=json.dumps({"action": "next"}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert "action" in data
        assert data["action"] == "next"


def test_herdr_helpers_lifecycle(tmp_path: Path):
    """Weryfikuje AGP-029: helpery cyklu życia i poleceń Herdr (hc / herdr-core)."""
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        m = MagicMock()
        m.returncode = 0
        if cmd[1] == "ls":
            m.stdout = json.dumps({"terminals": [{"address": "t1", "name": "supervisor", "state": "live"}]})
        elif cmd[1] == "get":
            m.stdout = json.dumps({"address": "t1", "name": "supervisor", "state": "live"})
        else:
            m.stdout = ""
        return m

    with patch("src.herdr_ops.is_herdr_available", return_value=True), \
         patch("src.herdr_ops.get_herdr_bin", return_value="hc"), \
         patch("subprocess.run", side_effect=fake_run):

        # 1. Sprawdzenie obecności terminala
        assert herdr_has_terminal("supervisor") is True
        assert any(c[0] == "hc" and c[1] == "get" and "supervisor" in c for c in calls)

        # 2. Uruchomienie Zarządcy w tle
        assert ensure_herdr_supervisor(tmp_path) is True

        # 3. Polecenie startowe
        cmd_str = build_herdr_start_command("supervisor")
        assert "hc" in cmd_str
        assert "supervisor" in cmd_str
        assert "--herder" in cmd_str

        # 4. Uruchomienie workera
        assert herdr_open_worker("AGP-029", tmp_path, "python -m pytest") is True
        assert any(c[0] == "hc" and c[1] == "run" and "--name" in c and "AGP-029" in c for c in calls)

        # 5. Zamknięcie workera
        assert herdr_close_worker("AGP-029") is True
        assert any(c[0] == "hc" and c[1] == "kill" and "AGP-029" in c for c in calls)
        assert any(c[0] == "hc" and c[1] == "rm" and "AGP-029" in c for c in calls)

        # 6. Lista terminali
        terms = herdr_list_terminals()
        assert len(terms) == 1
        assert terms[0]["name"] == "supervisor"


def test_launch_agent_cli_with_herdr(tmp_path: Path):
    """Weryfikuje uruchomienie Agenta Wykonawczego przez Herdr (hc run) w worktree."""
    from src.launcher import launch_agent_cli

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    (tasks_dir / "AGP-029.md").write_text("# AGP-029\n## Cel\nCel testu Herdr\n", encoding="utf-8")

    fake_workers = []

    def mock_herdr_worker(ticket, work_dir, command=None, max_agents=None):
        fake_workers.append((ticket, str(work_dir), command))
        return True

    with patch("src.launcher.is_herdr_available", return_value=True), \
         patch("src.launcher.herdr_open_worker", side_effect=mock_herdr_worker), \
         patch("src.launcher.prepare_worktree", return_value=(tmp_path, "feat/AGP-029-herdr")):

        res = launch_agent_cli(tmp_path, "AGP-029", dry_run=False)
        assert res["status"] == "ok"
        assert res["herdr_pane"] is True
        assert "Herdr" in res["message"]
        assert len(fake_workers) == 1
        assert fake_workers[0][0] == "AGP-029"


def test_docker_appliance_and_compose_herdr_integration():
    """Weryfikuje AGP-029: instalację Herdr Core, Claude, agy; poświadczenia w .apcfg/home zamiast profilu hosta (AGP-038)."""
    dockerfile = (ROOT / "docker" / "appliance.Dockerfile").read_text(encoding="utf-8")
    assert "ARG HC_VERSION=" in dockerfile
    assert "ARG CLAUDE_CODE_VERSION=" in dockerfile
    assert "ARG AGY_VERSION=" in dockerfile
    assert "/usr/local/bin/herder" in dockerfile

    compose = (ROOT / "docker" / "docker-compose.yml").read_text(encoding="utf-8")
    for host_profile_mount in (".gemini:", ".claude:", ".claude.json:", ".config:", ".gitconfig:"):
        assert host_profile_mount not in compose
    assert "HOME=/workspace/.apcfg/home" in compose
    assert "/.apcfg/secrets.env" in compose
    assert "HERDR_SOCKET_PATH=/workspace/.apcfg/home/.config/herdr/herdr.sock" in compose


def test_herdr_questions_rest_endpoints(terminal_server: str):
    """Weryfikuje AGP-029: endpointy GET /api/herdr/questions oraz POST /api/herdr/questions/answer."""
    import urllib.request
    from src.question_buffer import get_question_buffer

    buf = get_question_buffer()
    buf.clear()
    buf.add_or_update("AGP-027", "Worker C", "Czy użyć xterm-addon-fit?", initial_state="RESOLVED_BY_PLANNER")
    q_human = buf.add_or_update("AGP-029", "Worker A", "Jaki timeout Herdr?", initial_state="PENDING_HUMAN")

    # 1. GET /api/herdr/questions
    req_get = urllib.request.Request(f"{terminal_server}/api/herdr/questions")
    with urllib.request.urlopen(req_get, timeout=3.0) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert "pending_human" in data
        assert "resolved_by_planner" in data
        assert "AGP-029" in data["pending_human"]
        assert data["total_pending_human_count"] >= 1

    # 2. POST /api/herdr/questions/answer
    ans_payload = json.dumps({
        "ticket": "AGP-029",
        "question_id": q_human.id,
        "answer": "5000ms"
    }).encode("utf-8")
    req_post = urllib.request.Request(
        f"{terminal_server}/api/herdr/questions/answer",
        data=ans_payload,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_post, timeout=3.0) as resp2:
        assert resp2.status == 200
        data2 = json.loads(resp2.read().decode("utf-8"))
        assert data2["ticket"] == "AGP-029"
        assert data2["question_id"] == q_human.id

    # Sprawdzenie czy w buforze stan został zaktualizowany
    item = buf.get_item(q_human.id)
    assert item is not None
    assert item.human_answer == "5000ms"


def test_active_agents_list_and_endpoints(terminal_server: str):
    """Weryfikuje pobieranie listy aktywnych agentów i akcji focus / send_keys / layout main-vertical."""
    from src.terminal_bridge import (
        get_active_agents_list,
        tmux_select_pane,
        tmux_send_keys,
    )
    agents = get_active_agents_list()
    assert len(agents) >= 1
    assert agents[0]["role"] == "supervisor"
    assert "status" in agents[0]

    # Test endpointu GET /api/terminal/agents
    req_agents = urllib.request.Request(f"{terminal_server}/api/terminal/agents")
    with urllib.request.urlopen(req_agents, timeout=3.0) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert "agents" in data
        assert isinstance(data["agents"], list)

    # Test POST /api/terminal/pane/action z akcją focus
    req_focus = urllib.request.Request(
        f"{terminal_server}/api/terminal/pane/action",
        data=json.dumps({"action": "focus", "target": "%0"}).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_focus, timeout=3.0) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res["action"] == "focus"

    # Test POST /api/terminal/pane/action z akcją send_keys
    req_keys = urllib.request.Request(
        f"{terminal_server}/api/terminal/pane/action",
        data=json.dumps({"action": "send_keys", "keys": "echo test"}).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_keys, timeout=3.0) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res["action"] == "send_keys"

    # Test POST /api/terminal/layout z layoutem main-vertical (Master-Detail)
    req_layout = urllib.request.Request(
        f"{terminal_server}/api/terminal/layout",
        data=json.dumps({"layout": "main-vertical"}).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_layout, timeout=3.0) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res["layout"] == "main-vertical"

    # Test POST /api/terminal/pane/action z akcją new_tab
    req_new_tab = urllib.request.Request(
        f"{terminal_server}/api/terminal/pane/action",
        data=json.dumps({"action": "new_tab", "name": "test-tab"}).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_new_tab, timeout=3.0) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res["status"] == "ok"
        assert res["name"] == "test-tab"

    # Test POST /api/terminal/pane/action z akcją close_tab
    req_close_tab = urllib.request.Request(
        f"{terminal_server}/api/terminal/pane/action",
        data=json.dumps({"action": "close_tab", "target": "test-tab"}).encode("utf-8"),
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req_close_tab, timeout=3.0) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res["action"] == "close_tab"
        assert res["applied"] is True


def test_terminal_session_multi_tab_command_resolution():
    """Weryfikuje izolację poleceń startowych PTY dla poszczególnych kart (supervisor vs worker)."""
    from src.terminal_bridge import TerminalSession, build_herdr_start_command

    # 1. Polecenie dla Zarządcy (supervisor)
    sup_cmd = build_herdr_start_command("supervisor")
    assert "supervisor" in sup_cmd
    assert "--herder" in sup_cmd

    # 2. Polecenie dla dedykowanego workera / karty
    worker_cmd = build_herdr_start_command("worker-42")
    assert "worker-42" in worker_cmd
    assert "--herder" not in worker_cmd
    assert "bash" in worker_cmd

    # 3. Sesja PTY z parametrem terminal_name
    sess_worker = TerminalSession(terminal_name="worker-42")
    assert sess_worker.terminal_name == "worker-42"
    cmd_worker = sess_worker._resolve_shell_command()
    assert "worker-42" in cmd_worker


def test_ensure_herdr_config_file_repairs_invalid_toml_and_incremental_utf8(tmp_path: Path):
    """Weryfikuje naprawę uszkodzonego config.toml Herdr oraz inkrementalne dekodowanie UTF-8 na granicach odczytu PTY."""
    import codecs
    from src.terminal_bridge import _ensure_herdr_config_file

    cfg_dir = tmp_path / ".config" / "herdr"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    cfg_file = cfg_dir / "config.toml"
    cfg_file.write_text('onboarding = false\n[terminal]\ndefault_shell = " /bin/bash\\\nnew_cwd\n', encoding="utf-8")

    _ensure_herdr_config_file(cfg_dir)

    repaired = cfg_file.read_text(encoding="utf-8")
    assert "onboarding = false" in repaired
    assert 'default_shell = "/bin/bash"' in repaired
    assert "[update]" in repaired
    assert "version_check = false" in repaired
    assert "\\\n" not in repaired

    # Weryfikacja inkrementalnego dekodera UTF-8 dla przeciętego 3-bajtowego znaku ramki Herdr ('─' = \xe2\x94\x80)
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    chunk1 = b"settings \xe2\x94"
    chunk2 = b"\x80 integrations"
    out1 = decoder.decode(chunk1, final=False)
    out2 = decoder.decode(chunk2, final=False)
    assert out1 == "settings "
    assert out2 == "─ integrations"
    assert (out1 + out2) == "settings ─ integrations"


def test_herdr_arrange_layout_and_extra_actions(tmp_path: Path):
    """Weryfikuje AGP-029: herdr_arrange_layout (Master-Detail, Auto-Siatka, Podział 1/N, Siatka->Karty) oraz herdr_pane_extra_action."""
    from src.herdr_client import HerdrClient
    from src.terminal_bridge import (
        herdr_arrange_layout,
        herdr_pane_extra_action,
        sync_active_worktrees_to_herdr,
    )

    class FakeHerdrSocketClient(HerdrClient):
        def __init__(self):
            super().__init__()
            self.calls = []

        def is_socket_available(self):
            return True

        def send_socket_request(self, method, params=None):
            self.calls.append((method, params or {}))
            if method == "session.snapshot":
                return {
                    "id": "1",
                    "result": {
                        "snapshot": {
                            "focused_workspace_id": "w1",
                            "focused_tab_id": "w1:t1",
                            "focused_pane_id": "w1:p1",
                            "tabs": [
                                {"tab_id": "w1:t1", "workspace_id": "w1", "index": 1, "label": "supervisor", "focused": True},
                                {"tab_id": "w1:t2", "workspace_id": "w1", "index": 2, "label": "AGP-029", "focused": False},
                                {"tab_id": "w1:t3", "workspace_id": "w1", "index": 3, "label": "AGP-030", "focused": False},
                            ],
                            "panes": [
                                {"pane_id": "w1:p1", "tab_id": "w1:t1", "workspace_id": "w1", "title": "supervisor", "focused": True, "rect": {"x": 0, "y": 0, "width": 80, "height": 24}},
                                {"pane_id": "w1:p2", "tab_id": "w1:t2", "workspace_id": "w1", "title": "AGP-029", "focused": False, "rect": {"x": 0, "y": 0, "width": 80, "height": 24}},
                                {"pane_id": "w1:p3", "tab_id": "w1:t3", "workspace_id": "w1", "title": "AGP-030", "focused": False, "rect": {"x": 0, "y": 0, "width": 80, "height": 24}},
                            ],
                            "agents": [],
                        }
                    },
                }
            if method == "pane.read":
                return {"id": "2", "result": {"read": {"text": "Antigravity Supervisor Ready >"}}}
            if method == "tab.create":
                return {"id": "3", "result": {"tab_id": "w1:t4", "pane_id": "w1:p4"}}
            return {"id": "4", "result": {"changed": True}}

    fake_client = FakeHerdrSocketClient()

    # 1. Master-Detail (main-vertical): Zarządca 45% po lewej, workerzy w kolumnie po prawej
    assert herdr_arrange_layout(fake_client, "main-vertical") is True
    move_calls = [p for c, p in fake_client.calls if c == "pane.move"]
    assert any(
        p.get("pane_id") == "w1:p2"
        and p.get("destination", {}).get("target_pane_id") == "w1:p1"
        and p.get("destination", {}).get("split") == "right"
        and p.get("destination", {}).get("ratio") == 0.45
        for p in move_calls
    )
    assert any(
        p.get("pane_id") == "w1:p3"
        and p.get("destination", {}).get("target_pane_id") == "w1:p2"
        and p.get("destination", {}).get("split") == "down"
        and p.get("destination", {}).get("ratio") == 0.5
        for p in move_calls
    )

    # 2. Auto-Siatka 2D (tiled)
    fake_client.calls.clear()
    assert herdr_arrange_layout(fake_client, "tiled") is True
    assert any(c == "pane.move" for c, _ in fake_client.calls)

    # 3. Proporcjonalny podział względem otwartych okien (rebalance / 1/N)
    fake_client.calls.clear()
    assert herdr_arrange_layout(fake_client, "rebalance") is True
    move_calls_reb = [p for c, p in fake_client.calls if c == "pane.move"]
    # Przy 3 otwartych oknach pierwszy podział ma ratio = 1/3 = 0.333, drugi 1/2 = 0.5
    assert any(p.get("destination", {}).get("ratio") == 0.333 for p in move_calls_reb)
    assert any(p.get("destination", {}).get("ratio") == 0.5 for p in move_calls_reb)

    # 4. Dodatkowe akcje Herdr (supervisor_output, start_agent, reload_config)
    with patch("src.herdr_client.HerdrClient", return_value=fake_client):
        out_res = herdr_pane_extra_action("supervisor_output")
        assert out_res["applied"] is True
        assert "Antigravity Supervisor Ready" in out_res["output"]

        ag_res = herdr_pane_extra_action("start_agent", target="supervisor", direction="agy")
        assert ag_res["applied"] is True

        cfg_res = herdr_pane_extra_action("reload_config")
        assert cfg_res["applied"] is True

    # 5. Synchronizacja aktywnych katalogów .worktrees/* do kart Herdr z poszanowaniem max_concurrent_agents
    wt_root = tmp_path / ".worktrees" / "AgentPulse-AGP-099"
    wt_root.mkdir(parents=True)
    # AGP-059: limit z <przestrzeń>/.apcfg/daemon_control.json dla repozytorium bazowego worktree (AgentPulse)
    (tmp_path / "AgentPulse" / ".git").mkdir(parents=True)
    (tmp_path / ".apcfg").mkdir()
    with patch("src.herdr_ops.is_herdr_available", return_value=True), \
         patch("src.herdr_ops.get_herdr_bin", return_value="herdr"), \
         patch("src.herdr_client.HerdrClient", return_value=fake_client), \
         patch.dict(os.environ, {"AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}):
        # Domyślnie max_concurrent_agents = 1, a w fake_client działają już 2 workerzy (AGP-029, AGP-030) -> blokada
        assert sync_active_worktrees_to_herdr(tmp_path) == 0

        # Po zwiększeniu limitu max_concurrent_agents w daemon_control.json -> otwiera AGP-099
        (tmp_path / ".apcfg" / "daemon_control.json").write_text(
            json.dumps({
                "mode": "auto",
                "repositories": {
                    "AgentPulse": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 5}
                },
            }),
            encoding="utf-8",
        )
        opened_count = sync_active_worktrees_to_herdr(tmp_path)
        assert opened_count == 1
        assert any(c == "tab.create" and p.get("label") == "AGP-099" for c, p in fake_client.calls)


def test_terminal_clipboard_osc52_shortcuts_and_contextmenu():
    """Weryfikuje AGP-029: obsługę schowka OSC 52, skrótów Ctrl+C / Ctrl+V oraz wyłączenie menu kontekstowego przeglądarki nad Herdr."""
    from src.herdr_client import HerdrClient

    html_content = page_source("terminal.html")
    assert "registerOscHandler(52" in html_content
    assert "inspectChunkForOsc52" not in html_content
    assert "normalizeCopiedTerminalText" in html_content
    assert "attachCustomKeyEventHandler" in html_content
    assert "pasteFromSystemClipboard" in html_content
    assert "addEventListener('contextmenu'" in html_content

    # Weryfikacja fallbacku pane.read do source='visible' przy pustym recent_unwrapped (np. ekran OAuth w agy)
    class AltScreenHerdrClient(HerdrClient):
        def is_socket_available(self):
            return True

        def resolve_pane_id(self, name=None):
            return "w1:p1"

        def send_socket_request(self, method, params=None):
            if method == "pane.read":
                if (params or {}).get("source") == "recent_unwrapped":
                    return {"id": "1", "result": {"read": {"text": "   "}}}
                if (params or {}).get("source") == "visible":
                    return {"id": "2", "result": {"read": {"text": "Welcome to the Antigravity CLI"}}}
            return {"id": "3", "result": {"type": "ok"}}

    c = AltScreenHerdrClient()
    assert c.read_terminal_output("supervisor") == "Welcome to the Antigravity CLI"


def test_herdr_pytest_guard_and_max_concurrent_agents_limit(tmp_path: Path):
    """Weryfikuje AGP-029: blokadę produkcyjnego gniazda Herdr podczas pytest (ochrona przed AGP-103/AGP-106) oraz egzekwowanie max_concurrent_agents."""
    import pytest
    from src.herdr_client import HerdrClient, get_default_socket_path, home_socket_path
    from src.launcher import TaskBlockedError, launch_agent_cli
    from src.terminal_bridge import (
        cleanup_orphaned_herdr_panes,
        herdr_open_worker,
        is_herdr_available,
    )

    # 1. Podczas działania pytest is_herdr_available() musi zwracać False, nawet gdy binarka herdr jest zainstalowana
    with patch("shutil.which", return_value="/usr/local/bin/herdr"):
        assert is_herdr_available() is False

    # 2. HerdrClient blokuje dostęp do domyślnego produkcyjnego gniazda podczas pytest
    for prod_sock in (home_socket_path(), get_default_socket_path()):
        prod_client = HerdrClient(socket_path=prod_sock)
        assert prod_client._is_blocked_by_pytest_guard() is True
        assert prod_client.is_socket_available() is False
        assert prod_client.send_socket_request("session.snapshot") is None

    # 3. Egzekwowanie limitu max_concurrent_agents oraz czyszczenie osieroconych paneli pytest
    class GuardedFakeHerdrClient(HerdrClient):
        def __init__(self):
            super().__init__(socket_path=tmp_path / "herdr.sock")
            self.calls = []
            self.tabs = [
                {"tab_id": "w1:t1", "label": "supervisor", "focused": True},
                {"tab_id": "w1:t2", "label": "AGP-029", "focused": False},
            ]
            self.panes = [
                {"pane_id": "w1:p1", "tab_id": "w1:t1", "title": "supervisor", "cwd": "/workspace"},
                # AGP-059: fikcyjny korzeń bez repozytorium bazowego -> karta liczona zachowawczo do każdego repozytorium
                {"pane_id": "w1:p2", "tab_id": "w1:t2", "title": "AGP-029", "cwd": "/atrapa-ws-agp059/.worktrees/AgentPulse-AGP-029"},
                {"pane_id": "w1:p99", "tab_id": "w1:t99", "title": "AGP-106", "cwd": "/tmp/pytest-of-root/pytest-0/.worktrees/test-AGP-106 (deleted)"},
            ]

        def is_socket_available(self):
            return True

        def send_socket_request(self, method, params=None):
            self.calls.append((method, params or {}))
            if method == "session.snapshot":
                return {"id": "1", "result": {"snapshot": {"workspaces": [{"workspace_id": "w1"}], "tabs": list(self.tabs), "panes": list(self.panes)}}}
            if method == "pane.close":
                pid = (params or {}).get("pane_id")
                self.panes = [p for p in self.panes if p["pane_id"] != pid]
                return {"id": "2", "result": {"changed": True}}
            if method == "tab.create":
                lbl = (params or {}).get("label", "new")
                self.tabs.append({"tab_id": f"w1:t_{lbl}", "label": lbl, "focused": True})
                return {"id": "3", "result": {"root_pane": {"pane_id": f"w1:p_{lbl}"}}}
            return {"id": "4", "result": {"changed": True}}

    fake_c = GuardedFakeHerdrClient()

    # 3a. Czyszczenie osieroconego panelu z /tmp/pytest-of-root
    closed = cleanup_orphaned_herdr_panes(fake_c)
    assert closed == 1
    assert any(m == "pane.close" and p.get("pane_id") == "w1:p99" for m, p in fake_c.calls)

    # 3b. Przy max_concurrent_agents = 1 i 1 aktywnym workerze (AGP-029), otwarcie nowego workera (AGP-030) jest blokowane
    (tmp_path / ".apcfg").mkdir(exist_ok=True)
    (tmp_path / ".apcfg" / "daemon_control.json").write_text(
        json.dumps({
            "mode": "manual",
            "repositories": {
                tmp_path.name: {"enabled": True, "execution_mode": "sequential", "max_concurrent_agents": 1}
            },
        }),
        encoding="utf-8",
    )

    with patch.dict(os.environ, {"AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}), \
         patch("src.herdr_ops.is_herdr_available", return_value=True), \
         patch("src.herdr_ops.get_herdr_bin", return_value="herdr"), \
         patch("src.herdr_supervisor.ensure_herdr_supervisor", return_value=True), \
         patch("src.herdr_client.HerdrClient", return_value=fake_c):
        # Próba uruchomienia drugiego workera (AGP-030) powyżej limitu 1 -> False
        assert herdr_open_worker("AGP-030", tmp_path, "agy") is False
        # Ponowne wywołanie dla już otwartego workera (AGP-029) -> przełącza fokus bez tworzenia duplikatu
        assert herdr_open_worker("AGP-029", tmp_path, "agy") is True
        assert any(m == "tab.focus" and p.get("tab_id") == "w1:t2" for m, p in fake_c.calls)

    # 3c. launch_agent_cli również rzuca TaskBlockedError, gdy osiągnięto limit max_concurrent_agents
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-030.md").write_text("# AGP-030\n## Cel\nTest limitu\n", encoding="utf-8")

    with patch.dict(os.environ, {"AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}), \
         patch("src.launcher.is_herdr_available", return_value=True), \
         patch("src.herdr_ops.is_herdr_available", return_value=True), \
         patch("src.herdr_ops.get_herdr_bin", return_value="herdr"), \
         patch("src.herdr_client.HerdrClient", return_value=fake_c), \
         patch("src.launcher.prepare_worktree", return_value=(tmp_path, "feat/AGP-030-test")):
        with pytest.raises(TaskBlockedError, match="limit równoległych agentów"):
            launch_agent_cli(tmp_path, "AGP-030", use_tmux=True, dry_run=False)

    # 4. Weryfikacja środowiska Terminala Gita (git-bash), LS_COLORS bez zielonego tła (ow=01;36), .apcfg oraz konfigurowalnych Szybkich Akcji
    from src.server import resolve_apcfg_path
    from src.terminal_bridge import (
        _GIT_BASH_RC_CONTENT,
        get_quick_actions,
        save_quick_actions,
    )
    assert "GIT-BASH" in _GIT_BASH_RC_CONTENT
    assert "alias gs='git status -sb'" in _GIT_BASH_RC_CONTENT
    assert "ow=01;36" in _GIT_BASH_RC_CONTENT
    assert "git-graph" in _GIT_BASH_RC_CONTENT

    # Test migracji i ścieżki .apcfg
    ws_dir = tmp_path / "ws_test"
    apcfg_dir = ws_dir / ".apcfg"
    apcfg_dir.mkdir(parents=True)
    old_ctrl = ws_dir / "daemon_control.json"
    old_ctrl.write_text('{"mode":"manual"}', encoding="utf-8")
    resolved_ctrl = resolve_apcfg_path(ws_dir, "daemon_control.json")
    assert resolved_ctrl == apcfg_dir / "daemon_control.json"
    assert resolved_ctrl.exists()
    assert not old_ctrl.exists()

    # Test zapisu i odczytu własnych przycisków szybkich akcji (.apcfg/quick_actions.json)
    qa_file = apcfg_dir / "quick_actions.json"
    with patch("src.terminal_bridge._get_quick_actions_file", return_value=qa_file):
        saved = save_quick_actions([{"id": "qa1", "label": "🚀 Deploy", "command": "git push", "enter": True}])
        assert len(saved) == 1
        assert saved[0]["label"] == "🚀 Deploy"
        loaded = get_quick_actions()
        assert len(loaded) == 1
        assert loaded[0]["command"] == "git push"

    dockerfile_txt = (ROOT / "docker" / "appliance.Dockerfile").read_text(encoding="utf-8")
    assert "git-lfs" in dockerfile_txt
    assert "tig" in dockerfile_txt
    assert "/usr/local/bin/git-bash" in dockerfile_txt

    term_html = page_source("terminal.html")
    assert "selectQuestionForChat" in term_html
    assert "pasteQuestionIntoChatWithNewline" in term_html
    assert "textarea-agy-chat" in term_html
    assert "quick-action-modal" in term_html
    assert "executeTerminalQuickCommand" in term_html
    assert "Git Graph" in term_html
    assert "updateSplitRestoreButton" in term_html
    assert "↩️ Przywróć" in term_html

    # 5. Weryfikacja repair_herdr_tab_labels (naprawa zduplikowanych zakładek 'supervisor', gdy jedna jest w .worktrees/AgentPulse-AGP-029)
    from src.terminal_bridge import repair_herdr_tab_labels

    class DupSupervisorHerdrClient(HerdrClient):
        def __init__(self):
            super().__init__(socket_path=tmp_path / "herdr2.sock")
            self.renames = []

        def is_socket_available(self):
            return True

        def send_socket_request(self, method, params=None):
            if method == "session.snapshot":
                return {
                    "id": "1",
                    "result": {
                        "snapshot": {
                            "tabs": [
                                {"tab_id": "w1:t2Y", "label": "supervisor", "focused": True, "pane_count": 1},
                                {"tab_id": "w1:t31", "label": "supervisor", "focused": False, "pane_count": 1},
                            ],
                            "panes": [
                                {"pane_id": "w1:pX", "tab_id": "w1:t2Y", "cwd": "/workspace/.worktrees/AgentPulse-AGP-029"},
                                {"pane_id": "w1:pW", "tab_id": "w1:t31", "cwd": "/workspace/AgentPulse"},
                            ],
                        }
                    },
                }
            if method == "tab.rename":
                self.renames.append(params)
                return {"id": "2", "result": {"changed": True}}
            return {"id": "3", "result": {"changed": True}}

    dup_client = DupSupervisorHerdrClient()
    repair_herdr_tab_labels(dup_client)
    assert any(r.get("tab_id") == "w1:t2Y" and r.get("label") == "AGP-029" for r in dup_client.renames)


def test_agp087_terminal_agents_spaces_and_layout_actions(terminal_server: str) -> None:
    """AGP-087 Wyrocznia (a, b, d): GET /api/terminal/agents z workspaces oraz POST layout i focus_workspace."""
    fake_agents = [
        {
            "id": "1",
            "name": "supervisor",
            "title": "Zarządca",
            "role": "supervisor",
            "active": True,
            "status": "ready",
            "backend": "herdr",
            "pane_count": 2,
            "workspace_id": "w1",
            "space": "Supervisor",
        },
        {
            "id": "2",
            "name": "AGP-087",
            "title": "AGP-087",
            "role": "worker",
            "active": False,
            "status": "ready",
            "backend": "herdr",
            "pane_count": 1,
            "workspace_id": "w2",
            "space": "AgentPulse",
        },
    ]
    fake_workspaces = [
        {"workspace_id": "w1", "label": "Supervisor", "active": True, "is_split": True, "pane_count": 2, "agent_count": 1},
        {"workspace_id": "w2", "label": "AgentPulse", "active": False, "is_split": False, "pane_count": 1, "agent_count": 1},
    ]

    with patch("src.server.get_active_agents_list", return_value=fake_agents), \
         patch("src.herdr_workers.get_workspaces_summary", return_value=(fake_workspaces, "w1")):
        # 1. GET /api/terminal/agents
        req = urllib.request.Request(f"{terminal_server}/api/terminal/agents")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))

        assert data["status"] == "ok"
        assert data["active_workspace_id"] == "w1"
        assert len(data["workspaces"]) == 2
        assert data["workspaces"][0]["label"] == "Supervisor"
        assert data["workspaces"][0]["is_split"] is True
        assert data["workspaces"][1]["label"] == "AgentPulse"
        assert data["workspaces"][1]["is_split"] is False
        assert data["agents"][0]["workspace_id"] == "w1"
        assert data["agents"][0]["space"] == "Supervisor"

        # Walidacja ze schematem kontraktu pulse-api.schema.json
        schema_full = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        agent_schema = schema_full["$defs"]["terminal_agents_response"]
        jsonschema.validate(instance=data, schema=agent_schema)

    # 2. POST /api/terminal/pane/action: focus_workspace
    called_methods = []

    class MockHerdrClient:
        def is_socket_available(self) -> bool:
            return True

        def get_snapshot(self) -> dict:
            return {
                "tabs": [{"tab_id": "w2:t1", "workspace_id": "w2", "focused": True}],
                "panes": [{"pane_id": "w2:p1", "tab_id": "w2:t1", "workspace_id": "w2"}],
            }

        def send_socket_request(self, method: str, params: dict | None = None) -> dict:
            called_methods.append((method, params or {}))
            return {"result": {"type": "ok"}}

    mock_herdr = MockHerdrClient()
    with patch("src.server.is_herdr_available", return_value=True), \
         patch("src.herdr_client.HerdrClient", return_value=mock_herdr):
        body = json.dumps({"action": "focus_workspace", "workspace_id": "w2"}).encode("utf-8")
        req = urllib.request.Request(
            f"{terminal_server}/api/terminal/pane/action",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            res = json.loads(resp.read().decode("utf-8"))
            assert res["status"] == "ok"
            assert res["action"] == "focus_workspace"
            assert res["workspace_id"] == "w2"

        assert any(m == "workspace.focus" and p.get("workspace_id") == "w2" for m, p in called_methods)
        assert any(m == "tab.focus" and p.get("tab_id") == "w2:t1" for m, p in called_methods)

    # 3. POST /api/terminal/pane/action: new_tab with workspace_id
    with patch("src.server.create_terminal_tab", return_value={"status": "ok", "name": "git·AgentPulse"}) as mock_create:
        body = json.dumps({"action": "new_tab", "workspace_id": "w2"}).encode("utf-8")
        req = urllib.request.Request(
            f"{terminal_server}/api/terminal/pane/action",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            res = json.loads(resp.read().decode("utf-8"))
            assert res["status"] == "ok"
        mock_create.assert_called_once_with(name="", command=None, repo=None, workspace_id="w2")

    # 4. POST /api/terminal/layout with workspace_id
    with patch("src.server.is_herdr_available", return_value=True), \
         patch("src.herdr_client.HerdrClient", return_value=mock_herdr), \
         patch("src.herdr_layout.herdr_arrange_layout", return_value=True) as mock_layout:
        body = json.dumps({"layout": "tiled", "workspace_id": "w2"}).encode("utf-8")
        req = urllib.request.Request(
            f"{terminal_server}/api/terminal/layout",
            data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            res = json.loads(resp.read().decode("utf-8"))
            assert res["status"] == "ok"
            assert res["layout"] == "tiled"
        mock_layout.assert_called_once()
        _, kwargs = mock_layout.call_args
        assert kwargs.get("workspace_id") == "w2"


def test_agp090_terminal_ui_config_endpoints(terminal_server: str, tmp_path: Path) -> None:
    """AGP-090 Wyrocznia (b): GET/POST /api/terminal/config z izolowanym AGENTPULSE_WORKSPACE_ROOT."""
    import jsonschema

    apcfg_dir = tmp_path / ".apcfg"
    apcfg_dir.mkdir(parents=True, exist_ok=True)

    with patch.dict(os.environ, {"AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}):
        # 1. GET /api/terminal/config -> stan domyślny 200 ok
        url = f"{terminal_server}/api/terminal/config"
        req = urllib.request.Request(url)
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))

        assert data["status"] == "ok"
        assert "config" in data
        cfg = data["config"]
        assert cfg["hide_spaces_bar"] is False
        assert len(cfg["bottom_actions"]) == 6

        # Walidacja ze schematem kontraktu
        schema_data = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        target_schema = {
            "$schema": schema_data.get("$schema"),
            "$defs": schema_data.get("$defs"),
            "$ref": "#/$defs/terminal_ui_config_response",
        }
        jsonschema.validate(instance=data, schema=target_schema)

        # 2. POST /api/terminal/config -> zapis nowej konfiguracji
        payload = {
            "hide_spaces_bar": True,
            "bottom_actions": [
                {
                    "label": "Nowa Akcja",
                    "kind": "command",
                    "command": "echo test",
                    "enter": True,
                    "variant": "purple",
                }
            ],
        }
        post_req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(post_req) as resp:
            assert resp.status == 200
            saved = json.loads(resp.read().decode("utf-8"))

        assert saved["status"] == "ok"
        assert saved["config"]["hide_spaces_bar"] is True
        assert len(saved["config"]["bottom_actions"]) == 1
        assert saved["config"]["bottom_actions"][0]["id"] == "nowa-akcja"

        # Ponowny GET -> utrwalone wartości
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            persisted = json.loads(resp.read().decode("utf-8"))
        assert persisted["config"]["hide_spaces_bar"] is True
        assert len(persisted["config"]["bottom_actions"]) == 1

        # 3. Błędne wejście: pusty body -> HTTP 400 invalid_terminal_config
        empty_req = urllib.request.Request(
            url,
            data=b"",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(empty_req)
            pytest.fail("Oczekiwano błędu HTTP 400 dla pustego ciała")
        except urllib.error.HTTPError as e:
            assert e.code == 400
            err_data = json.loads(e.read().decode("utf-8"))
            assert err_data["status"] == "error"
            assert err_data["reason"] == "invalid_terminal_config"

        # Błędne wejście: niepoprawny JSON
        bad_json_req = urllib.request.Request(
            url,
            data=b"not a json{",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_json_req)
            pytest.fail("Oczekiwano błędu HTTP 400 dla uszkodzonego JSON")
        except urllib.error.HTTPError as e:
            assert e.code == 400
            err_data = json.loads(e.read().decode("utf-8"))
            assert err_data["reason"] == "invalid_terminal_config"

        # Błędne wejście: pusta komenda dla command
        bad_cmd_req = urllib.request.Request(
            url,
            data=json.dumps({"bottom_actions": [{"label": "Zła", "kind": "command", "command": "  "}]}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_cmd_req)
            pytest.fail("Oczekiwano błędu HTTP 400 dla pustej komendy")
        except urllib.error.HTTPError as e:
            assert e.code == 400
            err_data = json.loads(e.read().decode("utf-8"))
            assert err_data["reason"] == "invalid_terminal_config"

        # Błędne wejście: zły typ bool (int zamiast bool)
        bad_bool_req = urllib.request.Request(
            url,
            data=json.dumps({"hide_spaces_bar": 1}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            urllib.request.urlopen(bad_bool_req)
            pytest.fail("Oczekiwano błędu HTTP 400 dla int zamiast bool")
        except urllib.error.HTTPError as e:
            assert e.code == 400
            err_data = json.loads(e.read().decode("utf-8"))
            assert err_data["reason"] == "invalid_terminal_config"


def test_agp090_terminal_ui_config_requires_json_content_type(terminal_server: str, tmp_path: Path) -> None:
    """AGP-090 runda 2 (P1), AGP-104: inny typ niż application/json ⇒ 415 straży; polecenie z cudzysłowem bez zmian."""
    (tmp_path / ".apcfg").mkdir(parents=True, exist_ok=True)
    url = f"{terminal_server}/api/terminal/config"
    quoted_command = 'echo "a" && echo \'b\''
    body = json.dumps({"bottom_actions": [{"label": "Cytat", "command": quoted_command}]}).encode("utf-8")

    with patch.dict(os.environ, {"AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}):
        for bad_type in ("text/plain", "application/x-www-form-urlencoded", "application/jsonx"):
            req = urllib.request.Request(url, data=body, headers={"Content-Type": bad_type}, method="POST")
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                urllib.request.urlopen(req)
            assert excinfo.value.code == 415
            err_data = json.loads(excinfo.value.read().decode("utf-8"))
            assert err_data["reason"] == "unsupported_media_type"

        ok_req = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(ok_req) as resp:
            assert resp.status == 200
            saved = json.loads(resp.read().decode("utf-8"))

        assert saved["config"]["bottom_actions"][0]["command"] == quoted_command
        with urllib.request.urlopen(url) as resp:
            persisted = json.loads(resp.read().decode("utf-8"))
        assert persisted["config"]["bottom_actions"][0]["command"] == quoted_command
