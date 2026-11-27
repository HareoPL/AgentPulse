"""Atomowe zapisy plików płotu zadania i backlogu przy odbiorze technicznym (AGP-174).

Łączy czyste przekształcenia tekstu z `src.domain.fences.receipt` z zapisem atomowym
`atomic_write_text` (zachowując propagację `PermissionError` i `ValueError`/`FileNotFoundError`).
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

from src.domain.fences.receipt import (
    format_odbiór_section,
    insert_backlog_in_fence_text,
    mark_backlog_ticket_closed_text,
    replace_receipt_section_text,
)
from src.io_utils import atomic_write_text


def ensure_backlog_in_task_fence(task_path: Path) -> bool:
    """Upewnia się, że docs/plans/backlog\\.md znajduje się w sekcji ## Dozwolone ścieżki płotu zadania."""
    if not task_path.is_file():
        return False
    updated_text = insert_backlog_in_fence_text(task_path.read_text(encoding="utf-8"))
    if updated_text is None:
        return False
    atomic_write_text(task_path, updated_text)
    return True


def write_task_signoff(
    task_path: Path,
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> None:
    """Zapisuje sekcję Odbiór do pliku zadania docs/tasks/<KLUCZ>-NNN.md przy użyciu zapisu atomowego."""
    if not (zmieniono.strip() and zmierzono.strip() and nie_uruchomiono.strip() and co_by_to_obaliło.strip()):
        raise ValueError("Wszystkie 4 pola odbioru są wymagane i nie mogą być puste.")

    if not task_path.is_file():
        raise FileNotFoundError(f"Plik zadania nie istnieje: {task_path}")

    text = task_path.read_text(encoding="utf-8")
    new_section = format_odbiór_section(zmieniono, zmierzono, nie_uruchomiono, co_by_to_obaliło)
    updated_text = replace_receipt_section_text(text, new_section)
    atomic_write_text(task_path, updated_text)
    ensure_backlog_in_task_fence(task_path)


def update_backlog(
    backlog_path: Path,
    ticket: str,
    commit_sha: str | None = None,
    date_str: str | None = None,
) -> bool:
    """Aktualizuje wiersz danego zadania w docs/plans/backlog.md dopisując **ZAMKNIĘTY YYYY-MM-DD**."""
    if not backlog_path.is_file():
        return False

    actual_date = date_str or datetime.now().strftime("%Y-%m-%d")
    updated_text, updated = mark_backlog_ticket_closed_text(
        backlog_path.read_text(encoding="utf-8"),
        ticket,
        actual_date,
        commit_sha,
    )
    if updated:
        atomic_write_text(backlog_path, updated_text)
    return updated
