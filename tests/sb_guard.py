"""Izolacja i strażnik prawdziwego Second Brain podczas testów (AGP-091).

Incydent AGP-090: w Docker Appliance `SECOND_BRAIN_DIR` jest ustawione na stałe, więc warunkowa
izolacja nic nie robiła, a archiwizacja w testach dopisywała `demo_repo` do prawdziwego
`04_Archive/`. Ten moduł (a) bezwarunkowo kieruje `SECOND_BRAIN_DIR` na istniejący katalog tymczasowy
i (b) porównuje `git status` prawdziwego Second Brain na początku i końcu sesji testów.
"""
from __future__ import annotations

import logging
import os
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

logger = logging.getLogger("agentpulse.tests.sb_guard")

GUARD_ENV = "AGENTPULSE_SB_GUARD"
ISOLATED_DIRNAME = "second-brain-isolated"
GIT_TIMEOUT_S = 30
FOREIGN_CHANGE_HINT = (
    "zmiany mogły pochodzić z innego procesu (synchronizacja odbioru, commit Planisty); "
    f"przy pracy równoległej wyłącz strażnika przez {GUARD_ENV}=0"
)


def isolate_second_brain(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Kieruje `SECOND_BRAIN_DIR` na istniejący katalog w `tmp_path`, niezależnie od środowiska.

    Katalog musi istnieć: resolver przyjmuje `SECOND_BRAIN_DIR` tylko dla istniejącego katalogu,
    inaczej spada na `AGENTPULSE_WORKSPACE_ROOT/secound-brain` i `/workspace/secound-brain`.
    """
    isolated = tmp_path / ISOLATED_DIRNAME
    isolated.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(isolated))
    return isolated


def is_guard_enabled(environ: dict[str, str] | None = None) -> bool:
    """Strażnik jest domyślnie włączony; `AGENTPULSE_SB_GUARD=0` go wyłącza."""
    env = os.environ if environ is None else environ
    return env.get(GUARD_ENV, "1").strip() != "0"


def is_git_repo(path: Path) -> bool:
    """Prawda, gdy `path` jest katalogiem roboczym repozytorium git."""
    if not path.is_dir():
        return False
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--is-inside-work-tree"],
            capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("sb_guard: git niedostępny dla %s (%s)", path, exc)
        return False
    return result.returncode == 0 and result.stdout.strip() == "true"


def snapshot(path: Path) -> frozenset[str]:
    """Migawka `git status --porcelain` bez blokady indeksu (tylko odczyt)."""
    result = subprocess.run(
        ["git", "--no-optional-locks", "-C", str(path), "status", "--porcelain", "--untracked-files=all"],
        capture_output=True, text=True, timeout=GIT_TIMEOUT_S, check=True,
    )
    return frozenset(line for line in result.stdout.splitlines() if line.strip())


def diff(before: frozenset[str], after: frozenset[str]) -> list[str]:
    """Wpisy statusu, które pojawiły się albo zmieniły po sesji (posortowane)."""
    return sorted(after - before)


def start_guard(resolve: Callable[[], Path]) -> tuple[Path, frozenset[str]] | None:
    """Wyznacza prawdziwy Second Brain i robi pierwszą migawkę; `None` ⇒ strażnik wyłączony."""
    if not is_guard_enabled():
        logger.info("sb_guard: wyłączony przez %s=0", GUARD_ENV)
        return None
    real_sb = Path(resolve())
    if not is_git_repo(real_sb):
        logger.info("sb_guard: wyłączony — %s nie istnieje albo nie jest repozytorium git", real_sb)
        return None
    try:
        return real_sb, snapshot(real_sb)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("sb_guard: wyłączony — migawka %s nieudana (%s)", real_sb, exc)
        return None


def finish_message(real_sb: Path, changed: list[str]) -> str:
    """Komunikat błędu sesji z listą nowych/zmienionych ścieżek."""
    lines = "\n".join(f"  {entry}" for entry in changed)
    return (
        f"sb_guard: sesja testów zmieniła prawdziwy Second Brain {real_sb}:\n{lines}\n"
        f"Uwaga: {FOREIGN_CHANGE_HINT}."
    )
