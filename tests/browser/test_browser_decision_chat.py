"""Testy przeglądarkowe AGP-196: czat centrum decyzji wysyła cytat pytania workera z flagą `quoted_question`.

`GET /api/herdr/questions`, `POST /api/terminal/pane/action` i `POST /api/herdr/questions/answer` podaje atrapa
Playwright (`page.route`); odmowa 409 `target_not_agent` ma kształt przykładu z `contracts/pulse-api.json` 1.39.0.
Oczekiwany tekst `keys` składa wzór z płotu AGP-196 („Stan obecny” pkt 1): `<pytanie>\\nOdpowiedź / Decyzja: <odpowiedź>`.
Testy AGP-199 (płot AGP-199, Wyrocznia (a) A, C, D; kontrakt 1.40.0): cytat w dowolnej linii albo zaznaczone pytanie
⇒ flaga, nieudana wysyłka (zerwane połączenie, 502) przywraca pole, linia `❯` w podglądzie dopiero po sukcesie.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from tests.browser.conftest import ServerCallCounter

SHELL_TAB = "git·AgentPulse"
RESOLVED_TICKET = "AGP-903"
PENDING_TICKET = "AGP-901"
QUESTION = "echo AGP196-niewykonane"
REPLY = "test AGP-196, nic nie wykonuj"
REFUSAL_MESSAGE = "Karta git·AgentPulse nie ma uruchomionego agenta CLI — nic nie wysłano."
EXPECTED_409_LOG = "the server responded with a status of 409 (Conflict)"


def _question(ticket: str, state: str) -> dict[str, Any]:
    return {"id": f"q-{ticket}-0", "ticket": ticket, "worker_name": ticket, "question": QUESTION, "raw_output": "",
            "state": state, "planner_answer": "tak" if state == "RESOLVED_BY_PLANNER" else None,
            "human_answer": None, "created_at": 1796025600.0, "updated_at": 1796025600.0}


QUESTIONS_PAYLOAD: dict[str, Any] = {
    "status": "ok", "pending_human": {PENDING_TICKET: [_question(PENDING_TICKET, "PENDING_HUMAN")]},
    "pending_supervisor": {}, "resolved_by_planner": [_question(RESOLVED_TICKET, "RESOLVED_BY_PLANNER")],
    "total_pending_human_count": 1, "total_pending_supervisor_count": 0, "total_resolved_count": 1,
    "herdr_available": True,
}


def _fulfill_json(route: Any, payload: dict[str, Any], status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


class _ChatPage:
    """Strona `/terminal.html` z otwartym centrum decyzji, celem czatu i zapisem żądań oraz okien `alert`."""

    def __init__(self, context: Any, base_url: str, target: str) -> None:
        self.page = context.new_page()
        self.errors: list[str] = []
        self.key_bodies: list[dict[str, Any]] = []
        self.answers: list[dict[str, Any]] = []
        self.alerts: list[str] = []
        self.page.on("console", self._on_console)
        self.page.on("pageerror", lambda err: self.errors.append(str(err)))
        self.page.on("dialog", self._on_dialog)
        self.page.route(re.compile(r".*/api/herdr/questions$"), lambda route: _fulfill_json(route, QUESTIONS_PAYLOAD))
        self.page.route(re.compile(r".*/api/herdr/questions/answer$"), self._answer_route)
        self.page.route(re.compile(r".*/api/terminal/pane/action$"), self._pane_action_route)
        self.page.goto(f"{base_url}/terminal.html")
        self.page.wait_for_load_state("networkidle")
        self.page.evaluate("() => openDecisionModal()")
        self.page.evaluate("(t) => window.switchModalChatTarget(t)", target)
        self.page.wait_for_load_state("networkidle")

    def _on_console(self, msg: Any) -> None:
        if msg.type == "error" and EXPECTED_409_LOG not in msg.text:
            self.errors.append(msg.text)

    def _on_dialog(self, dialog: Any) -> None:
        self.alerts.append(dialog.message)
        dialog.accept()

    def _answer_route(self, route: Any) -> None:
        self.answers.append(json.loads(route.request.post_data or "{}"))
        _fulfill_json(route, {"status": "ok", "sent_to_terminal": True, "message": "ok"})

    def _pane_action_route(self, route: Any) -> None:
        body = json.loads(route.request.post_data or "{}")
        if body.get("action") != "send_keys":
            _fulfill_json(route, {"status": "ok", "output": ""})
            return
        self.key_bodies.append(body)
        if body.get("quoted_question") is True:
            _fulfill_json(route, {"status": "error", "reason": "target_not_agent", "message": REFUSAL_MESSAGE}, 409)
            return
        _fulfill_json(route, {"status": "ok", "action": "send_keys", "applied": True, "target": body.get("target")})

    def chat_value(self) -> str:
        return self.page.locator("#supervisor-chat-input").input_value()

    def type_reply_and_send(self, reply: str) -> None:
        chat = self.page.locator("#supervisor-chat-input")
        chat.evaluate("(el, reply) => { el.value = el.value + reply; }", reply)
        chat.press("Enter")


def test_f_quoted_question_to_shell_refused_restores_text_selection_and_alerts(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    chat.page.evaluate("() => loadHerdrQuestions()")
    chat.page.locator(".question-card-resolved[data-index='0']").evaluate("el => el.click()")
    selected_before = chat.page.evaluate("() => activeSelectedQuestion")
    banner_label = chat.page.locator("#chat-selected-question-label").text_content()
    chat.type_reply_and_send(REPLY)
    full_text = f"> [{RESOLVED_TICKET}] Pytanie: {QUESTION}\n{REPLY}"

    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value(full_text)
    assert chat.key_bodies == [{"action": "send_keys", "keys": f"{QUESTION}\nOdpowiedź / Decyzja: {REPLY}",
                                "target": SHELL_TAB, "quoted_question": True}]
    assert chat.page.evaluate("() => activeSelectedQuestion") == selected_before
    expect_api(chat.page.locator("#chat-selected-question-banner")).to_have_class(re.compile(r"\bactive\b"))
    assert chat.page.locator("#chat-selected-question-label").text_content() == banner_label
    assert chat.alerts == [REFUSAL_MESSAGE]
    assert chat.answers == []
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


def test_g_text_without_quote_sent_without_flag(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    with chat.page.expect_request(re.compile(r".*/api/terminal/pane/action$")):
        chat.type_reply_and_send("git status -sb")

    assert chat.key_bodies == [{"action": "send_keys", "keys": "git status -sb", "target": SHELL_TAB}]
    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value("")
    assert chat.alerts == []
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


def test_h_pending_question_with_id_answered_without_pane_action(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    chat.page.evaluate("() => loadHerdrQuestions()")
    chat.page.locator(f"#container-pending-human .question-card[data-qid='q-{PENDING_TICKET}-0']").evaluate(
        "el => el.click()")
    with chat.page.expect_request(re.compile(r".*/api/herdr/questions/answer$")):
        chat.type_reply_and_send(REPLY)

    assert chat.answers == [{"ticket": PENDING_TICKET, "question_id": f"q-{PENDING_TICKET}-0", "answer": REPLY}]
    assert chat.key_bodies == []
    assert chat.chat_value() == ""
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


# --- AGP-199 ---
QUOTE_199 = "> [AGP-901] Pytanie: echo AGP199-niewykonane"
HEADER_199 = "[AGP-901] Pytanie: echo AGP199-niewykonane"
REPLY_199 = "test AGP-199"
SEND_FAILED_MESSAGE = "Nie udało się wysłać — błąd połączenia z serwerem. Tekst wrócił do pola."
EXPECTED_FAILED_LOGS = ("net::ERR_FAILED", "the server responded with a status of 502")


class _FailingSendPage(_ChatPage):
    """`send_keys` kończy się zerwanym połączeniem (`abort`) albo 502 z treścią nie-JSON; podgląd bez `output`."""

    def __init__(self, context: Any, base_url: str, target: str, failure: str) -> None:
        self.failure = failure
        super().__init__(context, base_url, target)

    def _on_console(self, msg: Any) -> None:
        if msg.type == "error" and not any(log in msg.text for log in EXPECTED_FAILED_LOGS):
            self.errors.append(msg.text)

    def _pane_action_route(self, route: Any) -> None:
        body = json.loads(route.request.post_data or "{}")
        if body.get("action") != "send_keys":
            _fulfill_json(route, {"status": "error"})
            return
        self.key_bodies.append(body)
        if self.failure == "abort":
            route.abort()
            return
        route.fulfill(status=502, content_type="text/plain", body="Bad Gateway")


class _PreviewWithoutOutputPage(_ChatPage):
    """Odczyt podglądu bez pola `output` (`{"status": "error"}`), więc GUI nie nadpisuje `#supervisor-live-output`."""

    def _pane_action_route(self, route: Any) -> None:
        body = json.loads(route.request.post_data or "{}")
        if body.get("action") != "send_keys":
            _fulfill_json(route, {"status": "error"})
            return
        super()._pane_action_route(route)


def _send_raw(chat: _ChatPage, raw: str) -> str:
    chat.page.locator("#supervisor-chat-input").evaluate("(el, raw) => { el.value = raw; }", raw)
    before = chat.chat_value()
    chat.page.locator("#supervisor-chat-input").press("Enter")
    return before


@pytest.mark.parametrize(("raw", "reply"), [
    (f"\n{QUOTE_199}\n{REPLY_199}", REPLY_199),
    (f"\r\n{QUOTE_199}\n{REPLY_199}", REPLY_199),
    (f"  \n\t  {QUOTE_199}\n{REPLY_199}", REPLY_199),
    (f"\u00a0\n{QUOTE_199}\n{REPLY_199}", REPLY_199),
    (f"ok\n{QUOTE_199}\n{REPLY_199}", f"ok\n{REPLY_199}"),
], ids=["pusta-linia", "crlf", "spacje-tab", "nbsp", "tekst-przed-cytatem"])
def test_agp199_a_quote_in_any_line_sent_with_flag_and_refused(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any, raw: str, reply: str,
) -> None:
    base_url, server_counter = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    before = _send_raw(chat, raw)

    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value(before)
    assert chat.key_bodies == [{"action": "send_keys", "keys": f"{HEADER_199}\n{reply}", "target": SHELL_TAB,
                                "quoted_question": True}]
    assert chat.alerts == [REFUSAL_MESSAGE]
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


def test_agp199_a_history_card_without_quote_line_sent_with_flag_and_refused(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    chat.page.evaluate("() => loadHerdrQuestions()")
    chat.page.locator(".question-card-resolved[data-index='0']").evaluate("el => el.click()")
    selected_before = chat.page.evaluate("() => activeSelectedQuestion")
    _send_raw(chat, REPLY_199)

    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value(REPLY_199)
    assert chat.key_bodies == [{"action": "send_keys", "keys": REPLY_199, "target": SHELL_TAB, "quoted_question": True}]
    assert chat.page.evaluate("() => activeSelectedQuestion") == selected_before
    assert chat.alerts == [REFUSAL_MESSAGE]
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


def test_agp199_a_multiline_text_without_quote_and_selection_sent_without_flag(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    with chat.page.expect_request(re.compile(r".*/api/terminal/pane/action$")):
        _send_raw(chat, f"ok\n{REPLY_199}")

    assert chat.key_bodies == [{"action": "send_keys", "keys": f"ok\n{REPLY_199}", "target": SHELL_TAB}]
    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value("")
    assert chat.alerts == []
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


# `textarea.value` zamienia CRLF na LF, więc podział `\r?\n` sprawdza bezpośrednie wywołanie na tekście z CRLF.
def test_agp199_a_crlf_text_parsed_as_quote_in_second_line(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, _ = browser_server
    chat = _ChatPage(browser_context, base_url, SHELL_TAB)
    parsed = chat.page.evaluate("(raw) => extractQuestionAndManualReply(raw)", f"\r\n{QUOTE_199}\r\n{REPLY_199}")

    assert parsed == {"hasQuotedQuestion": True, "header": HEADER_199, "manualReply": REPLY_199}
    assert chat.errors == []


@pytest.mark.parametrize("failure", ["abort", "502"])
def test_agp199_c_failed_send_to_supervisor_restores_text_selection_and_alerts(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any, failure: str,
) -> None:
    base_url, server_counter = browser_server
    chat = _FailingSendPage(browser_context, base_url, SHELL_TAB, failure)
    chat.page.evaluate("() => loadHerdrQuestions()")
    card = chat.page.locator(f".question-card[data-qid='q-{PENDING_TICKET}-0']")
    card.locator("[data-action='chat']").evaluate("el => el.click()")
    selected_before = chat.page.evaluate("() => activeSelectedQuestion")
    banner_label = chat.page.locator("#chat-selected-question-label").text_content()
    chat.page.locator("#supervisor-chat-input").evaluate("(el, reply) => { el.value = el.value + reply; }", REPLY_199)
    full_text = chat.chat_value()
    chat.page.locator("#btn-send-to-supervisor-only").click()

    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value(full_text)
    assert full_text == f"> [{PENDING_TICKET}] Pytanie: {QUESTION}\n{REPLY_199}"
    assert chat.key_bodies == [{"action": "send_keys", "keys": f"{QUESTION}\nOdpowiedź / Decyzja: {REPLY_199}",
                                "target": "supervisor", "quoted_question": True}]
    assert chat.page.evaluate("() => activeSelectedQuestion") == selected_before
    expect_api(chat.page.locator("#chat-selected-question-banner")).to_have_class(re.compile(r"\bactive\b"))
    assert chat.page.locator("#chat-selected-question-label").text_content() == banner_label
    expect_api(card).to_have_class(re.compile(r"\bselected\b"))
    assert chat.alerts == [SEND_FAILED_MESSAGE]
    assert "❯ " not in (chat.page.locator("#supervisor-live-output").text_content() or "")
    assert chat.answers == []
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


def test_agp199_d_refused_send_leaves_no_prompt_line_in_preview(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    chat = _PreviewWithoutOutputPage(browser_context, base_url, SHELL_TAB)
    before = _send_raw(chat, f"{QUOTE_199}\n{REPLY_199}")

    expect_api(chat.page.locator("#supervisor-chat-input")).to_have_value(before)
    assert chat.alerts == [REFUSAL_MESSAGE]
    assert "❯ " not in (chat.page.locator("#supervisor-live-output").text_content() or "")
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []


def test_agp199_d_successful_send_adds_prompt_line_to_preview(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    chat = _PreviewWithoutOutputPage(browser_context, base_url, "supervisor")
    _send_raw(chat, REPLY_199)

    expect_api(chat.page.locator("#supervisor-live-output")).to_contain_text(f"❯ {REPLY_199}")
    assert chat.key_bodies == [{"action": "send_keys", "keys": REPLY_199, "target": "supervisor"}]
    assert chat.alerts == []
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert chat.errors == []
