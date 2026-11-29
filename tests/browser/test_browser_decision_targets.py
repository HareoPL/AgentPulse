"""Testy przeglądarkowe AGP-199: cel czatu centrum decyzji, oznaczenie karty bez agenta i szablony pod polem czatu.

Wyrocznia: płot AGP-199 („Zachowanie po zmianie” pkt 4, 6, 7; Wyrocznia (a) I, J, K) i kontrakt
`contracts/pulse-api.json` 1.40.0 — pozycja listy `GET /api/terminal/agents` z polem `agent` (`claude`, `agy` albo
`null`; brak pola w ścieżce `tmux`). `GET /api/terminal/agents`, `GET /api/herdr/questions` i
`POST /api/terminal/pane/action` podaje atrapa Playwright (`page.route`); trzy treści szablonów jak przed AGP-199.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from tests.browser.conftest import ServerCallCounter

WORKER_TICKET = "AGP-901"
QUESTION = "Czy scalić gałąź AGP-901?"
SHELL_TAB = "git·AgentPulse"
QUOTED_NAME = "a'b\"c"
SHELL_TITLE = "Karta bez agenta CLI — czat wyśle tylko Twój tekst, cytat pytania może zostać odrzucony"
MISSING_TAB_NOTE = "(karta workera niedostępna — cel czatu bez zmian)"
TEMPLATES = (
    ("📋 Do odbioru", "Jakie zadania są obecnie gotowe do odbioru technicznego i jaki jest stan testów?"),
    ("📐 Decyzja", "Czy wprowadzić proponowane zmiany w architekturze i zsynchronizować płot zadania?"),
    ("🟣 Git", "Jaki jest aktualny stan gałęzi Git, worktrees oraz ostatnich commitów?"),
)


def _agent(name: str, **extra: Any) -> dict[str, Any]:
    role = "supervisor" if name == "supervisor" else "worker"
    return {"id": name, "name": name, "title": f"Worker {name}", "role": role, "status": "working",
            "active": False, "pane_count": 1, **extra}


QUESTIONS_PAYLOAD: dict[str, Any] = {
    "status": "ok",
    "pending_human": {WORKER_TICKET: [{
        "id": f"q-{WORKER_TICKET}-0", "ticket": WORKER_TICKET, "worker_name": WORKER_TICKET, "question": QUESTION,
        "raw_output": "", "state": "PENDING_HUMAN", "planner_answer": None, "human_answer": None,
        "created_at": 1796025600.0, "updated_at": 1796025600.0,
    }]},
    "pending_supervisor": {}, "resolved_by_planner": [],
    "total_pending_human_count": 1, "total_pending_supervisor_count": 0, "total_resolved_count": 0,
    "herdr_available": True,
}


def _fulfill_json(route: Any, payload: dict[str, Any]) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


class _TargetsPage:
    """Strona `/terminal.html` z otwartym centrum decyzji i atrapą listy celów czatu; zapis żądań podglądu."""

    def __init__(self, context: Any, base_url: str, agents: list[dict[str, Any]]) -> None:
        self.page = context.new_page()
        self.errors: list[str] = []
        self.pane_bodies: list[dict[str, Any]] = []
        self.page.on("console", lambda msg: self.errors.append(msg.text) if msg.type == "error" else None)
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        payload = {"status": "ok", "agents": agents, "workspaces": [], "active_workspace_id": None}
        self.page.route(re.compile(r".*/api/terminal/agents$"), lambda route: _fulfill_json(route, payload))
        self.page.route(re.compile(r".*/api/herdr/questions$"), lambda route: _fulfill_json(route, QUESTIONS_PAYLOAD))
        self.page.route(re.compile(r".*/api/terminal/pane/action$"), self._pane_action_route)
        self.page.goto(f"{base_url}/terminal.html")
        self.page.wait_for_load_state("networkidle")
        self.page.evaluate("() => openDecisionModal()")
        self.page.wait_for_load_state("networkidle")

    def _pane_action_route(self, route: Any) -> None:
        self.pane_bodies.append(json.loads(route.request.post_data or "{}"))
        _fulfill_json(route, {"status": "ok", "output": ""})

    def pill(self, name: str) -> Any:
        return self.page.locator("#modal-target-pills .btn-ctx-pill").filter(has_text=name)

    def preview_targets(self) -> list[str]:
        return [b.get("target") for b in self.pane_bodies if b.get("action") == "supervisor_output"]


def _reply_in_chat(view: _TargetsPage) -> None:
    card = view.page.locator(f"#container-pending-human .question-card[data-qid='q-{WORKER_TICKET}-0']")
    card.locator("[data-action='chat']").click()


def test_i_reply_in_chat_switches_target_and_preview_to_worker_tab(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    view = _TargetsPage(browser_context, base_url, [_agent("supervisor", agent="claude"),
                                                    _agent(WORKER_TICKET, agent="claude")])
    view.pane_bodies.clear()
    _reply_in_chat(view)

    expect_api(view.page.locator("#modal-active-target-badge")).to_have_text(f"Aktywny cel: {WORKER_TICKET}")
    expect_api(view.page.locator("#modal-target-pills .btn-ctx-pill.active")).to_have_attribute(
        "data-target", WORKER_TICKET)
    view.page.wait_for_load_state("networkidle")
    assert WORKER_TICKET in view.preview_targets()
    expect_api(view.page.locator("#supervisor-chat-input")).to_have_value(
        f"> [{WORKER_TICKET}] Pytanie: {QUESTION}\n")
    assert MISSING_TAB_NOTE not in (view.page.locator("#chat-selected-question-label").text_content() or "")
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert view.errors == []


def test_i_reply_in_chat_without_worker_tab_keeps_target_and_notes_banner(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    view = _TargetsPage(browser_context, base_url, [_agent("supervisor", agent="claude")])
    _reply_in_chat(view)

    expect_api(view.page.locator("#supervisor-chat-input")).to_have_value(
        f"> [{WORKER_TICKET}] Pytanie: {QUESTION}\n")
    expect_api(view.page.locator("#modal-active-target-badge")).to_have_text("Aktywny cel: supervisor")
    expect_api(view.page.locator("#chat-selected-question-label")).to_contain_text(MISSING_TAB_NOTE)
    assert WORKER_TICKET not in view.preview_targets()
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert view.errors == []


def test_j_shell_tab_marked_and_quoted_name_selects_exact_target(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    view = _TargetsPage(browser_context, base_url, [_agent("supervisor", agent="claude"),
                                                    _agent(SHELL_TAB, agent=None), _agent(QUOTED_NAME)])

    shell = view.pill(SHELL_TAB)
    expect_api(shell).to_have_count(1)
    assert (shell.text_content() or "").startswith("🐚 ")
    assert "bez agenta" in (shell.text_content() or "")
    assert shell.get_attribute("title") == SHELL_TITLE
    supervisor = view.page.locator("#modal-target-pills .btn-ctx-pill[data-target='supervisor']")
    assert supervisor.text_content() == "👑 supervisor" and supervisor.get_attribute("title") is None
    quoted = view.pill(QUOTED_NAME)
    assert quoted.text_content() == f"👷 {QUOTED_NAME}" and quoted.get_attribute("title") is None
    assert view.page.locator("#modal-target-pills [onclick]").count() == 0

    view.pane_bodies.clear()
    quoted.click()

    expect_api(view.page.locator("#modal-active-target-badge")).to_have_text(f"Aktywny cel: {QUOTED_NAME}")
    assert view.page.evaluate("() => currentModalChatTarget") == QUOTED_NAME
    view.page.wait_for_load_state("networkidle")
    assert view.preview_targets() == [QUOTED_NAME]
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert view.errors == []


@pytest.mark.parametrize("position", range(len(TEMPLATES)))
def test_k_templates_under_chat_field_in_one_row_paste_full_text(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any, position: int,
) -> None:
    base_url, server_counter = browser_server
    view = _TargetsPage(browser_context, base_url, [_agent("supervisor", agent="claude")])

    assert view.page.locator("#container-quick-templates").count() == 0
    left_column = view.page.locator(".decision-modal-body > .modal-panel").first
    assert left_column.locator("[data-template]").count() == 0
    assert view.page.locator(".agy-terminal-prompt-wrapper #chat-quick-templates").count() == 1
    buttons = view.page.locator("#chat-quick-templates button")
    assert [(b.text_content(), b.get_attribute("title")) for b in buttons.all()] == list(TEMPLATES)
    assert buttons.locator("xpath=self::*[@onclick]").count() == 0
    row_box = view.page.locator("#chat-quick-templates").bounding_box()
    button_box = buttons.first.bounding_box()
    assert row_box and button_box and row_box["height"] <= button_box["height"] + 8

    buttons.nth(position).click()

    expect_api(view.page.locator("#supervisor-chat-input")).to_have_value(
        f"> [supervisor] Pytanie: {TEMPLATES[position][1]}\n")
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert view.errors == []
