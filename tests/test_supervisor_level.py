"""Testy AGP-048 (Wyrocznia a): poziom Zarządcy `supervisor_level`, prompt i ustawienia sesji, restart przy zmianie.

Wyrocznia: płot `docs/tasks/AGP-048.md` („Zachowanie po zmianie” pkt 1) i D-26. Prompt i ustawienia Z1 porównujemy
z wynikiem `build_supervisor_prompt` / `build_supervisor_settings` sprzed zmiany (kod `d996425`), zapisanym niżej
dosłownie; restart sesji liczy atrapa portu `SupervisorPort`, a zapis konfiguracji idzie przez prawdziwy
`handle_save_config` na pliku w katalogu tymczasowym.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest

from src import herdr_supervisor
from src.adapters import supervisor_config
from src.adapters.supervisor_config import read_supervisor_level
from src.ai_switch import AiSwitchService
from src.api.server import config_routes
from src.domain import supervisor_inbox
from src.domain.supervisor_session import (
    build_supervisor_prompt,
    build_supervisor_settings,
    format_read_usage,
)

WS = "/ws"
REPOS = ["/ws/AgentPulse", "/ws/secound-brain"]

# Wynik `build_supervisor_prompt("/ws", REPOS)` sprzed AGP-048 (kod d996425).
PROMPT_Z1_BEFORE = (
    "POZIOM: Z1\n"
    "Stan AgentPulse czytasz wyłącznie poleceniem /ws/AgentPulse/scripts/ap-read <odczyt> (dozwolone odczyty: "
    "overview, tasks <repo> [STATUS], task <repo> <TICKET>, questions, sprint <id> [SPRINT], daemon, agents, "
    "ai-switch, signoff <repo> <TICKET>), a płoty (docs/tasks/), backlogi i ROADMAP.md narzędziem Read z "
    "monitorowanych katalogów (/ws/AgentPulse, /ws/secound-brain).\n"
    "Na pytania o stan, odbiory, pytania workerów i karty zacznij od /ws/AgentPulse/scripts/ap-read overview, "
    "a po szczegóły sięgaj odczytami task, tasks, questions, sprint.\n"
    "Wywołuj /ws/AgentPulse/scripts/ap-read samodzielnie, bez potoków, przekierowań i innych poleceń, bo są odrzucane.\n"
    "Przedstaw się jednym zdaniem i czekaj na pytanie Właściciela."
)

# Wynik `build_supervisor_settings("/ws", REPOS)` sprzed AGP-048 (kod d996425).
SETTINGS_BEFORE: dict[str, Any] = {
    "permissions": {
        "defaultMode": "dontAsk",
        "allow": ["Bash(/ws/AgentPulse/scripts/ap-read:*)"],
        "deny": [
            "Bash(curl:*)",
            "Bash(wget:*)",
            "Read(//ws/.apcfg/**)",
            "Read(//**/.env*)",
            "Read(//**/*.pem)",
            "Read(//**/*.key)",
            "Read(//**/credentials.*)",
            "Read(//**/secrets.*)",
            "Read(//**/.credentials.json)",
            "Read(//**/.git/config)",
        ],
        "additionalDirectories": ["/ws/AgentPulse", "/ws/secound-brain"],
    }
}


def _write_cfg(ws: Path, cfg: dict[str, Any] | str) -> Path:
    path = ws / ".apcfg" / "agentpulse.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(cfg if isinstance(cfg, str) else json.dumps(cfg), encoding="utf-8")
    return path


# --- prompt i ustawienia --------------------------------------------------------------------------------------


@pytest.mark.parametrize("level", [None, "Z1", "Z3"])
def test_a_prompt_and_settings_for_z1_equal_to_before(level: str | None) -> None:
    kwargs = {} if level is None else {"level": level}
    assert build_supervisor_prompt(WS, REPOS, **kwargs) == PROMPT_Z1_BEFORE
    assert build_supervisor_settings(WS, REPOS, **kwargs) == SETTINGS_BEFORE
    assert "inbox" not in format_read_usage()


def test_a_prompt_z2_has_level_line_inbox_read_and_same_permissions() -> None:
    prompt = build_supervisor_prompt(WS, REPOS, level="Z2")
    lines = prompt.split("\n")
    assert lines[0] == "POZIOM: Z2"
    assert f"(dozwolone odczyty: {format_read_usage()}, inbox, draft <repo> <TICKET>, escalation <repo> <TICKET>)" in prompt
    assert "/ws/AgentPulse/scripts/ap-read inbox" in prompt
    assert "/ws/AgentPulse/scripts/ap-answer answer <id> <ścieżka#Nagłówek H2>" in prompt
    assert "/ws/AgentPulse/scripts/ap-answer escalate <id> <A|B|C>" in prompt
    assert "Nie piszesz do kart workerów" in prompt
    assert "5 minut" in prompt and "Planiście" in prompt
    assert lines[-1] == "Przedstaw się jednym zdaniem i czekaj na pytanie Właściciela."
    assert ";" not in prompt and "'" not in prompt
    settings = build_supervisor_settings(WS, REPOS, level="Z2")
    expected_allow = [*SETTINGS_BEFORE["permissions"]["allow"], "Bash(/ws/AgentPulse/scripts/ap-answer:*)"]
    assert settings == {"permissions": {**SETTINGS_BEFORE["permissions"], "allow": expected_allow}}


@pytest.mark.parametrize(("cfg", "expected_line"), [
    ({"supervisor_level": "Z2"}, "POZIOM: Z2"),
    ({"supervisor_level": "Z1"}, "POZIOM: Z1"),
    ({"supervisor_level": "Z3"}, "POZIOM: Z1"),
    ({}, "POZIOM: Z1"),
])
def test_a_resolve_supervisor_cmd_uses_level_from_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cfg: dict[str, Any], expected_line: str,
) -> None:
    ws = tmp_path / "workspace"
    _write_cfg(ws, cfg)
    monkeypatch.delenv("AGENTPULSE_SUPERVISOR_AGENT", raising=False)
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd == "claude" else None)
    prepared: list[dict[str, Any]] = []

    def fake_prepare(sup_dir: Path, profile: Path, settings: dict[str, Any]) -> bool:
        prepared.append(settings)
        return True

    monkeypatch.setattr(herdr_supervisor, "prepare_supervisor_workspace", fake_prepare)

    cmd = herdr_supervisor._resolve_supervisor_agent_cmd(ws)

    agent_part = cmd.rsplit("&& ", 1)[1]
    assert agent_part.startswith(f"claude --agent supervisor '{expected_line}\n")
    ws_posix = ws.resolve().as_posix()
    assert len(prepared) == 1
    expected_allow = [f"Bash({ws_posix}/AgentPulse/scripts/ap-read:*)"]
    if expected_line == "POZIOM: Z2":
        expected_allow.append(f"Bash({ws_posix}/AgentPulse/scripts/ap-answer:*)")
    assert prepared[0]["permissions"]["allow"] == expected_allow


# --- read_supervisor_level -------------------------------------------------------------------------------------


def test_a_read_supervisor_level_defaults_to_z1_on_missing_broken_or_unknown(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True)
    assert read_supervisor_level(ws) == "Z1"
    _write_cfg(ws, "{ to nie jest JSON")
    assert read_supervisor_level(ws) == "Z1"
    _write_cfg(ws, {"supervisor_level": "Z9"})
    assert read_supervisor_level(ws) == "Z1"
    _write_cfg(ws, {"supervisor_level": 2})
    assert read_supervisor_level(ws) == "Z1"
    _write_cfg(ws, '["Z2"]')
    assert read_supervisor_level(ws) == "Z1"
    _write_cfg(ws, {"supervisor_level": "Z2"})
    assert read_supervisor_level(ws) == "Z2"
    _write_cfg(ws, {"supervisor_level": "Z1"})
    assert read_supervisor_level(ws) == "Z1"


def test_a_level_sets_of_adapter_and_domain_are_equal() -> None:
    assert supervisor_config.SUPERVISOR_LEVELS == supervisor_inbox.SUPERVISOR_LEVELS == ("Z1", "Z2")
    assert supervisor_config.SUPERVISOR_LEVEL_KEY == supervisor_inbox.SUPERVISOR_LEVEL_KEY == "supervisor_level"
    assert supervisor_config.DEFAULT_SUPERVISOR_LEVEL == supervisor_inbox.LEVEL_Z1


# --- POST /api/config ------------------------------------------------------------------------------------------


class FakePort:
    """Atrapa `SupervisorPort`: gotowe gniazdo, bez kart workerów, licznik restartów Zarządcy."""

    def __init__(self) -> None:
        self.restarts = 0

    def ensure_ready(self) -> bool:
        return True

    def list_workers(self) -> list[str]:
        return []

    def restart_supervisor(self) -> tuple[bool, str]:
        self.restarts += 1
        return True, ""


class FakeHandler:
    """Atrapa handlera HTTP dla `handle_save_config`: ciało JSON, przechwycona odpowiedź, wspólna usługa AI."""

    def __init__(self, root: Path, body: dict[str, Any], port: FakePort) -> None:
        self.repo_root = root
        self._body = body
        self._service = AiSwitchService(root, port=port)
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> dict[str, Any]:
        return self._body

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))

    def _ai_switch_service(self) -> AiSwitchService:
        return self._service


AGY = {"default_ai_tool": "agy", "default_model": "gemini-3.8-flash-high", "agent_mode": "accept-edits", "effort": "high"}


@pytest.fixture
def ws(tmp_path: Path) -> Path:
    root = tmp_path / "ws"
    _write_cfg(root, AGY)
    return root


def _save(ws: Path, body: dict[str, Any], port: FakePort) -> tuple[int, dict[str, Any]]:
    handler = FakeHandler(ws, body, port)
    config_routes.handle_save_config(handler)
    assert len(handler.sent) == 1
    return handler.sent[0]


def test_a_post_config_rejects_unknown_level_without_write(ws: Path) -> None:
    cfg_path = ws / ".apcfg" / "agentpulse.json"
    before = cfg_path.read_text(encoding="utf-8")
    port = FakePort()

    code, payload = _save(ws, {"supervisor_level": "Z3"}, port)

    assert code == 400
    assert payload["status"] == "error" and "Z3" in payload["message"] and "reason" not in payload
    assert cfg_path.read_text(encoding="utf-8") == before
    assert port.restarts == 0


def test_a_post_config_level_change_restarts_session_once(ws: Path) -> None:
    port = FakePort()

    code, payload = _save(ws, {"supervisor_level": "Z2"}, port)

    assert code == 200
    assert port.restarts == 1
    assert payload["supervisor_restart"]["ok"] is True
    assert "Z2" in payload["supervisor_restart"]["message"]
    assert payload["config"]["supervisor_level"] == "Z2"
    assert read_supervisor_level(ws) == "Z2"


def test_a_post_config_without_level_change_has_no_restart_and_no_field(ws: Path) -> None:
    _write_cfg(ws, {**AGY, "supervisor_level": "Z2"})
    port = FakePort()

    code, payload = _save(ws, {"supervisor_level": "Z2", "scan_interval_seconds": 30}, port)
    assert code == 200 and port.restarts == 0 and "supervisor_restart" not in payload

    code, payload = _save(ws, {"scan_interval_seconds": 45}, port)
    assert code == 200 and port.restarts == 0 and "supervisor_restart" not in payload


def test_a_post_config_missing_key_counts_as_z1(ws: Path) -> None:
    port = FakePort()
    code, payload = _save(ws, {"supervisor_level": "Z1"}, port)
    assert code == 200 and port.restarts == 0 and "supervisor_restart" not in payload


def test_a_post_config_tool_and_level_change_restart_once(ws: Path) -> None:
    port = FakePort()

    code, payload = _save(ws, {"default_ai_tool": "claude", "default_model": "opus", "supervisor_level": "Z2"}, port)

    assert code == 200
    assert payload["ai_switch"]["state"] == "idle" and payload["ai_switch"]["active"]["tool"] == "claude"
    assert port.restarts == 1
    assert payload["supervisor_restart"]["ok"] is True


def test_a_post_config_restart_failure_is_reported(ws: Path) -> None:
    class FailingPort(FakePort):
        def restart_supervisor(self) -> tuple[bool, str]:
            self.restarts += 1
            return False, "brak gniazda"

    port = FailingPort()
    code, payload = _save(ws, {"supervisor_level": "Z2"}, port)

    assert code == 200 and port.restarts == 1
    assert payload["supervisor_restart"] == {
        "ok": False,
        "message": "Poziom Zarządcy Z2 zapisany, ale restart sesji Zarządcy nie powiódł się: brak gniazda",
    }


def test_a_supervisor_level_is_writable_but_not_in_default_config() -> None:
    assert "supervisor_level" in config_routes.CONFIG_WRITABLE_KEYS
    assert "supervisor_level" not in config_routes.DEFAULT_CONFIG
