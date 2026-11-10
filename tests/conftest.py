"""Wspólne fixture testów AgentPulse.

Strażnik terminala (AGP-033): żaden test nie może otworzyć prawdziwego okna Windows Terminal ani
procesu `agy` / `claude` / `herdr`. Podmieniany jest wyłącznie `subprocess` widziany przez
moduły `GUARDED_MODULES` (dynamiczny shim modułu) — git, `subprocess.run` i sesje PTY zwykłej
powłoki działają naprawdę. Wyłącznik: `AGENTPULSE_ALLOW_REAL_TERMINAL=1`.
Po dekompozycji AGP-040 lista obejmuje fasady i każdy moduł `src/`, który importuje `subprocess`
po wydzieleniu z `terminal_bridge` / `launcher` (test statyczny w `tests/test_terminal_guard.py`).
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

ALLOW_ENV = "AGENTPULSE_ALLOW_REAL_TERMINAL"
GUARDED_MODULES: tuple[str, ...] = (
    "src.launcher",
    "src.terminal_bridge",
    "src.herdr_ops",
    "src.herdr_layout",
    "src.herdr_supervisor",
    "src.herdr_workers",
    "src.herder_tui",
    "src.model_catalog",
    "src.planner_launch",
    "src.pty_ws",
    "src.tmux_ops",
)
BLOCKED_PROGRAMS: frozenset[str] = frozenset({"wt", "agy", "claude", "herdr", "hc"})
SHELL_PROGRAMS: frozenset[str] = frozenset({"powershell", "pwsh", "cmd", "bash", "sh", "zsh", "dash"})
_AGENT_IN_COMMAND = re.compile(r"(?<![\w.-])(agy|claude)(?![\w-])", re.IGNORECASE)
_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".ps1")


def _argv(cmd: Any) -> list[str]:
    if isinstance(cmd, (str, bytes)):
        text = cmd.decode() if isinstance(cmd, bytes) else cmd
        try:
            return shlex.split(text, posix=False)
        except ValueError:
            return text.split()
    return [os.fspath(c) if not isinstance(c, str) else c for c in cmd]


def _program_name(arg0: str) -> str:
    name = Path(arg0.strip('"\'')).name.lower()
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def is_blocked_command(cmd: Any) -> bool:
    """True dla `wt`/`agy`/`claude`/`herdr`/`hc` oraz powłoki, której polecenie uruchamia `agy`/`claude`."""
    argv = _argv(cmd)
    if not argv:
        return False
    program = _program_name(argv[0])
    if program in BLOCKED_PROGRAMS:
        return True
    shells = SHELL_PROGRAMS | {_program_name(os.environ.get("SHELL", ""))} - {""}
    return program in shells and any(_AGENT_IN_COMMAND.search(a) for a in argv[1:])


class FakeTerminalProcess:
    """Atrapa procesu terminala: udaje działający proces, który nigdy się nie kończy."""

    pid = 0
    returncode = None
    stdin = stdout = stderr = None

    def __init__(self, cmd: list[str]) -> None:
        self.args = cmd

    def poll(self) -> None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        raise subprocess.TimeoutExpired(cmd=self.args, timeout=timeout or 0)

    def communicate(self, *args: Any, **kwargs: Any) -> tuple[None, None]:
        return None, None

    def terminate(self) -> None:
        return None

    kill = terminate


class _SubprocessShim(types.ModuleType):
    """Przekazuje dynamicznie wszystkie atrybuty `subprocess` (także mocki testów), poza Popen."""

    def __init__(self, guarded_popen: Callable[..., Any]) -> None:
        super().__init__("subprocess_terminal_guard")
        self._guarded_popen = guarded_popen

    def __getattr__(self, name: str) -> Any:
        return self._guarded_popen if name == "Popen" else getattr(subprocess, name)


def install_terminal_guard(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Instaluje strażnika w modułach `GUARDED_MODULES`; zwraca listę przechwyconych poleceń.

    Przy `AGENTPULSE_ALLOW_REAL_TERMINAL=1` nic nie podmienia (lista zostaje pusta).
    """
    spawned: list[list[str]] = []
    if os.environ.get(ALLOW_ENV) == "1":
        return spawned

    import importlib

    real_popen = subprocess.Popen

    def guarded_popen(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        current = subprocess.Popen
        if current is not real_popen:  # test sam zamockował Popen — oddajemy mu wywołanie bez zmian
            return current(cmd, *args, **kwargs)
        if is_blocked_command(cmd):
            argv = _argv(cmd)
            spawned.append(argv)
            return FakeTerminalProcess(argv)
        return real_popen(cmd, *args, **kwargs)

    shim = _SubprocessShim(guarded_popen)
    for mod_name in GUARDED_MODULES:
        monkeypatch.setattr(importlib.import_module(mod_name), "subprocess", shim)
    return spawned


@pytest.fixture(autouse=True)
def _no_real_terminal_spawn(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Autouse dla każdego testu w `tests/`: blokuje prawdziwe okna terminala i procesy agentów."""
    return install_terminal_guard(monkeypatch)


@pytest.fixture(autouse=True)
def _isolate_second_brain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """AGP-073: domyślna izolacja SECOND_BRAIN_DIR na tmp_path dla testów bez własnego katalogu."""
    if "SECOND_BRAIN_DIR" not in os.environ:
        sb_tmp = tmp_path / "second-brain-isolated"
        monkeypatch.setenv("SECOND_BRAIN_DIR", str(sb_tmp))
        return sb_tmp
    return Path(os.environ["SECOND_BRAIN_DIR"])
