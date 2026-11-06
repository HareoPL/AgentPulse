"""Testy AGP-037: ustawienia agenta zależne od wybranego narzędzia CLI (claude / agy).

Wyrocznia: specyfikacja `claude --help` (2.1.318) i `agy --help` (1.5.1) zmierzona 2026-11-06 w Docker Appliance:
- `claude --permission-mode` ∈ {acceptEdits, auto, bypassPermissions, manual, dontAsk, plan}, `--effort`
  ∈ {low, medium, high, xhigh, max}, brak `--sandbox`, interaktywnie prompt pozycyjny;
- `agy --mode` ∈ {accept-edits, auto, plan}, `--effort` jak wyżej, `--sandbox`, `-i / --prompt-interactive`;
  modele `agy models` niosą poziom effort w sufiksie nazwy (`gemini-3.8-flash-low`).
Żaden test nie uruchamia prawdziwego CLI ani terminala; sieć zamockowana (brak ANTHROPIC_API_KEY, brak `agy` w PATH).
"""
from __future__ import annotations

import json
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.cli_tool import build_tool_flags, model_effort_level, tool_capabilities, validate_tool_settings
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP na wolnym porcie

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = json.loads((ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))

# Zapisane wartości specyfikacji (nagłówek płotu AGP-037).
SPEC_CLAUDE_PERMISSION_MODES = {"acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"}
SPEC_AGY_MODES = {"accept-edits", "auto", "plan"}
SPEC_EFFORT = ["low", "medium", "high", "xhigh", "max"]


def _defs(name: str) -> dict[str, Any]:
    return {"$defs": SCHEMA["$defs"], "$ref": f"#/$defs/{name}"}


def _flag(flags: list[str], name: str) -> str | None:
    return flags[flags.index(name) + 1] if name in flags else None


# (a) możliwości claude i agy = specyfikacja (tryby, effort, sandbox)
def test_a_capabilities_match_cli_help_spec() -> None:
    claude = tool_capabilities("claude")
    agy = tool_capabilities("agy")

    assert claude["mode_flag"] == "--permission-mode"
    assert {m["flag"] for m in claude["modes"]} == SPEC_CLAUDE_PERMISSION_MODES
    assert claude["effort_levels"] == SPEC_EFFORT
    assert claude["sandbox"] is False and claude["effort_in_model"] is False
    assert claude["interactive_flag"] == ""

    assert agy["mode_flag"] == "--mode"
    assert {m["value"] for m in agy["modes"]} == SPEC_AGY_MODES == {m["flag"] for m in agy["modes"]}
    assert agy["effort_levels"] == SPEC_EFFORT
    assert agy["sandbox"] is True and agy["effort_in_model"] is True
    assert "--prompt-interactive" in agy["interactive_flag"]

    for caps in (claude, agy):
        assert caps["skip_permissions"] is True
        assert caps["default_mode"] in {m["value"] for m in caps["modes"]}
        assert caps["default_mode"] != "bypassPermissions", "bypassPermissions nigdy jako domyślny"


# (b) agy + model z sufiksem poziomu ⇒ brak --effort; model bez sufiksu ⇒ --effort; claude ⇒ zawsze --effort
def test_b_agy_effort_suffix_in_model_skips_effort_flag() -> None:
    assert "--effort" not in build_tool_flags("agy", model="gemini-3.8-flash-low", effort="high")
    assert "--effort" not in build_tool_flags("agy", model="claude-opus-5-5-xhigh", effort="low")
    assert _flag(build_tool_flags("agy", model="gemini-4-argon", effort="high"), "--effort") == "high"
    assert _flag(build_tool_flags("claude", model="sonnet", effort="high"), "--effort") == "high"
    assert _flag(build_tool_flags("claude", model="claude-opus-5-5-high", effort="low"), "--effort") == "low"


@pytest.mark.parametrize(
    ("tool", "model", "expected"),
    [
        ("agy", "gemini-3.8-flash-low", "low"),
        ("agy", "gemini-4-argon-medium", "medium"),
        ("agy", "claude-opus-5-5-xhigh", "xhigh"),
        ("agy", "gemini-3.8-flash-high", "high"),
        ("agy", "gemini-4-argon", None),
        ("agy", "", None),
        ("claude", "claude-opus-5-5-high", None),
    ],
)
def test_b_model_effort_level(tool: str, model: str, expected: str | None) -> None:
    assert model_effort_level(tool, model) == expected


# (c) claude + sandbox ⇒ brak --sandbox; tryby manual / dontAsk ⇒ --permission-mode manual|dontAsk
def test_c_claude_sandbox_dropped_and_native_modes(caplog: pytest.LogCaptureFixture) -> None:
    flags = build_tool_flags("claude", model="sonnet", mode="manual", sandbox=True)
    assert "--sandbox" not in flags
    assert _flag(flags, "--permission-mode") == "manual"
    assert "nie obsługuje --sandbox" in caplog.text

    assert _flag(build_tool_flags("claude", mode="dontAsk"), "--permission-mode") == "dontAsk"
    assert _flag(build_tool_flags("claude", mode="accept-edits"), "--permission-mode") == "acceptEdits"
    assert build_tool_flags("agy", sandbox=True) == ["--sandbox"]


def test_c_agy_rejects_claude_only_modes(caplog: pytest.LogCaptureFixture) -> None:
    flags = build_tool_flags("agy", mode="dontAsk")
    assert "--mode" not in flags and "--permission-mode" not in flags
    assert "dontAsk" in caplog.text
    assert validate_tool_settings("agy", "dontAsk", "high") is not None
    assert validate_tool_settings("agy", "accept-edits", "ultra") is not None
    assert validate_tool_settings("claude", "dontAsk", "max") is None
    assert validate_tool_settings("claude", "", "") is None


# (d) POST /api/config z default_ai_tool: agy i trybem dontAsk ⇒ 400, plik bez zmian
def test_d_post_config_rejects_mode_unsupported_by_tool(test_server: dict[str, Any]) -> None:  # noqa: F811
    config_file = test_server["repo_path"] / "agentpulse.json"
    original = json.dumps({"default_ai_tool": "claude", "agent_mode": "dontAsk"})
    config_file.write_text(original, encoding="utf-8")

    def post(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"{test_server['url']}/api/config", data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST",
        )
        try:
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode("utf-8"))

    status, data = post({"default_ai_tool": "agy", "agent_mode": "dontAsk"})
    assert status == 400 and data["status"] == "error" and "dontAsk" in data["message"]
    assert config_file.read_text(encoding="utf-8") == original

    status, _ = post({"default_ai_tool": "agy"})  # zapisany dontAsk nie pasuje do agy
    assert status == 400
    assert config_file.read_text(encoding="utf-8") == original

    status, _ = post({"effort": "ultra"})
    assert status == 400

    status, data = post({"default_ai_tool": "agy", "agent_mode": "plan", "effort": "low"})
    assert status == 200 and data["config"]["agent_mode"] == "plan"


# (e) GET /api/models/available?tool=… niesie capabilities zgodne ze schematem dla obu narzędzi
def test_e_models_available_carries_capabilities(test_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    real_which = shutil.which
    monkeypatch.setattr(shutil, "which", lambda cmd, *a, **k: None if cmd == "agy" else real_which(cmd, *a, **k))

    for tool in ("claude", "agy"):
        with urllib.request.urlopen(f"{test_server['url']}/api/models/available?tool={tool}") as resp:
            data = json.loads(resp.read().decode("utf-8"))
        jsonschema.validate(instance=data, schema=_defs("available_models_response"))
        assert data["cli_tool"] == tool
        assert data["capabilities"] == tool_capabilities(tool)
        assert data["capabilities"]["tool"] == tool
