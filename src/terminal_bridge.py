"""Dwukierunkowy mostek WebSocket PTY oraz interaktywny Herder TUI Zarządcy (AGP-027).

Implementuje natywną obsługę protokołu WebSocket (RFC 6455) w czystym Pythonie (D-01),
zarządzanie sesjami pseudo-terminala PTY (Linux/Docker Appliance), fallback Windows
oraz interaktywny pulpit Agenta Zarządcy (Herder Supervisor TUI).
"""
from __future__ import annotations

import base64
import codecs
import hashlib
import json
import logging
import math
import os
import re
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
from typing import Any, Callable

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


def is_herdr_available() -> bool:
    """Sprawdza czy oficjalne narzędzie Herdr (herdr / hc / herdr-core / herder) jest zainstalowane w systemie."""
    if os.environ.get("AGENTPULSE_NO_HERDR") == "1":
        return False
    if os.environ.get("AGENTPULSE_FORCE_HERDR") == "1":
        return True
    if "PYTEST_CURRENT_TEST" in os.environ:
        return False
    return any(shutil.which(cmd) is not None for cmd in ("herdr", "hc", "herdr-core", "herder"))


def get_herdr_bin() -> str:
    """Zwraca dostępny binarz Herdr (preferuje natywny herdr TUI, fallback do hc)."""
    for cmd in ("herdr", "hc", "herdr-core", "herder"):
        if shutil.which(cmd):
            return cmd
    return "hc"


_GIT_BASH_RC_CONTENT = """# AgentPulse Git Bash Terminal Profile (Herdr Default Shell)
export PATH="/usr/local/bin:$PATH"
export GIT_PAGER="less -FRX"
export PAGER="less -FRX"
export EDITOR="nano"
export GIT_EDITOR="nano"
export LESS="-FRX"

# Naprawa kolorów ls (brak zielonego tła ow=34;42 / tw=30;42 na zamontowanych z Windows katalogach 0777)
eval "$(dircolors -b 2>/dev/null)" || true
export LS_COLORS="${LS_COLORS}:di=01;36:ow=01;36:tw=01;36:st=01;36:ln=01;35:ex=01;32"
export LS_OPTIONS='--color=auto'
alias ls='ls $LS_OPTIONS'
alias ll='ls $LS_OPTIONS -la'
alias l='ls $LS_OPTIONS -lA'
alias grep='grep --color=auto'

# Skróty i aliasy Git (jak w Git Bash + VS Code Git Graph)
alias gs='git status -sb'
alias gst='git status'
alias gl='git log --oneline --graph --decorate -n 25'
alias git-graph='tig --all 2>/dev/null || git log --graph --all --decorate --oneline --color=always'
alias gg='git log --graph --all --decorate --oneline -n 30'
alias gd='git diff'
alias gds='git diff --staged'
alias gb='git branch -vv'
alias gw='git worktree list'
alias ga='git add'
alias gc='git commit'
alias gco='git checkout'
alias gsw='git switch'
alias gp='git push'
alias gpl='git pull'

if [ -f /usr/share/bash-completion/bash_completion ]; then
    . /usr/share/bash-completion/bash_completion
fi
if [ -f /usr/share/bash-completion/completions/git ]; then
    . /usr/share/bash-completion/completions/git
fi
if [ -f /usr/lib/git-core/git-sh-prompt ]; then
    . /usr/lib/git-core/git-sh-prompt
fi

export GIT_PS1_SHOWDIRTYSTATE=1
export GIT_PS1_SHOWSTASHSTATE=1
export GIT_PS1_SHOWUNTRACKEDFILES=1
export GIT_PS1_SHOWUPSTREAM="auto"

# Automatyczna naprawa ścieżek Windows (C:/...) w pliku .git dla worktrees otwieranych w kontenerze
if [ -f ".git" ] && grep -qE "gitdir: [A-Za-z]:/" ".git" 2>/dev/null; then
    python3 -c '
import os
from pathlib import Path
wt = Path.cwd()
gfile = wt / ".git"
txt = gfile.read_text(encoding="utf-8", errors="replace").strip()
if "/.git/worktrees/" in txt:
    tail = txt.split("/.git/worktrees/", 1)[1].strip()
    repo_name = "-".join(wt.name.split("-")[:-2]) if len(wt.name.split("-")) >= 3 else "AgentPulse"
    cand = wt.parent.parent / repo_name / ".git" / "worktrees" / tail
    if cand.is_dir():
        gfile.write_text(f"gitdir: {os.path.relpath(cand, wt)}\\n", encoding="utf-8")
        (cand / "gitdir").write_text(f"{os.path.relpath(gfile, cand)}\\n", encoding="utf-8")
' 2>/dev/null || true
fi

__agentpulse_git_branch() {
    if type __git_ps1 >/dev/null 2>&1; then
        __git_ps1 " (%s)"
    else
        local br
        br=$(git symbolic-ref --short HEAD 2>/dev/null || git rev-parse --short HEAD 2>/dev/null)
        if [ -n "$br" ]; then
            printf " (%s)" "$br"
        fi
    fi
}

if [ "$PWD" = "/workspace" ] && [ ! -d "/workspace/.git" ]; then
    if [ -d "/workspace/AgentPulse/.git" ]; then
        cd /workspace/AgentPulse
    elif [ -d "/workspace/secound-brain/.git" ]; then
        cd /workspace/secound-brain
    fi
fi

PS1='\\[\\033[01;32m\\]\\u@agentpulse\\[\\033[00m\\] \\[\\033[01;35m\\]GIT-BASH\\[\\033[00m\\] \\[\\033[01;33m\\]\\w\\[\\033[01;36m\\]$(__agentpulse_git_branch)\\[\\033[00m\\]\\n\\$ '

if [ -z "$AGENTPULSE_GIT_BANNER_SHOWN" ] && [[ $- == *i* ]]; then
    export AGENTPULSE_GIT_BANNER_SHOWN=1
    if git rev-parse --is-inside-work-tree >/dev/null 2>&1; then
        _repo_name=$(basename "$(git rev-parse --show-toplevel 2>/dev/null)")
        _branch_name=$(git symbolic-ref --short HEAD 2>/dev/null || git rev-parse --short HEAD 2>/dev/null)
        printf "\\033[1;35m🟣 TERMINAL GITA (Git Bash)\\033[0m — Repo: \\033[1;36m%s\\033[0m | Gałąź: \\033[1;33m%s\\033[0m | Skróty: \\033[90mgs, gl, git-graph, gd, gb, gw, tig, agy, claude\\033[0m\\n" "$_repo_name" "$_branch_name"
        git status -sb 2>/dev/null | head -n 8
        printf "\\n"
    else
        printf "\\033[1;35m🟣 TERMINAL GITA (Git Bash)\\033[0m — Katalog: \\033[1;33m%s\\033[0m | Skróty: \\033[90mgs, gl, git-graph, gd, gb, gw, tig\\033[0m\\n\\n" "$PWD"
    fi
fi
"""


def _ensure_git_bash_environment() -> str:
    """Konfiguruje środowisko Terminala Gita (/usr/local/bin/git-bash oraz /etc/git-bash.bashrc) w kontenerze Linuksowym."""
    if sys.platform == "win32":
        return "/bin/bash"
    git_bash_bin = Path("/usr/local/bin/git-bash")
    git_bash_rc = Path("/etc/git-bash.bashrc")
    try:
        if Path("/etc").is_dir() and os.access("/etc", os.W_OK):
            git_bash_rc.write_text(_GIT_BASH_RC_CONTENT, encoding="utf-8")
        if Path("/usr/local/bin").is_dir() and os.access("/usr/local/bin", os.W_OK):
            wrapper = (
                "#!/bin/bash\n"
                "if [ $# -gt 0 ]; then\n"
                '  exec /bin/bash "$@"\n'
                "fi\n"
                "exec /bin/bash --rcfile /etc/git-bash.bashrc -i\n"
            )
            git_bash_bin.write_text(wrapper, encoding="utf-8")
            git_bash_bin.chmod(0o755)
        root_bashrc = Path.home() / ".bashrc"
        if Path.home().as_posix() == "/root" and root_bashrc.parent.is_dir() and os.access(root_bashrc.parent, os.W_OK):
            cur_rc = root_bashrc.read_text(encoding="utf-8", errors="replace") if root_bashrc.exists() else ""
            if "/etc/git-bash.bashrc" not in cur_rc:
                root_bashrc.write_text(
                    cur_rc.rstrip() + "\n\n# AgentPulse Git Bash Terminal\n[ -f /etc/git-bash.bashrc ] && . /etc/git-bash.bashrc\n",
                    encoding="utf-8",
                )
    except Exception as e:
        logger.debug("Nie udało się skonfigurować /usr/local/bin/git-bash: %s", e)
    return str(git_bash_bin) if git_bash_bin.exists() else "/bin/bash"


def _ensure_herdr_config_file(cfg_dir: Path | None = None) -> None:
    """Zapewnia poprawną bazową konfigurację ~/.config/herdr/config.toml (brak onboardingu, powłoka Terminala Gita)."""
    is_custom_dir = cfg_dir is not None
    if cfg_dir is None:
        cfg_dir = Path.home() / ".config" / "herdr"
    default_shell = "/bin/bash" if is_custom_dir else _ensure_git_bash_environment()
    cfg_file = cfg_dir / "config.toml"
    clean_toml = (
        f'onboarding = false\n\n[terminal]\ndefault_shell = "{default_shell}"\nnew_cwd = "follow"\n\n'
        '[ui]\nprompt_new_tab_name = false\nconfirm_close = false\n\n'
        '[update]\nversion_check = false\nmanifest_check = false\n'
    )
    try:
        if cfg_file.exists():
            cur = cfg_file.read_text(encoding="utf-8", errors="replace")
            if (
                "onboarding = false" in cur
                and f'default_shell = "{default_shell}"' in cur
                and "[update]" in cur
                and "\\\n" not in cur
            ):
                return
        cfg_dir.mkdir(parents=True, exist_ok=True)
        cfg_file.write_text(clean_toml, encoding="utf-8")
    except Exception as e:
        logger.debug("Nie udało się zapisać config.toml dla Herdr: %s", e)


def herdr_has_terminal(name: str) -> bool:
    """Sprawdza czy w Herdr istnieje aktywny terminal / karta o zadanej nazwie lub identyfikatorze."""
    if not is_herdr_available():
        return False
    hc = get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            return bool(client.resolve_tab_id(name) or client.resolve_pane_id(name))
    try:
        res = subprocess.run([hc, "get", name], capture_output=True, text=True, check=False, timeout=3.0)
        if res.returncode == 0:
            if res.stdout.strip().startswith("{"):
                data = json.loads(res.stdout)
                return data.get("state") != "finished"
            return True
        return False
    except Exception:
        return False


_SUPERVISOR_BOOTSTRAPPED_PANES: set[str] = set()


def _resolve_supervisor_agent_cmd(ws: Path) -> str:
    """Zwraca komendę startową Agenta Zarządcy (agy / claude) wg Ustawień Globalnych (AGP-032).

    Narzędzie: AGENTPULSE_SUPERVISOR_AGENT > `default_ai_tool` z `.apcfg/agentpulse.json` > PATH.
    Polecenie (model, effort, tryb) składa AgentCommandBuilder — bez promptu. Gdy wybranego CLI
    nie ma w PATH, startuje Herder TUI (bez cichej podmiany na drugie narzędzie).
    """
    from src.cli_tool import load_ai_config, resolve_cli_tool
    from src.launcher import AgentCommandBuilder  # import leniwy: launcher importuje terminal_bridge

    cfg = load_ai_config(ws)
    chosen = resolve_cli_tool(cfg=cfg, use_supervisor_env=True)
    if not shutil.which(chosen):
        logger.warning("Agent Zarządca: narzędzie '%s' niedostępne w PATH — start Herder TUI.", chosen)
        return f'"{sys.executable}" -m src.terminal_bridge --herder'
    agent_cmd = (
        AgentCommandBuilder(chosen)
        .with_model(str(cfg.get("default_model") or ""))
        .with_effort(str(cfg.get("effort") or ""))
        .with_mode(str(cfg.get("agent_mode") or ""))
        .build_worker_cli_command()
    )
    sb_dir = ws / "secound-brain"
    cd_part = f'cd "{sb_dir}" 2>/dev/null || cd "{ws}"; ' if sb_dir.is_dir() else ""
    return (
        f'{cd_part}clear && printf "\\033[1;36m👑 AGENT ZARZĄDCA (SUPERVISOR) — Czat Orkiestracji ({chosen})\\033[0m\\n'
        f'\\033[90mPrzestrzeń: {ws} | Przełącz silnik: agy / claude / herder\\033[0m\\n\\n" && {agent_cmd}'
    )


def get_max_concurrent_agents_limit(repo_path: Path | str | None = None) -> int:
    """Odczytuje maksymalną dozwoloną liczbę równoległych agentów (Max agentów) z .apcfg/daemon_control.json.

    Ścieżka worktree (`.worktrees/<repo>-<TICKET>`) jest zamieniana na repozytorium bazowe (AGP-034),
    więc limit jest zawsze liczony dla repozytorium, a nie dla katalogu roboczego zadania.
    """
    from src.git_ops import resolve_base_repo

    repo_path = resolve_base_repo(repo_path) if repo_path else None
    ws = get_workspace_root()
    candidates = [
        ws / ".apcfg" / "daemon_control.json",
        ws / "daemon_control.json",
        Path.cwd() / ".apcfg" / "daemon_control.json",
        Path.cwd() / "daemon_control.json",
        Path("/app/daemon_control.json"),
    ]
    if repo_path:
        rp = Path(repo_path).resolve()
        candidates.insert(0, rp / "daemon_control.json")
        candidates.insert(1, rp / ".apcfg" / "daemon_control.json")
        candidates.insert(2, rp.parent / ".apcfg" / "daemon_control.json")
        candidates.insert(3, rp.parent / "daemon_control.json")

    ctrl: dict[str, Any] = {}
    for cpath in candidates:
        try:
            if cpath.is_file():
                ctrl = json.loads(cpath.read_text(encoding="utf-8"))
                if isinstance(ctrl, dict):
                    break
        except Exception:
            continue

    repos = ctrl.get("repositories", {})
    if isinstance(repos, list):
        repos = {item["name"]: item for item in repos if isinstance(item, dict) and "name" in item}

    repo_name = ""
    if repo_path:
        rp_str = Path(repo_path).resolve().name
        # Jeśli to worktree np. AgentPulse-AGP-029 -> wyciągnij nazwę bazowego repozytorium
        parts = rp_str.split("-")
        repo_name = "-".join(parts[:-2]) if len(parts) >= 3 and parts[-1].isdigit() else rp_str

    if isinstance(repos, dict) and repos:
        cfg = repos.get(repo_name) or repos.get("AgentPulse") or repos.get("default")
        if not isinstance(cfg, dict):
            first_val = next(iter(repos.values()), None)
            if isinstance(first_val, dict):
                cfg = first_val
        if isinstance(cfg, dict):
            if str(cfg.get("execution_mode", "sequential")).lower() == "sequential":
                return 1
            try:
                return max(1, int(cfg.get("max_concurrent_agents", 1)))
            except Exception:
                return 1

    try:
        return max(1, int(ctrl.get("max_concurrent_agents", 1)))
    except Exception:
        return 1


# AGP-039: karty systemowe nigdy nie są workerami; worker = kafel w `.worktrees/` albo etykieta ticketu.
SYSTEM_TABS: frozenset[str] = frozenset({"supervisor", "planner"})
WORKER_LABEL_RE = re.compile(r"^[A-Z][A-Z0-9]*-\d{3}(-qa)?$")
DELETED_SUFFIX = " (deleted)"


def strip_deleted_suffix(path: str) -> str:
    """Obcina sufiks „ (deleted)”, który Linux dopisuje do `cwd` procesu po usunięciu katalogu."""
    text = str(path or "").replace("\\", "/").rstrip()
    while text.endswith(DELETED_SUFFIX.strip()):
        text = text[: -len(DELETED_SUFFIX.strip())].rstrip()
    return text.rstrip("/")


def _pane_worktree_dirs(pane: dict[str, Any]) -> list[str]:
    """Katalogi `.worktrees/<nazwa>` z `cwd` / `foreground_cwd` kafla (bez sufiksu „ (deleted)”)."""
    dirs: list[str] = []
    for key in ("cwd", "foreground_cwd"):
        raw = strip_deleted_suffix(str(pane.get(key) or ""))
        if "/.worktrees/" in raw:
            head, tail = raw.split("/.worktrees/", 1)
            dirs.append(f"{head}/.worktrees/{tail.split('/')[0]}")
    return dirs


def is_worker_tab(label: str, panes: list[dict[str, Any]]) -> bool:
    """Jedno kryterium workera (AGP-039): kafel w `.worktrees/` albo etykieta ticketu; nigdy `SYSTEM_TABS`."""
    name = str(label or "").strip()
    if name.lower() in SYSTEM_TABS:
        return False
    if any(_pane_worktree_dirs(p) for p in panes):
        return True
    return bool(WORKER_LABEL_RE.match(name))


def worker_tabs_from_snapshot(snap: dict[str, Any]) -> list[dict[str, Any]]:
    """Karty workerów ze snapshotu Herdr: `tab_id`, `label`, `ticket`, `worktree` (katalog lub '')."""
    panes = [p for p in snap.get("panes", []) if isinstance(p, dict)]
    workers: list[dict[str, Any]] = []
    for tab in snap.get("tabs", []):
        if not isinstance(tab, dict):
            continue
        t_id = str(tab.get("tab_id") or "")
        label = str(tab.get("label") or "").strip()
        t_panes = [p for p in panes if str(p.get("tab_id")) == t_id]
        if not t_id or not is_worker_tab(label, t_panes):
            continue
        wt_dirs = [d for p in t_panes for d in _pane_worktree_dirs(p)]
        ticket = next((_extract_worktree_ticket(p) for p in t_panes if _extract_worktree_ticket(p)), "")
        workers.append({"tab_id": t_id, "label": label, "ticket": ticket or label.upper(), "worktree": wt_dirs[0] if wt_dirs else ""})
    return workers


def find_worker_tab(snap: dict[str, Any] | None, ticket: str, worktree_path: Path | str | None = None) -> str | None:
    """`tab_id` karty zadania: najpierw kafel z `cwd` równym katalogowi worktree, potem etykieta ticketu."""
    if not snap:
        return None
    workers = worker_tabs_from_snapshot(snap)
    if worktree_path:
        want = strip_deleted_suffix(str(worktree_path)).lower()
        for w in workers:
            if w["worktree"] and w["worktree"].lower() == want:
                return str(w["tab_id"])
    want_label = (ticket or "").strip().lower()
    for w in workers:
        if want_label and w["label"].lower() == want_label:
            return str(w["tab_id"])
    return None


def _live_herdr_client() -> Any | None:
    """Klient Herdr z aktywnym gniazdem albo None (brak Herdr / tryb CLI)."""
    if not is_herdr_available() or get_herdr_bin() != "herdr":
        return None
    from src.herdr_client import HerdrClient
    client = HerdrClient()
    return client if client.is_socket_available() else None


def list_active_herdr_workers(exclude_ticket: str | None = None) -> list[str]:
    """Nazwy otwartych kart workerów w Herdr wg `is_worker_tab` (AGP-035, AGP-039)."""
    excl = (exclude_ticket or "").strip().lower()
    client = _live_herdr_client()
    snap = client.get_snapshot() if client is not None else None
    if snap and isinstance(snap.get("tabs"), list):
        repair_herdr_tab_labels(client)
        snap = client.get_snapshot() or snap
        return [w["label"] for w in worker_tabs_from_snapshot(snap) if not excl or w["label"].lower() != excl]
    names: list[str] = []
    for t in herdr_list_terminals():
        label = str(t.get("name") or t.get("id") or "").strip()
        if excl and label.lower() == excl:
            continue
        if is_worker_tab(label, [{"cwd": t.get("cwd", "")}]):
            names.append(label)
    return names


def count_active_herdr_workers(exclude_ticket: str | None = None) -> int:
    """Liczba otwartych kart workerów w Herdr (to samo kryterium co `list_active_herdr_workers`)."""
    return len(list_active_herdr_workers(exclude_ticket))


def herdr_focus_task_tab(ticket: str, worktree_path: Path | str | None = None) -> bool:
    """Przełącza fokus na działającą kartę zadania; True, gdy karta istnieje (AGP-039: `already_running`)."""
    client = _live_herdr_client()
    if client is None:
        return False
    tab_id = find_worker_tab(client.get_snapshot(), ticket, worktree_path)
    if not tab_id:
        return False
    client.send_socket_request("tab.focus", {"tab_id": tab_id})
    return True


def herdr_close_task_tab(ticket: str, worktree_path: Path | str | None = None) -> bool:
    """Zamyka kartę zadania (`tab.close`, kończy proces agenta); True także, gdy karty już nie ma."""
    if not is_herdr_available():
        return True
    client = _live_herdr_client()
    if client is None:
        return herdr_close_worker(ticket)
    snap = client.get_snapshot()
    if not snap:
        return False
    tab_id = find_worker_tab(snap, ticket, worktree_path)
    if not tab_id:
        return True
    res = client.send_socket_request("tab.close", {"tab_id": tab_id})
    return bool(res and "result" in res and "error" not in res)


class HerdrTaskTerminalPort:
    """Implementacja `task_manager.TerminalPort`: karta Herdr zadania + kafel starej siatki tmux."""

    def close_task_terminal(self, ticket: str, worktree_path: Path | str | None) -> bool:
        try:
            closed = herdr_close_task_tab(ticket, worktree_path)
        except Exception as e:
            logger.warning("Błąd zamykania karty Herdr zadania %s: %s", ticket, e)
            closed = False
        try:
            tmux_close_worker_pane(ticket)
        except Exception as e:
            logger.debug("Brak kafelka tmux do zamknięcia dla %s: %s", ticket, e)
        return closed


def sweep_orphan_worker_tabs(is_ticket_closed: Callable[[str], bool], client: Any | None = None) -> list[str]:
    """Zamyka karty workerów zadań `CLOSED` albo bez katalogu worktree; nigdy kart systemowych ani `git-NNNN`."""
    client = client or _live_herdr_client()
    snap = client.get_snapshot() if client is not None else None
    if not snap:
        return []
    closed: list[str] = []
    for w in worker_tabs_from_snapshot(snap):
        orphan = bool(w["worktree"]) and not Path(w["worktree"]).is_dir()
        if not orphan and not (w["ticket"] and is_ticket_closed(w["ticket"])):
            continue
        res = client.send_socket_request("tab.close", {"tab_id": w["tab_id"]})
        if res and "result" in res:
            closed.append(w["label"])
            logger.info("Zamiatanie: zamknięto osieroconą kartę workera %s (%s).", w["label"], w["worktree"] or "zadanie zamknięte")
    return closed


_AGENT_TOOL_RE = re.compile(r"(?:^|[\s/\\])(agy|claude)(?=$|[\s\-]|\.(?:js|exe|cmd)\b)", re.IGNORECASE)


def detect_agent_tool(foreground: list[dict[str, Any]] | None) -> str | None:
    """Rozpoznaje CLI agenta (agy / claude) wśród procesów pierwszego planu karty (`pane.process_info`)."""
    for proc in foreground or []:
        if not isinstance(proc, dict):
            continue
        parts: list[str] = []
        for key in ("name", "exe", "command", "cmdline", "argv", "args"):
            value = proc.get(key)
            if isinstance(value, list):
                parts.extend(str(v) for v in value)
            elif value:
                parts.append(str(value))
        m = _AGENT_TOOL_RE.search(" ".join(parts))
        if m:
            return m.group(1).lower()
    return None


def _expected_supervisor_tool(ws: Path) -> str | None:
    """CLI, na którym powinien działać Zarządca (wg `active`); None, gdy nie wymuszamy (przełączanie, brak CLI)."""
    from src.ai_switch import load_state
    from src.cli_tool import load_ai_config, resolve_cli_tool

    if load_state(ws)["state"] == "switching":
        return None
    chosen = resolve_cli_tool(cfg=load_ai_config(ws), use_supervisor_env=True)
    return chosen if shutil.which(chosen) else None


def _pane_foreground(client: Any, pane_id: str) -> list[dict[str, Any]]:
    pinfo = client.send_socket_request("pane.process_info", {"pane_id": pane_id})
    fg = ((pinfo or {}).get("result") or {}).get("process_info", {}).get("foreground_processes", [])
    return fg if isinstance(fg, list) else []


def _replace_supervisor_pane(client: Any, ws: Path) -> tuple[bool, str]:
    """Zastępuje kartę `supervisor` nową z bieżącym CLI (AGP-035); historia rozmowy świadomie przepada.

    Nowa karta powstaje PRZED zamknięciem starego panelu, więc przestrzeń robocza Herdr nigdy nie
    zostaje pusta. Polecenie startowe składa `_resolve_supervisor_agent_cmd` (narzędzie, model, effort, tryb).
    """
    old_pane = client.resolve_pane_id("supervisor")
    res = client.send_socket_request("tab.create", {"label": "supervisor", "cwd": str(ws), "focus": True})
    result = (res or {}).get("result")
    if not isinstance(result, dict):
        return False, f"Herdr nie utworzył nowej karty Zarządcy ({(res or {}).get('error') or 'brak odpowiedzi gniazda'})."
    new_pane = str((result.get("root_pane") or {}).get("pane_id") or result.get("pane_id") or "")
    if not new_pane:
        return False, "Herdr nie zwrócił identyfikatora panelu nowej karty Zarządcy."
    if old_pane and old_pane != new_pane:
        client.send_socket_request("pane.close", {"pane_id": old_pane})
    _PANE_TAB_LABELS[new_pane] = "supervisor"
    _SUPERVISOR_BOOTSTRAPPED_PANES.add(new_pane)
    if not client.send_terminal_input(new_pane, _resolve_supervisor_agent_cmd(ws)):
        return False, f"Nie udało się wysłać polecenia startowego do panelu Zarządcy {new_pane}."
    logger.info("Agent Zarządca uruchomiony ponownie w panelu %s (poprzedni: %s).", new_pane, old_pane or "brak")
    return True, ""


def restart_herdr_supervisor(workspace: Path | str | None = None) -> tuple[bool, str]:
    """Restartuje Agenta Zarządcę na AI z ustawień (AGP-035); bez Herdr nie ma czego restartować (sukces)."""
    if not is_herdr_available():
        return True, ""
    ws = Path(workspace or get_workspace_root()).resolve()
    hc = get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient

        client = HerdrClient()
        if not client.is_socket_available():
            return False, "Gniazdo Herdr Socket API jest niedostępne."
        return _replace_supervisor_pane(client, ws)
    try:
        subprocess.run([hc, "kill", "supervisor"], capture_output=True, check=False, timeout=3.0)
        subprocess.run([hc, "rm", "supervisor"], capture_output=True, check=False, timeout=3.0)
        res = subprocess.run(
            [hc, "run", "--bg", "--name", "supervisor", "--cwd", str(ws), "bash", "-lc", _resolve_supervisor_agent_cmd(ws)],
            capture_output=True, check=False, timeout=5.0,
        )
    except Exception as e:
        return False, f"Błąd restartu Zarządcy przez {hc}: {e}"
    return (True, "") if res.returncode == 0 else (False, f"{hc} run zakończył się kodem {res.returncode}.")


class HerdrSupervisorPort:
    """Adapter `src.ai_switch.SupervisorPort` na Herdr (karty workerów + restart Zarządcy) — AGP-035."""

    def __init__(self, workspace: Path | str | None = None) -> None:
        self.workspace = Path(workspace).resolve() if workspace else get_workspace_root()

    def list_workers(self) -> list[str]:
        return list_active_herdr_workers()

    def restart_supervisor(self) -> tuple[bool, str]:
        return restart_herdr_supervisor(self.workspace)


def cleanup_orphaned_herdr_panes(client: Any | None = None) -> int:
    """Zamyka osierocone panele Herdr utworzone w skasowanych katalogach lub testach pytest (/tmp/pytest...)."""
    if client is None:
        from src.herdr_client import HerdrClient
        client = HerdrClient()
    if not client.is_socket_available():
        return 0
    snap = client.get_snapshot() or {}
    panes = snap.get("panes", [])
    closed = 0
    for idx, p in enumerate(panes):
        pid = str(p.get("pane_id", ""))
        cwd = str(p.get("cwd", "")).replace("\\", "/")
        if idx == 0 or pid == "w1:p1":
            continue
        if "/tmp/pytest" in cwd or "pytest-of-" in cwd or "(deleted)" in cwd:
            client.send_socket_request("pane.close", {"pane_id": pid})
            closed += 1
    return closed


def repair_worktree_gitdir_paths(wt_dir: Path) -> None:
    """Naprawia metadane worktree zapisane w innym środowisku przez `git worktree repair` po bieżącej stronie (AGP-036).

    Wcześniej plik `.git` był przepisywany na ścieżki względne, których git < 2.48 nie rozumie po stronie
    repozytorium — worktree zostawał `prunable`, a `git worktree prune` go wyrejestrowywał.
    """
    from src.git_ops import ensure_worktree_usable, resolve_base_repo

    try:
        wt = Path(wt_dir)
        if not (wt / ".git").is_file():
            return
        base = resolve_base_repo(wt)
        if base != wt.resolve():
            ensure_worktree_usable(base, wt)
    except Exception as e:
        logger.debug("Naprawa metadanych worktree %s nie powiodła się: %s", wt_dir, e)


def sync_active_worktrees_to_herdr(workspace: Path | str | None = None) -> int:
    """Otwiera w Herdr karty dla aktywnych katalogów worktree (.worktrees/<REPO>-<TICKET>) z poszanowaniem limitu Max agentów."""
    if not is_herdr_available() or get_herdr_bin() != "herdr":
        return 0
    from src.herdr_client import HerdrClient
    ws = Path(workspace or get_workspace_root()).resolve()
    wt_root = ws / ".worktrees"
    if not wt_root.is_dir() and (ws.parent / ".worktrees").is_dir():
        wt_root = ws.parent / ".worktrees"
    if not wt_root.is_dir():
        return 0
    client = HerdrClient()
    if not client.is_socket_available():
        return 0
    cleanup_orphaned_herdr_panes(client)
    snap = client.get_snapshot() or {}
    existing_labels = {str(t.get("label", "")).strip().lower() for t in snap.get("tabs", [])}
    max_agents = get_max_concurrent_agents_limit(ws)
    active_workers = count_active_herdr_workers()
    opened = 0
    for item in sorted(wt_root.iterdir()):
        if not item.is_dir() or item.name.startswith(".") or "pytest" in item.name.lower():
            continue
        repair_worktree_gitdir_paths(item)
        if (active_workers + opened) >= max_agents:
            break
        parts = item.name.split("-")
        ticket_label = f"{parts[-2]}-{parts[-1]}" if len(parts) >= 3 and parts[-1].isdigit() else item.name
        if ticket_label.lower() in existing_labels or item.name.lower() in existing_labels:
            continue
        w_cwd = str(item.resolve())
        res = client.send_socket_request("tab.create", {"label": ticket_label, "cwd": w_cwd, "focus": False})
        if res and isinstance(res.get("result"), dict):
            existing_labels.add(ticket_label.lower())
            opened += 1
            pane_id = (res["result"].get("root_pane") or {}).get("pane_id") or res["result"].get("pane_id")
            if pane_id:
                banner_cmd = (
                    f'clear && printf "\\033[1;35m🟣 TERMINAL GITA — WORKER TASKA: {ticket_label}\\033[0m\\n'
                    f'\\033[90mWorktree: {w_cwd} | Skróty Git: gs, gl, gd, gw, tig | Agenci: agy / claude\\033[0m\\n\\n" && git status -sb'
                )
                client.send_terminal_input(str(pane_id), banner_cmd)
    return opened


def ensure_herdr_supervisor(workspace: Path | str | None = None) -> bool:
    """Uruchamia serwer Herdr, czat Agenta Zarządcy (supervisor) oraz karty aktywnych worktrees."""
    if not is_herdr_available():
        return False
    ws = Path(workspace or get_workspace_root()).resolve()
    hc = get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        _ensure_herdr_config_file()
        client = HerdrClient()
        if not client.is_socket_available():
            try:
                subprocess.Popen(
                    [hc, "server"],
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    cwd=str(ws),
                )
                for _ in range(15):
                    time.sleep(0.1)
                    if client.is_socket_available():
                        break
            except Exception as e:
                logger.warning("Nie udało się uruchomić serwera herdr: %s", e)
        if client.is_socket_available():
            client.send_socket_request("server.reload_config", {})
            client.send_socket_request("popup.close", {})
            cleanup_orphaned_herdr_panes(client)
            repair_herdr_tab_labels(client)
            snap = client.get_snapshot()
            created_ws = False
            if not snap or not snap.get("workspaces"):
                client.send_socket_request("workspace.create", {"cwd": str(ws), "label": "AgentPulse", "focus": True})
                snap = client.get_snapshot()
                created_ws = True
            if snap and snap.get("tabs"):
                repair_herdr_tab_labels(client)
                sup_tab_id = client.resolve_tab_id("supervisor") or str(snap["tabs"][0].get("tab_id", "w1:t1"))
                sup_pane_id = client.resolve_pane_id("supervisor") or "w1:p1"
                fg = _pane_foreground(client, sup_pane_id)
                running_tool = detect_agent_tool(fg)
                expected_tool = _expected_supervisor_tool(ws) if running_tool else None
                if running_tool and expected_tool and running_tool != expected_tool:
                    # AGP-035: ustawienie wygrywa ze wznowieniem sesji przez Herdr (np. `agy --conversation <id>`).
                    logger.info("Zarządca działa na '%s', a ustawienie to '%s' — zastępuję kartę supervisor.", running_tool, expected_tool)
                    ok, error = _replace_supervisor_pane(client, ws)
                    if ok:
                        sup_tab_id = client.resolve_tab_id("supervisor") or sup_tab_id
                    else:
                        logger.warning("Nie udało się zastąpić Zarządcy: %s", error)
                elif sup_pane_id not in _SUPERVISOR_BOOTSTRAPPED_PANES:
                    is_idle_shell = len(fg) <= 1 and all(
                        str(p.get("name", "")).lower() in ("bash", "sh", "zsh", "") for p in fg
                    )
                    if is_idle_shell:
                        out_txt = client.read_terminal_output(sup_pane_id, lines=5).strip()
                        if len(out_txt.splitlines()) <= 2:
                            sup_cmd = _resolve_supervisor_agent_cmd(ws)
                            client.send_terminal_input(sup_pane_id, sup_cmd)
                    _SUPERVISOR_BOOTSTRAPPED_PANES.add(sup_pane_id)
                if created_ws or "__worktrees_synced__" not in _SUPERVISOR_BOOTSTRAPPED_PANES:
                    _SUPERVISOR_BOOTSTRAPPED_PANES.add("__worktrees_synced__")
                    opened = sync_active_worktrees_to_herdr(ws)
                    if created_ws or opened > 0:
                        client.send_socket_request("tab.focus", {"tab_id": sup_tab_id})
            return True

    if herdr_has_terminal("supervisor"):
        return True
    herder_cmd = f'"{sys.executable}" -m src.terminal_bridge --herder'
    try:
        cmd_args = [hc, "run", "--bg", "--name", "supervisor", "--cwd", str(ws)]
        cmd_args.extend(shlex.split(herder_cmd, posix=(sys.platform != "win32")))
        res = subprocess.run(cmd_args, capture_output=True, check=False, timeout=5.0)
        return res.returncode == 0
    except Exception as e:
        logger.warning("Błąd uruchamiania Zarządcy w Herdr: %s", e)
        return False


def build_herdr_start_command(terminal_name: str = "supervisor") -> str:
    """Buduje polecenie powłoki podpinające Web Terminal pod sesję Herdr TUI (herdr) lub hc attach."""
    hc = get_herdr_bin()
    if hc == "herdr" and sys.platform != "win32":
        if terminal_name == "supervisor":
            return f"bash -c 'exec herdr || \"{sys.executable}\" -m src.terminal_bridge --herder # supervisor'"
        return f"bash -c 'exec herdr # {terminal_name}'"

    if terminal_name == "supervisor":
        herder_cmd = f'"{sys.executable}" -m src.terminal_bridge --herder'
    else:
        herder_cmd = "bash" if sys.platform != "win32" else "cmd.exe"
    if sys.platform != "win32":
        return (
            f"bash -c '{hc} get {terminal_name} >/dev/null 2>&1 || "
            f"{hc} run --bg --name {terminal_name} --cwd \"${{AGENTPULSE_WORKSPACE_ROOT:-/workspace}}\" {herder_cmd}; "
            f"exec {hc} attach {terminal_name}'"
        )
    return f"{hc} attach {terminal_name} || {herder_cmd}"


def herdr_open_worker(ticket: str, work_dir: Path | str, command: str | None = None, max_agents: int | None = None) -> bool:
    """Tworzy nową kartę workera w Herdr (tab.create) z kontrolą duplikatów i limitu max_concurrent_agents.

    `max_agents` podaje wywołujący (launcher liczy go raz dla repozytorium bazowego, AGP-034);
    bez niego limit jest rozwiązywany od repozytorium bazowego ścieżki `work_dir`.
    """
    if not is_herdr_available():
        return False
    wpath = str(Path(work_dir).resolve())
    wpath_norm = wpath.replace("\\", "/").lower()
    if ("pytest-of-" in wpath_norm or "/tmp/pytest" in wpath_norm) and "PYTEST_CURRENT_TEST" not in os.environ:
        logger.warning("Zablokowano herdr_open_worker dla katalogu testowego pytest: %s (%s)", ticket, wpath)
        return False

    hc = get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        ensure_herdr_supervisor(work_dir)
        client = HerdrClient()
        if client.is_socket_available():
            with _HERDR_OPEN_LOCK:
                return _herdr_open_worker_locked(client, ticket, work_dir, wpath, command, max_agents)

    cmd_args = [hc, "run", "--bg", "--name", ticket, "--cwd", wpath]
    if command:
        cmd_args.extend(shlex.split(command, posix=(sys.platform != "win32")))
    else:
        cmd_args.append("bash" if sys.platform != "win32" else "cmd.exe")
    try:
        res = subprocess.run(cmd_args, capture_output=True, check=False, timeout=5.0)
        return res.returncode == 0
    except Exception as e:
        logger.warning("Błąd uruchamiania workera %s w Herdr: %s", ticket, e)
        return False


_HERDR_OPEN_LOCK = threading.Lock()


def _herdr_open_worker_locked(
    client: Any, ticket: str, work_dir: Path | str, wpath: str, command: str | None, max_agents: int | None
) -> bool:
    """Sprawdzenie istniejącej karty, limitu i `tab.create` jako jedna sekcja krytyczna (AGP-039)."""
    cleanup_orphaned_herdr_panes(client)
    # 1. Jeśli karta dla tego ticketa już istnieje, przełącz na nią fokus (brak duplikatów!)
    existing_tab_id = find_worker_tab(client.get_snapshot(), ticket, wpath) or client.resolve_tab_id(ticket)
    if existing_tab_id:
        client.send_socket_request("tab.focus", {"tab_id": existing_tab_id})
        return True
    # 2. Egzekwowanie limitu Max agentów (max_concurrent_agents z daemon_control.json)
    if max_agents is None:
        max_agents = get_max_concurrent_agents_limit(work_dir)
    active_workers = count_active_herdr_workers(exclude_ticket=ticket)
    if active_workers >= max_agents:
        logger.warning(
            "Zablokowano powołanie workera %s w Herdr: osiągnięto limit max_concurrent_agents (%d/%d).",
            ticket,
            active_workers,
            max_agents,
        )
        return False
    res = client.send_socket_request("tab.create", {"label": ticket, "cwd": wpath, "focus": True})
    if res and isinstance(res.get("result"), dict):
        pane_id = res["result"].get("root_pane", {}).get("pane_id")
        if command and pane_id:
            client.send_terminal_input(str(pane_id), command)
        return True
    return False


def herdr_close_worker(ticket: str) -> bool:
    """Zamyka kartę lub kafel workera w Herdr (tab.close / pane.close lub hc kill && hc rm)."""
    if not is_herdr_available():
        return False
    hc = get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            tab_id = client.resolve_tab_id(ticket)
            if tab_id:
                res = client.send_socket_request("tab.close", {"tab_id": tab_id})
                return bool(res and "result" in res)
            pane_id = client.resolve_pane_id(ticket)
            if pane_id:
                res = client.send_socket_request("pane.close", {"pane_id": pane_id})
                return bool(res and "result" in res)
            return False

    try:
        subprocess.run([hc, "kill", ticket], capture_output=True, check=False, timeout=3.0)
        subprocess.run([hc, "rm", ticket], capture_output=True, check=False, timeout=3.0)
        return True
    except Exception as e:
        logger.warning("Błąd zamykania workera %s w Herdr: %s", ticket, e)
        return False


def herdr_list_terminals() -> list[dict[str, Any]]:
    """Pobiera listę aktywnych kart/terminali zarządzanych przez Herdr (session.snapshot lub hc ls)."""
    if not is_herdr_available():
        return []
    hc = get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            repair_herdr_tab_labels(client)
            return client.list_terminals()
    try:
        res = subprocess.run([hc, "ls"], capture_output=True, text=True, check=False, timeout=3.0)
        if res.returncode == 0 and res.stdout.strip().startswith("{"):
            data = json.loads(res.stdout)
            return data.get("terminals", [])
        return []
    except Exception:
        return []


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


def create_terminal_tab(name: str | None = None, command: str | None = None, session_name: str = "herder-grid") -> dict[str, Any]:
    """Tworzy nowy Terminal Gita / kartę w Herdr (tab.create) lub w siatce tmux."""
    ws = get_workspace_root()
    git_cwd = ws
    if not (ws / ".git").exists():
        for cand in ("AgentPulse", "secound-brain"):
            if (ws / cand / ".git").exists():
                git_cwd = ws / cand
                break
    gen_id = f"git-{int(time.time() * 10) % 10000}"
    tab_name = name.strip() if name and name.strip() else gen_id

    if is_herdr_available():
        if get_herdr_bin() == "herdr":
            from src.herdr_client import HerdrClient
            ensure_herdr_supervisor(ws)
            client = HerdrClient()
            if client.is_socket_available():
                res = client.send_socket_request("tab.create", {"label": tab_name, "cwd": str(git_cwd), "focus": True})
                if res and isinstance(res.get("result"), dict):
                    tab_obj = res["result"].get("tab", {})
                    pane_obj = res["result"].get("root_pane", {})
                    tab_id = str(tab_obj.get("tab_id") or tab_name)
                    pane_id = str(pane_obj.get("pane_id") or tab_id)
                    if command and pane_id:
                        client.send_socket_request("pane.send_input", {"pane_id": pane_id, "text": command, "submit": True})
                    return {"status": "ok", "id": tab_id, "pane_id": pane_id, "name": tab_name, "mode": "herdr"}
        ok = herdr_open_worker(ticket=tab_name, work_dir=git_cwd, command=command)
        return {"status": "ok" if ok else "warning", "id": tab_name, "name": tab_name, "mode": "herdr"}

    if is_tmux_available():
        ok = tmux_open_worker_pane(ticket=tab_name, work_dir=ws, command=command, session_name=session_name)
        if not ok:
            ok = tmux_split_window("h", session_name=session_name)
        return {"status": "ok" if ok else "warning", "id": tab_name, "name": tab_name, "mode": "tmux"}

    return {"status": "ok", "id": tab_name, "name": tab_name, "mode": "fallback"}


def close_terminal_tab(target: str, session_name: str = "herder-grid") -> bool:
    """Zamyka wskazany terminal / kartę (Herdr lub tmux)."""
    if is_herdr_available():
        herdr_close_worker(target)
    if is_tmux_available() and tmux_has_session(session_name):
        if target.startswith("%"):
            subprocess.run(["tmux", "kill-pane", "-t", target], capture_output=True, check=False)
            tmux_select_layout("tiled", session_name)
            return True
        return tmux_close_worker_pane(target, session_name)
    return True


_PANE_TAB_LABELS: dict[str, str] = {}


def _extract_worktree_ticket(pane_info: dict[str, Any]) -> str:
    """Wyciąga identyfikator zadania (np. AGP-029) ze ścieżki cwd/foreground_cwd kafelka w .worktrees/."""
    for key in ("foreground_cwd", "cwd"):
        raw = strip_deleted_suffix(str(pane_info.get(key) or ""))
        if "/.worktrees/" in raw:
            wt_part = raw.split("/.worktrees/", 1)[1].split("/")[0]
            m = re.search(r"([A-Z0-9]+-\d+)$", wt_part, re.IGNORECASE)
            return m.group(1).upper() if m else wt_part
    return ""


def _infer_pane_label(pane_info: dict[str, Any], tabs_by_id: dict[str, dict[str, Any]], tab_pane_counts: dict[str, int]) -> str:
    """Wyznacza oryginalną etykietę karty dla kafelka (priorytet: ścieżka worktree -> pojedyncza karta -> pamięć)."""
    pid = str(pane_info.get("pane_id") or "")
    tid = str(pane_info.get("tab_id") or "")
    wt_ticket = _extract_worktree_ticket(pane_info)
    if wt_ticket:
        _PANE_TAB_LABELS[pid] = wt_ticket
        return wt_ticket
    if tid in tabs_by_id and tab_pane_counts.get(tid, 1) == 1:
        lbl = str(tabs_by_id[tid].get("label") or "").strip()
        if lbl and lbl != "1":
            _PANE_TAB_LABELS[pid] = lbl
            return lbl
    if pid in _PANE_TAB_LABELS and _PANE_TAB_LABELS[pid]:
        return _PANE_TAB_LABELS[pid]
    title = str(pane_info.get("title") or "").strip()
    if title and not title.startswith("/") and title not in ("bash", "sh", "git-bash"):
        return title
    return ""


def repair_herdr_tab_labels(client: Any) -> None:
    """Naprawia nazwy kart w Herdr: karty w .worktrees/* otrzymują nazwę zadania (np. AGP-029), a duplikaty supervisor są usuwane."""
    snap = client.get_snapshot()
    if not snap or not isinstance(snap.get("tabs"), list) or not isinstance(snap.get("panes"), list):
        return
    tabs = snap.get("tabs", [])
    panes = snap.get("panes", [])
    supervisor_seen = False
    for idx, tab in enumerate(tabs):
        t_id = str(tab.get("tab_id") or "")
        if not t_id:
            continue
        cur_lbl = str(tab.get("label") or "").strip()
        t_panes = [p for p in panes if str(p.get("tab_id")) == t_id]
        if len(t_panes) == 1:
            p0 = t_panes[0]
            pid = str(p0.get("pane_id") or "")
            wt_ticket = _extract_worktree_ticket(p0)
            if wt_ticket:
                _PANE_TAB_LABELS[pid] = wt_ticket
                if cur_lbl != wt_ticket:
                    client.send_socket_request("tab.rename", {"tab_id": t_id, "label": wt_ticket})
                continue
            if cur_lbl in ("1", "", "supervisor") or cur_lbl.startswith("AGP-10"):
                if not supervisor_seen:
                    supervisor_seen = True
                    _PANE_TAB_LABELS[pid] = "supervisor"
                    if cur_lbl != "supervisor":
                        client.send_socket_request("tab.rename", {"tab_id": t_id, "label": "supervisor"})
                else:
                    saved = _PANE_TAB_LABELS.get(pid)
                    fallback_lbl = saved if (saved and saved != "supervisor") else f"terminal-{idx + 1}"
                    _PANE_TAB_LABELS[pid] = fallback_lbl
                    if cur_lbl != fallback_lbl:
                        client.send_socket_request("tab.rename", {"tab_id": t_id, "label": fallback_lbl})
            else:
                _PANE_TAB_LABELS[pid] = cur_lbl
        elif len(t_panes) > 1 and not supervisor_seen and cur_lbl == "supervisor":
            supervisor_seen = True


def herdr_arrange_layout(client: Any, layout: str = "tiled") -> bool:
    """Układa aktualnie otwarte okna w Herdr (2D Auto-Siatka, Master-Detail, Proporcjonalne Kolumny/Wiersze, Przywrócenie Kart)."""
    if layout in ("zoom", "resize-pane -Z"):
        res = client.send_socket_request("pane.zoom", {"mode": "toggle"})
        return bool(res and "result" in res)

    client.send_socket_request("pane.zoom", {"mode": "off"})
    snap = client.get_snapshot()
    if not snap or not isinstance(snap.get("panes"), list):
        return False

    all_panes_info = snap.get("panes", [])
    if not all_panes_info:
        return True

    tabs_list = snap.get("tabs", []) if isinstance(snap.get("tabs"), list) else []
    tabs_by_id = {str(t.get("tab_id")): t for t in tabs_list if isinstance(t, dict) and t.get("tab_id")}
    tab_pane_counts: dict[str, int] = {}
    for p in all_panes_info:
        tid = str(p.get("tab_id") or "")
        tab_pane_counts[tid] = tab_pane_counts.get(tid, 0) + 1

    # Zapamiętaj etykiety kart przed łączeniem/rozdzielaniem okien
    for p in all_panes_info:
        _infer_pane_label(p, tabs_by_id, tab_pane_counts)

    ws_id = str(snap.get("focused_workspace_id") or "w1")
    focused_tab_id = str(snap.get("focused_tab_id") or all_panes_info[0].get("tab_id") or "w1:t1")
    sup_tab_id = client.resolve_tab_id("supervisor") or focused_tab_id
    sup_pane_id = client.resolve_pane_id("supervisor")
    if sup_pane_id and sup_pane_id not in _PANE_TAB_LABELS:
        _PANE_TAB_LABELS[str(sup_pane_id)] = "supervisor"

    if layout == "disperse-tabs":
        # Rozdziel wszystkie podzielone karty z powrotem do osobnych kart i przywróć ich nazwy
        split_tab_ids = [tid for tid, cnt in tab_pane_counts.items() if cnt > 1]
        if not split_tab_ids and focused_tab_id in tab_pane_counts:
            split_tab_ids = [focused_tab_id]
        for s_tid in split_tab_ids:
            t_panes = [p for p in all_panes_info if str(p.get("tab_id")) == s_tid]
            if len(t_panes) <= 1:
                continue
            primary_p = next(
                (p for p in t_panes if str(p.get("pane_id")) == sup_pane_id and not _extract_worktree_ticket(p)),
                next((p for p in t_panes if not _extract_worktree_ticket(p)), t_panes[0]),
            )
            primary_pid = str(primary_p.get("pane_id"))
            primary_lbl = _PANE_TAB_LABELS.get(primary_pid) or _infer_pane_label(primary_p, tabs_by_id, tab_pane_counts) or "supervisor"
            if primary_lbl:
                client.send_socket_request("tab.rename", {"tab_id": s_tid, "label": primary_lbl})
            for p_other in t_panes:
                pid = str(p_other.get("pane_id"))
                if pid == primary_pid:
                    continue
                saved_lbl = _infer_pane_label(p_other, tabs_by_id, tab_pane_counts) or _PANE_TAB_LABELS.get(pid)
                mv_res = client.send_socket_request("pane.move", {"pane_id": pid, "destination": {"type": "new_tab", "workspace_id": ws_id}})
                new_tid = None
                if mv_res and isinstance(mv_res.get("result"), dict):
                    res_obj = mv_res["result"]
                    new_tid = str(res_obj.get("tab_id") or (res_obj.get("tab") or {}).get("tab_id") or "") or None
                if not new_tid:
                    snap_after = client.get_snapshot()
                    if snap_after and isinstance(snap_after.get("panes"), list):
                        new_tid = next((str(px.get("tab_id")) for px in snap_after["panes"] if str(px.get("pane_id")) == pid), None)
                if new_tid and saved_lbl:
                    client.send_socket_request("tab.rename", {"tab_id": new_tid, "label": saved_lbl})
        repair_herdr_tab_labels(client)
        final_sup_tid = client.resolve_tab_id("supervisor") or sup_tab_id
        client.send_socket_request("tab.focus", {"tab_id": final_sup_tid})
        return True

    target_tab_id = sup_tab_id
    tab_panes_info = [p for p in all_panes_info if str(p.get("tab_id")) == focused_tab_id]

    # Jeśli w bieżącej karcie jest tylko 1 okno (lub wybrano gather-all / main-vertical), zbierz wszystkie aktualnie otwarte okna do karty supervisor
    if layout in ("gather-all", "main-vertical") or len(tab_panes_info) <= 1:
        selected_info = list(all_panes_info)
        target_tab_id = sup_tab_id
    else:
        selected_info = list(tab_panes_info)
        target_tab_id = focused_tab_id

    if len(selected_info) <= 1:
        return True

    # Ustal główny kafel (Zarządca / pierwszy kafel w docelowej karcie)
    primary = next((p for p in selected_info if str(p.get("pane_id")) == sup_pane_id), None)
    if primary is None:
        primary = next((p for p in selected_info if str(p.get("tab_id")) == target_tab_id), selected_info[0])

    p0 = str(primary["pane_id"])
    others = [str(p["pane_id"]) for p in selected_info if str(p["pane_id"]) != p0]

    # Jeśli p0 nie jest jeszcze w target_tab_id, przenieś go tam
    if str(primary.get("tab_id")) != target_tab_id:
        t_first = next((str(p["pane_id"]) for p in all_panes_info if str(p.get("tab_id")) == target_tab_id), None)
        if t_first:
            client.send_socket_request(
                "pane.move",
                {"pane_id": p0, "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": t_first, "split": "right", "ratio": 0.5}},
            )

    # Wyizoluj pozostałe kafelki z target_tab_id do tymczasowych kart, aby przebudować drzewo podziału od czystego p0
    snap_cur = client.get_snapshot() or snap
    cur_in_target = {str(p["pane_id"]) for p in snap_cur.get("panes", []) if str(p.get("tab_id")) == target_tab_id and str(p["pane_id"]) != p0}
    for pid in others:
        if pid in cur_in_target:
            client.send_socket_request("pane.move", {"pane_id": pid, "destination": {"type": "new_tab", "workspace_id": ws_id}})

    ordered = [p0] + others
    n = len(ordered)

    if layout == "main-vertical":
        # Master-Detail: p0 (Zarządca) po lewej (45% szerokości), pozostałe otwarte okna równo w pionie po prawej (55%)
        client.send_socket_request(
            "pane.move",
            {"pane_id": others[0], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": p0, "split": "right", "ratio": 0.45}},
        )
        for i in range(1, len(others)):
            ratio = round(1.0 / (len(others) - i + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": others[i], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": others[i - 1], "split": "down", "ratio": ratio}},
            )
    elif layout in ("even-horizontal", "rebalance"):
        # Proporcjonalny podział w poziomie (N równych kolumn obok siebie)
        for i in range(1, n):
            ratio = round(1.0 / (n - i + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": ordered[i], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": ordered[i - 1], "split": "right", "ratio": ratio}},
            )
    elif layout in ("even-vertical", "main-horizontal"):
        # Proporcjonalny podział w pionie (N równych wierszy jeden pod drugim)
        for i in range(1, n):
            ratio = round(1.0 / (n - i + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": ordered[i], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": ordered[i - 1], "split": "down", "ratio": ratio}},
            )
    else:
        # Auto-Siatka 2D (tiled / gather-all): zbalansowana siatka ceil(sqrt(N)) kolumn x wierszy
        cols = math.ceil(math.sqrt(n))
        top_cols = min(cols, n)
        for col in range(1, top_cols):
            ratio = round(1.0 / (top_cols - col + 1), 3)
            client.send_socket_request(
                "pane.move",
                {"pane_id": ordered[col], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": ordered[col - 1], "split": "right", "ratio": ratio}},
            )
        for col in range(top_cols):
            col_list = [ordered[idx] for idx in range(col, n, top_cols)]
            m_c = len(col_list)
            for r in range(1, m_c):
                ratio = round(1.0 / (m_c - r + 1), 3)
                client.send_socket_request(
                    "pane.move",
                    {"pane_id": col_list[r], "destination": {"type": "tab", "tab_id": target_tab_id, "target_pane_id": col_list[r - 1], "split": "down", "ratio": ratio}},
                )

    client.send_socket_request("tab.focus", {"tab_id": target_tab_id})
    client.send_socket_request("pane.focus", {"pane_id": p0})
    return True


DEFAULT_QUICK_ACTIONS: list[dict[str, Any]] = [
    {"id": "qa-git-st", "label": "📌 git status -sb", "command": "git status -sb", "enter": True},
    {"id": "qa-git-br", "label": "🌿 git branch -vv", "command": "git branch -vv", "enter": True},
    {"id": "qa-git-wt", "label": "📂 git worktree list", "command": "git worktree list", "enter": True},
    {"id": "qa-git-log", "label": "📜 git log -n 15", "command": "git log --oneline --graph --decorate -n 15", "enter": True},
]


def _get_quick_actions_file() -> Path:
    """Zwraca ścieżkę do pliku .apcfg/quick_actions.json w przestrzeni roboczej."""
    ws = get_workspace_root()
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
        _ensure_herdr_config_file()
        r1 = client.send_socket_request("server.reload_config", {})
        client.send_socket_request("popup.close", {})
        return {"status": "ok", "action": action, "applied": bool(r1 and "result" in r1)}
    if action == "sync_worktrees":
        opened = sync_active_worktrees_to_herdr()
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


def tmux_select_layout(layout: str = "tiled", session_name: str = "herder-grid") -> bool:
    """Zmienia układ kafelków (Herdr Socket API v22 herdr_arrange_layout lub tmux select-layout)."""
    herdr_ok = False
    if is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            herdr_ok = herdr_arrange_layout(client, layout)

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
    if is_herdr_available():
        terminals = herdr_list_terminals()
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
    if is_herdr_available():
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            herdr_dir = "right" if direction == "h" else "down"
            res = client.send_socket_request(
                "pane.split",
                {"direction": herdr_dir, "cwd": str(get_workspace_root()), "focus": True},
            )
            herdr_ok = bool(res and "result" in res)

    if not is_tmux_available() or not tmux_has_session(session_name):
        return herdr_ok
    flag = "-h" if direction == "h" else "-v"
    try:
        res = subprocess.run(
            ["tmux", "split-window", flag, "-t", session_name, "-c", str(get_workspace_root())],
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
    if is_herdr_available():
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
    if is_herdr_available():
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
    if is_herdr_available():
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


def get_active_agents_list(session_name: str = "herder-grid") -> list[dict[str, Any]]:
    """Zwraca ujednoliconą listę aktywnych agentów i terminali (Herdr/tmux) ze statusami."""
    agents: list[dict[str, Any]] = []
    from src.question_buffer import get_question_buffer
    buf = get_question_buffer()
    summary = buf.get_grouped_summary()
    pending_human = summary.get("pending_human", {})

    if is_herdr_available():
        terminals = herdr_list_terminals()
        has_supervisor = False
        for t in terminals:
            t_name = str(t.get("name") or t.get("id") or "worker")
            if t_name == "supervisor":
                has_supervisor = True
            is_blocked = t_name in pending_human or t.get("state") == "blocked"
            agents.append({
                "id": str(t.get("id") or t_name),
                "name": t_name,
                "title": f"Nadzorca (Herder)" if t_name == "supervisor" else f"Worker {t_name}",
                "role": "supervisor" if t_name == "supervisor" else "worker",
                "status": "blocked" if is_blocked else (t.get("state") or "working"),
                "active": bool(t.get("active", False)),
                "has_pending_question": t_name in pending_human,
                "pending_questions_count": len(pending_human.get(t_name, [])),
                "pane_count": int(t.get("pane_count", 1)),
            })
        if not has_supervisor:
            agents.insert(0, {
                "id": "supervisor",
                "name": "supervisor",
                "title": "Nadzorca (Herder)",
                "role": "supervisor",
                "status": "working",
                "active": True,
                "has_pending_question": False,
                "pending_questions_count": 0,
                "pane_count": 1,
            })
        else:
            agents.sort(key=lambda a: 0 if a.get("role") == "supervisor" else 1)
        return agents

    # Fallback tmux
    panes = tmux_list_panes(session_name)
    if not panes:
        return [{
            "id": "supervisor",
            "name": "supervisor",
            "title": "Nadzorca (Herder)",
            "role": "supervisor",
            "status": "working",
            "active": True,
            "has_pending_question": False,
            "pending_questions_count": 0,
        }]

    for idx, p in enumerate(panes):
        title = p.get("title") or ("supervisor" if idx == 0 else f"worker-{idx}")
        is_sup = idx == 0 or "supervisor" in title.lower() or "herder" in title.lower()
        t_name = "supervisor" if is_sup else title
        is_blocked = t_name in pending_human
        agents.append({
            "id": p.get("pane_id") or f"%{idx}",
            "name": t_name,
            "title": "Nadzorca (Herder)" if is_sup else f"Worker {t_name}",
            "role": "supervisor" if is_sup else "worker",
            "status": "blocked" if is_blocked else "working",
            "active": bool(p.get("active", False)),
            "has_pending_question": is_blocked,
            "pending_questions_count": len(pending_human.get(t_name, [])),
        })
    return agents


def tmux_select_next_pane(session_name: str = "herder-grid") -> bool:
    """Przełącza fokus na kolejny kafelek lub kartę (Herdr / tmux)."""
    herdr_ok = False
    if is_herdr_available():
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
    if is_herdr_available():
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


def get_default_shell() -> str:
    """Zwraca domyślną powłokę lub komendę Agenta Zarządcy (Herdr / tmux)."""
    env_cmd = os.environ.get("AGENTPULSE_TERMINAL_CMD")
    if env_cmd:
        return env_cmd
    if is_herdr_available() and is_pty_available():
        return build_herdr_start_command("supervisor")
    if is_tmux_available() and is_pty_available():
        return build_tmux_start_command()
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

    def __init__(self, cols: int = 100, rows: int = 30, terminal_name: str = "supervisor") -> None:
        self.cols, self.rows = cols, rows
        self.terminal_name = terminal_name.strip() if terminal_name and terminal_name.strip() else "supervisor"
        self.master_fd: int | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.running = False
        self.workspace = get_workspace_root()

    def _resolve_shell_command(self) -> str:
        """Określa polecenie powłoki dla danej sesji (Herdr attach, tmux lub domyślny shell)."""
        env_cmd = os.environ.get("AGENTPULSE_TERMINAL_CMD")
        if env_cmd and self.terminal_name == "supervisor":
            return env_cmd
        if is_herdr_available() and is_pty_available():
            return build_herdr_start_command(self.terminal_name)
        if is_tmux_available() and is_pty_available():
            return build_tmux_start_command()
        if self.terminal_name != "supervisor":
            return build_herdr_start_command(self.terminal_name)
        return get_default_shell()

    def start(self) -> None:
        """Inicjalizuje deskryptory PTY lub proces potomny."""
        if is_herdr_available():
            try:
                if self.terminal_name == "supervisor":
                    ensure_herdr_supervisor(self.workspace)
                else:
                    if not herdr_has_terminal(self.terminal_name):
                        herdr_open_worker(ticket=self.terminal_name, work_dir=self.workspace)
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
        if is_tmux_available() and tmux_has_session("herder-grid"):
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
            "workspace_root": str(get_workspace_root()),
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
                                    _ensure_herdr_config_file()
                                    repair_worktree_gitdir_paths(session.workspace)
                                    session.start()
                                    start_pty_reader(reader_gen[0])
                                    session.resize(session.cols, session.rows)
                                    continue
                                if msg.get("type") == "layout":
                                    tmux_select_layout(str(msg.get("layout", "tiled")))
                                    continue
                                if msg.get("type") == "grid_sync":
                                    sync_herder_grid()
                                    continue
                                if msg.get("type") == "pane_action":
                                    act = str(msg.get("action", ""))
                                    if act == "split_h":
                                        tmux_split_window("h")
                                    elif act == "split_v":
                                        tmux_split_window("v")
                                    elif act == "kill":
                                        tmux_kill_current_pane()
                                    elif act == "next":
                                        tmux_select_next_pane()
                                    elif act == "copy_mode":
                                        tmux_enter_copy_mode()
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
            try: subprocess.run([sub], cwd=str(get_workspace_root()))
            except Exception as e: sys.stdout.write(f"\r\nBłąd: {e}\r\n")
        elif cmd in ("5", "g", "grid", "layout"):
            tmux_select_layout("tiled")
            sys.stdout.write("\r\n\x1b[32mOdświeżono i wyrównano siatkę kafelków tmux (tiled).\x1b[0m\r\n")
            sys.stdout.flush()
            time.sleep(0.5)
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


def handle_websocket(sock: socket.socket, sec_key: str, cols: int = 100, rows: int = 30, terminal_name: str = "supervisor") -> None:
    """Punkt wejścia serwera HTTP do obsługi mostka WebSocket PTY."""
    bridge_manager.handle_connection(sock, sec_key, cols=cols, rows=rows, terminal_name=terminal_name)


if __name__ == "__main__":
    if "--herder" in sys.argv:
        run_herder_tui()
