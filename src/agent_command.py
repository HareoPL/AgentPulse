"""Wzorzec Builder poleceń CLI agentów (agy / claude) i terminala (AGP-032, AGP-040)."""
from __future__ import annotations

import os
import shlex
import shutil
import sys
from pathlib import Path
from typing import Any

from src.cli_tool import build_tool_flags, prompt_args


class AgentCommandBuilder:
    """Wzorzec Builder do ustandaryzowanego składania poleceń CLI agentów i terminala."""

    def __init__(self, tool: str = "agy") -> None:
        self.tool = (tool or "agy").strip().lower()
        self.model: str | None = None; self.effort: str | None = None; self.mode: str | None = None
        self.sandbox: bool = False; self.skip_permissions: bool = False; self.interactive: bool = True
        self.prompt: str = ""; self.work_dir: Path | None = None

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

    def build_flags(self) -> list[str]:
        """Flagi zgodne ze składnią narzędzia (AGP-032): agy `--mode/--sandbox`, claude `--permission-mode`."""
        return build_tool_flags(self.tool, self.model, self.effort, self.mode, self.sandbox, self.skip_permissions)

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
