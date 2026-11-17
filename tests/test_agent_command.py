"""Testy Buildera poleceń CLI agentów (src/agent_command.py): profil agenta recenzenta (AGP-092, D-09), `in_task_dir` (AGP-116)."""
from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from src.agent_command import AgentCommandBuilder, in_task_dir


def test_claude_with_agent_profile_adds_agent_flag() -> None:
    cmd = AgentCommandBuilder("claude").with_agent_profile("contract-fence-reviewer").build_worker_cli_command()
    assert cmd == "claude --agent contract-fence-reviewer"


def test_agent_profile_after_other_flags() -> None:
    cmd = AgentCommandBuilder("claude").with_model("opus").with_agent_profile("qa-hil-engineer").build_worker_cli_command()
    assert cmd == "claude --model opus --agent qa-hil-engineer"


def test_agy_ignores_agent_profile() -> None:
    cmd = AgentCommandBuilder("agy").with_agent_profile("qa-hil-engineer").build_worker_cli_command()
    assert "--agent" not in cmd and cmd.startswith("agy")


@pytest.mark.parametrize("role", ["x; rm -rf /", "a b", "$(whoami)", "ro`le", ""])
def test_unsafe_or_empty_role_is_dropped(role: str) -> None:
    builder = AgentCommandBuilder("claude").with_agent_profile(role)
    assert builder.agent_profile is None
    assert builder.build_worker_cli_command() == "claude"


def test_profile_can_be_cleared() -> None:
    builder = AgentCommandBuilder("claude").with_agent_profile("qa-hil-engineer").with_agent_profile(None)
    assert builder.build_worker_cli_command() == "claude"


# AGP-116: polecenie agenta wpisywane do powłoki panelu Herdr zaczyna się od `cd <drzewo zadania> &&`
def test_in_task_dir_plain_path_without_quotes_after_resolve(tmp_path: Path) -> None:
    wt = tmp_path / "worktrees" / "AgentPulse-AGP-116"
    wt.mkdir(parents=True)
    unresolved = wt / ".." / "AgentPulse-AGP-116"
    assert in_task_dir("agy --mode auto", unresolved) == f"cd {wt.resolve().as_posix()} && agy --mode auto"
    assert in_task_dir("claude", str(wt)) == f"cd {wt.resolve().as_posix()} && claude"


def test_in_task_dir_quotes_path_with_space(tmp_path: Path) -> None:
    wt = tmp_path / "drzewo zadania"
    wt.mkdir()
    result = in_task_dir("claude --agent qa-hil-engineer", wt)
    assert result == f"cd '{wt.resolve().as_posix()}' && claude --agent qa-hil-engineer"
    assert shlex.split(result)[:2] == ["cd", wt.resolve().as_posix()]


@pytest.mark.parametrize("command", ["", "   ", "\n"])
def test_in_task_dir_empty_command_gives_empty_result(command: str, tmp_path: Path) -> None:
    assert in_task_dir(command, tmp_path) == ""
