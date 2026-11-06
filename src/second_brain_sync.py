"""Moduł synchronizacji i commitowania notatek profilu w Second Brain.

Realizuje wzorzec Hub-and-Spoke (AGP-019), dbając o aktualizację rejestru zadań
w notatce architektonicznej projektu (01_Projects/<repo>/README.md) oraz
automatyczny Git commit w repozytorium Second Brain.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from src.io_utils import atomic_write_text

logger = logging.getLogger("agentpulse.second_brain_sync")

SECOND_BRAIN_DIRNAME = "secound-brain"
WINDOWS_SECOND_BRAIN_DIR = r"C:\.Code\0_AI_Workspace\secound-brain"
CONTAINER_SECOND_BRAIN_DIR = "/workspace/secound-brain"
_DOS_DRIVE_RE = re.compile(r"^[A-Za-z]:([\\/]|$)")


def is_foreign_windows_path(raw: str, platform: str | None = None) -> bool:
    r"""Czy ścieżka w składni DOS/Windows trafiła na platformę POSIX (np. `C:\...` w kontenerze Linux).

    Na POSIX `Path("C:\x")` jest ścieżką względną o nazwie z dwukropkiem i ukośnikami —
    `mkdir(parents=True)` utworzyłby wtedy śmieciowy katalog w bieżącym katalogu roboczym.
    """
    plat = platform or sys.platform
    if plat == "win32":
        return False
    return bool(_DOS_DRIVE_RE.match(raw)) or "\\" in raw


def default_second_brain_dir(platform: str | None = None) -> Path:
    """Ostateczny fallback: punkt montowania kontenera na POSIX, ścieżka Właściciela wyłącznie na Windows."""
    plat = platform or sys.platform
    return Path(WINDOWS_SECOND_BRAIN_DIR if plat == "win32" else CONTAINER_SECOND_BRAIN_DIR)


def _sanitize(raw: Path | str | None, platform: str) -> Path | None:
    """Zwraca ścieżkę z wartości wejściowej albo None, gdy pusta lub w obcej składni DOS."""
    if raw is None or not str(raw).strip():
        return None
    text = str(raw).strip()
    if is_foreign_windows_path(text, platform):
        logger.warning("Odrzucono ścieżkę Second Brain w składni Windows na platformie %s: %s", platform, text)
        return None
    return Path(text)


def resolve_second_brain_dir(
    custom_path: Path | str | None = None,
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Wyznacza katalog Second Brain (AGP-030).

    Priorytety: jawny `custom_path` (rozstrzygający także, gdy katalog jeszcze nie istnieje —
    wywołujący wskazał go świadomie, np. izolowany katalog testowy; inaczej zapis cicho trafiłby
    do prawdziwego Second Brain) → `SECOND_BRAIN_DIR` → `${AGENTPULSE_WORKSPACE_ROOT}/secound-brain`
    → `/workspace/secound-brain` (tylko POSIX) → katalogi względne (`cwd`, rodzeństwo repozytorium)
    → fallback platformowy. Kandydaci od drugiego szczebla muszą istnieć. Ścieżki DOS na POSIX
    są odrzucane na każdym szczeblu.
    """
    plat = platform or sys.platform
    environ = os.environ if env is None else env

    explicit = _sanitize(custom_path, plat)
    if explicit is not None:
        return explicit.resolve()

    candidates: list[Path] = []
    env_dir = _sanitize(environ.get("SECOND_BRAIN_DIR"), plat)
    if env_dir is not None:
        candidates.append(env_dir)
    ws_root = _sanitize(environ.get("AGENTPULSE_WORKSPACE_ROOT"), plat)
    if ws_root is not None:
        candidates.append(ws_root / SECOND_BRAIN_DIRNAME)
    if plat != "win32":
        candidates.append(Path(CONTAINER_SECOND_BRAIN_DIR))
    candidates.append(Path.cwd() / SECOND_BRAIN_DIRNAME)
    candidates.append(Path(__file__).resolve().parents[2] / SECOND_BRAIN_DIRNAME)

    for candidate in candidates:
        if candidate.is_dir():
            return candidate.resolve()
    return default_second_brain_dir(plat)


# Zgodność wsteczna importów; wartość zależna od platformy, nigdy ścieżka DOS na POSIX.
DEFAULT_SECOND_BRAIN_DIR = default_second_brain_dir()


def update_second_brain(
    readme_path: Path,
    ticket: str,
    commit_sha: str,
    date_str: str | None = None,
) -> bool:
    """Aktualizuje profil w Second Brain zamieniając checkbox zadania na zamknięty.

    Wzorce:
    - [ ] `TICKET` -> - [x] `TICKET` (ZAMKNIĘTE YYYY-MM-DD, commit <SHA>)
    - [ ] **TICKET** -> - [x] **TICKET** (ZAMKNIĘTE YYYY-MM-DD, commit <SHA>)
    """
    if not readme_path.is_file():
        return False

    actual_date = date_str or datetime.now().strftime("%Y-%m-%d")
    text = readme_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    updated = False
    new_lines: list[str] = []

    closure_tag = f"(ZAMKNIĘTE {actual_date}, commit {commit_sha})"

    for line in lines:
        m = re.match(
            rf"^(\s*-\s*\[)[ xX](\]\s*)([`*]*{re.escape(ticket)}[`*]*)(.*)$",
            line,
        )
        if m:
            prefix_box = m.group(1)
            suffix_box = m.group(2)
            ticket_formatted = m.group(3)
            rest = m.group(4)

            rest_clean = re.sub(r"\s*\(ZAMKNIĘTE[^\)]*\)", "", rest)
            rest_clean = re.sub(r"\s*\*\([^\)]*ZAMKNIĘT[^\)]*\)\*", "", rest_clean)

            new_line = f"{prefix_box}x{suffix_box}{ticket_formatted} {closure_tag}{rest_clean}"
            new_lines.append(new_line)
            updated = True
        else:
            new_lines.append(line)

    if updated:
        atomic_write_text(readme_path, "\n".join(new_lines) + "\n")

    return updated


def commit_second_brain_sync(
    second_brain_dir: Path | str,
    readme_rel_path: str,
    ticket: str,
    repo_name: str,
) -> bool:
    """Wykonuje git commit w repozytorium Second Brain synchronizujący zamknięcie zadania."""
    sb_dir = Path(second_brain_dir).resolve()
    if not (sb_dir / ".git").is_dir():
        logger.info("Katalog %s nie jest repozytorium Gita, pomijam commit w Second Brain.", sb_dir)
        return False

    cmd_add = ["git", "-C", str(sb_dir), "add", str(readme_rel_path)]
    res_add = subprocess.run(
        cmd_add,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res_add.returncode != 0:
        err = (res_add.stderr or res_add.stdout or "").strip()
        logger.warning("Błąd git add w Second Brain (%s): %s", sb_dir, err)
        return False

    cmd_diff = ["git", "-C", str(sb_dir), "diff", "--staged", "--name-only"]
    res_diff = subprocess.run(
        cmd_diff,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    staged = (res_diff.stdout or "").strip()
    if not staged:
        logger.info("Brak zmian do scommitowania w Second Brain dla %s (%s).", ticket, sb_dir)
        return False

    commit_subject = f"docs(projects): synchronizacja odbioru zadania {ticket} w {repo_name}"
    commit_trailer = f"Refs: {ticket}"
    cmd_commit = ["git", "-C", str(sb_dir), "commit", "-m", commit_subject, "-m", commit_trailer]
    res_commit = subprocess.run(
        cmd_commit,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res_commit.returncode != 0:
        err = (res_commit.stderr or res_commit.stdout or "").strip()
        logger.warning("Błąd git commit w Second Brain (%s): %s", sb_dir, err)
        return False

    logger.info("Pomyślnie scommitowano synchronizację zadania %s w Second Brain (%s).", ticket, sb_dir)
    return True
