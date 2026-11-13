"""Testy Buildera poleceń CLI agentów (src/agent_command.py): profil agenta recenzenta (AGP-092, D-09)."""
from __future__ import annotations

import pytest

from src.agent_command import AgentCommandBuilder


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
