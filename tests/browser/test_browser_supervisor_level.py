"""Testy przeglądarkowe AGP-048 (Wyrocznia d): poziom Zarządcy w Ustawieniach i grupa „Czeka na Zarządcę”.

Ustawienia (`web/index.html`): `GET /api/config` i `POST /api/config` podaje atrapa Playwright (`page.route`),
która zapisuje ciało żądania zapisu. Centrum decyzji (`web/terminal.html`): `GET /api/herdr/questions` z jednym
pytaniem w `pending_supervisor` albo bez tego pola (stary serwer); `POST /api/herdr/questions/answer` zapisuje
atrapa. Zakończenie `res.json()` w stronie liczy `__apJsonDone` z `add_init_script` — bez `sleep`.
"""
from __future__ import annotations

import json
import re
from typing import Any

from src.cli_tool import tool_capabilities
from tests.browser.conftest import ServerCallCounter

INIT_SCRIPT = """
window.__apJsonDone = 0;
const __apJson = Response.prototype.json;
Response.prototype.json = function () {
  return __apJson.call(this).finally(() => { window.__apJsonDone += 1; });
};
"""
RESTART_MESSAGE = "Poziom Zarządcy Z1: sesja Zarządcy uruchomiona ponownie."
SUP_QUESTION = {
    "id": "q-AGP-900-abc123", "ticket": "AGP-900", "worker_name": "AGP-900",
    "question": "Czy zmiana ma dotyczyć także trybu manual?", "raw_output": "", "state": "PENDING_SUPERVISOR",
    "planner_answer": None, "human_answer": None, "created_at": 1796025600.0, "updated_at": 1796025600.0,
    "choices": [], "yes_no": True,
}


def _fulfill_json(route: Any, payload: dict[str, Any]) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _config(level: str) -> dict[str, Any]:
    return {"default_ai_tool": "claude", "default_model": "opus", "agent_mode": "accept-edits", "effort": "high",
            "interactive": True, "sandbox": False, "skip_permissions": False, "scan_interval_seconds": 60,
            "supervisor_level": level}


def _errors(page: Any) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    return errors


def test_d_settings_switch_shows_level_saves_it_and_shows_restart_message(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    page.add_init_script(INIT_SCRIPT)
    errors = _errors(page)
    posted: list[dict[str, Any]] = []

    def config_route(route: Any) -> None:
        if route.request.method == "POST":
            body = json.loads(route.request.post_data or "{}")
            posted.append(body)
            _fulfill_json(route, {
                "status": "ok", "config": {**_config("Z2"), **body}, "message": "Konfiguracja została pomyślnie zapisana.",
                "ai_switch": {"status": "ok", "state": "idle", "message": None, "active": {"tool": "claude", "model": "opus"}},
                "supervisor_restart": {"ok": True, "message": RESTART_MESSAGE},
                "git_identity": {"git_user_name": None, "git_user_email": None}, "git_identity_applied": False,
                "git_identity_warning": None,
            })
            return
        _fulfill_json(route, {"status": "ok", "config": _config("Z2"), "git_identity": {"git_user_name": None, "git_user_email": None}})

    page.route(re.compile(r".*/api/config$"), config_route)
    page.route(re.compile(r".*/api/models/available.*"), lambda route: _fulfill_json(route, {
        "status": "ok", "cli_tool": "claude", "models": ["opus"], "source": "static",
        "capabilities": tool_capabilities("claude"),
    }))
    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")

    page.evaluate("() => openSettingsModal('general')")
    select = page.locator("#global-supervisor-level-select")
    expect_api(select).to_have_value("Z2")
    expect_api(page.locator("#global-supervisor-level-hint")).to_contain_text("restartuje sesję Zarządcy")

    select.select_option("Z1")
    page.locator("#btn-save-settings").click()

    expect_api(page.locator("#settings-feedback")).to_contain_text(RESTART_MESSAGE)
    assert len(posted) == 1 and posted[0]["supervisor_level"] == "Z1"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def _questions(with_supervisor: bool) -> dict[str, Any]:
    payload: dict[str, Any] = {"status": "ok", "resolved_by_planner": [], "pending_human": {}, "total_pending_human_count": 0,
                               "total_resolved_count": 0, "herdr_available": True}
    if with_supervisor:
        payload.update(pending_supervisor={"AGP-900": [SUP_QUESTION]}, total_pending_supervisor_count=1)
    return payload


def _open_terminal(page: Any, base_url: str, with_supervisor: bool, answers: list[dict[str, Any]]) -> None:
    def answer_route(route: Any) -> None:
        answers.append(json.loads(route.request.post_data or "{}"))
        _fulfill_json(route, {"status": "ok", "sent_to_terminal": True, "message": "ok"})

    page.route(re.compile(r".*/api/herdr/questions$"), lambda route: _fulfill_json(route, _questions(with_supervisor)))
    page.route(re.compile(r".*/api/herdr/questions/answer$"), answer_route)
    page.goto(f"{base_url}/terminal.html")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => loadHerdrQuestions()")


def test_d_pending_supervisor_question_has_own_group_and_owner_answer(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    page.add_init_script(INIT_SCRIPT)
    errors = _errors(page)
    answers: list[dict[str, Any]] = []
    _open_terminal(page, base_url, True, answers)

    group = page.locator("#group-pending-supervisor")
    expect_api(group).to_contain_text("Czeka na Zarządcę (zapas Planisty po 5 min)")
    card = page.locator("#container-pending-supervisor .question-card[data-qid='q-AGP-900-abc123']")
    expect_api(card).to_contain_text("Czy zmiana ma dotyczyć także trybu manual?")
    expect_api(page.locator("#badge-pending-supervisor-count")).to_have_text("1")
    assert page.locator("#container-pending-human .question-card").count() == 0

    with page.expect_request(re.compile(r".*/api/herdr/questions/answer$")) as request_info:
        card.locator("button", has_text="Tak (y)").evaluate("el => el.click()")

    assert request_info.value.method == "POST"
    assert json.loads(request_info.value.post_data or "{}") == {
        "ticket": "AGP-900", "question_id": "q-AGP-900-abc123", "answer": "y",
    }
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_d_old_server_without_pending_supervisor_has_no_group_and_no_errors(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    page.add_init_script(INIT_SCRIPT)
    errors = _errors(page)
    _open_terminal(page, base_url, False, [])
    page.wait_for_function("() => window.__apJsonDone >= 1")
    assert page.locator("#container-pending-human").count() == 1

    assert page.locator("#group-pending-supervisor").count() == 0
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []
