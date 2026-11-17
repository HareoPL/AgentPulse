"""Wzorzec Builder poleceń CLI agentów (agy / claude) i terminala (AGP-032, AGP-040, AGP-071, AGP-116)."""
from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

from src.agy_trust import is_safe_cli_path
from src.cli_tool import build_tool_flags, prompt_args

logger = logging.getLogger("agentpulse.agent_command")

SETTINGS_FLAG = "--settings"
AGENT_FLAG = "--agent"
AGENT_ROLE_RE = re.compile(r"[A-Za-z0-9._-]+")


def in_task_dir(command: str, work_dir: Path | str) -> str:
    """Polecenie agenta wpisywane do interaktywnej powłoki panelu z `cd <drzewo> &&` (AGP-116); puste ⇒ pusty wynik.

    Powłoka panelu Herdr może startować poza drzewem zadania (karta główna nowej przestrzeni ma katalog przestrzeni,
    a `/etc/git-bash.bashrc` przy `/workspace` robi `cd /workspace/AgentPulse`), więc katalog agenta ustala polecenie.
    """
    if not command.strip():
        return ""
    return f"cd {shlex.quote(Path(work_dir).resolve().as_posix())} && {command}"


class AgentCommandBuilder:
    """Wzorzec Builder do ustandaryzowanego składania poleceń CLI agentów i terminala."""

    def __init__(self, tool: str = "agy") -> None:
        self.tool = (tool or "agy").strip().lower()
        self.model: str | None = None; self.effort: str | None = None; self.mode: str | None = None
        self.sandbox: bool = False; self.skip_permissions: bool = False; self.interactive: bool = True
        self.prompt: str = ""; self.work_dir: Path | None = None; self.settings_file: str | None = None
        self.agent_profile: str | None = None

    def with_model(self, model: str | None) -> AgentCommandBuilder:
        if model: self.model = model.strip()
        return self

    def with_effort(self, effort: str | None) -> AgentCommandBuilder:
        if effort: self.effort = effort.strip()
        return self

    def with_mode(self, mode: str | None) -> AgentCommandBuilder:
        if mode: self.mode = mode.strip()
        return self

    def with_sandbox(self, sandbox: bool) -> AgentCommandBuilder:
        self.sandbox = bool(sandbox); return self

    def with_skip_permissions(self, skip: bool) -> AgentCommandBuilder:
        self.skip_permissions = bool(skip); return self

    def with_interactive(self, interactive: bool) -> AgentCommandBuilder:
        self.interactive = bool(interactive); return self

    def with_prompt(self, prompt: str) -> AgentCommandBuilder:
        self.prompt = prompt.replace('"', "'"); return self

    def with_work_dir(self, work_dir: Path | str | None) -> AgentCommandBuilder:
        self.work_dir = Path(work_dir).resolve() if work_dir else None; return self

    def with_settings_file(self, settings_file: Path | str | None) -> AgentCommandBuilder:
        """Plik ustawień sesji `agy` (`--settings <plik>`, AGP-071); ignorowany dla innych narzędzi."""
        if not settings_file:
            self.settings_file = None
            return self
        path = Path(settings_file).as_posix()
        if not is_safe_cli_path(path):  # AGP-020: linia powłoki bez cytowania i bez JSON-a
            logger.warning("Pominięto %s %s: ścieżka ze spacją lub cudzysłowem.", SETTINGS_FLAG, path)
            self.settings_file = None
            return self
        self.settings_file = path
        return self

    def with_agent_profile(self, role: str | None) -> AgentCommandBuilder:
        """Profil agenta sesji (`claude --agent <rola>`, AGP-092); rola spoza `[A-Za-z0-9._-]` jest pomijana."""
        clean = (role or "").strip()
        if clean and not AGENT_ROLE_RE.fullmatch(clean):
            logger.warning("Pominięto profil agenta %r: niedozwolone znaki w nazwie roli.", clean)
            clean = ""
        self.agent_profile = clean or None
        return self

    def build_flags(self) -> list[str]:
        """Flagi zgodne ze składnią narzędzia (AGP-032): agy `--mode/--sandbox [--settings]`, claude `--permission-mode`."""
        flags = build_tool_flags(self.tool, self.model, self.effort, self.mode, self.sandbox, self.skip_permissions)
        if self.tool == "agy" and self.settings_file:
            flags += [SETTINGS_FLAG, self.settings_file]
        if self.tool == "claude" and self.agent_profile:
            flags += [AGENT_FLAG, self.agent_profile]
        return flags

    def _shell_line(self, quote: Any) -> str:
        """Linia polecenia CLI dla powłoki; cytowany jest wyłącznie prompt (ostatni argument)."""
        p_args = prompt_args(self.tool, self.interactive, self.prompt)
        if p_args:
            p_args = p_args[:-1] + [quote(p_args[-1])]
        return " ".join([self.tool] + self.build_flags() + p_args)

    def build_terminal_command(self) -> list[str]:
        target_dir = self.work_dir or Path.cwd()
        wt_path = shutil.which("wt.exe") or shutil.which("wt")

        if wt_path:
            return [wt_path, "-d", str(target_dir), self.tool] + self.build_flags() + prompt_args(self.tool, self.interactive, self.prompt)

        if sys.platform != "win32":
            return self.build_posix_shell_command(target_dir)

        ps_path = shutil.which("powershell.exe") or "powershell"
        line = self._shell_line(lambda text: "'" + text.replace("'", "''") + "'")
        return [ps_path, "-NoExit", "-Command", f"cd '{target_dir}'; {line}"]

    def build_posix_shell_command(self, target_dir: Path) -> list[str]:
        """Polecenie terminala na Linux/POSIX (kontener Docker Appliance): `$SHELL -c` zamiast powershell.exe."""
        shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
        return [shell, "-c", f"cd {shlex.quote(target_dir.as_posix())} && {self.build_worker_cli_command()}"]

    def build_worker_cli_command(self) -> str:
        """Buduje polecenie CLI agenta (agy / claude) dla kafelka tmux / Herdr; bez promptu — samo CLI z flagami."""
        return self._shell_line(lambda text: "'" + text.replace("'", "'\\''") + "'")
