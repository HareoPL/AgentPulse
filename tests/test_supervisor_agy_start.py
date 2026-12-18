"""Testy AGP-226 (Wyrocznia a): start Zarządcy na `claude` / `agy`, wznowienie karty, prompt, skrzynka i `/api/config`.

Wyrocznia: płot `docs/tasks/AGP-226.md` („Zachowanie po zmianie” pkt 5–8, przypadki (g)–(k) punktu 10) i pomiary
`agy` 1.5.9 S8–S10b (wznowienie `agy --conversation` gubi `--settings`; bez `--add-dir`). Herdr działa na atrapie
gniazda z `tests/test_herdr_tab_lifecycle.py`; testy nie uruchamiają `agy` ani `claude` i pracują na `tmp_path`.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from src.domain import supervisor_agy as agy
from src.domain.supervisor_agy import build_supervisor_agy_hooks

WS = "/workspace"
REPOS = [f"{WS}/AgentPulse", f"{WS}/secound-brain", f"{WS}/ekosystem/monthly"]


# --- (g) skrzynka: karta Zarządcy na claude albo agy ----------------------------------------------------------------

@pytest.mark.parametrize(("agent_name", "expected"), [("agy", "w1:p1"), ("claude", "w1:p1"), ("codex", None), ("bash", None)])
def test_g_find_supervisor_pane_accepts_claude_and_agy(agent_name: str, expected: str | None) -> None:
    from src.api.supervisor.inbox_cycle import find_supervisor_pane
    from tests.test_supervisor_inbox_cycle import FakeHerdr as InboxHerdr

    hc = InboxHerdr()
    hc.agent_name = agent_name
    assert find_supervisor_pane(hc) == expected


# --- (h) polecenie startowe Zarządcy w herdr_supervisor -------------------------------------------------------------

def _start_ws(tmp_path: Path, cfg: dict[str, Any], name: str = "workspace") -> Path:
    ws = tmp_path / name
    (ws / ".apcfg").mkdir(parents=True)
    (ws / ".apcfg" / "agentpulse.json").write_text(json.dumps(cfg), encoding="utf-8")
    profile = ws / "AgentPulse" / ".claude" / "agents" / "supervisor.md"
    profile.parent.mkdir(parents=True)
    profile.write_text("# profil\n", encoding="utf-8")
    (ws / "AgentPulse" / ".git").mkdir()
    (ws / "stare.tar").write_text("", encoding="utf-8")
    return ws


@pytest.fixture
def start_env(monkeypatch: pytest.MonkeyPatch) -> Any:
    from src import herdr_supervisor
    from src import workspace_repos

    workspace_repos.clear_cache()
    monkeypatch.delenv("AGENTPULSE_SUPERVISOR_AGENT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd in ("claude", "agy") else None)
    return herdr_supervisor


def test_h_agy_start_command_writes_settings_and_hooks(tmp_path: Path, start_env: Any) -> None:
    ws = _start_ws(tmp_path, {"supervisor_tool": "agy", "supervisor_model": "gemini-4-neon-high", "supervisor_level": "Z2"})
    cmd = start_env._resolve_supervisor_agent_cmd(ws)
    sup = (ws / ".apcfg" / "supervisor").resolve()
    agent_part = cmd.rsplit("&& ", 1)[1]
    assert agent_part.startswith(f"agy --model gemini-4-neon-high --settings {sup.as_posix()}/agy-settings.json -i 'POZIOM: Z2\n")
    assert not {"--add-dir", "--agent", "--mode"} & set(cmd.split())
    assert f"printf {agy.shell_single_quote(agy.supervisor_banner(ws.resolve(), 'Z2', 'agy'))} && agy " in cmd
    settings = json.loads((sup / "agy-settings.json").read_text(encoding="utf-8"))
    assert f"read_file({ws.resolve().as_posix()}/stare.tar)" in settings["permissions"]["deny"]
    assert json.loads((sup / ".agents" / "hooks.json").read_text(encoding="utf-8")) == build_supervisor_agy_hooks(ws.resolve(), "Z2")


@pytest.mark.parametrize("failure", ["entries", "write", "space", "profile"])
def test_h_agy_start_falls_back_to_herder_never_agy_without_settings(
    tmp_path: Path, start_env: Any, monkeypatch: pytest.MonkeyPatch, failure: str,
) -> None:
    ws = _start_ws(tmp_path, {"supervisor_tool": "agy"}, name="work space" if failure == "space" else "workspace")
    if failure == "entries":
        monkeypatch.setattr(start_env, "list_workspace_entries", lambda ws: None)
    elif failure == "write":
        monkeypatch.setattr(start_env, "prepare_supervisor_agy_workspace", lambda *a: None)
    elif failure == "profile":
        (ws / "AgentPulse" / ".claude" / "agents" / "supervisor.md").unlink()
    cmd = start_env._resolve_supervisor_agent_cmd(ws)
    assert cmd.endswith("-m src.terminal_bridge --herder") and "agy" not in cmd


@pytest.mark.parametrize(("model", "expected"), [("", "claude --agent supervisor 'POZIOM: Z1\n"),
                                                 ("opus", "claude --model opus --agent supervisor 'POZIOM: Z1\n")])
def test_h_claude_start_command_unchanged_without_model(tmp_path: Path, start_env: Any, model: str, expected: str) -> None:
    from src.domain.supervisor_session import build_supervisor_prompt

    ws = _start_ws(tmp_path, {"supervisor_model": model})
    cmd = start_env._resolve_supervisor_agent_cmd(ws)
    assert cmd.rsplit("&& ", 1)[1].startswith(expected)
    if not model:
        sup, prompt = (ws / ".apcfg" / "supervisor").resolve(), build_supervisor_prompt(ws.resolve(), [ws.resolve() / "AgentPulse"])
        quoted = agy.shell_single_quote(prompt.replace('"', "'"))
        banner = agy.shell_single_quote(agy.supervisor_banner(ws.resolve(), "Z1"))
        assert cmd == f"cd '{sup.as_posix()}' && clear && printf {banner} && claude --agent supervisor {quoted}"


def test_h_expected_supervisor_tool_follows_config_and_path(tmp_path: Path, start_env: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _start_ws(tmp_path, {"supervisor_tool": "agy"})
    assert start_env._expected_supervisor_tool(ws) == "agy"
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/claude" if cmd == "claude" else None)
    assert start_env._expected_supervisor_tool(ws) is None
    (ws / ".apcfg" / "agentpulse.json").write_text("{}", encoding="utf-8")
    assert start_env._expected_supervisor_tool(ws) == "claude"


# --- (i) karta agy wznowiona przez Herdr bez --settings ---------------------------------------------------------------

from tests.test_herdr_tab_lifecycle import SYNC_MARK, ProcessHerdr, _closing_panes, srv, ws80  # noqa: E402,F401


def _agy_fg(ws: Path, with_settings: bool) -> list[dict[str, Any]]:
    argv = ["node", "/usr/local/bin/agy"]
    if with_settings:
        argv += ["--settings", f"{ws.resolve().as_posix()}/.apcfg/supervisor/agy-settings.json"]
    return [{"name": "node", "cmdline": argv + ["--conversation", "c1"]}]


def _supervisor_on(srv: ProcessHerdr, ws: Path, fg: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, tool: str) -> str:  # noqa: F811
    from src import herdr_supervisor

    _closing_panes(srv)
    monkeypatch.setattr(herdr_supervisor, "_expected_supervisor_tool", lambda w: tool)
    herdr_supervisor._SUPERVISOR_BOOTSTRAPPED_PANES.add(SYNC_MARK)
    sup_dir = (ws / ".apcfg" / "supervisor").resolve()
    sup_dir.mkdir(parents=True, exist_ok=True)
    pane_id = srv.pane_of("supervisor")
    next(p for p in srv.panes if p["pane_id"] == pane_id)["foreground_cwd"] = sup_dir.as_posix()
    srv.foreground[pane_id] = fg
    return pane_id


@pytest.mark.parametrize("fg_kind", ["resumed", "unreadable"])
def test_i_resumed_agy_card_without_settings_is_replaced(
    srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, fg_kind: str,  # noqa: F811
) -> None:
    from src import herdr_supervisor

    fg = _agy_fg(ws80, False) if fg_kind == "resumed" else [{"name": "agy"}]
    old_pane = _supervisor_on(srv, ws80, fg, monkeypatch, "agy")
    caplog.set_level("INFO")
    assert herdr_supervisor.ensure_herdr_supervisor(ws80) is True
    assert srv.requested("pane.close") == [{"pane_id": old_pane}] and len(srv.requested("tab.create")) == 1
    assert "Zarządca agy bez --settings — zastępuję kartę supervisor." in caplog.text


@pytest.mark.parametrize(("fg_kind", "tool"), [("with_settings", "agy"), ("claude", "claude"), ("bootstrapped", "agy")])
def test_i_agy_card_with_settings_claude_or_own_card_is_kept(
    srv: ProcessHerdr, ws80: Path, monkeypatch: pytest.MonkeyPatch, fg_kind: str, tool: str,  # noqa: F811
) -> None:
    from src import herdr_supervisor
    from tests.test_herdr_tab_lifecycle import CLAUDE_FG

    fg = {"with_settings": _agy_fg(ws80, True), "claude": CLAUDE_FG, "bootstrapped": _agy_fg(ws80, False)}[fg_kind]
    pane_id = _supervisor_on(srv, ws80, fg, monkeypatch, tool)
    if fg_kind == "bootstrapped":
        herdr_supervisor._SUPERVISOR_BOOTSTRAPPED_PANES.add(pane_id)
    assert herdr_supervisor.ensure_herdr_supervisor(ws80) is True
    assert srv.requested("tab.create") == [] and srv.requested("pane.close") == [] and srv.inputs(pane_id) == []


# --- (j) prompt Zarządcy dla agy i claude ---------------------------------------------------------------------------

def test_j_agy_prompt_reads_profile_and_has_no_read_tool_name() -> None:
    from src.domain.supervisor_session import build_supervisor_prompt

    for level in ("Z1", "Z2"):
        claude_prompt = build_supervisor_prompt(WS, REPOS, level)
        assert build_supervisor_prompt(WS, REPOS, level, "claude") == claude_prompt
        agy_prompt = build_supervisor_prompt(WS, REPOS, level, "agy")
        lines = agy_prompt.split("\n")
        assert lines[0] == f"POZIOM: {level}"
        assert lines[1] == (f"Najpierw przeczytaj plik {WS}/AgentPulse/.claude/agents/supervisor.md — to Twój profil "
                            "roli; stosuj go w całej rozmowie.")
        assert "narzędziem Read" not in agy_prompt and "narzędziem odczytu plików" in agy_prompt
        assert "\n".join([lines[0], *lines[2:]]) == claude_prompt.replace("narzędziem Read", "narzędziem odczytu plików")


# --- (k) GET/POST /api/config i kontrakt 1.52.0 ---------------------------------------------------------------------

from tests.test_supervisor_level import AGY, FakeHandler, FakePort, _write_cfg  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


def _save(ws: Path, body: dict[str, Any], port: FakePort) -> tuple[int, dict[str, Any]]:
    from src.api.server import config_routes

    handler = FakeHandler(ws, body, port)
    config_routes.handle_save_config(handler)
    assert len(handler.sent) == 1
    return handler.sent[0]


@pytest.fixture
def cfg_ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    _write_cfg(root, AGY)
    return root


def test_k_post_config_saves_normalized_tool_and_model_and_restarts_once(cfg_ws: Path) -> None:
    port = FakePort()
    code, payload = _save(cfg_ws, {"supervisor_tool": " AGY ", "supervisor_model": " gemini-4-neon-high "}, port)
    assert code == 200 and port.restarts == 1
    stored = json.loads((cfg_ws / ".apcfg" / "agentpulse.json").read_text(encoding="utf-8"))
    assert (stored["supervisor_tool"], stored["supervisor_model"]) == ("agy", "gemini-4-neon-high")
    assert payload["supervisor_restart"] == {
        "ok": True, "message": "Zarządca agy / gemini-4-neon-high: sesja Zarządcy uruchomiona ponownie.",
    }


@pytest.mark.parametrize("body", [{"supervisor_tool": ""}, {"supervisor_tool": "codex"}, {"supervisor_model": "a b"},
                                  {"supervisor_model": "x" * 129}, {"supervisor_tool": "agy", "supervisor_model": 3}])
def test_k_post_config_rejects_invalid_tool_or_model_without_write(cfg_ws: Path, body: dict[str, Any]) -> None:
    cfg_path = cfg_ws / ".apcfg" / "agentpulse.json"
    before, port = cfg_path.read_text(encoding="utf-8"), FakePort()
    code, payload = _save(cfg_ws, body, port)
    assert code == 400 and payload["status"] == "error" and payload["message"] and "reason" not in payload
    assert cfg_path.read_text(encoding="utf-8") == before and port.restarts == 0


@pytest.mark.parametrize(("stored", "body", "restarts", "message"), [
    ({"supervisor_tool": "agy", "supervisor_model": "m-1"}, {"supervisor_tool": "agy", "supervisor_model": "m-1"}, 0, None),
    ({}, {"supervisor_tool": "claude", "supervisor_model": ""}, 0, None),
    ({"supervisor_tool": "agy"}, {"supervisor_model": "m-2"}, 1, "Zarządca agy / m-2: sesja Zarządcy uruchomiona ponownie."),
    ({"supervisor_tool": "agy"}, {"supervisor_tool": "claude"}, 1,
     "Zarządca claude / model domyślny: sesja Zarządcy uruchomiona ponownie."),
    ({}, {"supervisor_tool": "agy", "supervisor_level": "Z2"}, 1,
     "Zarządca agy / model domyślny: sesja Zarządcy uruchomiona ponownie."),
    ({"supervisor_tool": "agy"}, {"supervisor_level": "Z2"}, 1, "Poziom Zarządcy Z2: sesja Zarządcy uruchomiona ponownie."),
])
def test_k_post_config_restart_rules_and_level_only_message_unchanged(
    cfg_ws: Path, stored: dict[str, Any], body: dict[str, Any], restarts: int, message: str | None,
) -> None:
    _write_cfg(cfg_ws, {**AGY, **stored})
    port = FakePort()
    code, payload = _save(cfg_ws, body, port)
    assert code == 200 and port.restarts == restarts
    assert payload.get("supervisor_restart") == (None if message is None else {"ok": True, "message": message})


def test_k_get_config_defaults_and_writable_keys() -> None:
    from src.api.server import config_routes

    assert {"supervisor_tool", "supervisor_model"} <= config_routes.CONFIG_WRITABLE_KEYS
    assert (config_routes.DEFAULT_CONFIG["supervisor_tool"], config_routes.DEFAULT_CONFIG["supervisor_model"]) == ("claude", "")


def test_k_contract_1_51_0_and_schema_parity() -> None:
    contract = json.loads((REPO_ROOT / "contracts" / "pulse-api.json").read_text(encoding="utf-8"))
    schema = json.loads((REPO_ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
    assert (contract["version"], contract["updated"]) == ("1.52.0", "2026-12-18")
    post = next(e for e in contract["additional_endpoints"] if e["path"] == "/api/config" and e["method"] == "POST")
    assert post["request"]["optional_fields"][-2:] == ["supervisor_tool", "supervisor_model"]
    assert "supervisor_tool" in post["response"]["fields"]["supervisor_restart"]
    assert "AGP-226" in post["response"]["error_responses"]["400"]["description"]
    assert post["response"]["error_responses"]["400"]["reasons"] == ["invalid_config_key"]
    props = schema["$defs"]["config_object"]["properties"]
    assert props["supervisor_tool"] == {"type": "string", "enum": ["claude", "agy"],
                                        "description": "AGP-226: narzędzie CLI Zarządcy (domyślnie claude); zmiana restartuje sesję Zarządcy"}
    assert props["supervisor_model"] == {
        "type": "string", "maxLength": 128, "pattern": "^[A-Za-z0-9._:/-]*$",
        "description": "AGP-226: opcjonalny model Zarządcy; pusty ciąg = model domyślny narzędzia; zmiana restartuje sesję Zarządcy",
    }
    assert agy.SUPERVISOR_MODEL_RE.pattern.replace("{0,128}", "*") == props["supervisor_model"]["pattern"]
