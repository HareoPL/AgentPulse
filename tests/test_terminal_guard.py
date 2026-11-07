"""Testy strażnika terminala z `tests/conftest.py` (AGP-033).

Wyrocznia: pomiar — pełny `pytest tests/ -q` nie otwiera okien terminala ani procesów agy/claude/herdr.
Te testy sprawdzają mechanizm; żaden z nich nie otwiera prawdziwego okna.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

import src.herdr_ops as herdr_ops_mod
import src.launcher as launcher_mod
import src.terminal_bridge as bridge_mod
from tests.conftest import ALLOW_ENV, GUARDED_MODULES, FakeTerminalProcess, install_terminal_guard, is_blocked_command


def _init_repo_with_fence(repo: Path, ticket: str = "AGP-901") -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True)

    git("init", "-b", "main")
    git("config", "user.name", "Test User")
    git("config", "user.email", "test@example.com")
    tasks = repo / "docs" / "tasks"
    tasks.mkdir(parents=True)
    (tasks / f"{ticket}.md").write_text(f"# {ticket} — Test strażnika\n\n> **Rola:** qa-hil-engineer\n\n## Cel\nTest\n", encoding="utf-8")
    git("add", ".")
    git("commit", "-m", f"docs(tasks): {ticket}\n\nRefs: {ticket}")


# (a) launch_agent_cli(dry_run=False) bez mocka -> wt.exe/agy przechwycone
def test_a_launch_agent_cli_real_run_is_intercepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _no_real_terminal_spawn: list[list[str]]) -> None:
    _init_repo_with_fence(tmp_path)
    monkeypatch.setattr(shutil, "which", lambda cmd: "C:/Windows/wt.exe" if cmd in ("wt.exe", "wt") else ("C:/bin/agy.exe" if cmd == "agy" else None))
    monkeypatch.setenv("AGENTPULSE_NO_HERDR", "1")

    result = launcher_mod.launch_agent_cli(tmp_path, "AGP-901", ai_tool="agy", dry_run=False, use_worktree=False, use_tmux=False)

    assert result["status"] == "ok"
    assert len(_no_real_terminal_spawn) == 1
    argv = _no_real_terminal_spawn[0]
    assert argv[0].endswith("wt.exe")
    assert "agy" in argv


# (b) git przechodzi do prawdziwego Popen
def test_b_git_reaches_real_popen(_no_real_terminal_spawn: list[list[str]]) -> None:
    proc = launcher_mod.subprocess.Popen(["git", "--version"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    out, _ = proc.communicate(timeout=30)

    assert not isinstance(proc, FakeTerminalProcess)
    assert proc.returncode == 0 and b"git version" in out
    assert _no_real_terminal_spawn == []


# (c) własny mock Popen testu ma pierwszeństwo
def test_c_test_own_popen_mock_receives_call(monkeypatch: pytest.MonkeyPatch, _no_real_terminal_spawn: list[list[str]]) -> None:
    received: list[Any] = []
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, *a, **k: received.append(cmd) or MagicMock(pid=42))

    proc = launcher_mod.subprocess.Popen(["wt.exe", "-d", ".", "agy"])
    bridge_mod.subprocess.Popen(["claude"])

    assert proc.pid == 42
    assert received == [["wt.exe", "-d", ".", "agy"], ["claude"]]
    assert _no_real_terminal_spawn == []


# (d) AGENTPULSE_ALLOW_REAL_TERMINAL=1 wyłącza strażnika (sprawdzane na atrapie)
def test_d_allow_env_disables_guard() -> None:
    received: list[Any] = []
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(launcher_mod, "subprocess", subprocess)  # zdjęcie strażnika z autouse na czas testu
        mp.setattr(bridge_mod, "subprocess", subprocess)
        mp.setenv(ALLOW_ENV, "1")

        spawned = install_terminal_guard(mp)

        assert launcher_mod.subprocess is subprocess
        assert bridge_mod.subprocess is subprocess
        mp.setattr(subprocess, "Popen", lambda cmd, *a, **k: received.append(cmd) or MagicMock())
        launcher_mod.subprocess.Popen(["wt.exe", "agy"])

    assert received == [["wt.exe", "agy"]]
    assert spawned == []


# (e) `herdr server` z terminal_bridge przechwycony
def test_e_herdr_server_from_terminal_bridge_is_intercepted(tmp_path: Path, _no_real_terminal_spawn: list[list[str]]) -> None:
    client = MagicMock()
    client.is_socket_available.return_value = False
    with patch.object(herdr_ops_mod, "is_herdr_available", return_value=True), \
         patch.object(herdr_ops_mod, "get_herdr_bin", return_value="herdr"), \
         patch.object(herdr_ops_mod, "_ensure_herdr_config_file"), \
         patch.object(herdr_ops_mod, "herdr_has_terminal", return_value=True), \
         patch.object(bridge_mod.time, "sleep"), \
         patch("src.herdr_client.HerdrClient", return_value=client):
        assert bridge_mod.ensure_herdr_supervisor(tmp_path) is True

    assert ["herdr", "server"] in _no_real_terminal_spawn


@pytest.mark.parametrize(
    ("cmd", "blocked"),
    [
        (["C:\\Program Files\\WindowsApps\\wt.exe", "-d", "x", "agy"], True),
        (["agy.exe", "-i", "prompt"], True),
        (["/usr/local/bin/claude", "-p", "x"], True),
        (["hc", "run", "--bg"], True),
        (["powershell.exe", "-NoExit", "-Command", "cd 'x'; claude --model opus 'P'"], True),
        (["/bin/bash", "-c", "cd '/w' && agy -i 'P'"], True),
        (["/bin/bash", "-l"], False),
        (["powershell.exe", "-Command", "Get-ChildItem"], False),
        (["git", "status"], False),
        ([sys.executable, "-m", "src.terminal_bridge", "--herder"], False),
    ],
)
def test_blocked_command_classification(cmd: list[str], blocked: bool) -> None:
    assert is_blocked_command(cmd) is blocked


# (AGP-040, Wyrocznia d) każdy moduł `src/` z `subprocess.Popen` jest pod strażnikiem
def test_every_module_with_popen_is_guarded() -> None:
    src_dir = Path(__file__).resolve().parents[1] / "src"
    with_popen = {f"src.{p.stem}" for p in src_dir.glob("*.py") if "subprocess.Popen" in p.read_text(encoding="utf-8")}

    assert with_popen, "brak modułów z subprocess.Popen — test nie sprawdza niczego"
    assert sorted(with_popen - set(GUARDED_MODULES)) == []
