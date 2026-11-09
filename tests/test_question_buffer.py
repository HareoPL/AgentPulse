"""Testy jednostkowe asynchronicznego bufora pytań (src/question_buffer.py)."""
from __future__ import annotations

import threading
from pathlib import Path

from src.question_buffer import (
    STATE_CONSULTING,
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_RESOLVED_BY_HUMAN,
    STATE_RESOLVED_BY_PLANNER,
    QuestionBuffer,
)
from src.question_store import QuestionStore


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


THREAD_JOIN_TIMEOUT_S = 5.0
CLAIM_THREADS = 10


def test_j_claim_for_consultation_is_exclusive_across_threads() -> None:
    """(j) `claim_for_consultation` z 10 wątków naraz ⇒ dokładnie jedno `True`, stan `CONSULTING` (AGP-058)."""
    buf = QuestionBuffer()
    item = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Czy wypchnąć gałąź?")
    barrier = threading.Barrier(CLAIM_THREADS)
    results: list[bool] = []
    results_lock = threading.Lock()

    def claim() -> None:
        barrier.wait(THREAD_JOIN_TIMEOUT_S)
        won = buf.claim_for_consultation(item.id)
        with results_lock:
            results.append(won)

    threads = [threading.Thread(target=claim) for _ in range(CLAIM_THREADS)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(THREAD_JOIN_TIMEOUT_S)

    assert sorted(results) == [False] * (CLAIM_THREADS - 1) + [True]
    assert buf.get_item(item.id).state == STATE_CONSULTING  # type: ignore[union-attr]
    assert buf.claim_for_consultation(item.id) is False
    assert buf.claim_for_consultation("q-nieistniejace") is False


def test_j_consulting_hidden_from_grouped_summary() -> None:
    """(j) Pytanie w stanie `CONSULTING` nie trafia do `pending_human` ani `resolved_by_planner`."""
    buf = QuestionBuffer()
    item = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Jaki port?")
    assert buf.claim_for_consultation(item.id) is True

    summary = buf.get_grouped_summary()
    assert summary["pending_human"] == {}
    assert summary["resolved_by_planner"] == []
    assert summary["total_pending_human_count"] == 0

    # Równoległe zgłoszenie tego samego tekstu w trakcie konsultacji zwraca ten sam rekord
    assert buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Jaki port?").id == item.id


def test_same_card_same_text_not_reregistered_until_card_released() -> None:
    """Odcisk ostatniego pytania karty: powtórka po rozwiązaniu ⇒ ten sam rekord, po zwolnieniu karty ⇒ nowy."""
    buf = QuestionBuffer()
    first = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Czy kontynuować? [y/n]")
    buf.mark_resolved_by_human(first.id, answer="y")

    repeat = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Czy kontynuować? [y/n]")
    assert repeat.id == first.id
    assert repeat.state == STATE_RESOLVED_BY_HUMAN

    buf.release_workers_except({"AGP-058"})
    assert buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Czy kontynuować? [y/n]").id == first.id

    buf.release_workers_except(set())
    fresh = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Czy kontynuować? [y/n]")
    assert fresh.id != first.id
    assert fresh.state == STATE_PENDING_PLANNER


def test_other_question_on_card_resets_fingerprint() -> None:
    """Inne pytanie tej samej karty zastępuje odcisk — powrót do poprzedniego tekstu rejestruje nowe pytanie."""
    buf = QuestionBuffer()
    q1 = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Pytanie A?")
    buf.mark_resolved_by_human(q1.id, answer="tak")
    q2 = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Pytanie B?")
    buf.mark_resolved_by_human(q2.id, answer="nie")

    q3 = buf.add_or_update(ticket="AGP-058", worker_name="AGP-058", question="Pytanie A?")
    assert q3.id not in (q1.id, q2.id)


def test_question_buffer_persistence_across_restart(tmp_path: Path) -> None:
    """Weryfikuje retencję pytań w QuestionBuffer po restarcie z bazą na dysku (AGP-043, D-02)."""
    db_file = tmp_path / "buffer_restart.db"

    # Instancja przed restartem
    buf1 = QuestionBuffer(db_path=db_file)
    q1 = buf1.add_or_update(ticket="AGP-043", worker_name="Worker-A", question="Czy bufor jest trwały?")
    buf1.mark_escalated_to_human(q1.id, reason="Wymaga weryfikacji D-02")

    q2 = buf1.add_or_update(ticket="AGP-043", worker_name="Worker-B", question="Drugie pytanie?")
    buf1.mark_resolved_by_planner(q2.id, answer="Tak, w SQLite WAL")

    # Symulacja restartu serwera/kontenera (nowa instancja wskazująca na tę samą bazę)
    buf2 = QuestionBuffer(db_path=db_file)
    assert buf2.get_item(q1.id) is not None
    assert buf2.get_item(q2.id) is not None

    summary = buf2.get_grouped_summary()
    assert summary["total_pending_human_count"] == 1
    assert summary["total_resolved_count"] == 1
    assert "AGP-043" in summary["pending_human"]
    assert summary["pending_human"]["AGP-043"][0]["id"] == q1.id
    assert summary["resolved_by_planner"][0]["id"] == q2.id


def test_question_buffer_store_injection(tmp_path: Path) -> None:
    """Weryfikuje wstrzyknięcie dedykowanego QuestionStore do QuestionBuffer (DIP)."""
    custom_store = QuestionStore(tmp_path / "custom.db")
    buf = QuestionBuffer(store=custom_store)
    assert buf.store is custom_store

    q = buf.add_or_update(ticket="AGP-043", worker_name="Worker-C", question="Wstrzyknięty magazyn?")
    assert custom_store.get_question(q.id) is not None
    custom_store.close()
