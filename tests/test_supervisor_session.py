"""Testy AGP-123 (Wyrocznia a i b — warstwa domenowa i polecenie Zarządcy):
`src/domain/supervisor_session.py` oraz `_resolve_supervisor_agent_cmd`.

Wyrocznia: pomiar Planisty 2026-11-23 (Claude Code 2.1.319, pkt 8–11 „Stanu obecnego” płotu AGP-123)
oraz zasady pkt 1, 4, 5, 6 i 7 płotu `docs/tasks/AGP-123.md`.
"""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import pytest

from src import herdr_supervisor
from src.domain.supervisor_session import (
    InvalidReadCommandError,
    READ_ENDPOINTS,
    build_supervisor_prompt,
    build_supervisor_settings,
    resolve_read_path,
)


def test_b_build_supervisor_settings_matches_exact_specification() -> None:
    ws = Path("/workspace")
    repos = [
        Path("/workspace/AgentPulse"),
        Path("/workspace/monthly_report"),
        Path("/workspace/secound-brain"),
    ]

    settings = build_supervisor_settings(ws, repos)

    assert settings == {
        "permissions": {
            "defaultMode": "dontAsk",
            "allow": [
                "Bash(/workspace/AgentPulse/scripts/ap-read:*)",
            ],
            "deny": [
                "Bash(curl:*)",
                "Bash(wget:*)",
                "Read(//workspace/.apcfg/**)",
                "Read(//**/.env*)",
                "Read(//**/*.pem)",
                "Read(//**/*.key)",
                "Read(//**/credentials.*)",
                "Read(//**/secrets.*)",
                "Read(//**/.credentials.json)",
                "Read(//**/.git/config)",
            ],
            "additionalDirectories": [
                "/workspace/AgentPulse",
                "/workspace/monthly_report",
                "/workspace/secound-brain",
            ],
        }
    }


def test_prompt_has_z1_level_reads_and_no_url_or_secret_references() -> None:
    ws = Path("/workspace")
    repos = [Path("/workspace/AgentPulse"), Path("/workspace/secound-brain")]

    prompt = build_supervisor_prompt(ws, repos)
    lines = prompt.splitlines()

    assert lines[0] == "POZIOM: Z1"
    assert "/workspace/AgentPulse/scripts/ap-read <odczyt>" in prompt
    for ep in READ_ENDPOINTS:
        assert ep.usage in prompt
    assert "docs/tasks/" in prompt
    assert "ROADMAP.md" in prompt
    assert "Read" in prompt
    assert "/workspace/AgentPulse" in prompt and "/workspace/secound-brain" in prompt
    assert lines[-1] == "Przedstaw się jednym zdaniem i czekaj na pytanie Właściciela."
    for forbidden in ("http://", "https://", "127.0.0.1", "8765", "instance_token", "token", ";", "agy"):
        assert forbidden not in prompt.lower()


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["pulse"], "/api/pulse"),
        (["questions"], "/api/herdr/questions"),
        (["daemon"], "/api/daemon/status"),
        (["agents"], "/api/terminal/agents"),
        (["ai-switch"], "/api/ai-switch"),
        (["product", "ekosystem"], "/api/products/ekosystem"),
        (["signoff", "AgentPulse", "AGP-123"], "/api/tasks/AgentPulse/AGP-123/signoff-progress"),
    ],
)
def test_domain_resolve_read_path_valid_commands(argv: list[str], expected: str) -> None:
    assert resolve_read_path(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["config"],
        ["product", "../x"],
        ["signoff", "AgentPulse", "AGP-1;ls"],
        ["task", "AgentPulse", "AGP-1"],
        ["pulse", "extra"],
    ],
)
def test_domain_resolve_read_path_rejects_invalid_commands(argv: list[str]) -> None:
    with pytest.raises(InvalidReadCommandError) as exc_info:
        resolve_read_path(argv)
    assert "pulse" in str(exc_info.value) and "signoff <repo> <TICKET>" in str(exc_info.value)


def test_a_resolve_supervisor_cmd_ignores_agy_auto_skip_and_env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws = tmp_path / "workspace"
    (ws / ".apcfg").mkdir(parents=True)
    (ws / ".apcfg" / "agentpulse.json").write_text(
        json.dumps({
            "default_ai_tool": "agy",
            "default_model": "gemini-4-neon-xhigh",
            "agent_mode": "auto",
            "effort": "high",
            "skip_permissions": True,
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTPULSE_SUPERVISOR_AGENT", "agy")
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("agy", "claude") else None)

    with caplog.at_level(logging.WARNING):
        cmd = herdr_supervisor._resolve_supervisor_agent_cmd(ws)

    sup_dir = (ws / ".apcfg" / "supervisor").resolve().as_posix()
    assert cmd.startswith(f"cd '{sup_dir}' && ")
    assert "Czat Orkiestracji (claude)" in cmd
    agent_part = cmd.rsplit("&& ", 1)[1]
    assert agent_part.startswith("claude --agent supervisor 'POZIOM: Z1\n")
    assert agent_part.endswith("'")
    for forbidden in (
        ";",
        "--permission-mode",
        "--dangerously-skip-permissions",
        "--model",
        "--effort",
        "--allowedTools",
        "agy",
    ):
        assert forbidden not in cmd
    env_warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "AGENTPULSE_SUPERVISOR_AGENT" in r.getMessage()]
    assert len(env_warnings) == 1


def test_a_resolve_supervisor_cmd_falls_back_to_herder_on_prepare_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ws = tmp_path / "workspace"
    ws.mkdir()
    monkeypatch.delenv("AGENTPULSE_SUPERVISOR_AGENT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd == "claude" else None)
    monkeypatch.setattr(herdr_supervisor, "prepare_supervisor_workspace", lambda *a, **k: False)

    with caplog.at_level(logging.WARNING):
        cmd = herdr_supervisor._resolve_supervisor_agent_cmd(ws)

    assert "--herder" in cmd
    assert "claude" not in cmd
    assert any(r.levelno == logging.WARNING for r in caplog.records)
