"""Testy AGP-226 (Wyrocznia a): narzędzie i model Zarządcy, warstwy 1–2 egzekwowania Z1/Z2 na `agy`.

Wyrocznia: płot `docs/tasks/AGP-226.md` („Zachowanie po zmianie” pkt 1–10) i pomiary `agy` 1.5.9 S1–S10b
(`agp226-agy-supervisor-z1-z2.md`, `agp226-agy-hooks-failure.md`): pary `command`/`unsandboxed` bez `*`,
brak `command(*)` w `deny`, hook `PreToolUse` bez owinięcia `"hooks"`, pusty wynik hooka = brak decyzji.
Testy nie uruchamiają `agy` ani `claude` i pracują wyłącznie na `tmp_path`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.domain import supervisor_agy as agy
from src.domain.supervisor_agy import build_supervisor_agy_hooks, build_supervisor_agy_settings, gate_decision

WS = "/workspace"
AP_READ = f"{WS}/AgentPulse/scripts/ap-read"
AP_ANSWER = f"{WS}/AgentPulse/scripts/ap-answer"
REPOS = [f"{WS}/AgentPulse", f"{WS}/secound-brain", f"{WS}/ekosystem/monthly"]
ENTRIES = [".apcfg", ".worktrees", "AgentPulse", "ekosystem", "notatki.txt", "secound-brain", "stare"]


def _call(command: Any, name: str = "run_command") -> dict[str, Any]:
    return {"toolCall": {"name": name, "args": {"CommandLine": command}}}


# --- (a) walidacja i normalizacja domeny ---------------------------------------------------------------------

@pytest.mark.parametrize(("body", "ok"), [
    ({"supervisor_tool": "agy"}, True), ({"supervisor_tool": " Claude "}, True), ({"supervisor_tool": ""}, False),
    ({"supervisor_tool": "codex"}, False), ({"supervisor_tool": None}, False), ({"supervisor_model": ""}, True),
    ({"supervisor_model": "gemini-4-neon-high"}, True), ({"supervisor_model": "x" * 129}, False),
    ({"supervisor_model": "a b"}, False), ({"supervisor_model": "m;rm"}, False), ({"supervisor_model": 5}, False),
])
def test_a_validate_supervisor_tool_config(body: dict[str, Any], ok: bool) -> None:
    err = agy.validate_supervisor_tool_config(body)
    assert (err is None) is ok
    if not ok:
        assert isinstance(err, str) and ("Zarządcy" in err or next(iter(body)) in err)


def test_a_normalize_tool_model_and_config_value() -> None:
    assert agy.normalize_supervisor_tool(None) == agy.normalize_supervisor_tool("  ") == "claude"
    assert agy.normalize_supervisor_tool(" AGY ") == "agy"
    assert agy.normalize_supervisor_model(None) == "" and agy.normalize_supervisor_model(" m-1 ") == "m-1"
    assert agy.normalize_supervisor_config_value("supervisor_tool", " AGY ") == "agy"
    assert agy.normalize_supervisor_config_value("supervisor_model", " m ") == "m"
    assert agy.normalize_supervisor_config_value("effort", " high ") == " high "


# --- (b) dokładny słownik agy-settings.json ------------------------------------------------------------------

def _expected_settings(allow: list[str]) -> dict[str, Any]:
    return {
        "trustedWorkspaces": [f"{WS}/.apcfg/supervisor"],
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": True,
        "permissions": {"allow": allow, "deny": [
            "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)", "command(curl)", "command(wget)",
            f"read_file({WS}/.apcfg)", "read_file(/proc)",
            f"read_file({WS}/.worktrees)", f"read_file({WS}/notatki.txt)", f"read_file({WS}/stare)",
            f"read_file({WS}/ekosystem/.worktrees)",
            f"read_file({WS}/AgentPulse/.env)", f"read_file({WS}/AgentPulse/.git/config)",
            f"read_file({WS}/secound-brain/.env)", f"read_file({WS}/secound-brain/.git/config)",
            f"read_file({WS}/ekosystem/monthly/.env)", f"read_file({WS}/ekosystem/monthly/.git/config)",
        ]},
    }


def test_b_agy_settings_z1_exact() -> None:
    settings = build_supervisor_agy_settings(Path(WS), [Path(r) for r in REPOS], "Z1", ENTRIES)
    assert settings == _expected_settings([f"command({AP_READ})", f"unsandboxed({AP_READ})"])
    deny = settings["permissions"]["deny"]
    assert "command(*)" not in deny
    assert not any("ekosystem)" in rule or "AgentPulse)" in rule or "secound-brain)" in rule for rule in deny)


def test_b_agy_settings_z2_adds_ap_answer_pair_only() -> None:
    settings = build_supervisor_agy_settings(WS, REPOS, "Z2", ENTRIES)
    allow = [f"command({AP_READ})", f"unsandboxed({AP_READ})", f"command({AP_ANSWER})", f"unsandboxed({AP_ANSWER})"]
    assert settings == _expected_settings(allow)
    assert build_supervisor_agy_settings(WS, REPOS, "Z9", ENTRIES)["permissions"]["allow"] == allow[:2]


# --- (c) i (g) hooks.json ----------------------------------------------------------------------------------

def test_c_agy_hooks_exact_without_hooks_wrapper() -> None:
    assert build_supervisor_agy_hooks(WS, "Z2") == {"agentpulse-supervisor-gate": {"PreToolUse": [{
        "matcher": "run_command",
        "hooks": [{"type": "command", "command": f"{WS}/AgentPulse/scripts/ap-gate --level Z2 --ws {WS}", "timeout": 10}],
    }]}}
    assert "hooks" not in build_supervisor_agy_hooks(WS, "Z1")


def test_g_agy_hooks_quote_paths_with_spaces() -> None:
    hook = build_supervisor_agy_hooks("/w s", "Z1")["agentpulse-supervisor-gate"]["PreToolUse"][0]["hooks"][0]
    assert hook["command"] == "'/w s/AgentPulse/scripts/ap-gate' --level Z1 --ws '/w s'"


# --- (d) tabela gate_decision ------------------------------------------------------------------------------

@pytest.mark.parametrize(("payload", "level", "decision"), [
    (_call(f"{AP_READ} overview"), "Z1", "allow"),
    (_call(f"{AP_READ} overview"), "Z2", "allow"),
    (_call(f'{AP_ANSWER} answer q1 "docs/a.md#B" "1"'), "Z1", "deny"),
    (_call(f'{AP_ANSWER} answer q1 "docs/a.md#B" "1"'), "Z2", "allow"),
    (_call(f"{AP_READ} questions && echo X"), "Z1", "deny"),
    (_call(f"{AP_READ} x | cat"), "Z1", "deny"),
    (_call(f"{AP_READ} $(id)"), "Z1", "deny"),
    (_call("`id`"), "Z1", "deny"),
    (_call(f"{AP_READ} > /tmp/x"), "Z1", "deny"),
    (_call(f"{AP_READ} overview; id"), "Z2", "deny"),
    (_call(f"{AP_READ} overview\nid"), "Z2", "deny"),
    (_call("./scripts/ap-read overview"), "Z1", "deny"),
    (_call("curl http://example.invalid"), "Z2", "deny"),
    (_call(f"{AP_READ} 'unterminated"), "Z1", "deny"),
    (_call(""), "Z1", "deny"),
    (_call(f"{AP_READ} overview", name="read_file"), "Z1", "deny"),
    ({"event": "PreToolUse"}, "Z1", "deny"),
    ({"toolCall": {"name": "run_command"}}, "Z1", "deny"),
    (_call(["ap-read"]), "Z1", "deny"),
])
def test_d_gate_decision_table(payload: dict[str, Any], level: str, decision: str) -> None:
    result = gate_decision(payload, WS, level)
    assert result["decision"] == decision
    assert ("reason" in result) is (decision == "deny")
