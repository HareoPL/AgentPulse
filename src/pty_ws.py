"""Mostek WebSocket PTY Web Terminala: ramki RFC 6455, sesje pseudo-terminala i ich menedżer (D-01, AGP-040)."""
from __future__ import annotations

import base64
import codecs
import hashlib
import json
import logging
import os
import shlex
import socket
import struct
import subprocess
import sys
import threading
import time
from typing import Any

from src import herdr_ops, herdr_supervisor, herdr_workers, tmux_ops

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi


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
    """Zwraca domyślną powłokę lub komendę Agenta Zarządcy (Herdr / tmux)."""
    env_cmd = os.environ.get("AGENTPULSE_TERMINAL_CMD")
    if env_cmd:
        return env_cmd
    if herdr_ops.is_herdr_available() and is_pty_available():
        return herdr_ops.build_herdr_start_command("supervisor")
    if tmux_ops.is_tmux_available() and is_pty_available():
        return tmux_ops.build_tmux_start_command()
    return f'"{sys.executable}" -m src.terminal_bridge --herder'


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

    def __init__(self, cols: int = 100, rows: int = 30, terminal_name: str = "supervisor") -> None:
        self.cols, self.rows = cols, rows
        self.terminal_name = terminal_name.strip() if terminal_name and terminal_name.strip() else "supervisor"
        self.master_fd: int | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.running = False
        self.workspace = herdr_ops.get_workspace_root()

    def _resolve_shell_command(self) -> str:
        """Określa polecenie powłoki dla danej sesji (Herdr attach, tmux lub domyślny shell)."""
        env_cmd = os.environ.get("AGENTPULSE_TERMINAL_CMD")
        if env_cmd and self.terminal_name == "supervisor":
            return env_cmd
        if herdr_ops.is_herdr_available() and is_pty_available():
            return herdr_ops.build_herdr_start_command(self.terminal_name)
        if tmux_ops.is_tmux_available() and is_pty_available():
            return tmux_ops.build_tmux_start_command()
        if self.terminal_name != "supervisor":
            return herdr_ops.build_herdr_start_command(self.terminal_name)
        return get_default_shell()

    def start(self) -> None:
        """Inicjalizuje deskryptory PTY lub proces potomny."""
        if herdr_ops.is_herdr_available():
            try:
                if self.terminal_name == "supervisor":
                    herdr_supervisor.ensure_herdr_supervisor(self.workspace)
                else:
                    if not herdr_ops.herdr_has_terminal(self.terminal_name):
                        herdr_workers.herdr_open_worker(ticket=self.terminal_name, work_dir=self.workspace)
            except Exception as e:
                logger.debug("Błąd inicjalizacji terminala %s w Herdr: %s", self.terminal_name, e)
        cmd_str = self._resolve_shell_command()
        env = {
            **os.environ,
            "TERM": "xterm-256color",
            "COLORTERM": "truecolor",
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "SHELL": os.environ.get("SHELL", "/bin/bash" if sys.platform != "win32" else "cmd.exe"),
        }
        if is_pty_available() and pty:
            master_fd, slave_fd = pty.openpty()
            self.master_fd = master_fd
            self.resize(self.cols, self.rows)

            def _pty_child_setup() -> None:
                if hasattr(os, "setsid"):
                    os.setsid()
                if fcntl is not None and termios is not None and hasattr(termios, "TIOCSCTTY"):
                    try:
                        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)
                    except OSError:
                        pass

            self.proc = subprocess.Popen(
                shlex.split(cmd_str),
                stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                preexec_fn=_pty_child_setup,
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
        """Zmienia geometrię terminala za pomocą fcntl.ioctl TIOCSWINSZ oraz synchronizuje okno tmux."""
        self.cols, self.rows = cols, rows
        if self.master_fd is not None and is_pty_available() and fcntl and termios:
            try:
                fcntl.ioctl(self.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
            except OSError as e:
                logger.debug("Błąd fcntl.ioctl TIOCSWINSZ: %s", e)

        # Wymuszenie rozszerzenia okna i paneli tmux do pełnej szerokości okna przeglądarki
        if tmux_ops.is_tmux_available() and tmux_ops.tmux_has_session("herder-grid"):
            try:
                subprocess.run(["tmux", "resize-window", "-t", "herder-grid", "-x", str(cols), "-y", str(rows)], capture_output=True, check=False)
                subprocess.run(["tmux", "refresh-client", "-S"], capture_output=True, check=False)
            except Exception:
                pass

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
            "workspace_root": str(herdr_ops.get_workspace_root()),
        }

    def handle_connection(self, sock: socket.socket, sec_key: str, cols: int = 100, rows: int = 30, terminal_name: str = "supervisor") -> None:
        """Obsługuje pełny cykl życia połączenia WebSocket i mostka PTY."""
        accept_key = compute_accept_key(sec_key)
        sock.sendall(
            f"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept_key}\r\n\r\n".encode("utf-8")
        )
        session_id = f"term_{terminal_name}_{time.time()}_{id(sock)}"
        session = TerminalSession(cols=cols, rows=rows, terminal_name=terminal_name)
        session.start()
        with self._lock:
            self.active_sessions[session_id] = session

        reader_gen = [0]

        def start_pty_reader(gen_id: int) -> None:
            def _pty_reader_loop() -> None:
                utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                while session.running and reader_gen[0] == gen_id:
                    try:
                        data = session.read(4096)
                        if not data or reader_gen[0] != gen_id:
                            break
                        text_chunk = utf8_decoder.decode(data, final=False)
                        if text_chunk and reader_gen[0] == gen_id:
                            send_websocket_frame(sock, 0x1, text_chunk.encode("utf-8"))
                    except (OSError, Exception):
                        break

            threading.Thread(target=_pty_reader_loop, daemon=True, name=f"PTYReader-{session_id}-{gen_id}").start()

        start_pty_reader(reader_gen[0])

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
                                    reader_gen[0] += 1
                                    session.close()
                                    herdr_ops._ensure_herdr_config_file()
                                    herdr_supervisor.repair_worktree_gitdir_paths(session.workspace)
                                    session.start()
                                    start_pty_reader(reader_gen[0])
                                    session.resize(session.cols, session.rows)
                                    continue
                                if msg.get("type") == "layout":
                                    tmux_ops.tmux_select_layout(str(msg.get("layout", "tiled")))
                                    continue
                                if msg.get("type") == "grid_sync":
                                    tmux_ops.sync_herder_grid()
                                    continue
                                if msg.get("type") == "pane_action":
                                    act = str(msg.get("action", ""))
                                    if act == "split_h":
                                        tmux_ops.tmux_split_window("h")
                                    elif act == "split_v":
                                        tmux_ops.tmux_split_window("v")
                                    elif act == "kill":
                                        tmux_ops.tmux_kill_current_pane()
                                    elif act == "next":
                                        tmux_ops.tmux_select_next_pane()
                                    elif act == "copy_mode":
                                        tmux_ops.tmux_enter_copy_mode()
                                    continue
                                if msg.get("type") == "send_input":
                                    text_inp = str(msg.get("data", ""))
                                    if text_inp:
                                        session.write(text_inp.encode("utf-8"))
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


def handle_websocket(sock: socket.socket, sec_key: str, cols: int = 100, rows: int = 30, terminal_name: str = "supervisor") -> None:
    """Punkt wejścia serwera HTTP do obsługi mostka WebSocket PTY."""
    bridge_manager.handle_connection(sock, sec_key, cols=cols, rows=rows, terminal_name=terminal_name)
