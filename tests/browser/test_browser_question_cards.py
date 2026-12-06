"""Testy przeglądarkowe AGP-189: karty pytań centrum decyzji bez wstrzyknięcia HTML i JS z treści pytania.

Treść pytania i nazwę workera pisze agent AI (wejście niezaufane). `GET /api/herdr/questions` i
`POST /api/herdr/questions/answer` podaje atrapa Playwright (`page.route`); `window.__xss` jest wskaźnikiem
wykonanego kodu. Złośliwe treści pochodzą z prototypu podatności Planisty (płot AGP-189, „Stan obecny” pkt 4):
domknięcie atrybutu cudzysłowem, encja `&#39;` dekodowana w wartości atrybutu, znacznik `img` z `onerror`.
Oczekiwane wklejenie do czatu liczy wzór `pasteQuestionIntoChatWithNewline` (`trim` + zwinięcie białych znaków).
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from tests.browser.conftest import ServerCallCounter

MALICIOUS = [
    'Plik "a.txt" onmouseover="window.__xss=1" x="',
    "&#39;);window.__xss=2;//",
    '<img src=x onerror="window.__xss=3">',
]
HUMAN_TICKET = "AGP-901"
SUPERVISOR_TICKET = "AGP-902"
RESOLVED_TICKET = "AGP-903"
WORKER_WITH_QUOTES = 'Worker "Alfa" O\'Brien (fikcyjny)'
CONTAINERS = "#container-pending-human, #container-pending-supervisor, #container-resolved-planner"
RESOLVED_QUESTION_ROW = ".question-card-resolved > div:nth-child(2)"


def _question(ticket: str, index: int, text: str, worker: str | None = None) -> dict[str, Any]:
    return {"id": f"q-{ticket}-{index}", "ticket": ticket, "worker_name": worker or ticket, "question": text,
            "raw_output": "", "state": "PENDING_HUMAN", "planner_answer": None, "human_answer": None,
            "created_at": 1796025600.0, "updated_at": 1796025600.0, "choices": [], "yes_no": True}


def _payload(texts: list[str], worker: str | None = None) -> dict[str, Any]:
    human = [_question(HUMAN_TICKET, i, t, worker) for i, t in enumerate(texts)]
    supervisor = [_question(SUPERVISOR_TICKET, i, t) for i, t in enumerate(texts)]
    resolved = [{**_question(RESOLVED_TICKET, i, t), "planner_answer": "tak"} for i, t in enumerate(texts)]
    return {"status": "ok", "pending_human": {HUMAN_TICKET: human}, "pending_supervisor": {SUPERVISOR_TICKET: supervisor},
            "resolved_by_planner": resolved, "total_pending_human_count": len(human),
            "total_pending_supervisor_count": len(supervisor), "total_resolved_count": len(resolved),
            "herdr_available": True}


def _pasted(ticket: str, text: str) -> str:
    return f"> [{ticket}] Pytanie: {' '.join(text.split())}\n"


def _fulfill_json(route: Any, payload: dict[str, Any]) -> None:
    route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _errors(page: Any) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    return errors


def _open_terminal(context: Any, base_url: str, payload: dict[str, Any]) -> tuple[Any, list[str], list[dict[str, Any]]]:
    page = context.new_page()
    errors = _errors(page)
    answers: list[dict[str, Any]] = []

    def answer_route(route: Any) -> None:
        answers.append(json.loads(route.request.post_data or "{}"))
        _fulfill_json(route, {"status": "ok", "sent_to_terminal": True, "message": "ok"})

    page.route(re.compile(r".*/api/herdr/questions$"), lambda route: _fulfill_json(route, payload))
    page.route(re.compile(r".*/api/herdr/questions/answer$"), answer_route)
    page.goto(f"{base_url}/terminal.html")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => loadHerdrQuestions()")
    return page, errors, answers


def _pending_card(page: Any, container: str, ticket: str, index: int) -> Any:
    return page.locator(f"#{container} .question-card[data-qid='q-{ticket}-{index}']")


def _chat_input(page: Any) -> str:
    return page.locator("#supervisor-chat-input").input_value()


def test_a_malicious_question_text_never_runs_code_and_stays_text(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    page, errors, _answers = _open_terminal(browser_context, base_url, _payload(MALICIOUS))
    assert page.locator("#container-pending-human .question-card").count() == len(MALICIOUS)
    assert page.locator("#container-pending-supervisor .question-card").count() == len(MALICIOUS)

    page.evaluate("""(sel) => document.querySelectorAll(sel).forEach(root => root.querySelectorAll('*').forEach(el => {
        el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
    }))""", CONTAINERS)
    page.evaluate("""(sel) => document.querySelectorAll(sel).forEach(root => {
        root.querySelectorAll('.question-card, .question-card button').forEach(el => el.click());
    })""", CONTAINERS)
    page.evaluate("() => loadHerdrQuestions()")

    assert page.evaluate("() => typeof window.__xss") == "undefined"
    on_attrs = page.evaluate("""(sel) => Array.from(document.querySelectorAll(sel)).flatMap(root =>
        Array.from(root.querySelectorAll('*')).flatMap(el =>
            el.getAttributeNames().filter(name => name.toLowerCase().startsWith('on'))))""", CONTAINERS)
    assert on_attrs == []
    assert page.locator("#decision-hub-modal .question-card img").count() == 0
    for container in ("container-pending-human", "container-pending-supervisor"):
        texts = page.locator(f"#{container} .question-text").all_text_contents()
        assert texts == MALICIOUS
    assert page.locator(RESOLVED_QUESTION_ROW).all_text_contents() == [f"P: {t}" for t in reversed(MALICIOUS)]
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


@pytest.mark.parametrize("index", range(len(MALICIOUS)))
def test_b_reply_in_chat_pastes_full_question_text(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any, index: int,
) -> None:
    base_url, server_counter = browser_server
    page, errors, _answers = _open_terminal(browser_context, base_url, _payload(MALICIOUS))
    text = MALICIOUS[index]
    card = _pending_card(page, "container-pending-human", HUMAN_TICKET, index)

    card.locator("button", has_text="Odpowiedz w czacie").evaluate("el => el.click()")
    assert _chat_input(page) == _pasted(HUMAN_TICKET, text)
    expect_api(card).to_have_class(re.compile(r"\bselected\b"))

    resolved_position = len(MALICIOUS) - 1 - index
    page.locator(f".question-card-resolved[data-index='{resolved_position}']").evaluate("el => el.click()")
    assert _chat_input(page) == _pasted(RESOLVED_TICKET, text)
    assert page.evaluate("() => typeof window.__xss") == "undefined"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_b_prime_multiline_question_is_selected_as_one_line(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    page, errors, _answers = _open_terminal(browser_context, base_url, _payload(["Linia 1\r\nLinia 2\nLinia 3"]))

    _pending_card(page, "container-pending-human", HUMAN_TICKET, 0).evaluate("el => el.click()")
    assert page.evaluate("() => activeSelectedQuestion.question") == "Linia 1 Linia 2 Linia 3"
    page.locator(".question-card-resolved[data-index='0']").evaluate("el => el.click()")
    assert page.evaluate("() => activeSelectedQuestion.question") == "Linia 1 Linia 2 Linia 3"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_c_quick_answers_post_unchanged_body_without_selecting_card(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    page, errors, answers = _open_terminal(browser_context, base_url, _payload(MALICIOUS))
    page.locator("#supervisor-chat-input").evaluate("el => { el.value = 'szkic odpowiedzi'; }")

    for index, (label, answer) in enumerate((("Tak (y)", "y"), ("Nie (n)", "n"))):
        card = _pending_card(page, "container-pending-human", HUMAN_TICKET, index)
        with page.expect_request(re.compile(r".*/api/herdr/questions/answer$")) as request_info:
            card.locator("button", has_text=label).evaluate("el => el.click()")
        assert json.loads(request_info.value.post_data or "{}") == {
            "ticket": HUMAN_TICKET, "question_id": f"q-{HUMAN_TICKET}-{index}", "answer": answer,
        }
        assert _chat_input(page) == "szkic odpowiedzi"
        assert page.locator("#decision-hub-modal .question-card.selected").count() == 0

    assert len(answers) == 2
    assert page.evaluate("() => typeof window.__xss") == "undefined"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_d_worker_name_with_quotes_is_attribute_value_and_header_text(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    page, errors, _answers = _open_terminal(browser_context, base_url, _payload(["Czy kontynuować?"], WORKER_WITH_QUOTES))
    card = _pending_card(page, "container-pending-human", HUMAN_TICKET, 0)

    assert card.get_attribute("data-worker") == WORKER_WITH_QUOTES
    assert card.locator(".question-ticket").text_content() == f"🎫 {HUMAN_TICKET} ({WORKER_WITH_QUOTES})"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_f_option_choice_buttons_and_conditional_yes_no_buttons(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter],
) -> None:
    base_url, server_counter = browser_server
    q_choices = {
        **_question(HUMAN_TICKET, 0, f"Który moduł?\n1. {MALICIOUS[2]}\n2. beta"),
        "choices": [{"number": "1", "label": MALICIOUS[2]}, {"number": "2", "label": "beta"}],
        "yes_no": False,
    }
    q_plain = {**_question(HUMAN_TICKET, 1, "Podaj nazwę pliku:"), "choices": [], "yes_no": False}
    payload = {
        "status": "ok", "pending_human": {HUMAN_TICKET: [q_choices, q_plain]}, "pending_supervisor": {},
        "resolved_by_planner": [], "total_pending_human_count": 2, "total_pending_supervisor_count": 0,
        "total_resolved_count": 0, "herdr_available": True,
    }
    page, errors, answers = _open_terminal(browser_context, base_url, payload)

    card_choices = _pending_card(page, "container-pending-human", HUMAN_TICKET, 0)
    choice_buttons = card_choices.locator("button[data-action='choice']")
    assert choice_buttons.all_text_contents() == [f"1. {MALICIOUS[2]}", "2. beta"]
    assert card_choices.locator("button[data-action='yes'], button[data-action='no']").count() == 0
    assert card_choices.locator("img").count() == 0

    card_plain = _pending_card(page, "container-pending-human", HUMAN_TICKET, 1)
    assert card_plain.locator("button[data-action='choice']").count() == 0
    assert card_plain.locator("button[data-action='yes'], button[data-action='no']").count() == 0

    with page.expect_request(re.compile(r".*/api/herdr/questions/answer$")) as request_info:
        choice_buttons.nth(1).evaluate("el => el.click()")
    assert json.loads(request_info.value.post_data or "{}") == {
        "ticket": HUMAN_TICKET, "question_id": f"q-{HUMAN_TICKET}-0", "answer": "2",
    }
    assert len(answers) == 1
    assert page.evaluate("() => typeof window.__xss") == "undefined"
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []
