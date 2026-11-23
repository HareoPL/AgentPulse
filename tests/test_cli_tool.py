"""Testy AGP-032: jedno źródło wyboru narzędzia CLI (agy / claude) i flagi zgodne z jego składnią.

Wyrocznia: specyfikacja `claude --help` (Claude Code CLI) — `--permission-mode`
(acceptEdits | auto | bypassPermissions | manual | dontAsk | plan), `--effort`
(low | medium | high | xhigh | max), `--model`, `--dangerously-skip-permissions`, `-p/--print`;
brak flag `--mode` i `--sandbox`. Żaden test nie uruchamia prawdziwego procesu CLI ani terminala.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from src import cli_tool, planner_consultant
from src.cli_tool import build_tool_flags, claude_permission_mode, load_ai_config, prompt_args, resolve_cli_tool
from src.launcher import AgentCommandBuilder
from src.terminal_bridge import _resolve_supervisor_agent_cmd


def _which_both(cmd: str) -> str | None:
    """Atrapa `shutil.which`: oba CLI w PATH, brak wt.exe (polecenia bez prawdziwego terminala)."""
    return f"/usr/bin/{cmd}" if cmd in ("agy", "claude") else None


def _builder(tool: str) -> AgentCommandBuilder:
    return (
        AgentCommandBuilder(tool)
        .with_model("sonnet")
        .with_mode("accept-edits")
        .with_effort("high")
        .with_sandbox(True)
        .with_skip_permissions(True)
    )


# (a) claude: --permission-mode zamiast --mode, bez --sandbox
def test_a_claude_flags_use_permission_mode_without_mode_or_sandbox(caplog: pytest.LogCaptureFixture) -> None:
    flags = _builder("claude").build_flags()

    assert flags[flags.index("--permission-mode") + 1] == "acceptEdits"
    assert "--mode" not in flags
    assert "--sandbox" not in flags
    assert flags[flags.index("--model") + 1] == "sonnet"
    assert flags[flags.index("--effort") + 1] == "high"
    assert "--dangerously-skip-permissions" in flags
    assert "claude nie obsługuje --sandbox" in caplog.text


@pytest.mark.parametrize(("gui_mode", "expected"), [("accept-edits", "acceptEdits"), ("plan", "plan"), ("auto", "auto"), ("bypassPermissions", "bypassPermissions")])
def test_a_claude_permission_mode_mapping(gui_mode: str, expected: str) -> None:
    assert claude_permission_mode(gui_mode) == expected


def test_a_claude_unknown_mode_and_effort_are_dropped_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    flags = build_tool_flags("claude", mode="turbo", effort="med")

    assert flags == []
    assert "turbo" in caplog.text and "med" in caplog.text


# (b) agy: flagi identyczne jak przed AGP-032 (regresja)
def test_b_agy_flags_unchanged_regression() -> None:
    assert _builder("agy").build_flags() == [
        "--model", "sonnet", "--mode", "accept-edits", "--effort", "high", "--sandbox", "--dangerously-skip-permissions",
    ]


def test_b_prompt_args_per_tool() -> None:
    assert prompt_args("agy", True, "P") == ["-i", "P"]
    assert prompt_args("agy", False, "P") == ["-p", "P"]
    assert prompt_args("claude", True, "P") == ["P"]
    assert prompt_args("claude", False, "P") == ["-p", "P"]
    assert prompt_args("claude", True, "") == []


def test_b_claude_non_interactive_worker_command_uses_print_flag() -> None:
    cmd = AgentCommandBuilder("claude").with_mode("plan").with_interactive(False).with_prompt("Zrób zadanie").build_worker_cli_command()
    assert cmd == "claude --permission-mode plan -p 'Zrób zadanie'"


# (c) priorytety resolve_cli_tool: argument > konfiguracja > PATH
def test_c_resolve_cli_tool_priorities(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", _which_both)
    monkeypatch.delenv(cli_tool.SUPERVISOR_ENV, raising=False)

    assert resolve_cli_tool("claude", {"default_ai_tool": "agy"}) == "claude"
    assert resolve_cli_tool("", {"default_ai_tool": "claude"}) == "claude"
    assert resolve_cli_tool("", {}) == "agy"

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/claude" if cmd == "claude" else None)
    assert resolve_cli_tool("", None) == "claude"

    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    assert resolve_cli_tool("", None) == "agy"


def test_c_selected_tool_missing_from_path_is_kept_with_warning(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/agy" if cmd == "agy" else None)
    assert resolve_cli_tool("", {"default_ai_tool": "claude"}) == "claude"
    assert "nie jest dostępne w PATH" in caplog.text


def test_c_supervisor_env_only_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", _which_both)
    monkeypatch.setenv(cli_tool.SUPERVISOR_ENV, "claude")
    cfg = {"default_ai_tool": "agy"}

    assert resolve_cli_tool("", cfg) == "agy"
    assert resolve_cli_tool("", cfg, use_supervisor_env=True) == "claude"
    assert resolve_cli_tool("agy", cfg, use_supervisor_env=True) == "agy"


def test_c_load_ai_config_reads_apcfg(tmp_path: Path) -> None:
    (tmp_path / ".apcfg").mkdir()
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(json.dumps({"default_ai_tool": "claude"}), encoding="utf-8")
    assert load_ai_config(tmp_path) == {"default_ai_tool": "claude"}
    assert load_ai_config(tmp_path / "brak") == {}


# (d) AGP-123: Agent Zarządca (Z1) zawsze startuje jako `claude --agent supervisor` w `.apcfg/supervisor`
def test_d_supervisor_uses_default_ai_tool_from_apcfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", _which_both)
    monkeypatch.delenv(cli_tool.SUPERVISOR_ENV, raising=False)
    (tmp_path / ".apcfg").mkdir()
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(
        json.dumps({"default_ai_tool": "agy", "default_model": "opus", "agent_mode": "auto", "effort": "high", "skip_permissions": True}),
        encoding="utf-8",
    )

    cmd = _resolve_supervisor_agent_cmd(tmp_path)

    sup_dir = (tmp_path / ".apcfg" / "supervisor").resolve().as_posix()
    assert cmd.startswith(f"cd '{sup_dir}' && ")
    assert "Czat Orkiestracji (claude)" in cmd
    agent_part = cmd.rsplit("&& ", 1)[1]
    assert agent_part.startswith("claude --agent supervisor 'POZIOM: Z1\n")
    assert agent_part.endswith("'")
    for forbidden in (";", "--permission-mode", "--dangerously-skip-permissions", "--model", "--effort", "--allowedTools", "agy"):
        assert forbidden not in cmd


def test_d_supervisor_env_overrides_config_and_missing_tool_falls_back_to_herder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / ".apcfg").mkdir()
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(json.dumps({"default_ai_tool": "agy"}), encoding="utf-8")
    monkeypatch.setattr(shutil, "which", _which_both)
    monkeypatch.setenv(cli_tool.SUPERVISOR_ENV, "agy")
    cmd = _resolve_supervisor_agent_cmd(tmp_path)
    assert cmd.rsplit("&& ", 1)[1].startswith("claude --agent supervisor 'POZIOM: Z1\n")
    assert "agy" not in cmd
    assert "AGENTPULSE_SUPERVISOR_AGENT" in caplog.text

    monkeypatch.delenv(cli_tool.SUPERVISOR_ENV)
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/agy" if cmd == "agy" else None)
    assert "--herder" in _resolve_supervisor_agent_cmd(tmp_path)


# (e) Konsultant Planisty wywołuje narzędzie z ustawień (`claude -p`), mimo agy w PATH
def test_e_consultant_uses_default_ai_tool_from_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", _which_both)
    monkeypatch.setattr(planner_consultant, "load_ai_config", lambda: {"default_ai_tool": "claude", "default_model": "sonnet"})
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_: Any) -> MagicMock:
        calls.append(cmd)
        return MagicMock(returncode=0, stdout="Wg 02_Areas/Python_Web/Python_Architecture_Standards.md", stderr="")

    monkeypatch.setattr(planner_consultant.subprocess, "run", fake_run)

    resolved, answer = planner_consultant.consult_planner_headless("AGP-032", "Pytanie?", second_brain_dir=tmp_path)

    assert resolved is True and "02_Areas" in answer
    assert len(calls) == 1
    assert calls[0][:2] == ["claude", "-p"]
    assert calls[0][-2:] == ["--model", "sonnet"]
