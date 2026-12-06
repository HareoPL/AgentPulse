"""Testy AGP-217 (Wyrocznia a, pkt 6 a–e): `max_option_number`, `plan_blocked_reply`, `question_option_numbers`, przedrostki."""
from __future__ import annotations

from pathlib import Path
import pytest

from src.domain.blocked_reply import BlockedReplyPlan, ReplyStep, plan_blocked_reply
from src.domain.question_windows import max_option_number, question_option_numbers
from src.domain.supervisor_answers import SupervisorAnswer, delivery_text, parse_answer_request
from src.planner_consultant import option_reply
from tests.test_herdr_agents import M7_QUESTION_SCREEN

_SCREENS = Path(__file__).resolve().parent / "fixtures" / "question_screens"
PERM_1_TO_3 = (_SCREENS / "claude_permission_dialog.txt").read_text(encoding="utf-8")
AGY_TRUST = (_SCREENS / "agy_trust_folder.txt").read_text(encoding="utf-8")
AGY_1_TO_3 = "Question\n────────\nQuestion 1/1: Który wariant?\n> 1. A\n  2. B\n  3. Write-in...\n  ↑/↓ Navigate\n"
HISTORY_LIST = "\n".join(f"  {i}. Krok z historii nr {i}" for i in range(1, 9)) + "\n\n"
QID, CIT = "q-AGP-217-abcdef", "repo/docs/plan.md#Zakres"


@pytest.mark.parametrize(("screen", "expected"), [
    (AGY_1_TO_3, 3), (M7_QUESTION_SCREEN, 4), (PERM_1_TO_3, 3), ("", None), (AGY_TRUST, None),
    (HISTORY_LIST + AGY_1_TO_3, 3), (HISTORY_LIST + PERM_1_TO_3, 3), (HISTORY_LIST + M7_QUESTION_SCREEN, 4),
])
def test_a_max_option_number(screen: str, expected: int | None) -> None:
    assert max_option_number(screen) == expected


@pytest.mark.parametrize(("screen", "digit"), [
    (AGY_1_TO_3, "7"), (AGY_1_TO_3, "4"), (M7_QUESTION_SCREEN, "5"), (PERM_1_TO_3, "9"), ("", "1"), (AGY_TRUST, "2"),
])
@pytest.mark.parametrize("allow_option", [False, True])
def test_b_digit_out_of_range_needs_human(screen: str, digit: str, allow_option: bool) -> None:
    plan = plan_blocked_reply(screen, digit, allow_option=allow_option)
    assert plan.steps == () and plan.needs_human is not None and "spoza listy" in plan.needs_human


@pytest.mark.parametrize("allow_option", [False, True])
def test_c_question_tool_and_free_text_steps_with_hash_at(allow_option: bool) -> None:
    assert plan_blocked_reply(AGY_1_TO_3, "2", allow_option=allow_option) == BlockedReplyPlan((ReplyStep("keys", "2"),))
    assert "Write-in" in (plan_blocked_reply(AGY_1_TO_3, "3", allow_option=allow_option).needs_human or "")
    for txt in ("zielony", "#1 wg dokumentu", "@docs/plan.md ok"):
        assert plan_blocked_reply(AGY_1_TO_3, f" {txt} ", allow_option=allow_option) == BlockedReplyPlan(
            (ReplyStep("keys", "3"), ReplyStep("input", txt), ReplyStep("keys", "enter")))
    assert plan_blocked_reply(AGY_1_TO_3, "linia1\nlinia2", allow_option=allow_option).needs_human is not None
    assert plan_blocked_reply(M7_QUESTION_SCREEN, "2", allow_option=allow_option) == BlockedReplyPlan((ReplyStep("keys", "2"),))
    for raw, clean in (("Green\n", "Green"), ("#1 ok\r\n", "#1 ok"), ("@plik.md tak", "@plik.md tak")):
        assert plan_blocked_reply(M7_QUESTION_SCREEN, raw, allow_option=allow_option) == BlockedReplyPlan(
            (ReplyStep("input", clean), ReplyStep("keys", "enter")))


def test_c_options_and_none_windows() -> None:
    assert plan_blocked_reply(PERM_1_TO_3, "2", allow_option=True) == BlockedReplyPlan((ReplyStep("keys", "2"),))
    assert "okno zgody" in (plan_blocked_reply(PERM_1_TO_3, "2", allow_option=False).needs_human or "")
    assert "okno zgody" in (plan_blocked_reply(PERM_1_TO_3, "#x", allow_option=True).needs_human or "")
    assert "brak rozpoznanego bloku opcji" in (plan_blocked_reply("", "tak", allow_option=True).needs_human or "")


@pytest.mark.parametrize(("question", "expected"), [
    ("Który tryb?\n1. Auto\n2. Manual", frozenset({"1", "2"})), ("Ile plików mam utworzyć?", frozenset()),
    ("1. Jedyna opcja", frozenset()), ("P?\n1. A\n2. B\n3. C\n4. Write-in...", frozenset({"1", "2", "3"})),
    ("P?\n1. Red\n2. Blue\n3. Type something.\n4. Chat about this", frozenset({"1", "2"})),
    ("P?\n1. Tak\n2. Write-in...", frozenset({"1"})),
])
def test_d_question_option_numbers_parity(question: str, expected: frozenset[str]) -> None:
    nums = question_option_numbers(question)
    assert nums == expected
    for n in "123456789":
        assert (option_reply(question, f"{n}\nuzasadnienie") == n) == (n in nums)


def test_d_delivery_text_without_option_list_adds_source() -> None:
    no_list, with_list = "Ile plików mam utworzyć?", "Który tryb?\n1. Auto\n2. Manual"
    assert delivery_text("2", CIT, option_reply(no_list, "2"), question_option_numbers(no_list)) == f"2 (Źródło: {CIT})"
    nums = question_option_numbers(with_list)
    assert delivery_text("2", CIT, option_reply(with_list, "2"), nums) == "2"
    assert delivery_text("7", CIT, option_reply(with_list, "7"), nums) == f"7 (Źródło: {CIT})"


def test_e_parse_prefixes_for_answer_and_escalation() -> None:
    for ans in ("#1 w kolejności: najpierw testy", "@docs/plan.md wg sekcji Zakres"):
        assert parse_answer_request({"action": "answer", "question_id": QID, "citation": CIT, "answer": ans}) == (
            SupervisorAnswer(QID, "repo/docs/plan.md", "Zakres", ans))
    for bad in (
        {"action": "answer", "question_id": QID, "citation": CIT, "answer": "/clear"},
        {"action": "answer", "question_id": QID, "citation": CIT, "answer": "!ls -la"},
        {"action": "escalate", "question_id": QID, "recommended": "A", "options": ["A) #x", "B) Nie"]},
        {"action": "escalate", "question_id": QID, "recommended": "B", "options": ["A) Tak", "B) @plik"]},
    ):
        assert parse_answer_request(bad) == "invalid_answer"
