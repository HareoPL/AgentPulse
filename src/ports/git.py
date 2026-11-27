"""Port operacji Git (AGP-173).

Warstwa `ports`: wyłącznie kontrakty `typing.Protocol`, bez importów z `src`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class GitOpsPort(Protocol):
    """Port interfejsu operacji Git (odpowiednik interfejsów sterowników z C Embedded)."""

    def is_tree_clean(self, repo_path: Path) -> bool:
        """Sprawdza, czy drzewo robocze repozytorium jest czyste (brak niescommitowanych zmian)."""
        ...

    def create_worktree(self, repo_path: Path, branch: str, target_dir: Path, base_branch: str = "main") -> None:
        """Tworzy odizolowane drzewo robocze git worktree."""
        ...

    def remove_worktree(self, repo_path: Path, target_dir: Path) -> None:
        """Usuwa drzewo robocze git worktree."""
        ...
