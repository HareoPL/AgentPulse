"""Czysta struktura żądania odbioru technicznego zadania (AGP-173)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class SignoffRequest:
    """Niemutowalne parametry żądania odbioru (`signoff_task`) niezależne od portów `terminal` i `tracker`."""

    repo_path: Path
    ticket: str
    zmieniono: str
    zmierzono: str
    nie_uruchomiono: str
    co_by_to_obaliło: str
    second_brain_dir: Path | None = None
    date_str: str | None = None
