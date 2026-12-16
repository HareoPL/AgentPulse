"""Okno narzędzia pytania `claude` (`AskUserQuestion`) i `agy` w skrzynce: detektor, klasyfikacja, odpowiedź (AGP-187).

Ekrany `agy` z pomiaru DZ-46 (`agy` 1.5.9, karty próbne `TST-003`–`TST-005`), ekrany `claude` z pomiaru AGP-108 M7.
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from src.domain.question_windows import classify_blocked_screen, write_in_option
from src.herdr_agents import AgentResult, HerdrAgentChannel
from src.herdr_client import HerdrClient
from src.planner_consultant import _run_consultation, option_reply, process_pending_questions_cycle
from src.prompts import build_agent_prompt, build_planner_consultation_prompt
from src.question_buffer import STATE_CONSULTING, STATE_PENDING_HUMAN, QuestionBuffer
from src.question_detector import detect_question
from tests.test_herdr_agents import _ag, FakeSocketClient, M7_PERMISSION_SCREEN, M7_QUESTION_SCREEN

_SCREENS = Path(__file__).resolve().parent / "fixtures" / "question_screens"
AGY_QUESTION = (_SCREENS / "agy_question_tool.txt").read_text(encoding="utf-8")
AGY_TRUST = (_SCREENS / "agy_trust_folder.txt").read_text(encoding="utf-8")
AGY_TEXT_DONE = (_SCREENS / "agy_text_question_done.txt").read_text(encoding="utf-8")
CLAUDE_EXPECTED = "Which color do you prefer?\n1. Red\n2. Blue\n3. Type something.\n4. Chat about this"
AGY_EXPECTED = "Który plik mam utworzyć?\n1. (Recommended) A: a.txt\n2. B: b.txt\n3. C: c.txt\n4. Write-in..."
_WRITES = ("pane.send_input", "pane.send_keys", "agent.prompt", "agent.send_keys")


# --- (a) detektor ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("cli_tool", [None, "claude", "agy"])
def test_a_detector_reads_question_tool_windows_of_claude_and_agy(cli_tool: str | None) -> None:
    assert detect_question(M7_QUESTION_SCREEN, cli_tool) == CLAUDE_EXPECTED
    assert detect_question(AGY_QUESTION, cli_tool) == AGY_EXPECTED
    assert detect_question(AGY_TRUST, cli_tool) is None


@pytest.mark.parametrize("cli_tool", [None, "claude", "agy"])
def test_a_detector_text_question_in_done_state_stays_none_for_agy(cli_tool: str | None) -> None:
    """Pomiar DZ-46 M4 (ekran z pomiaru): `detect_question` daje `None` dla `None`, `claude` i `agy` (AGP-188)."""
    assert detect_question(AGY_TEXT_DONE, cli_tool) is None


def test_a_prime_footer_with_content_below_gives_no_tool_window() -> None:
    stale = AGY_QUESTION + "Wybrano a.txt, tworzę plik.\n"
    assert detect_question(stale, None) is None
    assert detect_question(stale, "agy") is None
    stale_claude = M7_QUESTION_SCREEN + "Odpowiedź przyjęta, kontynuuję pracę.\n"
    assert detect_question(stale_claude, "claude") is None


# --- (b) klasyfikacja -----------------------------------------------------------------------------------------------
def test_b_classification_of_blocked_windows() -> None:
    assert classify_blocked_screen(AGY_QUESTION) == "question_tool"
    assert write_in_option(AGY_QUESTION) == "4"
    assert classify_blocked_screen(AGY_TRUST) == "none"
    assert classify_blocked_screen(M7_QUESTION_SCREEN) == "free_text"
    assert classify_blocked_screen(M7_PERMISSION_SCREEN) == "options"
    assert write_in_option(M7_QUESTION_SCREEN) is None
    no_header = AGY_QUESTION.replace("Question 1/1: Który plik mam utworzyć?\n", "")
    assert write_in_option(no_header) is None


# --- (c) odpowiedź do okna `agy` ------------------------------------------------------------------------------------
def _agy_client() -> FakeSocketClient:
    return FakeSocketClient({
        "agent.get": _ag("blocked"),
        "agent.read": {"result": {"read": {"text": AGY_QUESTION}}},
        "pane.send_input": {"result": {"type": "ok"}},
        "pane.send_keys": {"result": {"type": "ok"}},
    })


def _writes(client: FakeSocketClient) -> list[tuple[str, dict]]:
    return [(m, p) for m, p in client.calls if m in _WRITES]


@pytest.mark.parametrize("allow_option", [False, True])
def test_c_agy_digit_selects_option(allow_option: bool) -> None:
    client = _agy_client()
    assert HerdrAgentChannel(client).reply("w8:p1", "2", allow_option=allow_option).status == "sent"
    assert _writes(client) == [("pane.send_keys", {"pane_id": "w8:p1", "keys": ["2"]})]


@pytest.mark.parametrize("allow_option", [False, True])
def test_c_agy_text_goes_through_write_in(allow_option: bool) -> None:
    client = _agy_client()
    assert HerdrAgentChannel(client).reply("w8:p1", " zielony ", allow_option=allow_option).status == "sent"
    assert _writes(client) == [
        ("pane.send_keys", {"pane_id": "w8:p1", "keys": ["4"]}),
        ("pane.send_input", {"pane_id": "w8:p1", "text": "zielony"}),
        ("pane.send_keys", {"pane_id": "w8:p1", "keys": ["enter"]}),
    ]
    assert [m for m, _ in client.calls].count("agent.get") == 1


@pytest.mark.parametrize("text", ["dwie\nlinie", "   "])
@pytest.mark.parametrize("allow_option", [False, True])
def test_c_agy_multiline_or_empty_text_needs_human_without_write(text: str, allow_option: bool) -> None:
    client = _agy_client()
    res = HerdrAgentChannel(client).reply("w8:p1", text, allow_option=allow_option)
    assert res.status == "needs_human" and "jedna linia tekstu" in (res.error or "")
    assert _writes(client) == []


def test_c_agy_socket_error_stops_remaining_steps() -> None:
    client = _agy_client()
    client.responses["pane.send_keys"] = {"error": {"code": "internal", "message": "gniazdo"}}
    res = HerdrAgentChannel(client).reply("w8:p1", "zielony")
    assert res.status == "error"
    assert _writes(client) == [("pane.send_keys", {"pane_id": "w8:p1", "keys": ["4"]})]


@pytest.mark.parametrize("allow_option", [False, True])
def test_c_prime_write_in_digit_alone_needs_human_without_write(allow_option: bool) -> None:
    client = _agy_client()
    res = HerdrAgentChannel(client).reply("w8:p1", "4", allow_option=allow_option)
    assert res.status == "needs_human" and "Write-in" in (res.error or "")
    assert _writes(client) == []


# --- (d) option_reply -----------------------------------------------------------------------------------------------
def test_d_option_reply_sends_only_option_number() -> None:
    answer = "2\nWg 02_Areas/Python_Web/Python_Architecture_Standards.md sekcja 3"
    assert option_reply(AGY_EXPECTED, answer) == "2"
    assert option_reply(AGY_EXPECTED, "7\nWg …") == "7\nWg …"
    assert option_reply(AGY_EXPECTED, "Wg D-15 plik b.txt") == "Wg D-15 plik b.txt"
    assert option_reply("Czy kontynuować? [y/N]", "1\nWg …") == "1\nWg …"
    assert option_reply(AGY_EXPECTED, "4\nwłasny.txt") == "4\nwłasny.txt"
    assert option_reply(CLAUDE_EXPECTED, "3\nZielony") == "3\nZielony"
    assert option_reply(CLAUDE_EXPECTED, "4\nPorozmawiajmy") == "4\nPorozmawiajmy"
    assert option_reply(CLAUDE_EXPECTED, "1\nWg …") == "1"


def _consult(answer: str, reply: AgentResult) -> tuple[MagicMock, object]:
    buf = QuestionBuffer()
    item = buf.add_or_update("AGP-187", "AGP-187", AGY_EXPECTED)
    assert buf.claim_for_consultation(item.id)
    client = MagicMock(spec=HerdrClient)
    client.resolve_pane_id.return_value = "w8:p1"
    channel = MagicMock()
    channel.reply.return_value = reply
    _run_consultation(client, buf, item, "/wt", lambda **_: (True, answer), None, channel=channel)
    return channel, item


def test_d_prime_consultation_sends_option_number_and_keeps_full_answer() -> None:
    answer = "2\nWg 01_Projects/ekosystem/pomiary/dz46-pytania-agy.md"
    channel, item = _consult(answer, AgentResult("sent"))
    channel.reply.assert_called_once_with("w8:p1", "2", allow_option=False)
    assert item.planner_answer == answer


def test_d_double_prime_escalation_reason_comes_from_reply_error() -> None:
    error = "okno pytania agy — odpowiedź: numer opcji albo jedna linia tekstu"
    _channel, item = _consult("dwie\nlinie", AgentResult("needs_human", error=error))
    assert item.state == STATE_PENDING_HUMAN
    assert f"{error}; propozycja Planisty: dwie\nlinie" in (item.planner_answer or "")
    assert "okno zgody" not in (item.planner_answer or "")


# --- (e) cykl pytań -------------------------------------------------------------------------------------------------
def test_e_cycle_registers_agy_question_tool_window() -> None:
    client = MagicMock(spec=HerdrClient)
    client.get_blocked_terminals.return_value = [{"name": "AGP-187", "state": "blocked", "cwd": "/wt"}]
    client.read_terminal_output.return_value = AGY_QUESTION
    client.extract_question_prompt.side_effect = detect_question
    buf = QuestionBuffer()
    started = process_pending_questions_cycle(client, buffer=buf, consult=lambda **_: (True, "1"), spawn=lambda _job: None)
    assert started == 1
    consulting = buf.items_in_state(STATE_CONSULTING)
    assert [(it.worker_name, it.question) for it in consulting] == [("AGP-187", AGY_EXPECTED)]


# --- (f) prompty ----------------------------------------------------------------------------------------------------
def test_f_prompts_require_question_tool_and_option_number() -> None:
    worker = build_agent_prompt("AGP-187", "feat/AGP-187", "python-backend-developer", ".claude/agents/x.md", "CLAUDE.md", None)
    assert "6. Pytania do Właściciela" in worker and "AskUserQuestion" in worker
    assert "nigdy zwykłym tekstem" in worker
    assert worker.index("5. Commit") < worker.index("6. Pytania") < worker.index("BEZWZGLĘDNE ZAKAZY")
    consultation = build_planner_consultation_prompt("AGP-187", AGY_EXPECTED)
    assert "4. PYTANIE Z NUMEROWANYMI OPCJAMI" in consultation
    assert "wyłącznie numer opcji (jedna cyfra)" in consultation
