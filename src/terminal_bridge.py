"""Dwukierunkowy mostek WebSocket PTY dla Web Terminala Agenta Zarządcy (AGP-027).

Implementuje natywną obsługę protokołu WebSocket (RFC 6455) w czystym Pythonie (D-01)
oraz zarządzanie sesjami pseudo-terminala PTY (Linux/Docker Appliance) i fallback
dla środowiska Windows.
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
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.terminal_bridge")

try:
    import fcntl
    import pty
    import termios
    PTY_AVAILABLE = True
except ImportError:
    fcntl = None  # type: ignore
    pty = None  # type: ignore
    termios = None  # type: ignore
    PTY_AVAILABLE = False

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def is_pty_available() -> bool:
    """Sprawdza czy pseudo-terminal PTY jest wspierany w bieżącym systemie operacyjnym."""
    return PTY_AVAILABLE and (hasattr(os, "openpty") or hasattr(pty, "openpty"))


def get_default_shell() -> str:
    """Zwraca domyślną powłokę lub komendę terminala dla bieżącego środowiska."""
    env_cmd = os.environ.get("AGENTPULSE_TERMINAL_CMD")
    if env_cmd:
        return env_cmd
    if sys.platform != "win32":
        bash_path = shutil.which("bash")
        if bash_path:
            return bash_path
        sh_path = shutil.which("sh")
        if sh_path:
            return sh_path
        return "/bin/sh"
    powershell_path = shutil.which("powershell.exe")
    if powershell_path:
        return powershell_path
    return "cmd.exe"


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
    """Odczytuje i odmaskowuje ramkę WebSocket przesłaną od klienta."""
    header = recv_exact(sock, 2)
    if not header or len(header) < 2:
        return None
    b1, b2 = header[0], header[1]
    opcode = b1 & 0x0F
    masked = bool(b2 & 0x80)
    payload_len = b2 & 0x7F

    if payload_len == 126:
        ext = recv_exact(sock, 2)
        if not ext:
            return None
        payload_len = struct.unpack("!H", ext)[0]
    elif payload_len == 127:
        ext = recv_exact(sock, 8)
        if not ext:
            return None
        payload_len = struct.unpack("!Q", ext)[0]

    mask_key = b""
    if masked:
        mask_key = recv_exact(sock, 4) or b""
        if len(mask_key) < 4:
            return None

    raw_data = recv_exact(sock, payload_len)
    if raw_data is None:
        return None

    if masked and mask_key:
        unmasked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(raw_data))
        return opcode, unmasked
    return opcode, raw_data


def send_websocket_frame(sock: socket.socket, opcode: int, payload: bytes) -> None:
    """Wysyła niemaskowaną ramkę WebSocket do klienta."""
    length = len(payload)
    b1 = 0x80 | (opcode & 0x0F)
    if length <= 125:
        header = bytes([b1, length])
    elif length <= 65535:
        header = bytes([b1, 126]) + struct.pack("!H", length)
    else:
        header = bytes([b1, 127]) + struct.pack("!Q", length)
    sock.sendall(header + payload)


class TerminalSession:
    """Reprezentuje interaktywną sesję terminala PTY powiązaną z procesem powłoki."""

    def __init__(self, cols: int = 100, rows: int = 30) -> None:
        self.cols = cols
        self.rows = rows
        self.master_fd: int | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.running = False
        self.workspace = get_workspace_root()

    def start(self) -> None:
        """Inicjalizuje deskryptory PTY lub proces potomny."""
        cmd_str = get_default_shell()
        env = dict(os.environ)
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        env["LANG"] = "C.UTF-8"
        env["LC_ALL"] = "C.UTF-8"

        if is_pty_available() and pty:
            master_fd, slave_fd = pty.openpty()
            self.master_fd = master_fd
            self.resize(self.cols, self.rows)

            cmd_args = shlex.split(cmd_str)
            preexec = getattr(os, "setsid", None)
            self.proc = subprocess.Popen(
                cmd_args,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                preexec_fn=preexec,
                close_fds=True,
                cwd=str(self.workspace),
                env=env,
            )
            os.close(slave_fd)
        else:
            # Fallback dla systemów bez natywnego PTY (np. Windows host)
            cmd_args = shlex.split(cmd_str) if sys.platform != "win32" else [cmd_str]
            self.proc = subprocess.Popen(
                cmd_args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                cwd=str(self.workspace),
                env=env,
            )
        self.running = True

    def resize(self, cols: int, rows: int) -> None:
        """Zmienia geometrię terminala za pomocą fcntl.ioctl TIOCSWINSZ."""
        self.cols = cols
        self.rows = rows
        if self.master_fd is not None and is_pty_available() and fcntl and termios:
            try:
                winsize = struct.pack("HHHH", rows, cols, 0, 0)
                fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, winsize)
            except OSError as e:
                logger.debug("Błąd fcntl.ioctl TIOCSWINSZ: %s", e)

    def write(self, data: bytes) -> None:
        """Przekazuje dane wejściowe ze strumienia klienta do PTY."""
        if self.master_fd is not None:
            try:
                os.write(self.master_fd, data)
            except OSError as e:
                logger.debug("Błąd zapisu do PTY: %s", e)
        elif self.proc and self.proc.stdin:
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except OSError as e:
                logger.debug("Błąd zapisu do stdin: %s", e)

    def read(self, max_bytes: int = 4096) -> bytes:
        """Odczytuje strumień wyjściowy procesu PTY."""
        if self.master_fd is not None:
            return os.read(self.master_fd, max_bytes)
        if self.proc and self.proc.stdout:
            chunk = self.proc.stdout.read1(max_bytes) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(max_bytes)
            return chunk or b""
        return b""

    def close(self) -> None:
        """Bezpiecznie sprząta proces potomny i zamyka deskryptory PTY."""
        self.running = False
        if self.proc and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1.0)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        if self.master_fd is not None:
            try:
                os.close(self.master_fd)
            except OSError:
                pass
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

    def _render_welcome_banner(self) -> str:
        """Generuje powitalny baner Agenta Zarządcy w kodach ANSI."""
        ws_path = str(get_workspace_root())
        pty_info = "Aktywne (Linux Appliance)" if is_pty_available() else f"Tryb emulacji ({sys.platform})"
        return (
            "\r\n\x1b[1;36m┌────────────────────────────────────────────────────────────────────────┐\x1b[0m\r\n"
            "\x1b[1;36m│\x1b[0m \x1b[1;32m⚡ AgentPulse — Web Terminal Agenta Zarządcy (Herder Supervisor)\x1b[0m       \x1b[1;36m│\x1b[0m\r\n"
            f"\x1b[1;36m│\x1b[0m Przestrzeń: {ws_path[:58]:<58} \x1b[1;36m│\x1b[0m\r\n"
            f"\x1b[1;36m│\x1b[0m Środowisko PTY: {pty_info[:54]:<54} \x1b[1;36m│\x1b[0m\r\n"
            "\x1b[1;36m│\x1b[0m Wpisz polecenie lub nadzoruj działanie agentów w kontenerze.          \x1b[1;36m│\x1b[0m\r\n"
            "\x1b[1;36m└────────────────────────────────────────────────────────────────────────┘\x1b[0m\r\n\r\n"
        )

    def handle_connection(self, sock: socket.socket, sec_key: str) -> None:
        """Obsługuje pełny cykl życia połączenia WebSocket i mostka PTY."""
        accept_key = compute_accept_key(sec_key)
        handshake_resp = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key}\r\n"
            "\r\n"
        )
        sock.sendall(handshake_resp.encode("utf-8"))

        session_id = f"term_{time.time()}_{id(sock)}"
        session = TerminalSession()
        session.start()

        with self._lock:
            self.active_sessions[session_id] = session

        # Przesłanie baneru powitalnego
        try:
            send_websocket_frame(sock, 0x1, self._render_welcome_banner().encode("utf-8"))
        except Exception as e:
            logger.debug("Błąd wysyłania baneru: %s", e)

        # Wątek asynchronicznego odczytu z PTY i wysyłania do klienta WebSocket
        def pty_reader_loop() -> None:
            while session.running:
                try:
                    data = session.read(4096)
                    if not data:
                        break
                    send_websocket_frame(sock, 0x1, data)
                except OSError:
                    break
                except Exception as ex:
                    logger.debug("Błąd pętli czytnika PTY: %s", ex)
                    break

        reader_thread = threading.Thread(target=pty_reader_loop, daemon=True, name=f"PTYReader-{session_id}")
        reader_thread.start()

        try:
            while session.running:
                frame = read_websocket_frame(sock)
                if frame is None:
                    break
                opcode, payload = frame
                if opcode == 0x8:  # Close
                    send_websocket_frame(sock, 0x8, payload)
                    break
                elif opcode == 0x9:  # Ping -> Pong
                    send_websocket_frame(sock, 0xA, payload)
                elif opcode in (0x1, 0x2):  # Text or binary
                    # Sprawdzenie czy payload to JSON kontrolny (np. resize)
                    if opcode == 0x1 and payload.startswith(b"{") and payload.endswith(b"}"):
                        try:
                            msg = json.loads(payload.decode("utf-8"))
                            if isinstance(msg, dict) and msg.get("type") == "resize":
                                cols = int(msg.get("cols", 100))
                                rows = int(msg.get("rows", 30))
                                session.resize(cols, rows)
                                continue
                            if isinstance(msg, dict) and msg.get("type") == "restart":
                                session.close()
                                session.start()
                                send_websocket_frame(sock, 0x1, self._render_welcome_banner().encode("utf-8"))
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


bridge_manager = TerminalBridgeManager()


def get_terminal_status() -> dict[str, Any]:
    """Zwraca bieżący status mostka terminala PTY."""
    return bridge_manager.get_status()


def handle_websocket(sock: socket.socket, sec_key: str) -> None:
    """Punkt wejścia serwera HTTP do obsługi mostka WebSocket PTY."""
    bridge_manager.handle_connection(sock, sec_key)
