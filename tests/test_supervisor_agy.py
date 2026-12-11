"""Testy AGP-226 (Wyrocznia a): narzędzie i model Zarządcy, warstwy 1–2 egzekwowania Z1/Z2 na `agy`.

Wyrocznia: płot `docs/tasks/AGP-226.md` („Zachowanie po zmianie” pkt 1–10) i pomiary `agy` 1.5.9 S1–S10b
(`agp226-agy-supervisor-z1-z2.md`, `agp226-agy-hooks-failure.md`): pary `command`/`unsandboxed` bez `*`,
brak `command(*)` w `deny`, hook `PreToolUse` bez owinięcia `"hooks"`, pusty wynik hooka = brak decyzji.
Testy nie uruchamiają `agy` ani `claude` i pracują wyłącznie na `tmp_path`.
"""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from src.adapters import supervisor_config, supervisor_workspace
from src.adapters.supervisor_config import read_supervisor_model, read_supervisor_tool
from src.adapters.supervisor_workspace import list_workspace_entries, prepare_supervisor_agy_workspace
from src.api import ap_gate
from src.domain import supervisor_agy as agy
from src.domain.supervisor_agy import build_supervisor_agy_hooks, build_supervisor_agy_settings, gate_decision

REPO_ROOT = Path(__file__).resolve().parent.parent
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


# --- (h) linia startowa agy i baner (domena) ---------------------------------------------------------------------

SUP = f"{WS}/.apcfg/supervisor"


def test_h_agy_command_with_model_and_settings_without_add_dir() -> None:
    cmd = agy.build_agy_supervisor_command(SUP, f"{SUP}/agy-settings.json", "gemini-4-neon-high", 'P "x" it\'s', "B")
    assert cmd == (
        f"cd '{SUP}' && clear && printf 'B' && agy --model gemini-4-neon-high "
        f"--settings {SUP}/agy-settings.json -i 'P '\\''x'\\'' it'\\''s'"
    )
    default = agy.build_agy_supervisor_command(SUP, f"{SUP}/agy-settings.json", "", "P", "B")
    assert default is not None and "--model" not in default
    assert default.endswith(f"&& agy --settings {SUP}/agy-settings.json -i 'P'")
    assert not {"--add-dir", "--agent", "--mode", "--sandbox", "--effort", "-p"} & set(cmd.split())


@pytest.mark.parametrize(("model", "head"), [
    ("gemini-4-neon-high", ["agy", "--model", "gemini-4-neon-high", "--settings", f"{SUP}/agy-settings.json"]),
    ("", ["agy", "--settings", f"{SUP}/agy-settings.json"]),
])
def test_h_agy_command_prompt_after_single_i_flag_last(model: str, head: list[str]) -> None:
    prompt = 'POZIOM: Z2\nZarządca "agy" it\'s -i'
    cmd = agy.build_agy_supervisor_command(SUP, f"{SUP}/agy-settings.json", model, prompt, "B")
    assert cmd is not None
    argv = shlex.split(cmd.rsplit("&& ", 1)[1])
    assert argv[-1] == prompt.replace('"', "'")
    assert argv[:-1] == [*head, "-i"]
    assert argv[:-1].count("-i") == 1 and "-p" not in argv[:-1]
    assert argv.index("--settings") < argv.index("-i") == len(argv) - 2


@pytest.mark.parametrize(("sup_dir", "settings", "model"), [
    ("/w s/.apcfg/supervisor", "/w s/.apcfg/supervisor/agy-settings.json", ""),
    (SUP, f"{SUP}/a'b.json", ""),
    (SUP, f"{SUP}/agy-settings.json", "m; rm -rf /"),
])
def test_h_agy_command_fail_closed_on_unsafe_path_or_model(sup_dir: str, settings: str, model: str) -> None:
    assert agy.build_agy_supervisor_command(sup_dir, settings, model, "P", "B") is None


def test_h_banner_agy_label_without_tool_name_and_claude_unchanged() -> None:
    claude_banner = agy.supervisor_banner(Path(WS), "Z1")
    assert claude_banner == agy.supervisor_banner(Path(WS), "Z1", "claude")
    assert "Czat Orkiestracji (claude)" in claude_banner
    agy_banner = agy.supervisor_banner(Path(WS), "Z2", "agy")
    assert "(Antigravity)" in agy_banner and "agy" not in agy_banner and ";" not in agy_banner


# --- (k) decyzja restartu sesji Zarządcy (domena) ---------------------------------------------------------------

@pytest.mark.parametrize(("previous", "saved", "expected"), [
    ({}, {}, (False, None)),
    ({"supervisor_tool": "claude"}, {"supervisor_tool": " CLAUDE "}, (False, None)),
    ({}, {"supervisor_level": "Z2"}, (True, None)),
    ({}, {"supervisor_tool": "agy"}, (True, "agy / model domyślny")),
    ({"supervisor_tool": "agy"}, {"supervisor_tool": "agy", "supervisor_model": "m-1"}, (True, "agy / m-1")),
    ({}, {"supervisor_tool": "agy", "supervisor_level": "Z2"}, (True, "agy / model domyślny")),
])
def test_k_supervisor_restart_change(previous: dict[str, Any], saved: dict[str, Any], expected: tuple[bool, Any]) -> None:
    assert agy.supervisor_restart_change(previous, saved) == expected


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


# --- (e3) gramatyka bramki: cytowanie pól ap-answer review (AGP-180) -----------------------------------------

REVIEW = f"{AP_ANSWER} review r-AGP-900-a1b2c3"


@pytest.mark.parametrize(("command", "level", "decision"), [
    (f"{REVIEW} '`kod` $HOME' 'a; b | c' 'x' 'y'", "Z2", "allow"),
    (f"{REVIEW} 'a'\\''b' 'x' 'y' 'z'", "Z2", "allow"),
    (f"{REVIEW} 'a'\\';id;'b' 'x' 'y' 'z'", "Z2", "deny"),
    (f"{REVIEW} $'x' 'x' 'y' 'z'", "Z2", "deny"),
    (f"{REVIEW} 'x' # y", "Z2", "deny"),
    (f"{REVIEW} a* 'x' 'y' 'z'", "Z2", "deny"),
    (f'{AP_ANSWER} answer q1 "docs/a.md#B" "a; b | c"', "Z2", "allow"),
    (f'{AP_ANSWER} answer q1 "docs/a.md#B" "$x"', "Z2", "deny"),
    (f'{AP_ANSWER} answer q1 "docs/a.md#B" "`id`"', "Z2", "deny"),
    (f'{AP_ANSWER} answer q1 "docs/a.md#B" "a\\"b"', "Z2", "deny"),
    (f'{AP_ANSWER} answer q1 "docs/a.md#B" "a!b"', "Z2", "deny"),
    (f'{AP_ANSWER} answer q1 "docs/a.md#B" "x"y', "Z2", "deny"),
    (f"{AP_ANSWER} answer q1 docs/a.md#B 'x'id", "Z2", "deny"),
    (f"{AP_ANSWER} answer q1 docs/a.md#B 'x'; id", "Z2", "deny"),
    (f"{REVIEW} 'a\nb' 'x' 'y' 'z'", "Z2", "deny"),
    (f"{AP_READ} overview\n", "Z1", "deny"),
    (f"{AP_READ} tasks AgentPulse IN_VERIFICATION", "Z1", "allow"),
    (f"{AP_ANSWER} answer q1 docs/a.md#B '1'", "Z2", "allow"),
    (f"{AP_ANSWER} answer q1 docs/a.md#Odbiór '1'", "Z2", "allow"),
    (f"{AP_READ} overview #x", "Z1", "deny"),
    (f"{AP_READ} overview ", "Z1", "deny"),
    (f"{AP_READ} overview ~", "Z1", "deny"),
    (f"{AP_READ} overview {{a,b}}", "Z1", "deny"),
    (f"{AP_READ} overview a*", "Z1", "deny"),
    (f"{AP_READ} tasks\tAgentPulse", "Z1", "deny"),
    (f"{AP_READ} overview 'a'\\';id;' '\\'", "Z1", "deny"),
    (f"{AP_READ} overview `id`", "Z1", "deny"),
    (f"{REVIEW} 'a' 'b' 'c' 'd'", "Z1", "deny"),
])
def test_e3_gate_grammar_quoting(command: str, level: str, decision: str) -> None:
    assert gate_decision(_call(command), WS, level)["decision"] == decision


# --- (e) nakładka scripts/ap-gate -----------------------------------------------------------------------------

def _run_gate(script: Path, stdin: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run([str(script), "--level", "Z1", "--ws", WS], input=stdin, capture_output=True,
                          text=True, cwd=cwd, timeout=30, check=False)


@pytest.mark.parametrize(("stdin", "decision"), [
    (json.dumps(_call(f"{AP_READ} overview")), "allow"),
    (json.dumps(_call(f"{AP_READ} overview && echo X")), "deny"),
    ("{ to nie jest JSON", "deny"),
    ("[]", "deny"),
])
def test_e_ap_gate_script_prints_one_json_and_exits_zero(tmp_path: Path, stdin: str, decision: str) -> None:
    proc = _run_gate(REPO_ROOT / "scripts" / "ap-gate", stdin, tmp_path)
    assert proc.returncode == 0
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    assert len(lines) == 1 and json.loads(lines[0])["decision"] == decision


def test_e_ap_gate_main_denies_missing_ws_argument() -> None:
    assert ap_gate.decide(["--level", "Z2"], json.dumps(_call(f"{AP_READ} overview")))["decision"] == "deny"
    assert ap_gate.decide(["--level", "Z7", "--ws", WS], json.dumps(_call(f"{AP_ANSWER} x")))["decision"] == "deny"


@pytest.mark.parametrize("stub_body", ["", "import sys\nsys.exit(1)\n", "print('   ')\n"])
def test_e_ap_gate_wrapper_turns_empty_or_failed_result_into_deny(tmp_path: Path, stub_body: str) -> None:
    (tmp_path / "scripts").mkdir()
    script = tmp_path / "scripts" / "ap-gate"
    shutil.copy2(REPO_ROOT / "scripts" / "ap-gate", script)
    (tmp_path / "src" / "api").mkdir(parents=True)
    (tmp_path / "src" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "api" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "src" / "api" / "ap_gate.py").write_text(stub_body, encoding="utf-8")
    proc = _run_gate(script, json.dumps(_call(f"{AP_READ} overview")), tmp_path)
    assert proc.returncode == 0
    assert json.loads(proc.stdout) == {"decision": "deny", "reason": "bramka bez decyzji"}


# --- (f) adaptery --------------------------------------------------------------------------------------------

def _write_cfg(ws: Path, data: Any) -> None:
    text = data if isinstance(data, str) else json.dumps(data)
    (ws / ".apcfg" / "agentpulse.json").write_text(text, encoding="utf-8")


def test_f_read_supervisor_tool_and_model_fall_back_on_bad_values(tmp_path: Path) -> None:
    (tmp_path / ".apcfg").mkdir()
    assert (read_supervisor_tool(tmp_path), read_supervisor_model(tmp_path)) == ("claude", "")
    for bad in ("{ zły JSON", '["agy"]', {"supervisor_tool": "codex", "supervisor_model": "a b"},
                {"supervisor_tool": 1, "supervisor_model": 7}, {"supervisor_model": "x" * 129}):
        _write_cfg(tmp_path, bad)
        assert (read_supervisor_tool(tmp_path), read_supervisor_model(tmp_path)) == ("claude", "")
    _write_cfg(tmp_path, {"supervisor_tool": " AGY ", "supervisor_model": "gemini-4-neon-high"})
    assert (read_supervisor_tool(tmp_path), read_supervisor_model(tmp_path)) == ("agy", "gemini-4-neon-high")


def test_f_adapter_constants_match_domain() -> None:
    assert supervisor_config.SUPERVISOR_TOOL_KEY == agy.SUPERVISOR_TOOL_KEY
    assert supervisor_config.SUPERVISOR_MODEL_KEY == agy.SUPERVISOR_MODEL_KEY
    assert supervisor_config.DEFAULT_SUPERVISOR_TOOL == agy.DEFAULT_SUPERVISOR_TOOL
    assert supervisor_config.SUPPORTED_SUPERVISOR_TOOLS == agy.SUPPORTED_SUPERVISOR_TOOLS
    assert supervisor_config.SUPERVISOR_MODEL_RE.pattern == agy.SUPERVISOR_MODEL_RE.pattern
    assert supervisor_workspace.AGY_SETTINGS_FILENAME == agy.AGY_SETTINGS_FILENAME
    assert supervisor_workspace.AGY_HOOKS_REL_PATH == agy.AGY_HOOKS_REL_PATH


def test_f_prepare_agy_workspace_writes_both_files(tmp_path: Path) -> None:
    sup = tmp_path / ".apcfg" / "supervisor"
    settings, hooks = build_supervisor_agy_settings(tmp_path, [], "Z1", []), build_supervisor_agy_hooks(tmp_path, "Z1")
    assert prepare_supervisor_agy_workspace(sup, settings, hooks) == sup / "agy-settings.json"
    assert (sup / "agy-settings.json").read_text(encoding="utf-8") == json.dumps(settings, indent=2) + "\n"
    assert json.loads((sup / ".agents" / "hooks.json").read_text(encoding="utf-8")) == hooks
    assert not list(sup.rglob("*.tmp"))


def test_f_prepare_agy_workspace_returns_none_on_write_error(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    blocker = tmp_path / "plik"
    blocker.write_text("x", encoding="utf-8")
    assert prepare_supervisor_agy_workspace(blocker / "supervisor", {}, {}) is None
    assert "agy" in caplog.text


def test_f_list_workspace_entries_includes_hidden_and_handles_error(tmp_path: Path) -> None:
    for name in ("b", ".worktrees", "a.tar"):
        (tmp_path / name).mkdir() if "." not in name[1:] else (tmp_path / name).write_text("", encoding="utf-8")
    assert list_workspace_entries(tmp_path) == [".worktrees", "a.tar", "b"]
    assert list_workspace_entries(tmp_path / "brak") is None
