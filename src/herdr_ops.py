"""Dostępność i konfiguracja Herdr: binarz, profil Terminala Gita, `config.toml`, przestrzeń robocza (AGP-040).

Wydzielone z `src/terminal_bridge.py` bez zmiany zachowania; moduł bazowy pakietu Herdr — nie importuje
żadnego innego modułu terminala.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi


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


def get_workspace_root() -> Path:
    """Zwraca ścieżkę do przestrzeni roboczej (/workspace w kontenerze lub bieżący katalog)."""
    env_ws = os.environ.get("AGENTPULSE_WORKSPACE_ROOT")
    if env_ws and Path(env_ws).is_dir():
        return Path(env_ws).resolve()
    return Path.cwd().resolve()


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
