"""Herder: interaktywny pulpit TUI Agenta Zarządcy i Szybkie Akcje panelu kart Herdr (AGP-027, AGP-040)."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any

from src import herdr_ops, herdr_supervisor, tmux_ops
from src.adapters.instance_token import read_token
from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi

INSTANCE_TOKEN_FILE = "instance_token"


def _herder_api_call(endpoint: str, data: dict[str, Any] | None = None) -> dict[str, Any]:
    """Zapytanie GET lub POST do lokalnego REST API AgentPulse z sekretem instancji (D-19, AGP-104).

    Sekret z `.apcfg/instance_token` przestrzeni roboczej; brak pliku albo błąd ⇒ pusta odpowiedź `{}`.
    """
    token = read_token(resolve_apcfg_path(herdr_ops.get_workspace_root(), INSTANCE_TOKEN_FILE))
    if not token:
        return {}
    port = os.environ.get("AGENTPULSE_PORT", "8765")
    url = f"http://127.0.0.1:{port}{endpoint}"
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    try:
        req = urllib.request.Request(
            url,
            data=json.dumps(data).encode("utf-8") if data is not None else None,
            headers=headers,
        )
        with urllib.request.urlopen(req, timeout=1.5) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return {}


def render_herder_dashboard() -> str:
    """Renderuje pełny ekran ANSI pulpitu Agenta Zarządcy (Herder Supervisor)."""
    ws, daemon, pulse = herdr_ops.get_workspace_root(), _herder_api_call("/api/daemon/status"), _herder_api_call("/api/pulse")
    mode = str(daemon.get("mode", "manual")).upper()
    pause_str = "\x1b[1;31mTAK (Wstrzymany)\x1b[0m" if daemon.get("global_pause", False) else "\x1b[1;32mNIE (Aktywny)\x1b[0m"
    poll_sec = daemon.get("poll_interval_sec", 5)

    all_tasks = [t for r in pulse.get("repositories", []) for t in r.get("tasks", [])]
    in_progress = [t for t in all_tasks if t.get("status") == "IN_PROGRESS"]
    in_verification = [t for t in all_tasks if t.get("status") == "IN_VERIFICATION"]
    qa_failed = [t for t in all_tasks if t.get("status") == "QA_FAILED"]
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
    if in_verification:
        lines.append("  \x1b[1;35m🔍 Weryfikacja QA (IN_VERIFICATION):\x1b[0m")
        lines.extend(f"    🧪 \x1b[1;35m[{t['ticket']}]\x1b[0m ({t.get('verifier_role') or 'recenzent'}) — {t.get('title', '')[:45]}" for t in in_verification[:4])
    if qa_failed:
        lines.append("  \x1b[1;31m⚠️ Odrzucone przez QA (QA_FAILED):\x1b[0m")
        lines.extend(f"    ❌ \x1b[1;31m[{t['ticket']}]\x1b[0m (Runda {t.get('verification_round', 1)}) — {t.get('title', '')[:45]}" for t in qa_failed[:4])
    lines.append("  \x1b[1;32m📋 Gotowe do Odbioru Technicznego (READY_FOR_REVIEW):\x1b[0m")
    lines.extend(f"    🔔 \x1b[1;32m[{t['ticket']}]\x1b[0m ({t.get('role') or 'agent'}) — Czeka na Twój odbiór!" for t in ready_review[:4]) if ready_review else lines.append("    \x1b[90m(Brak zadań oczekujących na odbiór)\x1b[0m")
    lines.append("  \x1b[1;34m⏳ Kolejne Zadania Odblokowane w DAG (FENCED):\x1b[0m")
    lines.extend(f"    • \x1b[1m[{t['ticket']}]\x1b[0m {t.get('title', '')[:50]}" for t in fenced[:4]) if fenced else lines.append("    \x1b[90m(Brak zadań w stanie FENCED)\x1b[0m")
    lines.extend([
        "\x1b[1;36m╠══════════════════════════════════════════════════════════════════════════════╣\x1b[0m",
        "  \x1b[1m[1/Enter]\x1b[0m Odśwież   \x1b[1m[2]\x1b[0m Auto/Manual   \x1b[1m[3]\x1b[0m Pauza/Wznów   \x1b[1m[4/bash]\x1b[0m Bash   \x1b[1m[5/grid]\x1b[0m Siatka   \x1b[1m[q]\x1b[0m Wyjście",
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
            try: subprocess.run([sub], cwd=str(herdr_ops.get_workspace_root()))
            except Exception as e: sys.stdout.write(f"\r\nBłąd: {e}\r\n")
        elif cmd in ("5", "g", "grid", "layout"):
            tmux_ops.tmux_select_layout("tiled")
            sys.stdout.write("\r\n\x1b[32mOdświeżono i wyrównano siatkę kafelków tmux (tiled).\x1b[0m\r\n")
            sys.stdout.flush()
            time.sleep(0.5)
        elif cmd in ("q", "quit", "exit"):
            sys.stdout.write("\r\n\x1b[90mZamykanie sesji Agenta Zarządcy...\x1b[0m\r\n")
            break
        else:
            sys.stdout.write(f"\r\n\x1b[90m$ {cmd}\x1b[0m\r\n")
            sys.stdout.flush()
            try: subprocess.run(cmd, shell=True, cwd=str(herdr_ops.get_workspace_root()))
            except Exception as e: sys.stdout.write(f"\r\nBłąd: {e}\r\n")
            try: input("\r\n\x1b[90m[Naciśnij Enter, aby powrócić...]\x1b[0m")
            except (EOFError, KeyboardInterrupt): pass


DEFAULT_QUICK_ACTIONS: list[dict[str, Any]] = [
    {"id": "qa-git-st", "label": "📌 git status -sb", "command": "git status -sb", "enter": True},
    {"id": "qa-git-br", "label": "🌿 git branch -vv", "command": "git branch -vv", "enter": True},
    {"id": "qa-git-wt", "label": "📂 git worktree list", "command": "git worktree list", "enter": True},
    {"id": "qa-git-log", "label": "📜 git log -n 15", "command": "git log --oneline --graph --decorate -n 15", "enter": True},
]


def _get_quick_actions_file() -> Path:
    """Zwraca ścieżkę do pliku .apcfg/quick_actions.json w przestrzeni roboczej."""
    ws = herdr_ops.get_workspace_root()
    apcfg = ws / ".apcfg"
    try:
        apcfg.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    return apcfg / "quick_actions.json"


def get_quick_actions() -> list[dict[str, Any]]:
    """Wczytuje listę konfigurowalnych przycisków Szybkich Akcji z .apcfg/quick_actions.json."""
    qfile = _get_quick_actions_file()
    if qfile.is_file():
        try:
            data = json.loads(qfile.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return data
        except Exception as e:
            logger.debug("Błąd odczytu quick_actions.json: %s", e)
    return list(DEFAULT_QUICK_ACTIONS)


def save_quick_actions(actions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Zapisuje listę konfigurowalnych przycisków Szybkich Akcji w .apcfg/quick_actions.json."""
    clean: list[dict[str, Any]] = []
    for idx, item in enumerate(actions if isinstance(actions, list) else []):
        if not isinstance(item, dict):
            continue
        lbl = str(item.get("label", "")).strip()
        cmd = str(item.get("command", "")).strip()
        if not lbl or not cmd:
            continue
        clean.append({
            "id": str(item.get("id") or f"qa-{int(time.time() * 1000)}-{idx}"),
            "label": lbl,
            "command": cmd,
            "enter": bool(item.get("enter", True)),
        })
    qfile = _get_quick_actions_file()
    try:
        qfile.parent.mkdir(parents=True, exist_ok=True)
        qfile.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception as e:
        logger.warning("Błąd zapisu quick_actions.json: %s", e)
    return clean


def herdr_pane_extra_action(action: str, target: str = "", direction: str = "right") -> dict[str, Any]:
    """Wykonuje rozszerzone akcje Herdr Socket API v22 oraz obsługuje zapis Szybkich Akcji w .apcfg."""
    if action == "get_quick_actions":
        return {"status": "ok", "action": action, "applied": True, "actions": get_quick_actions()}
    if action == "save_quick_actions":
        try:
            parsed = json.loads(direction) if direction and direction.startswith("[") else []
        except Exception:
            parsed = []
        saved = save_quick_actions(parsed)
        return {"status": "ok", "action": action, "applied": True, "actions": saved}

    from src.herdr_client import HerdrClient
    client = HerdrClient()
    if not client.is_socket_available():
        return {"status": "warning", "action": action, "applied": False}

    if action == "supervisor_output":
        out = client.read_terminal_output(target or "supervisor", lines=80)
        return {"status": "ok", "action": action, "applied": True, "output": out}
    if action == "swap_panes":
        pane_id = client.resolve_pane_id(target if target else None)
        res = client.send_socket_request("pane.swap", {"pane_id": pane_id, "direction": direction or "right"})
        if not (res and "result" in res):
            res = client.send_socket_request("pane.swap", {"pane_id": pane_id, "direction": "left"})
        return {"status": "ok", "action": action, "applied": bool(res and "result" in res)}
    if action == "resize_pane":
        pane_id = client.resolve_pane_id(target if target else None)
        res = client.send_socket_request("pane.resize", {"pane_id": pane_id, "direction": direction or "right", "amount": 0.1})
        return {"status": "ok", "action": action, "applied": bool(res and "result" in res)}
    if action == "clear_pane":
        pane_id = client.resolve_pane_id(target if target else None)
        res = client.send_socket_request("pane.clear", {"pane_id": pane_id} if pane_id else {})
        return {"status": "ok", "action": action, "applied": bool(res and "result" in res)}
    if action == "reload_config":
        herdr_ops._ensure_herdr_config_file()
        r1 = client.send_socket_request("server.reload_config", {})
        client.send_socket_request("popup.close", {})
        return {"status": "ok", "action": action, "applied": bool(r1 and "result" in r1)}
    if action == "sync_worktrees":
        opened = herdr_supervisor.sync_active_worktrees_to_herdr()
        return {"status": "ok", "action": action, "applied": True, "opened_count": opened}
    if action == "start_agent":
        agent_cli = direction if direction in ("claude", "agy", "herder", "git-bash") else "agy"
        pane_id = client.resolve_pane_id(target if target else "supervisor")
        if pane_id:
            if agent_cli == "herder":
                cmd_txt = f'"{sys.executable}" -m src.terminal_bridge --herder'
            elif agent_cli == "git-bash":
                cmd_txt = "/usr/local/bin/git-bash" if Path("/usr/local/bin/git-bash").exists() else "bash"
            else:
                cmd_txt = agent_cli
            ok = client.send_terminal_input(pane_id, cmd_txt)
            return {"status": "ok", "action": action, "applied": ok, "agent": agent_cli}
    return {"status": "warning", "action": action, "applied": False}
