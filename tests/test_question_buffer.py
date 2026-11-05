"""Testy jednostkowe asynchronicznego bufora pytań (src/question_buffer.py)."""
from __future__ import annotations

from src.question_buffer import (
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_RESOLVED_BY_HUMAN,
    STATE_RESOLVED_BY_PLANNER,
    QuestionBuffer,
)


def test_question_buffer_add_and_deduplicate() -> None:
    """Weryfikuje rejestrowanie i unikanie duplikacji pytań dla tego samego ticketa."""
    buf = QuestionBuffer()

    q1 = buf.add_or_update(ticket="AGP-027", worker_name="Worker A", question="Czy użyć xterm-addon-fit?")
    assert q1.state == STATE_PENDING_PLANNER
    assert q1.ticket == "AGP-027"

    # Powtórne to samo pytanie nie tworzy nowego rekordu
    q2 = buf.add_or_update(ticket="AGP-027", worker_name="Worker A", question="Czy użyć xterm-addon-fit?")
    assert q1.id == q2.id

    # Inne pytanie tworzy nowy rekord
    q3 = buf.add_or_update(ticket="AGP-027", worker_name="Worker A", question="Jaki port?")
    assert q3.id != q1.id


def test_question_buffer_lifecycle_states() -> None:
    """Weryfikuje cykl życia pytania (Planista -> Eskalacja -> Człowiek)."""
    buf = QuestionBuffer()

    q = buf.add_or_update(ticket="AGP-029", worker_name="Worker B", question="Jaki timeout?")
    assert q.state == STATE_PENDING_PLANNER

    # 1. Eskalacja do człowieka gdy Planista nie znał odpowiedzi
    ok_esc = buf.mark_escalated_to_human(q.id, reason="Brak wpisu w docs/decisions.md")
    assert ok_esc is True
    item = buf.get_item(q.id)
    assert item is not None
    assert item.state == STATE_PENDING_HUMAN
    assert "Brak wpisu" in (item.planner_answer or "")

    # 2. Odpowiedź człowieka
    ok_ans = buf.mark_resolved_by_human(q.id, answer="5000ms")
    assert ok_ans is True
    item2 = buf.get_item(q.id)
    assert item2 is not None
    assert item2.state == STATE_RESOLVED_BY_HUMAN
    assert item2.human_answer == "5000ms"


def test_question_buffer_grouped_summary_multiticket() -> None:
    """Weryfikuje pogrupowane zestawienie pytań dla wielu workerów równolegle (Worker A, B, C)."""
    buf = QuestionBuffer()

    # Worker C: rozwiązane autonomicznie przez Planistę
    qc1 = buf.add_or_update(ticket="AGP-027", worker_name="Worker C", question="Czy fitAddon jest wymagany?")
    buf.mark_resolved_by_planner(qc1.id, answer="Tak, zgodnie z D-01 fitAddon jest w web/vendor/xterm/.")

    # Worker A: 2 pytania oczekujące na człowieka
    qa1 = buf.add_or_update(ticket="AGP-028", worker_name="Worker A", question="Jaka rola recenzenta?")
    buf.mark_escalated_to_human(qa1.id, reason="Wybór architekta")
    qa2 = buf.add_or_update(ticket="AGP-028", worker_name="Worker A", question="Czy dopuścić bypass QA?")
    buf.mark_escalated_to_human(qa2.id, reason="Polityka bezpieczeństwa")

    # Worker B: 1 pytanie oczekujące na człowieka
    qb1 = buf.add_or_update(ticket="AGP-029", worker_name="Worker B", question="Jaki layout domyślny?")
    buf.mark_escalated_to_human(qb1.id, reason="Decyzja UX")

    summary = buf.get_grouped_summary()

    # Sprawdzenie sekcji rozwiązanych przez Planistę
    assert len(summary["resolved_by_planner"]) == 1
    assert summary["resolved_by_planner"][0]["ticket"] == "AGP-027"
    assert "Tak, zgodnie z D-01" in summary["resolved_by_planner"][0]["planner_answer"]

    # Sprawdzenie pogrupowanych pytań do Człowieka
    pending = summary["pending_human"]
    assert "AGP-028" in pending
    assert "AGP-029" in pending
    assert len(pending["AGP-028"]) == 2
    assert len(pending["AGP-029"]) == 1

    assert summary["total_pending_human_count"] == 3
    assert summary["total_resolved_count"] == 1
