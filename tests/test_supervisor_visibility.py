"""Testy AGP-221 (Wyrocznia a): opcje pytań z serwera, monit tak/nie, licznik skrzynki i poziom w banerze Zarządcy."""
from __future__ import annotations

import json
import logging
import shutil
from pathlib import Path

import pytest

from src import herdr_supervisor, question_detector
from src.domain import question_windows
from src.domain.question_windows import is_yes_no_question, question_choices, question_option_numbers
from src.domain.supervisor_question_views import render_questions
from src.planner_consultant import option_reply
from src.question_store import QuestionItem

MEASURED_QUESTION = (
    "Który moduł … ?\n1. alfa\n2. beta\n3. gamma\n4. delta\n5. Type something.\n6. Chat about this"
)
REVERSED_WITH_WRITE_IN = "Wybierz krok:\n3. Write-in...\n2. Drugi\n1. Pierwszy"
REPO_ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    ("question", "expected_choices"),
    [
        (MEASURED_QUESTION, [("1", "alfa"), ("2", "beta"), ("3", "gamma"), ("4", "delta")]),
        (REVERSED_WITH_WRITE_IN, [("1", "Pierwszy"), ("2", "Drugi")]),
        ("1. Jedyna opcja", []),
        ("Czy na pewno chcesz kontynuować?", []),
    ],
)
def test_a_question_choices_and_option_numbers_parity(
    question: str, expected_choices: list[tuple[str, str]],
) -> None:
    assert question_choices(question) == expected_choices
    nums = question_option_numbers(question)
    assert nums == frozenset(num for num, _ in expected_choices)
    for digit in "123456789":
        assert (option_reply(question, f"{digit}\nuzasadnienie") == digit) == (digit in nums)


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Zatwierdzić zmianę? [y/n]", True),
        ("Kontynuować (tak/nie)?", True),
        ("Apply patch (Y/N)", True),
        ("Czy zmiana ma dotyczyć także trybu manual?", False),
        (MEASURED_QUESTION, False),
    ],
)
def test_b_is_yes_no_question_and_single_regex_source(question: str, expected: bool) -> None:
    assert is_yes_no_question(question) is expected
    assert question_detector.YES_NO_RE is question_windows.YES_NO_RE
    detector_src = (REPO_ROOT / "src" / "question_detector.py").read_text(encoding="utf-8")
    assert "YES_NO_RE = " not in detector_src


def test_c_question_item_to_dict_computes_choices_and_yes_no() -> None:
    list_item = QuestionItem(id="q-1", ticket="AGP-221", worker_name="AGP-221", question=MEASURED_QUESTION)
    list_dict = list_item.to_dict()
    assert list_dict["choices"] == [
        {"number": "1", "label": "alfa"},
        {"number": "2", "label": "beta"},
        {"number": "3", "label": "gamma"},
        {"number": "4", "label": "delta"},
    ]
    assert list_dict["yes_no"] is False
    assert json.loads(json.dumps(list_dict))["choices"] == list_dict["choices"]

    yn_item = QuestionItem(id="q-2", ticket="AGP-221", worker_name="AGP-221", question="Kontynuować? [y/n]")
    yn_dict = yn_item.to_dict()
    assert yn_dict["choices"] == []
    assert yn_dict["yes_no"] is True
    assert json.loads(json.dumps(yn_dict))["yes_no"] is True


def test_d_render_questions_shows_pending_supervisor_count() -> None:
    payload = {
        "total_pending_human_count": 0,
        "total_resolved_count": 2,
        "total_pending_supervisor_count": 3,
        "herdr_available": True,
        "pending_human": {},
    }
    assert render_questions(payload) == (
        "PYTANIA (0)\n"
        "rozwiązane przez Planistę: 2 · czeka na Zarządcę: 3 · herdr: dostępny\n"
    )


@pytest.mark.parametrize("level", ["Z1", "Z2"])
def test_e_supervisor_banner_and_warning_reflect_configured_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, level: str,
) -> None:
    (tmp_path / ".apcfg").mkdir()
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(
        json.dumps({"supervisor_level": level}), encoding="utf-8",
    )
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}" if cmd == "claude" else None)
    monkeypatch.setenv("AGENTPULSE_SUPERVISOR_AGENT", "agy")

    banner = herdr_supervisor._supervisor_banner(tmp_path, level)
    with caplog.at_level(logging.WARNING):
        cmd = herdr_supervisor._resolve_supervisor_agent_cmd(tmp_path)

    expected_role = f"Rola: supervisor ({level})"
    assert expected_role in banner
    assert expected_role in cmd
    assert f"Agent Zarządca ({level}): AGENTPULSE_SUPERVISOR_AGENT" in caplog.text
