"""Testy jednostkowe modułu rejestru postępu procedury odbioru (AGP-089).

Wyrocznia:
- test_signoff_progress_lifecycle: inicjalizacja kroków, zmiana stanu na running, done i pomiar czasów.
- test_signoff_progress_thread_safety: równoległe aktualizacje i odczyty z wielu wątków bez błędów współbieżności.
- test_signoff_progress_ttl_cleanup: czyszczenie starych wpisów po upływie czasu życia.
"""

from __future__ import annotations

import concurrent.futures
import time

import pytest

from src.signoff_progress import (
    STEP_DEFINITIONS,
    SignoffProgressTracker,
    get_signoff_progress_tracker,
    reset_signoff_progress_tracker,
)


def test_signoff_progress_lifecycle() -> None:
    """Weryfikuje cykl życia postępu odbioru: init -> start step -> finish step -> done."""
    tracker = SignoffProgressTracker(ttl_seconds=10.0)
    repo = "AgentPulse"
    ticket = "AGP-089"

    # 1. Start signoff
    init_res = tracker.start_signoff(repo, ticket)
    assert init_res["status"] == "running"
    assert init_res["repo"] == repo
    assert init_res["ticket"] == ticket
    assert len(init_res["steps"]) == len(STEP_DEFINITIONS)
    assert all(s["status"] == "pending" for s in init_res["steps"])

    # 2. Start pierwszego kroku
    tracker.start_step(repo, ticket, "pre_check")
    snap1 = tracker.get_progress(repo, ticket)
    assert snap1 is not None
    assert snap1["current_step"] == "pre_check"
    step_pre = next(s for s in snap1["steps"] if s["id"] == "pre_check")
    assert step_pre["status"] == "running"

    time.sleep(0.02)

    # 3. Zakończenie kroku
    tracker.finish_step(repo, ticket, "pre_check", status="done")
    snap2 = tracker.get_progress(repo, ticket)
    assert snap2 is not None
    assert snap2["current_step"] is None
    step_pre_done = next(s for s in snap2["steps"] if s["id"] == "pre_check")
    assert step_pre_done["status"] == "done"
    assert step_pre_done["duration_ms"] >= 15.0

    # 4. Użycie context managera dla worktree_commit
    with tracker.step(repo, ticket, "worktree_commit"):
        time.sleep(0.01)

    snap3 = tracker.get_progress(repo, ticket)
    assert snap3 is not None
    step_wt = next(s for s in snap3["steps"] if s["id"] == "worktree_commit")
    assert step_wt["status"] == "done"
    assert step_wt["duration_ms"] >= 8.0

    # 5. Zakończenie całego procesu
    tracker.finish_signoff(repo, ticket, status="done", second_brain_committed=True)
    snap4 = tracker.get_progress(repo, ticket)
    assert snap4 is not None
    assert snap4["status"] == "done"
    assert snap4["second_brain_committed"] is True
    assert snap4["total_duration_ms"] >= 20.0


def test_signoff_progress_thread_safety() -> None:
    """Weryfikuje bezpieczne równoległe zapisy i odczyty z wielu wątków."""
    tracker = SignoffProgressTracker(ttl_seconds=60.0)
    repo = "MultiThreadRepo"

    def worker(idx: int) -> None:
        t = f"AGP-{100 + idx}"
        tracker.start_signoff(repo, t)
        for sid, _ in STEP_DEFINITIONS:
            tracker.start_step(repo, t, sid)
            _ = tracker.get_progress(repo, t)
            tracker.finish_step(repo, t, sid, status="done")
        tracker.finish_signoff(repo, t, status="done")

    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
        futures = [executor.submit(worker, i) for i in range(20)]
        concurrent.futures.wait(futures)
        for f in futures:
            assert f.exception() is None

    # Weryfikacja że każdy wpis istnieje i jest poprawnie ukończony
    for i in range(20):
        t = f"AGP-{100 + i}"
        prog = tracker.get_progress(repo, t)
        assert prog is not None
        assert prog["status"] == "done"
        assert all(s["status"] == "done" for s in prog["steps"])


def test_signoff_progress_ttl_cleanup() -> None:
    """Weryfikuje automatyczne usuwanie zakończonych wpisów po upływie TTL."""
    tracker = SignoffProgressTracker(ttl_seconds=0.1)
    repo = "TtlRepo"
    t1 = "AGP-001"
    t2 = "AGP-002"

    tracker.start_signoff(repo, t1)
    tracker.finish_signoff(repo, t1, status="done")

    tracker.start_signoff(repo, t2)
    # t2 pozostaje running (nie zakończone, finished_at is None)

    # Bezpośrednio po zakończeniu: t1 nadal jest dostępne
    assert tracker.get_progress(repo, t1) is not None
    assert tracker.get_progress(repo, t2) is not None

    # Po upływie TTL
    time.sleep(0.15)

    # get_progress automatycznie wywołuje cleanup_expired
    assert tracker.get_progress(repo, t1) is None
    # t2 jako wciąż działające NIE może zostać usunięte
    assert tracker.get_progress(repo, t2) is not None


def test_signoff_progress_error_handling() -> None:
    """Weryfikuje obsługę błędów w context managerze step."""
    tracker = SignoffProgressTracker()
    repo = "ErrorRepo"
    ticket = "AGP-500"

    tracker.start_signoff(repo, ticket)
    with pytest.raises(RuntimeError, match="Symulowany błąd Gita"):
        with tracker.step(repo, ticket, "git_merge"):
            raise RuntimeError("Symulowany błąd Gita")

    prog = tracker.get_progress(repo, ticket)
    assert prog is not None
    assert prog["status"] == "failed"
    assert "Symulowany błąd Gita" in (prog["error"] or "")
    step_merge = next(s for s in prog["steps"] if s["id"] == "git_merge")
    assert step_merge["status"] == "failed"
    assert "Symulowany błąd Gita" in (step_merge["error"] or "")


def test_global_singleton_reset() -> None:
    """Weryfikuje poprawne działanie globalnego rejestru."""
    reset_signoff_progress_tracker()
    tracker1 = get_signoff_progress_tracker()
    tracker2 = get_signoff_progress_tracker()
    assert tracker1 is tracker2

    tracker1.start_signoff("R", "AGP-999")
    assert tracker2.get_progress("R", "AGP-999") is not None

    reset_signoff_progress_tracker()
    tracker3 = get_signoff_progress_tracker()
    assert tracker3 is not tracker1
    assert tracker3.get_progress("R", "AGP-999") is None


def test_running_returns_only_active_signoffs() -> None:
    """AGP-135: `running()` zwraca wyłącznie pary `(repo, ticket)` ze statusem `running`."""
    tracker = SignoffProgressTracker(ttl_seconds=60.0)
    assert tracker.running() == []

    tracker.start_signoff("AgentPulse", "AGP-135")
    tracker.start_signoff("OtherRepo", "OTH-001")
    assert set(tracker.running()) == {("AgentPulse", "AGP-135"), ("OtherRepo", "OTH-001")}

    tracker.finish_signoff("OtherRepo", "OTH-001", status="done")
    assert tracker.running() == [("AgentPulse", "AGP-135")]

    tracker.finish_signoff("AgentPulse", "AGP-135", status="failed", error="błąd")
    assert tracker.running() == []
