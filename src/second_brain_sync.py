"""Moduł synchronizacji i commitowania notatek profilu w Second Brain.

Realizuje wzorzec Hub-and-Spoke (AGP-019), dbając o aktualizację rejestru zadań
w notatce architektonicznej projektu (01_Projects/<repo>/README.md) oraz
automatyczny Git commit w repozytorium Second Brain.
"""
from __future__ import annotations

import logging
import re
import subprocess
from datetime import datetime
from pathlib import Path

from src.io_utils import atomic_write_text

logger = logging.getLogger("agentpulse.second_brain_sync")

DEFAULT_SECOND_BRAIN_DIR = Path(r"C:\.Code\0_AI_Workspace\secound-brain")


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
