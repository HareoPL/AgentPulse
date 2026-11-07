"""Testy detektora pytań workera na zrzutach ekranów (src/question_detector.py, AGP-058)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from src.herdr_client import HerdrClient
from src.question_detector import clean_screen_lines, detect_question

FIXTURES = Path(__file__).parent / "fixtures" / "question_screens"
CASES: list[dict[str, Any]] = json.loads((FIXTURES / "cases.json").read_text(encoding="utf-8"))
FALSE_CASES = [c for c in CASES if c["oczekiwane"] is None]
TRUE_CASES = [c for c in CASES if c["oczekiwane"] is not None]


def _screen(case: dict[str, Any]) -> str:
    return (FIXTURES / case["plik"]).read_text(encoding="utf-8")


def test_cases_cover_required_screens() -> None:
    """Minimum z płotu: 5 fałszywych i 4 prawdziwe zrzuty, każdy z opisanym źródłem."""
    assert len(FALSE_CASES) >= 4 and len(TRUE_CASES) >= 4
    assert all(c["źródło"] for c in CASES)
    assert any(c["źródło"].startswith("zrzut 2026-11-07") for c in CASES)


@pytest.mark.parametrize("case", FALSE_CASES, ids=lambda c: c["plik"])
def test_a_status_screens_give_no_question(case: dict[str, Any]) -> None:
    """(a) Zero fałszywych trafień: linie statusu, stopki i linia wejścia nie są pytaniem i znikają z treści."""
    screen = _screen(case)
    assert detect_question(screen, case["cli_tool"]) is None
    assert detect_question(screen) is None
    content = "\n".join(clean_screen_lines(screen, case["cli_tool"]))
    for fragment in case.get("usunięte", []):
        assert fragment not in content


@pytest.mark.parametrize("case", TRUE_CASES, ids=lambda c: c["plik"])
def test_b_real_questions_are_detected(case: dict[str, Any]) -> None:
    """(b) Prawdziwe pytanie (tekst „?”, `[y/n]`, lista opcji) ⇒ tekst z oczekiwanym fragmentem."""
    screen = _screen(case)
    for tool in (case["cli_tool"], None):
        question = detect_question(screen, tool)
        assert question is not None
        assert case["oczekiwane"] in question
    content = "\n".join(clean_screen_lines(screen, case["cli_tool"]))
    for fragment in case.get("usunięte", []):
        assert fragment not in content


def test_c_option_list_with_cursor_kept_and_input_line_dropped() -> None:
    """(c) Lista opcji z kursorem `❯` zostaje (nagłówek + opcje), linia wejścia `❯ <tekst>` znika."""
    dialog = _screen({"plik": "claude_permission_dialog.txt"})
    question = detect_question(dialog, "claude")
    assert question is not None
    lines = question.splitlines()
    assert lines[0] == "Do you want to proceed?"
    assert lines[1:] == [
        "1. Yes",
        "2. Yes, and don't ask again for git push commands in /workspace/.worktrees/AgentPulse-AGP-058",
        "3. No, and tell Claude what to do differently (esc)",
    ]
    typed = _screen({"plik": "claude_input_line_question.txt"})
    assert all("czy możesz" not in line for line in clean_screen_lines(typed, "claude"))
    assert detect_question("Kontynuować?\n❯ 1. Tak\n") is None


def test_d_plain_last_line_is_not_a_question() -> None:
    """(d) Ekran bez pytania na dole treści ⇒ `None` (koniec zwracania ostatniej linii)."""
    assert detect_question("Compiling...\nRunning tests...\n412 passed in 79.75s") is None
    assert detect_question("Czy to zadziała? Sprawdzam.\nGotowe, zmiany zapisane.") is None
    assert detect_question("") is None
    assert detect_question("\x1b[32m\x1b[0m\n   \n") is None


def test_ansi_and_herdr_overlay_are_stripped() -> None:
    """Kody ANSI i nakładka Herdr wklejona w środek linii nie psują pytania."""
    screen = "\x1b[1mCzy nadpisać plik Jump to bottom (ctrl+End) ↓config.json?\x1b[0m\n"
    assert detect_question(screen) == "Czy nadpisać plik config.json?"


@pytest.mark.parametrize("case", CASES, ids=lambda c: c["plik"])
def test_e_herdr_client_delegates_to_detector(case: dict[str, Any]) -> None:
    """(e) `HerdrClient.extract_question_prompt` daje ten sam wynik co `detect_question`."""
    screen = _screen(case)
    client = HerdrClient()
    assert client.extract_question_prompt(screen) == detect_question(screen)
    assert client.extract_question_prompt(screen, case["cli_tool"]) == detect_question(screen, case["cli_tool"])
