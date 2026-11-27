"""Port terminala zadania (AGP-039, AGP-173).

Warstwa `ports`: wyłącznie kontrakty `typing.Protocol`, bez importów z `src`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol


class TerminalPort(Protocol):
    """Port terminala zadania (AGP-039); implementacja: `src.terminal_bridge.HerdrTaskTerminalPort`."""

    def close_task_terminal(self, ticket: str, worktree_path: Path | None) -> bool:
        """Zamyka kartę terminala powiązaną z zadaniem; zwraca True, gdy zamknięto."""
        ...
