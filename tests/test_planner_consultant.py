"""Testy jednostkowe modułu konsultacji z Planistą Second Brain (src/planner_consultant.py)."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.herdr_client import HerdrClient
from src.planner_consultant import (
    TOKEN_NO_KNOWLEDGE,
    build_planner_consultation_prompt,
    consult_planner_headless,
    parse_planner_response,
    process_pending_questions_cycle,
)
from src.question_buffer import STATE_PENDING_HUMAN, STATE_RESOLVED_BY_PLANNER, QuestionBuffer


def test_build_planner_prompt_anti_hallucination_rules() -> None:
    """Weryfikuje obecność żelaznych reguł zakazu zgadywania i faktów w prompcie."""
    prompt = build_planner_consultation_prompt(
        ticket="AGP-029",
        question="Czy można użyć biblioteki X?",
        context={"repo": "AgentPulse"},
    )
    assert "BEZWZGLĘDNY ZAKAZ ZGADYWANIA I KONFABULACJI" in prompt
    assert TOKEN_NO_KNOWLEDGE in prompt
    assert "Wyrocznią faktów jest repozytorium Second Brain" in prompt
    assert "Czy można użyć biblioteki X?" in prompt


def test_parse_planner_response_known_fact() -> None:
    """Weryfikuje pomyślne parsowanie odpowiedzi, gdy Planista znalazł fakt w Second Brain."""
    text = "Zgodnie z 02_Areas/Python_Web/SQLite_WAL_Concurrency.md należy użyć PRAGMA journal_mode=WAL."
    resolved, answer = parse_planner_response(text)
    assert resolved is True
    assert "journal_mode=WAL" in answer


def test_parse_planner_response_missing_knowledge() -> None:
    """Weryfikuje detekcję braku wiedzy w Second Brain i ekstrakcję powodu eskalacji."""
    text = f"""{TOKEN_NO_KNOWLEDGE}
Powód: Brak decyzji D-NN odnośnie integracji zewnętrznej biblioteki XYZ.
Pytanie do Właściciela: Czy akceptujesz dodanie zależności XYZ?
"""
    resolved, reason = parse_planner_response(text)
    assert resolved is False
    assert "Brak decyzji D-NN" in reason


def test_process_pending_questions_cycle_integration() -> None:
    """Weryfikuje cykl przetwarzania zablokowanych terminali i auto-odpowiedź/eskalację."""
    mock_client = MagicMock(spec=HerdrClient)
    # Zablokowany terminal workera
    mock_client.get_blocked_terminals.return_value = [
        {"name": "AGP-027", "state": "blocked", "cwd": "/workspace/.worktrees/AgentPulse-AGP-027"}
    ]
    mock_client.read_terminal_output.return_value = "Compiling...\nCzy dodać xterm.js do web/vendor? [y/N]"
    mock_client.extract_question_prompt.return_value = "Czy dodać xterm.js do web/vendor? [y/N]"
    mock_client.send_terminal_input.return_value = True

    buf = QuestionBuffer()

    # Symulacja: Planista zna odpowiedź z Second Brain
    with patch("src.planner_consultant.consult_planner_headless") as mock_consult:
        mock_consult.return_value = (True, "Tak, zgodnie z D-01 offline-first")
        count = process_pending_questions_cycle(mock_client, buffer=buf)
        assert count == 1

        summary = buf.get_grouped_summary()
        assert len(summary["resolved_by_planner"]) == 1
        assert summary["total_pending_human_count"] == 0
        mock_client.send_terminal_input.assert_called_with("AGP-027", "Tak, zgodnie z D-01 offline-first")

    # Kolejny cykl dla nowego pytania, którego Planista NIE ZNA
    buf.clear()
    with patch("src.planner_consultant.consult_planner_headless") as mock_consult_fail:
        mock_consult_fail.return_value = (False, "Brak zapisu w profilu projektu")
        count2 = process_pending_questions_cycle(mock_client, buffer=buf)
        assert count2 == 1

        summary2 = buf.get_grouped_summary()
        assert len(summary2["resolved_by_planner"]) == 0
        assert summary2["total_pending_human_count"] == 1
        assert "AGP-027" in summary2["pending_human"]
