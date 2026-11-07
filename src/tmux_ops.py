"""Siatka tmux `herder-grid` i odpowiedniki akcji kafelków w Herdr Socket API (AGP-040)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

from src import herdr_layout, herdr_ops

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi


def is_tmux_available() -> bool:
    """Sprawdza czy narzędzie tmux jest zainstalowane i dostępne w systemie."""
    if os.environ.get("AGENTPULSE_NO_TMUX") == "1":
        return False
    if os.environ.get("AGENTPULSE_FORCE_TMUX") == "1":
        return True
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    return shutil.which("tmux") is not None


def build_tmux_start_command(session_name: str = "herder-grid") -> str:
    """Buduje polecenie uruchomienia lub dołączenia do sesji tmux herder-grid."""
    herder_cmd = f'"{sys.executable}" -m src.terminal_bridge --herder'
    return f"tmux new-session -A -s {session_name} -n supervisor {herder_cmd}"


def tmux_has_session(session_name: str = "herder-grid") -> bool:
    """Sprawdza czy sesja tmux o zadanej nazwie jest aktywna."""
    if not is_tmux_available():
        return False
    try:
        res = subprocess.run(["tmux", "has-session", "-t", session_name], capture_output=True, check=False)
        return res.returncode == 0
    except Exception:
        return False


def tmux_open_worker_pane(
    ticket: str,
    work_dir: Path | str,
    command: str | None = None,
    session_name: str = "herder-grid",
) -> bool:
    """Otwiera nowy kafelek workera w siatce herder-grid i reorganizuje siatkę."""
    if not is_tmux_available():
        return False
    wpath = str(Path(work_dir).resolve())
    if not tmux_has_session(session_name):
        try:
            init_cmd = f'"{sys.executable}" -m src.terminal_bridge --herder'
            subprocess.run(["tmux", "new-session", "-d", "-s", session_name, "-n", "supervisor", init_cmd], check=False)
        except Exception as e:
            logger.warning("Nie udało się utworzyć sesji tmux %s: %s", session_name, e)
            return False

    cmd_args = ["tmux", "split-window", "-t", session_name, "-c", wpath]
    if command:
        cmd_args.extend(["bash", "-c", f"{command}; exec bash"])
    try:
        res = subprocess.run(cmd_args, capture_output=True, check=False)
        if res.returncode != 0 and command:
            subprocess.run(["tmux", "split-window", "-t", session_name, "-c", wpath], capture_output=True, check=False)
        subprocess.run(["tmux", "select-pane", "-t", session_name, "-T", ticket], capture_output=True, check=False)
        tmux_select_layout("tiled", session_name)
        return True
    except Exception as e:
        logger.warning("Błąd otwierania kafelka tmux dla %s: %s", ticket, e)
        return False


def tmux_close_worker_pane(ticket: str, session_name: str = "herder-grid") -> bool:
    """Zamyka kafelek workera powiązany z danym ticketem i wyrównuje siatkę."""
    if not is_tmux_available() or not tmux_has_session(session_name):
        return False
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_name, "-F", "#{pane_id}:#{pane_title}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                if ":" in line:
                    pane_id, title = line.strip().split(":", 1)
                    if ticket in title:
                        subprocess.run(["tmux", "kill-pane", "-t", pane_id], capture_output=True, check=False)
                        tmux_select_layout("tiled", session_name)
                        return True
        return False
    except Exception as e:
        logger.warning("Błąd zamykania kafelka tmux dla %s: %s", ticket, e)
        return False


def tmux_select_layout(layout: str = "tiled", session_name: str = "herder-grid") -> bool:
    """Zmienia układ kafelków (Herdr Socket API v22 herdr_arrange_layout lub tmux select-layout)."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            herdr_ok = herdr_layout.herdr_arrange_layout(client, layout)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    try:
        if layout in ("zoom", "resize-pane -Z"):
            res = subprocess.run(["tmux", "resize-pane", "-t", session_name, "-Z"], capture_output=True, check=False)
        else:
            valid = layout if layout in ("tiled", "even-horizontal", "even-vertical", "main-horizontal", "main-vertical") else "tiled"
            res = subprocess.run(["tmux", "select-layout", "-t", session_name, valid], capture_output=True, check=False)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok


def tmux_list_panes(session_name: str = "herder-grid") -> list[dict[str, Any]]:
    """Zwraca listę aktywnych kafelków w sesji tmux herder-grid."""
    if not is_tmux_available() or not tmux_has_session(session_name):
        return []
    try:
        res = subprocess.run(
            ["tmux", "list-panes", "-t", session_name, "-F", "#{pane_id}\t#{pane_active}\t#{pane_title}\t#{pane_current_path}\t#{pane_width}\t#{pane_height}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return []
        panes = []
        for line in res.stdout.splitlines():
            parts = line.strip().split("\t")
            if len(parts) >= 6:
                panes.append({
                    "pane_id": parts[0],
                    "active": parts[1] == "1",
                    "title": parts[2],
                    "path": parts[3],
                    "width": int(parts[4]) if parts[4].isdigit() else 0,
                    "height": int(parts[5]) if parts[5].isdigit() else 0,
                })
        return panes
    except Exception:
        return []


def sync_herder_grid(session_name: str = "herder-grid") -> dict[str, Any]:
    """Wymusza synchronizację siatki kafelków Herdr lub tmux."""
    if herdr_ops.is_herdr_available():
        terminals = herdr_layout.herdr_list_terminals()
        return {
            "status": "ok",
            "mode": "herdr",
            "terminals_count": len(terminals),
            "terminals": terminals,
            "panes_count": len(terminals),
            "layout": "herdr",
        }
    ok = tmux_select_layout("tiled", session_name)
    panes = tmux_list_panes(session_name)
    return {"status": "ok" if ok else "warning", "mode": "tmux", "panes_count": len(panes), "layout": "tiled"}


def tmux_split_window(direction: str = "h", session_name: str = "herder-grid") -> bool:
    """Otwiera nowy kafelek w zadanym kierunku (Herdr pane.split right/down lub tmux split-window)."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            herdr_dir = "right" if direction == "h" else "down"
            res = client.send_socket_request(
                "pane.split",
                {"direction": herdr_dir, "cwd": str(herdr_ops.get_workspace_root()), "focus": True},
            )
            herdr_ok = bool(res and "result" in res)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    flag = "-h" if direction == "h" else "-v"
    try:
        res = subprocess.run(
            ["tmux", "split-window", flag, "-t", session_name, "-c", str(herdr_ops.get_workspace_root())],
            capture_output=True,
            check=False,
        )
        tmux_select_layout("tiled", session_name)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok


def tmux_kill_current_pane(session_name: str = "herder-grid") -> bool:
    """Zamyka aktualnie aktywny kafelek (Herdr pane.close lub tmux kill-pane)."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            pane_id = client.resolve_pane_id()
            if pane_id:
                res = client.send_socket_request("pane.close", {"pane_id": pane_id})
                herdr_ok = bool(res and "result" in res)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    try:
        res = subprocess.run(["tmux", "kill-pane", "-t", session_name], capture_output=True, check=False)
        tmux_select_layout("tiled", session_name)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok


def tmux_select_pane(target: str, session_name: str = "herder-grid") -> bool:
    """Przełącza fokus na konkretną kartę lub kafelek w Herdr (tab.focus / pane.focus) lub tmux."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            tab_id = client.resolve_tab_id(target)
            if tab_id:
                r_tab = client.send_socket_request("tab.focus", {"tab_id": tab_id})
                herdr_ok = bool(r_tab and "result" in r_tab)
            pane_id = client.resolve_pane_id(target)
            if pane_id:
                r_pane = client.send_socket_request("pane.focus", {"pane_id": pane_id})
                herdr_ok = herdr_ok or bool(r_pane and "result" in r_pane)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    try:
        cmd = ["tmux", "select-pane", "-t", target if target.startswith("%") else f"{session_name}:{target}"]
        res = subprocess.run(cmd, capture_output=True, check=False)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok


def tmux_send_keys(keys: str, target: str | None = None, session_name: str = "herder-grid", enter: bool = True) -> bool:
    """Wysyła ciąg znaków lub polecenie do kafelka Herdr (pane.send_input / pane.send_keys) lub tmux."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            pane_id = client.resolve_pane_id(target)
            if pane_id:
                if keys in ("C-c", "ctrl+c", "\x03"):
                    res = client.send_socket_request("pane.send_keys", {"pane_id": pane_id, "keys": ["ctrl+c"]})
                    herdr_ok = bool(res and "result" in res)
                elif enter:
                    herdr_ok = client.send_terminal_input(pane_id, keys)
                else:
                    res = client.send_socket_request("pane.send_input", {"pane_id": pane_id, "text": keys})
                    herdr_ok = bool(res and "result" in res)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    try:
        cmd = ["tmux", "send-keys"]
        if target:
            cmd.extend(["-t", target if target.startswith("%") else f"{session_name}:{target}"])
        else:
            cmd.extend(["-t", session_name])
        cmd.append(keys)
        if enter:
            cmd.append("C-m")
        res = subprocess.run(cmd, capture_output=True, check=False)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok


def tmux_select_next_pane(session_name: str = "herder-grid") -> bool:
    """Przełącza fokus na kolejny kafelek lub kartę (Herdr / tmux)."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            snap = client.get_snapshot()
            if snap and isinstance(snap.get("tabs"), list) and len(snap["tabs"]) > 1:
                tabs = snap["tabs"]
                cur_idx = next((i for i, t in enumerate(tabs) if t.get("focused")), 0)
                next_tab = tabs[(cur_idx + 1) % len(tabs)]
                r_next = client.send_socket_request("tab.focus", {"tab_id": str(next_tab["tab_id"])})
                herdr_ok = bool(r_next and "result" in r_next)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    try:
        res = subprocess.run(["tmux", "select-pane", "-t", session_name, "-t", ":.+"], capture_output=True, check=False)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok


def tmux_enter_copy_mode(session_name: str = "herder-grid") -> bool:
    """Włącza tryb copy-mode/scrollback pozwalający na swobodne przewijanie historii wyjścia."""
    herdr_ok = False
    if herdr_ops.is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            pane_id = client.resolve_pane_id()
            if pane_id:
                res = client.send_socket_request("pane.scroll", {"pane_id": pane_id, "lines": -10})
                herdr_ok = bool(res and "result" in res)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    try:
        res = subprocess.run(["tmux", "copy-mode", "-t", session_name], capture_output=True, check=False)
        return res.returncode == 0 or herdr_ok
    except Exception:
        return herdr_ok
