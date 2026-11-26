"""Testy jednostkowe trwałego magazynu pytań SQLite WAL (src/question_store.py, AGP-043)."""
from __future__ import annotations

import threading
import time
from pathlib import Path

from src.db import open_db
from src.question_store import (
    STATE_CONSULTING,
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_RESOLVED_BY_HUMAN,
    STATE_RESOLVED_BY_PLANNER,
    QuestionItem,
    QuestionStore,
    QuestionStoreProtocol,
)


def test_question_store_protocol_conformance() -> None:
    """Weryfikuje zgodność implementacji QuestionStore z QuestionStoreProtocol (DIP)."""
    store = QuestionStore(":memory:")
    assert isinstance(store, QuestionStoreProtocol)
    store.close()


def test_question_store_save_and_get() -> None:
    """Weryfikuje zapis i odczyt pytania w QuestionStore."""
    store = QuestionStore(":memory:")
    now = time.time()
    item = QuestionItem(
        id="q-AGP-043-1",
        ticket="AGP-043",
        worker_name="Worker-1",
        question="Czy użyć WAL?",
        raw_output="Pełny log wyjścia",
        state=STATE_PENDING_PLANNER,
        created_at=now,
        updated_at=now,
    )
    saved = store.save_question(item)
    assert saved.id == "q-AGP-043-1"

    fetched = store.get_question("q-AGP-043-1")
    assert fetched is not None
    assert fetched.id == "q-AGP-043-1"
    assert fetched.ticket == "AGP-043"
    assert fetched.worker_name == "Worker-1"
    assert fetched.question == "Czy użyć WAL?"
    assert fetched.raw_output == "Pełny log wyjścia"
    assert fetched.state == STATE_PENDING_PLANNER

    assert store.get_question("nieistniejace") is None
    store.close()


def test_question_store_save_dict() -> None:
    """Weryfikuje zapis pytania przekazanego jako słownik."""
    store = QuestionStore(":memory:")
    saved = store.save_question({
        "id": "q-AGP-043-2",
        "ticket": "AGP-043",
        "worker_name": "Worker-2",
        "question": "Jaki jest limit?",
        "state": STATE_PENDING_PLANNER,
    })
    assert saved.id == "q-AGP-043-2"

    fetched = store.get_question("q-AGP-043-2")
    assert fetched is not None
    assert fetched.ticket == "AGP-043"
    assert fetched.question == "Jaki jest limit?"
    store.close()


def test_question_store_list_and_filter() -> None:
    """Weryfikuje listowanie i filtrowanie pytań po stanie."""
    store = QuestionStore(":memory:")
    store.save_question(QuestionItem(
        id="q-1", ticket="T-1", worker_name="W-1", question="Pytanie 1", state=STATE_PENDING_PLANNER
    ))
    store.save_question(QuestionItem(
        id="q-2", ticket="T-2", worker_name="W-2", question="Pytanie 2", state=STATE_PENDING_HUMAN
    ))
    store.save_question(QuestionItem(
        id="q-3", ticket="T-3", worker_name="W-3", question="Pytanie 3", state=STATE_RESOLVED_BY_PLANNER
    ))

    all_qs = store.list_questions()
    assert len(all_qs) == 3

    pending_human = store.list_questions(filter_state=STATE_PENDING_HUMAN)
    assert len(pending_human) == 1
    assert pending_human[0].id == "q-2"

    resolved_planner = store.list_questions(filter_state=STATE_RESOLVED_BY_PLANNER)
    assert len(resolved_planner) == 1
    assert resolved_planner[0].id == "q-3"

    empty_filter = store.list_questions(filter_state=STATE_CONSULTING)
    assert len(empty_filter) == 0
    store.close()


def test_question_store_update_answer_lifecycle() -> None:
    """Weryfikuje cykl życia aktualizacji odpowiedzi (HUMAN, PLANNER, ESCALATE)."""
    store = QuestionStore(":memory:")
    store.save_question(QuestionItem(
        id="q-life", ticket="T-10", worker_name="W-10", question="Pytanie życiowe?", state=STATE_PENDING_PLANNER
    ))

    # 1. Eskalacja do człowieka
    ok_esc = store.update_answer("q-life", "Brak danych w Second Brain", by="ESCALATE")
    assert ok_esc is True
    item = store.get_question("q-life")
    assert item is not None
    assert item.state == STATE_PENDING_HUMAN
    assert "Brak danych" in (item.planner_answer or "")

    # 2. Rozwiązanie przez człowieka
    ok_human = store.update_answer("q-life", "Użyj konfiguracji domyślnej", by="HUMAN")
    assert ok_human is True
    item2 = store.get_question("q-life")
    assert item2 is not None
    assert item2.state == STATE_RESOLVED_BY_HUMAN
    assert item2.human_answer == "Użyj konfiguracji domyślnej"

    # 3. Rozwiązanie przez planistę dla innego pytania
    store.save_question(QuestionItem(
        id="q-plan", ticket="T-11", worker_name="W-11", question="Pytanie do planisty?", state=STATE_PENDING_PLANNER
    ))
    ok_planner = store.update_answer("q-plan", "Odpowiedź z D-02", by="PLANNER")
    assert ok_planner is True
    item_plan = store.get_question("q-plan")
    assert item_plan is not None
    assert item_plan.state == STATE_RESOLVED_BY_PLANNER
    assert item_plan.planner_answer == "Odpowiedź z D-02"

    # Aktualizacja nieistniejącego pytania
    assert store.update_answer("brak", "odp") is False
    store.close()


def test_question_store_persistence_across_restart(tmp_path: Path) -> None:
    """Weryfikuje pełną retencję danych po restarcie instancji QuestionStore (zapis na dysk, D-02)."""
    db_file = tmp_path / "persistent_questions.db"

    # 1. Tworzymy pierwszą instancję i zapisujemy stan
    store1 = QuestionStore(db_file)
    store1.save_question(QuestionItem(
        id="q-persist-1",
        ticket="AGP-043",
        worker_name="Worker-A",
        question="Czy dane przeżyją restart?",
        raw_output="output-1",
        state=STATE_PENDING_PLANNER,
    ))
    store1.save_question(QuestionItem(
        id="q-persist-2",
        ticket="AGP-043",
        worker_name="Worker-B",
        question="Drugie pytanie?",
        state=STATE_PENDING_HUMAN,
    ))
    store1.update_answer("q-persist-2", "Tak, przeżyją", by="HUMAN")
    store1.close()

    # 2. Tworzymy drugą instancję wskazującą na ten sam plik bazy (symulacja restartu serwera/kontenera)
    store2 = QuestionStore(db_file)
    items = store2.list_questions()
    assert len(items) == 2

    q1 = store2.get_question("q-persist-1")
    assert q1 is not None
    assert q1.question == "Czy dane przeżyją restart?"
    assert q1.state == STATE_PENDING_PLANNER
    assert q1.raw_output == "output-1"

    q2 = store2.get_question("q-persist-2")
    assert q2 is not None
    assert q2.state == STATE_RESOLVED_BY_HUMAN
    assert q2.human_answer == "Tak, przeżyją"
    store2.close()


def test_question_store_wal_pragmas(tmp_path: Path) -> None:
    """Weryfikuje czy baza na dysku działa w trybie WAL z busy_timeout=5000 (D-02)."""
    db_file = tmp_path / "wal_check.db"
    store = QuestionStore(db_file)
    store.save_question(QuestionItem(
        id="q-wal", ticket="T-WAL", worker_name="W-WAL", question="Test WAL", state=STATE_PENDING_PLANNER
    ))
    store.close()

    conn = open_db(db_file)
    journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
    conn.close()

    assert journal_mode.upper() == "WAL"
    assert int(busy_timeout) == 5000


def test_question_store_delete_and_clear() -> None:
    """Weryfikuje usuwanie i czyszczenie bazy pytań."""
    store = QuestionStore(":memory:")
    store.save_question(QuestionItem(
        id="q-del-1", ticket="T-D1", worker_name="W-1", question="Do usunięcia", state=STATE_PENDING_PLANNER
    ))
    store.save_question(QuestionItem(
        id="q-del-2", ticket="T-D2", worker_name="W-2", question="Do wyczyszczenia", state=STATE_PENDING_PLANNER
    ))

    assert store.delete_question("q-del-1") is True
    assert store.get_question("q-del-1") is None
    assert store.delete_question("q-del-1") is False

    assert len(store.list_questions()) == 1
    store.clear()
    assert len(store.list_questions()) == 0
    store.close()


def test_question_store_concurrent_threads(tmp_path: Path) -> None:
    """Weryfikuje bezpieczny równoległy zapis pytań z wielu wątków (SQLite WAL + lock)."""
    db_file = tmp_path / "concurrent.db"
    store = QuestionStore(db_file)
    thread_count = 10
    questions_per_thread = 5

    def worker_job(thread_idx: int) -> None:
        for i in range(questions_per_thread):
            store.save_question(QuestionItem(
                id=f"q-t{thread_idx}-i{i}",
                ticket=f"AGP-{thread_idx}",
                worker_name=f"Worker-{thread_idx}",
                question=f"Pytanie {i} z wątku {thread_idx}",
                state=STATE_PENDING_PLANNER,
            ))

    threads = [threading.Thread(target=worker_job, args=(t,)) for t in range(thread_count)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)

    all_saved = store.list_questions()
    assert len(all_saved) == thread_count * questions_per_thread
    store.close()


def test_agp134_purge_resolved_questions_preserves_active_and_recent() -> None:
    """AGP-134 (Wyrocznia d): usuwa tylko stare RESOLVED_*, nigdy aktywne stany ani świeże (< 24 h / < retention)."""
    store = QuestionStore(":memory:")
    now, day = 1_800_000_000.0, 86400.0
    rows = [
        ("q-old-human", STATE_RESOLVED_BY_HUMAN, 70.0),
        ("q-old-planner", STATE_RESOLVED_BY_PLANNER, 61.0),
        ("q-old-pending-human", STATE_PENDING_HUMAN, 120.0),
        ("q-old-pending-planner", STATE_PENDING_PLANNER, 120.0),
        ("q-old-consulting", STATE_CONSULTING, 120.0),
        ("q-fresh-planner", STATE_RESOLVED_BY_PLANNER, 10.0),
        ("q-12h-human", STATE_RESOLVED_BY_HUMAN, 0.5),
    ]
    for qid, state, age_days in rows:
        ts = now - age_days * day
        store.save_question(QuestionItem(id=qid, ticket="AGP-1", worker_name="W1", question=qid, state=state, created_at=ts, updated_at=ts))

    assert store.purge_resolved_questions(retention_days=60, now=now) == 2
    assert {item.id for item in store.list_questions()} == {
        "q-old-pending-human", "q-old-pending-planner", "q-old-consulting", "q-fresh-planner", "q-12h-human",
    }

    # Nawet retention_days=0 musi zawsze zachować co najmniej 24 h marginesu ochronnego.
    assert store.purge_resolved_questions(retention_days=0, now=now) == 1
    assert {item.id for item in store.list_questions()} == {
        "q-old-pending-human", "q-old-pending-planner", "q-old-consulting", "q-12h-human",
    }
    store.close()
