"""Testy przeglądarkowe AGP-225 (Wyrocznia c): sekcja „Recenzent QA (tylko do odczytu)” w GUI Ustawień.

`GET/POST /api/config` oraz `GET /api/models/available` obsługują atrapy Playwright (`page.route`),
więc test działa bez sieci i bez wywołań na realny serwer (`server_counter.count == 0`).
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


def _fulfill_json(route: Any, payload: dict[str, Any]) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _base_config(**overrides: Any) -> dict[str, Any]:
    return {
        "default_ai_tool": "claude",
        "default_model": "sonnet",
        "agent_mode": "accept-edits",
        "effort": "high",
        "interactive": True,
        "sandbox": False,
        "skip_permissions": False,
        "scan_interval_seconds": 60,
        "supervisor_level": "Z1",
        "qa_reviewer_tool": "claude",
        "qa_reviewer_model": "",
        **overrides,
    }


def _collect_errors(page: Any) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    return errors


def _install_routes(
    page: Any, initial_cfg: dict[str, Any], posted: list[dict[str, Any]], fetched_tools: list[str],
) -> None:
    state = dict(initial_cfg)

    def config_route(route: Any) -> None:
        if route.request.method == "POST":
            body = json.loads(route.request.post_data or "{}")
            posted.append(body)
            state.update(body)
            _fulfill_json(route, {
                "status": "ok",
                "config": dict(state),
                "message": "Konfiguracja została pomyślnie zapisana.",
                "ai_switch": {"status": "ok", "state": "idle", "message": None, "active": {"tool": "claude", "model": "sonnet"}},
                "git_identity": {"git_user_name": None, "git_user_email": None},
                "git_identity_applied": False,
                "git_identity_warning": None,
            })
            return
        _fulfill_json(route, {
            "status": "ok",
            "config": dict(state),
            "git_identity": {"git_user_name": None, "git_user_email": None},
        })

    def models_route(route: Any) -> None:
        query = urllib.parse.parse_qs(urllib.parse.urlparse(route.request.url).query)
        tool = (query.get("tool") or ["claude"])[0]
        fetched_tools.append(tool)
        models = AGY_MODELS if tool == "agy" else CLAUDE_MODELS
        _fulfill_json(route, {
            "status": "ok",
            "cli_tool": tool,
            "models": models,
            "source": "static",
            "capabilities": tool_capabilities(tool),
        })

    page.route(re.compile(r".*/api/config$"), config_route)
    page.route(re.compile(r".*/api/models/available.*"), models_route)


def test_c_qa_reviewer_settings_switch_to_agy_models_and_save(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    errors = _collect_errors(page)
    posted: list[dict[str, Any]] = []
    fetched_tools: list[str] = []
    _install_routes(page, _base_config(), posted, fetched_tools)

    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => openSettingsModal('general')")

    qa_tool = page.locator("#global-qa-tool-select")
    qa_model = page.locator("#global-qa-model-select")
    expect_api(qa_tool).to_have_value("claude")
    expect_api(qa_model).to_have_value("")
    expect_api(page.locator("#global-qa-tool-hint")).to_contain_text("agy --settings")

    qa_tool.select_option("agy")
    expect_api(qa_model).to_be_enabled()
    expect_api(qa_model).to_have_value("")
    options = qa_model.locator("option").evaluate_all("els => els.map(e => e.value)")
    assert options == ["", "gemini-4-neon-high", "gemini-4-carbon-high"]
    assert "sonnet" not in options and "opus" not in options
    assert "agy" in fetched_tools

    page.locator("#btn-save-settings").click()
    expect_api(page.locator("#settings-feedback")).to_contain_text("pomyślnie zapisana")
    assert len(posted) == 1
    assert posted[0]["qa_reviewer_tool"] == "agy" and posted[0]["qa_reviewer_model"] == ""

    page.evaluate("() => openSettingsModal('general')")
    qa_model.select_option("gemini-4-neon-high")
    page.locator("#btn-save-settings").click()
    expect_api(page.locator("#settings-feedback")).to_contain_text("pomyślnie zapisana")
    assert len(posted) == 2
    assert posted[1]["qa_reviewer_tool"] == "agy" and posted[1]["qa_reviewer_model"] == "gemini-4-neon-high"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_c_qa_reviewer_settings_keeps_unverified_saved_model(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    errors = _collect_errors(page)
    posted: list[dict[str, Any]] = []
    fetched_tools: list[str] = []
    _install_routes(page, _base_config(qa_reviewer_tool="agy", qa_reviewer_model="custom-qa-model"), posted, fetched_tools)

    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => openSettingsModal('general')")

    qa_model = page.locator("#global-qa-model-select")
    expect_api(qa_model).to_be_enabled()
    expect_api(qa_model).to_have_value("custom-qa-model")
    expect_api(qa_model.locator("option[value='custom-qa-model']")).to_contain_text("(zapisany, niezweryfikowany)")
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []
