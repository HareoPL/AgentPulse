"""Moduł rejestru postępu procedury odbioru technicznego zadań (AGP-089).

Zapewnia wątkowo bezpieczne śledzenie etapów procedury signoff_task:
1. pre_check: Sprawdzenie stanu i tożsamości Gita
2. worktree_commit: Zapis sekcji Odbiór, backlogu i commit w worktree
3. git_merge: Scalenie gałęzi z gałęzią główną (main)
4. herdr_cleanup: Zamknięcie karty i procesu agenta w Herdr
5. worktree_remove: Usunięcie dedykowanego worktree i gałęzi
6. second_brain_sync: Synchronizacja notatki i commit w Second Brain

Zgodny z regułami DIP (protokół strukturalny), logowaniem logging i TTL cleanup.
"""

from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator, Protocol, Sequence

logger = logging.getLogger(__name__)

DEFAULT_SIGNOFF_TTL_SECONDS: float = 60.0

STEP_DEFINITIONS: list[tuple[str, str]] = [
    ("pre_check", "Sprawdzenie stanu i tożsamości Gita"),
    ("worktree_commit", "Zapis sekcji Odbiór, backlogu i commit w worktree"),
    ("git_merge", "Scalenie gałęzi z gałęzią główną (main)"),
    ("herdr_cleanup", "Zamknięcie karty i procesu agenta w Herdr"),
    ("worktree_remove", "Usunięcie dedykowanego worktree i gałęzi"),
    ("second_brain_sync", "Synchronizacja notatki i commit w Second Brain"),
]

LAUNCH_STEP_DEFINITIONS: list[tuple[str, str]] = [
    ("clean_check", "Sprawdzenie czystości drzewa (demon)"),
    ("pre_check", "Płot, stan i zależności zadania"),
    ("slot", "Miejsce w limicie agentów"),
    ("workspace", "Gałąź i worktree zadania"),
    ("trust", "Zaufanie folderu dla CLI"),
    ("terminal", "Karta Herdr i uruchomienie CLI z promptem"),
]


class SignoffProgressTrackerPort(Protocol):
    """Protokół śledzenia postępu procedury odbioru technicznego zadania."""

    def start_signoff(self, repo: str, ticket: str) -> dict[str, Any]:
        """Inicjalizuje wpis postępu dla pary (repo, ticket)."""
        ...

    def start_step(self, repo: str, ticket: str, step_id: str) -> None:
        """Oznacza rozpoczęcie danego kroku."""
        ...

    def finish_step(
        self,
        repo: str,
        ticket: str,
        step_id: str,
        status: str = "done",
        error: str | None = None,
    ) -> None:
        """Zamyka krok ze wskazanym statusem (done, failed, skipped)."""
        ...

    def record_step(
        self,
        repo: str,
        ticket: str,
        step_id: str,
        status: str,
        duration_ms: float,
    ) -> None:
        """Zapisuje krok ze statusem i czasem zmierzonym poza rejestrem."""
        ...

    def finish_signoff(
        self,
        repo: str,
        ticket: str,
        status: str = "done",
        error: str | None = None,
        second_brain_committed: bool | None = None,
    ) -> None:
        """Kończy całą procedurę signoff i oznacza czas zakończenia."""
        ...

    def get_progress(self, repo: str, ticket: str) -> dict[str, Any] | None:
        """Zwraca migawkę postępu dla danego zadania lub None."""
        ...

    def cleanup_expired(self, now: float | None = None) -> int:
        """Czyści zakończone wpisy starsze niż TTL."""
        ...

    def running(self) -> list[tuple[str, str]]:
        """Zwraca listę par `(repo, ticket)` odbiorów będących w stanie `running`."""
        ...


class SignoffProgressTracker:
    """Wątkowo bezpieczny rejestr etapów procedury signoff z automatycznym TTL."""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_SIGNOFF_TTL_SECONDS,
        step_definitions: Sequence[tuple[str, str]] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._ttl_seconds = float(ttl_seconds)
        self._step_definitions: list[tuple[str, str]] = (
            list(step_definitions) if step_definitions is not None else list(STEP_DEFINITIONS)
        )
        self._entries: dict[tuple[str, str], dict[str, Any]] = {}

    def _make_empty_steps(self) -> list[dict[str, Any]]:
        return [
            {
                "id": sid,
                "label": label,
                "status": "pending",
                "duration_ms": 0.0,
                "error": None,
                "start_perf": 0.0,
            }
            for sid, label in self._step_definitions
        ]

    @staticmethod
    def _find_step(entry: dict[str, Any], step_id: str) -> dict[str, Any] | None:
        for step in entry["steps"]:
            if step["id"] == step_id:
                return step
        return None

    def start_signoff(self, repo: str, ticket: str) -> dict[str, Any]:
        """Rozpoczyna rejestrację nowej procedury odbioru."""
        with self._lock:
            self._cleanup_expired_locked()
            key = (repo, ticket)
            entry = {
                "repo": repo,
                "ticket": ticket,
                "status": "running",
                "current_step": None,
                "error": None,
                "second_brain_committed": None,
                "start_perf": time.perf_counter(),
                "started_at": time.time(),
                "finished_at": None,
                "finished_perf": None,
                "steps": self._make_empty_steps(),
            }
            self._entries[key] = entry
            return self._build_snapshot_locked(entry)

    def start_step(self, repo: str, ticket: str, step_id: str) -> None:
        """Oznacza krok jako running i zapamiętuje czas startu."""
        with self._lock:
            entry = self._entries.get((repo, ticket))
            if not entry:
                self.start_signoff(repo, ticket)
                entry = self._entries[(repo, ticket)]

            entry["current_step"] = step_id
            for step in entry["steps"]:
                if step["id"] == step_id:
                    step["status"] = "running"
                    step["start_perf"] = time.perf_counter()
                    break

    def finish_step(
        self,
        repo: str,
        ticket: str,
        step_id: str,
        status: str = "done",
        error: str | None = None,
    ) -> None:
        """Kończy dany krok, oblicza czas trwania w ms i zapisuje błąd."""
        with self._lock:
            entry = self._entries.get((repo, ticket))
            if not entry:
                return

            if entry.get("current_step") == step_id:
                entry["current_step"] = None

            for step in entry["steps"]:
                if step["id"] == step_id:
                    step["status"] = status
                    step["error"] = error
                    if step.get("start_perf"):
                        elapsed = (time.perf_counter() - step["start_perf"]) * 1000.0
                        step["duration_ms"] = round(elapsed, 1)
                    break

            if status == "failed":
                entry["status"] = "failed"
                entry["error"] = error or f"Błąd na etapie {step_id}"

    def skip_step(self, repo: str, ticket: str, step_id: str) -> None:
        """Oznacza krok jako pominięty (skipped)."""
        self.finish_step(repo, ticket, step_id, status="skipped")

    def record_step(
        self,
        repo: str,
        ticket: str,
        step_id: str,
        status: str,
        duration_ms: float,
    ) -> None:
        """Zapisuje krok ze statusem i czasem zmierzonym poza rejestrem (np. clean_check z demona)."""
        with self._lock:
            entry = self._entries.get((repo, ticket))
            if not entry:
                return
            if entry.get("current_step") == step_id:
                entry["current_step"] = None
            step = self._find_step(entry, step_id)
            if step is not None:
                step["status"] = status
                step["duration_ms"] = round(max(0.0, float(duration_ms)), 1)
                step["error"] = None

    def finish_signoff(
        self,
        repo: str,
        ticket: str,
        status: str = "done",
        error: str | None = None,
        second_brain_committed: bool | None = None,
    ) -> None:
        """Ustawia status końcowy procedury signoff i czas wygaśnięcia TTL."""
        with self._lock:
            entry = self._entries.get((repo, ticket))
            if not entry:
                return

            entry["current_step"] = None
            entry["status"] = status
            if error:
                entry["error"] = error
            if second_brain_committed is not None:
                entry["second_brain_committed"] = second_brain_committed

            entry["finished_at"] = time.time()
            entry["finished_perf"] = time.perf_counter()

    @contextmanager
    def step(self, repo: str, ticket: str, step_id: str) -> Iterator[None]:
        """Context manager do automatycznego mierzenia czasu i obsługi błędów kroku."""
        self.start_step(repo, ticket, step_id)
        try:
            yield
            self.finish_step(repo, ticket, step_id, status="done")
        except Exception as exc:
            err_msg = str(exc)
            self.finish_step(repo, ticket, step_id, status="failed", error=err_msg)
            self.finish_signoff(repo, ticket, status="failed", error=err_msg)
            raise

    def get_progress(self, repo: str, ticket: str) -> dict[str, Any] | None:
        """Zwraca migawkę postępu zadania z aktualnymi czasami trwania."""
        with self._lock:
            self._cleanup_expired_locked()
            entry = self._entries.get((repo, ticket))
            if not entry:
                return None
            return self._build_snapshot_locked(entry)

    def running(self) -> list[tuple[str, str]]:
        """Zwraca listę par `(repo, ticket)` dla trwających odbiorów w stanie `running`."""
        with self._lock:
            self._cleanup_expired_locked()
            return [
                (str(entry["repo"]), str(entry["ticket"]))
                for entry in self._entries.values()
                if entry.get("status") == "running"
            ]

    def _build_snapshot_locked(self, entry: dict[str, Any]) -> dict[str, Any]:
        now_perf = time.perf_counter()
        if entry["finished_perf"] is not None:
            total_duration_ms = (entry["finished_perf"] - entry["start_perf"]) * 1000.0
        else:
            total_duration_ms = (now_perf - entry["start_perf"]) * 1000.0

        steps_out = []
        for s in entry["steps"]:
            dur = s["duration_ms"]
            if s["status"] == "running" and s["start_perf"]:
                dur = round((now_perf - s["start_perf"]) * 1000.0, 1)
            steps_out.append(
                {
                    "id": s["id"],
                    "label": s["label"],
                    "status": s["status"],
                    "duration_ms": dur,
                    "error": s.get("error"),
                }
            )

        return {
            "status": entry["status"],
            "repo": entry["repo"],
            "ticket": entry["ticket"],
            "current_step": entry["current_step"],
            "total_duration_ms": round(total_duration_ms, 1),
            "error": entry["error"],
            "second_brain_committed": entry["second_brain_committed"],
            "steps": steps_out,
        }

    def cleanup_expired(self, now: float | None = None) -> int:
        """Czyści zakończone wpisy starsze niż TTL."""
        with self._lock:
            return self._cleanup_expired_locked(now)

    def _cleanup_expired_locked(self, now: float | None = None) -> int:
        curr = time.time() if now is None else now
        to_delete = [
            key
            for key, entry in self._entries.items()
            if entry.get("finished_at") is not None
            and (curr - entry["finished_at"]) >= self._ttl_seconds
        ]
        for key in to_delete:
            del self._entries[key]
        return len(to_delete)


_GLOBAL_TRACKER: SignoffProgressTracker | None = None
_GLOBAL_TRACKER_LOCK = threading.Lock()


def get_signoff_progress_tracker() -> SignoffProgressTracker:
    """Zwraca globalny singleton rejestru postępu signoff."""
    global _GLOBAL_TRACKER
    if _GLOBAL_TRACKER is None:
        with _GLOBAL_TRACKER_LOCK:
            if _GLOBAL_TRACKER is None:
                _GLOBAL_TRACKER = SignoffProgressTracker()
    return _GLOBAL_TRACKER


def reset_signoff_progress_tracker() -> None:
    """Resetuje stan globalnego rejestru (do użycia w testach)."""
    global _GLOBAL_TRACKER
    with _GLOBAL_TRACKER_LOCK:
        _GLOBAL_TRACKER = SignoffProgressTracker()


_GLOBAL_LAUNCH_TRACKER: SignoffProgressTracker | None = None
_GLOBAL_LAUNCH_TRACKER_LOCK = threading.Lock()


def get_launch_progress_tracker() -> SignoffProgressTracker:
    """Zwraca globalny singleton rejestru postępu startu zadania (AGP-167)."""
    global _GLOBAL_LAUNCH_TRACKER
    if _GLOBAL_LAUNCH_TRACKER is None:
        with _GLOBAL_LAUNCH_TRACKER_LOCK:
            if _GLOBAL_LAUNCH_TRACKER is None:
                _GLOBAL_LAUNCH_TRACKER = SignoffProgressTracker(step_definitions=LAUNCH_STEP_DEFINITIONS)
    return _GLOBAL_LAUNCH_TRACKER


def reset_launch_progress_tracker() -> None:
    """Resetuje stan globalnego rejestru postępu startu zadania (do użycia w testach)."""
    global _GLOBAL_LAUNCH_TRACKER
    with _GLOBAL_LAUNCH_TRACKER_LOCK:
        _GLOBAL_LAUNCH_TRACKER = SignoffProgressTracker(step_definitions=LAUNCH_STEP_DEFINITIONS)
