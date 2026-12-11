"""Testy przeglądarkowe AGP-226 (Wyrocznia c): „Zarządca: narzędzie i model” w GUI Ustawień.

`GET/POST /api/config` oraz `GET /api/models/available` obsługują atrapy Playwright (`page.route`),
więc test działa bez sieci i bez wywołań na realny serwer (`server_counter.count == 0`). Wyrocznia: płot
`docs/tasks/AGP-226.md` pkt 9 — lista modeli wyłącznie wybranego narzędzia, pusta opcja = bez `--model`,
zapis wysyła `supervisor_tool` i `supervisor_model`.
"""
from __future__ import annotations

import json
import re
import urllib.parse
from typing import Any

from src.cli_tool import tool_capabilities
from tests.browser.conftest import ServerCallCounter

CLAUDE_MODELS = [{"id": "sonnet", "name": "Sonnet"}, {"id": "opus", "name": "Opus"}]
AGY_MODELS = [
    {"id": "gemini-4-neon-high", "name": "Gemini 4 Neon (High)"},
    {"id": "gemini-4-carbon-high", "name": "Gemini 4 Carbon (High)"},
]
RESTART_MESSAGE = "Zarządca agy / gemini-4-neon-high: sesja Zarządcy uruchomiona ponownie."


def _fulfill_json(route: Any, payload: dict[str, Any]) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _base_config(**overrides: Any) -> dict[str, Any]:
    return {
        "default_ai_tool": "claude", "default_model": "sonnet", "agent_mode": "accept-edits", "effort": "high",
        "interactive": True, "sandbox": False, "skip_permissions": False, "scan_interval_seconds": 60,
        "supervisor_level": "Z1", "qa_reviewer_tool": "claude", "qa_reviewer_model": "",
        "supervisor_tool": "claude", "supervisor_model": "", **overrides,
    }


def _collect_errors(page: Any) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    return errors


def _install_routes(page: Any, initial_cfg: dict[str, Any], posted: list[dict[str, Any]], fetched: list[str]) -> None:
    state = dict(initial_cfg)

    def config_route(route: Any) -> None:
        if route.request.method == "POST":
            body = json.loads(route.request.post_data or "{}")
            posted.append(body)
            changed = any(state.get(k) != body.get(k) for k in ("supervisor_tool", "supervisor_model"))
            state.update(body)
            payload: dict[str, Any] = {
                "status": "ok", "config": dict(state), "message": "Konfiguracja została pomyślnie zapisana.",
                "ai_switch": {"status": "ok", "state": "idle", "message": None, "active": {"tool": "claude", "model": "sonnet"}},
                "git_identity": {"git_user_name": None, "git_user_email": None},
                "git_identity_applied": False, "git_identity_warning": None,
            }
            if changed:
                payload["supervisor_restart"] = {"ok": True, "message": RESTART_MESSAGE}
            _fulfill_json(route, payload)
            return
        _fulfill_json(route, {"status": "ok", "config": dict(state), "git_identity": {"git_user_name": None, "git_user_email": None}})

    def models_route(route: Any) -> None:
        tool = (urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query).get("tool") or ["claude"])[0]
        fetched.append(tool)
        _fulfill_json(route, {
            "status": "ok", "cli_tool": tool, "models": AGY_MODELS if tool == "agy" else CLAUDE_MODELS,
            "source": "static", "capabilities": tool_capabilities(tool),
        })

    page.route(re.compile(r".*/api/config$"), config_route)
    page.route(re.compile(r".*/api/models/available.*"), models_route)


def _open(page: Any, base_url: str, cfg: dict[str, Any], posted: list[dict[str, Any]], fetched: list[str]) -> None:
    _install_routes(page, cfg, posted, fetched)
    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => openSettingsModal('general')")


def _option_values(select: Any) -> list[str]:
    return select.locator("option").evaluate_all("els => els.map(e => e.value)")


def test_c_supervisor_tool_switch_to_agy_loads_only_agy_models_and_saves(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    errors = _collect_errors(page)
    posted: list[dict[str, Any]] = []
    fetched: list[str] = []
    _open(page, base_url, _base_config(), posted, fetched)

    sup_tool = page.locator("#global-supervisor-tool-select")
    sup_model = page.locator("#global-supervisor-model-select")
    expect_api(sup_tool).to_have_value("claude")
    expect_api(sup_model).to_be_enabled()
    expect_api(sup_model).to_have_value("")
    assert _option_values(sup_model) == ["", "sonnet", "opus"]
    expect_api(page.locator("#global-supervisor-tool-hint")).to_contain_text("restartuje sesję Zarządcy")
    expect_api(page.locator("#btn-fetch-supervisor-models")).to_be_visible()

    sup_tool.select_option("agy")
    expect_api(sup_model).to_be_enabled()
    expect_api(sup_model).to_have_value("")
    assert _option_values(sup_model) == ["", "gemini-4-neon-high", "gemini-4-carbon-high"]
    assert "agy" in fetched
    assert _option_values(page.locator("#global-qa-model-select")) == ["", "sonnet", "opus"]

    sup_model.select_option("gemini-4-neon-high")
    page.locator("#btn-save-settings").click()
    expect_api(page.locator("#settings-feedback")).to_contain_text(RESTART_MESSAGE)
    assert len(posted) == 1
    assert posted[0]["supervisor_tool"] == "agy" and posted[0]["supervisor_model"] == "gemini-4-neon-high"
    assert posted[0]["qa_reviewer_tool"] == "claude" and posted[0]["qa_reviewer_model"] == ""

    page.evaluate("() => openSettingsModal('general')")
    expect_api(sup_tool).to_have_value("agy")
    expect_api(sup_model).to_be_enabled()
    expect_api(sup_model).to_have_value("gemini-4-neon-high")
    sup_model.select_option("")
    page.locator("#btn-save-settings").click()
    expect_api(page.locator("#settings-feedback")).to_contain_text(RESTART_MESSAGE)
    assert len(posted) == 2
    assert posted[1]["supervisor_tool"] == "agy" and posted[1]["supervisor_model"] == ""
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_c_supervisor_saved_agy_model_kept_and_unverified_marked(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    errors = _collect_errors(page)
    posted: list[dict[str, Any]] = []
    fetched: list[str] = []
    _open(page, base_url, _base_config(supervisor_tool="agy", supervisor_model="custom-sup-model"), posted, fetched)

    sup_model = page.locator("#global-supervisor-model-select")
    expect_api(page.locator("#global-supervisor-tool-select")).to_have_value("agy")
    expect_api(sup_model).to_be_enabled()
    expect_api(sup_model).to_have_value("custom-sup-model")
    expect_api(sup_model.locator("option[value='custom-sup-model']")).to_contain_text("(zapisany, niezweryfikowany)")
    assert "sonnet" not in _option_values(sup_model)

    page.locator("#global-supervisor-tool-select").select_option("claude")
    expect_api(sup_model).to_be_enabled()
    expect_api(sup_model).to_have_value("")
    assert _option_values(sup_model) == ["", "sonnet", "opus"]
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []
