"""Dwukierunkowy mostek WebSocket PTY oraz interaktywny Herder TUI Zarządcy (AGP-027).

Implementuje natywną obsługę protokołu WebSocket (RFC 6455) w czystym Pythonie (D-01),
zarządzanie sesjami pseudo-terminala PTY (Linux/Docker Appliance), fallback Windows
oraz interaktywny pulpit Agenta Zarządcy (Herder Supervisor TUI).
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import shlex
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.terminal_bridge")

try:
    import fcntl
    import pty
    import termios
    PTY_AVAILABLE = True
except ImportError:
    fcntl, pty, termios = None, None, None  # type: ignore
    PTY_AVAILABLE = False

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def is_pty_available() -> bool:
    """Sprawdza czy pseudo-terminal PTY jest wspierany w bieżącym systemie operacyjnym."""
    return PTY_AVAILABLE and (hasattr(os, "openpty") or hasattr(pty, "openpty"))


def get_default_shell() -> str:
    """Zwraca domyślną powłokę lub komendę Agenta Zarządcy (Herder TUI)."""
    env_cmd = os.environ.get("AGENTPULSE_TERMINAL_CMD")
    if env_cmd:
        return env_cmd
    return f'"{sys.executable}" -m src.terminal_bridge --herder'


def get_workspace_root() -> Path:
    """Zwraca ścieżkę do przestrzeni roboczej (/workspace w kontenerze lub bieżący katalog)."""
    env_ws = os.environ.get("AGENTPULSE_WORKSPACE_ROOT")
    if env_ws and Path(env_ws).is_dir():
        return Path(env_ws).resolve()
    return Path.cwd().resolve()


def compute_accept_key(sec_key: str) -> str:
    """Oblicza wartość nagłówka Sec-WebSocket-Accept wg specyfikacji RFC 6455."""
    combined = (sec_key.strip() + WS_GUID).encode("utf-8")
    return base64.b64encode(hashlib.sha1(combined).digest()).decode("ascii")


def recv_exact(sock: socket.socket, length: int) -> bytes | None:
    """Odbiera dokładnie zadaną liczbę bajtów z gniazda TCP."""
    buf = bytearray()
    while len(buf) < length:
        chunk = sock.recv(length - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)


def read_websocket_frame(sock: socket.socket) -> tuple[int, bytes] | None:
    """Odczytuje i odmaskowuje ramkę WebSocket (RFC 6455)."""
    hdr = recv_exact(sock, 2)
    if not hdr:
        return None
    opcode, masked, length = hdr[0] & 0x0F, bool(hdr[1] & 0x80), hdr[1] & 0x7F
    if length == 126:
        ext = recv_exact(sock, 2)
        if not ext:
            return None
        length = struct.unpack("!H", ext)[0]
    elif length == 127:
        ext = recv_exact(sock, 8)
        if not ext:
            return None
        length = struct.unpack("!Q", ext)[0]
    mask = recv_exact(sock, 4) if masked else b""
    data = recv_exact(sock, length)
    if data is None:
        return None
    if masked and mask:
        return opcode, bytes(b ^ mask[i % 4] for i, b in enumerate(data))
    return opcode, data


def send_websocket_frame(sock: socket.socket, opcode: int, payload: bytes) -> None:
    """Wysyła niemaskowaną ramkę WebSocket do klienta."""
    length, b1 = len(payload), 0x80 | (opcode & 0x0F)
    if length <= 125:
        hdr = bytes([b1, length])
    elif length <= 65535:
        hdr = bytes([b1, 126]) + struct.pack("!H", length)
    else:
        hdr = bytes([b1, 127]) + struct.pack("!Q", length)
    sock.sendall(hdr + payload)


class TerminalSession:
    """Reprezentuje interaktywną sesję terminala PTY powiązaną z procesem powłoki."""

    def __init__(self, cols: int = 100, rows: int = 30) -> None:
        self.cols, self.rows = cols, rows
        self.master_fd: int | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.running = False
        self.workspace = get_workspace_root()

    def start(self) -> None:
        """Inicjalizuje deskryptory PTY lub proces potomny."""
        cmd_str = get_default_shell()
        env = {**os.environ, "TERM": "xterm-256color", "COLORTERM": "truecolor", "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8"}
        if is_pty_available() and pty:
            master_fd, slave_fd = pty.openpty()
            self.master_fd = master_fd
            self.resize(self.cols, self.rows)
            self.proc = subprocess.Popen(
                shlex.split(cmd_str),
                stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                preexec_fn=getattr(os, "setsid", None),
                close_fds=True, cwd=str(self.workspace), env=env,
            )
            os.close(slave_fd)
        else:
            cmd_args = shlex.split(cmd_str, posix=(sys.platform != "win32"))
            self.proc = subprocess.Popen(
                cmd_args,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=str(self.workspace), env=env,
            )
        self.running = True

    def resize(self, cols: int, rows: int) -> None:
        """Zmienia geometrię terminala za pomocą fcntl.ioctl TIOCSWINSZ."""
        self.cols, self.rows = cols, rows
        if self.master_fd is not None and is_pty_available() and fcntl and termios:
            try:
                fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            except OSError as e:
                logger.debug("Błąd fcntl.ioctl TIOCSWINSZ: %s", e)

    def write(self, data: bytes) -> None:
        """Przekazuje dane wejściowe ze strumienia klienta do PTY."""
        if self.master_fd is not None:
            try:
                os.write(self.master_fd, data)
            except OSError:
                pass
        elif self.proc and self.proc.stdin:
            try:
                if b"\r" in data and b"\n" not in data:
                    data = data.replace(b"\r", b"\n")
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except OSError:
                pass

    def read(self, max_bytes: int = 4096) -> bytes:
        """Odczytuje strumień wyjściowy procesu PTY."""
        if self.master_fd is not None:
            return os.read(self.master_fd, max_bytes)
        if self.proc and self.proc.stdout:
            return getattr(self.proc.stdout, "read1", self.proc.stdout.read)(max_bytes) or b""
        return b""

    def close(self) -> None:
        """Bezpiecznie sprząta proces potomny i zamyka deskryptory PTY."""
        self.running = False
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1.0)
            except Exception:
                try: self.proc.kill()
                except Exception: pass
        if self.master_fd is not None:
            try: os.close(self.master_fd)
            except OSError: pass
            self.master_fd = None


class TerminalBridgeManager:
    """Zarządca aktywnych sesji Web Terminala oraz mostka WebSocket."""

    def __init__(self) -> None:
        self.active_sessions: dict[str, TerminalSession] = {}
        self._lock = threading.Lock()

    def get_active_sessions_count(self) -> int:
        """Zwraca liczbę aktualnie otwartych sesji terminala."""
        with self._lock:
            return len(self.active_sessions)

    def get_status(self) -> dict[str, Any]:
        """Zwraca status dostępności PTY oraz metryki sesji."""
        return {
            "status": "ok",
            "pty_available": is_pty_available(),
            "active_sessions": self.get_active_sessions_count(),
            "platform": sys.platform,
            "default_shell": get_default_shell(),
            "workspace_root": str(get_workspace_root()),
        }

    def handle_connection(self, sock: socket.socket, sec_key: str) -> None:
        """Obsługuje pełny cykl życia połączenia WebSocket i mostka PTY."""
        accept_key = compute_accept_key(sec_key)
        sock.sendall(
            f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key}\r\n\r\n".encode("utf-8")
        )
        session_id = f"term_{time.time()}_{id(sock)}"
        session = TerminalSession()
        session.start()
        with self._lock:
            self.active_sessions[session_id] = session

        def pty_reader_loop() -> None:
            while session.running:
                try:
                    data = session.read(4096)
                    if not data:
                        break
                    send_websocket_frame(sock, 0x1, data)
                except (OSError, Exception):
                    break

        threading.Thread(target=pty_reader_loop, daemon=True, name=f"PTYReader-{session_id}").start()

        try:
            while session.running:
                frame = read_websocket_frame(sock)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:
                    send_websocket_frame(sock, 0x8, payload)
                    break
                elif opcode == 0x9:
                    send_websocket_frame(sock, 0xA, payload)
                elif opcode in (0x1, 0x2):
                    if opcode == 0x1 and payload.startswith(b"{") and payload.endswith(b"}"):
                        try:
                            msg = json.loads(payload.decode("utf-8"))
                            if isinstance(msg, dict):
                                if msg.get("type") == "resize":
                                    session.resize(int(msg.get("cols", 100)), int(msg.get("rows", 30)))
                                    continue
                                if msg.get("type") == "restart":
                                    session.close(); session.start()
                                    continue
                        except Exception:
                            pass
                    session.write(payload)
        except (ConnectionResetError, BrokenPipeError):
            pass
        except Exception as e:
            logger.warning("Błąd w sesji terminala %s: %s", session_id, e)
        finally:
            session.close()
            with self._lock:
                self.active_sessions.pop(session_id, None)
            try:
                sock.close()
            except Exception:
                pass


# --- Interaktywny Agent Zarządca (Herder TUI) ---

def _herder_api_call(endpoint: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Wykonuje bezpieczne zapytanie HTTP GET lub POST do lokalnego REST API AgentPulse."""
    port = os.environ.get("AGENTPULSE_PORT", "8765")
    url = f"http://127.0.0.1:{port}{endpoint}"
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode("utf-8") if data is not None else None,
            headers={"Content-Type": "application/json"} if data is not None else {},
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}


def render_herder_dashboard() -> str:
    """Renderuje pełny ekran ANSI pulpitu Agenta Zarządcy (Herder Supervisor)."""
    ws, daemon, pulse = get_workspace_root(), _herder_api_call("/api/daemon/status"), _herder_api_call("/api/pulse")
    mode = str(daemon.get("mode", "manual")).upper()
    pause_str = "\x1b[1;31mTAK (Wstrzymany)\x1b[0m" if daemon.get("global_pause", False) else "\x1b[1;32mNIE (Aktywny)\x1b[0m"
    poll_sec = daemon.get("poll_interval_sec", 5)

    all_tasks = [t for r in pulse.get("repositories", []) for t in r.get("tasks", [])]
    in_progress = [t for t in all_tasks if t.get("status") == "IN_PROGRESS"]
    ready_review = [t for t in all_tasks if t.get("status") == "READY_FOR_REVIEW"]
    fenced = [t for t in all_tasks if t.get("status") == "FENCED" and not t.get("is_blocked")]

    lines = [
        "\x1b[2J\x1b[H\x1b[1;36m╔══════════════════════════════════════════════════════════════════════════════╗\x1b[0m",
        "\x1b[1;36m║\x1b[0m \x1b[1;32m⚡ AGENTPULSE HERDER — AGENT ZARZĄDCA (SUPERVISOR TUI)\x1b[0m                       \x1b[1;36m║\x1b[0m",
        "\x1b[1;36m╠══════════════════════════════════════════════════════════════════════════════╣\x1b[0m",
        f"  \x1b[1mPrzestrzeń robocza:\x1b[0m {str(ws)[:58]}",
        f"  \x1b[1mDemon DAG:\x1b[0m          Tryb: \x1b[1;33m{mode}\x1b[0m | Pauza: {pause_str} | Interwał: {poll_sec}s",
        "\x1b[1;36m╟──────────────────────────────────────────────────────────────────────────────╢\x1b[0m",
        "  \x1b[1;33m👷 Aktywni Workerzy w Worktrees:\x1b[0m",
    ]
    lines.extend(f"    • \x1b[1m[{t['ticket']}]\x1b[0m ({t.get('role') or 'agent'}) — {t.get('title', '')[:45]}" for t in in_progress[:4]) if in_progress else lines.append("    \x1b[90m(Brak aktywnych workerów w trakcie realizacji)\x1b[0m")
    lines.append("  \x1b[1;32m📋 Gotowe do Odbioru Technicznego (READY_FOR_REVIEW):\x1b[0m")
    lines.extend(f"    🔔 \x1b[1;32m[{t['ticket']}]\x1b[0m ({t.get('role') or 'agent'}) — Czeka na Twój odbiór!" for t in ready_review[:4]) if ready_review else lines.append("    \x1b[90m(Brak zadań oczekujących na odbiór)\x1b[0m")
    lines.append("  \x1b[1;34m⏳ Kolejne Zadania Odblokowane w DAG (FENCED):\x1b[0m")
    lines.extend(f"    • \x1b[1m[{t['ticket']}]\x1b[0m {t.get('title', '')[:50]}" for t in fenced[:4]) if fenced else lines.append("    \x1b[90m(Brak zadań w stanie FENCED)\x1b[0m")
    lines.extend([
        "\x1b[1;36m╠══════════════════════════════════════════════════════════════════════════════╣\x1b[0m",
        "  \x1b[1m[1/Enter]\x1b[0m Odśwież   \x1b[1m[2]\x1b[0m Auto/Manual   \x1b[1m[3]\x1b[0m Pauza/Wznów   \x1b[1m[4/bash]\x1b[0m Bash   \x1b[1m[q]\x1b[0m Wyjście",
        "\x1b[1;36m╚══════════════════════════════════════════════════════════════════════════════╝\x1b[0m",
    ])
    return "\r\n".join(lines) + "\r\n\r\n"


def run_herder_tui() -> None:
    """Główna pętla interaktywnego pulpitu Agenta Zarządcy (Herder Supervisor)."""
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass

    while True:
        sys.stdout.write(render_herder_dashboard())
        sys.stdout.flush()
        try:
            cmd = input("\x1b[1;32mHerder>\x1b[0m ").strip()
        except (EOFError, KeyboardInterrupt):
            sys.stdout.write("\r\n\x1b[90mZamykanie sesji Agenta Zarządcy...\x1b[0m\r\n")
            break

        if not cmd or cmd in ("1", "r", "refresh"):
            continue
        if cmd in ("2", "mode"):
            cur = _herder_api_call("/api/daemon/status").get("mode", "manual")
            _herder_api_call("/api/daemon/control", {"mode": "manual" if cur == "auto" else "auto"})
        elif cmd in ("3", "pause"):
            cur_p = bool(_herder_api_call("/api/daemon/status").get("global_pause", False))
            _herder_api_call("/api/daemon/control", {"global_pause": not cur_p})
        elif cmd in ("4", "bash", "shell", "sh"):
            sub = shutil.which("bash") or shutil.which("sh") or (shutil.which("powershell.exe") if sys.platform == "win32" else "/bin/sh")
            sys.stdout.write(f"\r\n\x1b[36mPowłoka {sub} (wpisz 'exit', aby wrócić)...\x1b[0m\r\n")
            sys.stdout.flush()
            try: subprocess.run([sub], cwd=str(get_workspace_root()))
            except Exception as e: sys.stdout.write(f"\r\nBłąd: {e}\r\n")
        elif cmd in ("q", "quit", "exit"):
            sys.stdout.write("\r\n\x1b[90mZamykanie sesji Agenta Zarządcy...\x1b[0m\r\n")
            break
        else:
            sys.stdout.write(f"\r\n\x1b[90m$ {cmd}\x1b[0m\r\n")
            sys.stdout.flush()
            try: subprocess.run(cmd, shell=True, cwd=str(get_workspace_root()))
            except Exception as e: sys.stdout.write(f"\r\nBłąd: {e}\r\n")
            try: input("\r\n\x1b[90m[Naciśnij Enter, aby powrócić...]\x1b[0m")
            except (EOFError, KeyboardInterrupt): pass


bridge_manager = TerminalBridgeManager()


def get_terminal_status() -> dict[str, Any]:
    """Zwraca bieżący status mostka terminala PTY."""
    return bridge_manager.get_status()


def handle_websocket(sock: socket.socket, sec_key: str) -> None:
    """Punkt wejścia serwera HTTP do obsługi mostka WebSocket PTY."""
    bridge_manager.handle_connection(sock, sec_key)


if __name__ == "__main__":
    if "--herder" in sys.argv:
        run_herder_tui()
