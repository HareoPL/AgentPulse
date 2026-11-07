"""Moduł czystej logiki domenowej parsowania i walidacji plików płotów (docs/tasks/*.md).

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Czysta domena i niezmienne struktury danych (@dataclass(frozen=True))
- Bezpieczny zapis atomowy (atomic_write_text)
- Logowanie przez logging zamiast print
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from src.io_utils import atomic_write_text
from src.scanner import (
    extract_task_dependencies,
    extract_task_role,
    has_implementation_commits,
    scan_task_branches,
    scan_tasks,
)

logger = logging.getLogger("agentpulse.fence_parser")


@dataclass(frozen=True)
class TaskReceipt:
    """Niemutowalna sekcja Odbiór w płocie zadania."""

    zmieniono: str
    zmierzono: str
    nie_uruchomiono: str
    co_by_to_obaliło: str


def format_odbiór_section(
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> str:
    """Formatuje standardową sekcję Odbiór zgodnie z wytycznymi Standardu 1.8.5."""
    return (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        f"- zmieniono: {zmieniono.strip()}\n"
        f"- zmierzono: {zmierzono.strip()}\n"
        f"- nie uruchomiono: {nie_uruchomiono.strip()}\n"
        f"- co by to obaliło: {co_by_to_obaliło.strip()}\n"
    )


def parse_task_file(task_path: Path, repo_path: Path | None = None) -> dict[str, Any]:
    """Ekstrahuje metadane, płot, zawartość oraz sekcję Odbiór z pliku zadania markdown."""
    if not task_path.is_file():
        raise FileNotFoundError(f"Nie znaleziono pliku zadania: {task_path}")

    text = task_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    header = lines[0] if lines else ""
    m_ticket = re.search(r"(AGP-\d+|[A-Z][A-Z0-9]+-\d+)", header)
    ticket = m_ticket.group(1) if m_ticket else task_path.stem

    title = header
    if "—" in header:
        title = header.split("—", 1)[1].strip()
    elif "-" in header:
        title = header.split("-", 1)[1].strip()

    # Ekstrakcja dozwolonych ścieżek
    allowed_paths: list[str] = []
    in_fence = False
    for line in lines:
        if line.startswith("## Dozwolone ścieżki"):
            in_fence = True
            continue
        if in_fence and line.startswith("## "):
            in_fence = False
            continue
        if in_fence and line.strip().startswith("- "):
            p = line.strip()[2:].strip().strip("`")
            if p:
                allowed_paths.append(p)

    # Ekstrakcja sekcji odbioru
    receipt: dict[str, str] = {
        "zmieniono": "",
        "zmierzono": "",
        "nie_uruchomiono": "",
        "co_by_to_obaliło": "",
    }
    odbiór_match = re.search(
        r"## Odbiór\s*(?:\([^)]+\))?\s*\r?\n((?:[ \t]*- [^\r\n]+\r?\n?)+)",
        text,
        re.MULTILINE,
    )
    if odbiór_match:
        for l in odbiór_match.group(1).splitlines():
            l_strip = l.strip()
            if m := re.match(r"^-\s*zmieniono:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["zmieniono"] = m.group(1).strip()
            elif m := re.match(r"^-\s*zmierzono:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["zmierzono"] = m.group(1).strip()
            elif m := re.match(r"^-\s*nie\s*uruchomiono:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["nie_uruchomiono"] = m.group(1).strip()
            elif m := re.match(r"^-\s*co\s*by\s*to\s*obaliło:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["co_by_to_obaliło"] = m.group(1).strip()

    is_closed_by_receipt = (
        len(receipt["zmieniono"].strip()) >= 5 and len(receipt["zmierzono"].strip()) >= 5
    )

    target_repo = repo_path
    task_tree_root = task_path.parents[2] if len(task_path.parents) >= 3 else None
    if not target_repo and task_tree_root is not None:
        if (task_tree_root / ".git").exists() or (task_tree_root / "docs" / "plans" / "backlog.md").is_file():
            target_repo = task_tree_root

    role = extract_task_role(text, allowed_paths)
    depends_on = extract_task_dependencies(text)
    is_blocked = False
    blocked_by: list[str] = []
    has_cycle = False
    path_conflicts: list[str] = []
    worktree_path: str | None = None
    found: dict[str, Any] | None = None

    if target_repo and target_repo.is_dir():
        try:
            repo_tasks = scan_tasks(target_repo)
            found = next((t for t in repo_tasks if t["ticket"] == ticket), None)
            if found:
                is_blocked = bool(found.get("is_blocked", False))
                blocked_by = list(found.get("blocked_by", []))
                has_cycle = bool(found.get("has_dependency_cycle", False))
                path_conflicts = list(found.get("path_conflicts_with", []))
                worktree_path = found.get("worktree_path")
        except Exception:
            pass

    # Sprawdzenie zamknięcia w docs/plans/backlog.md (z wyniku pamięci lub fallbacku plikowego)
    is_closed_in_backlog = bool(found and found.get("status") == "CLOSED")
    backlog_roots: list[Path] = []
    if task_tree_root is not None and (not target_repo or task_tree_root.resolve() != target_repo.resolve()):
        backlog_roots.append(task_tree_root)
    if found is None and target_repo is not None:
        backlog_roots.append(target_repo)
    for b_root in backlog_roots:
        backlog_path = b_root / "docs" / "plans" / "backlog.md"
        if backlog_path.is_file():
            backlog_text = backlog_path.read_text(encoding="utf-8")
            if re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|[^\n]*\*\*ZAMKNIĘT", backlog_text, re.IGNORECASE):
                is_closed_in_backlog = True
                break

    is_closed = is_closed_in_backlog or is_closed_by_receipt

    if is_closed:
        status = "CLOSED"
        path_conflicts = []
    elif found and "status" in found:
        status = found["status"]
    else:
        has_impl_commits = False
        is_in_branch_or_wt = bool(worktree_path)
        if target_repo and target_repo.is_dir():
            has_impl_commits = has_implementation_commits(target_repo, ticket)
            if not is_in_branch_or_wt:
                try:
                    is_in_branch_or_wt = ticket in scan_task_branches(target_repo)
                except Exception:
                    pass

        if has_impl_commits:
            status = "READY_FOR_REVIEW"
        elif is_in_branch_or_wt:
            status = "IN_PROGRESS"
        else:
            status = "FENCED"

    return {
        "ticket": ticket,
        "title": title,
        "status": status,
        "role": role,
        "allowed_paths": allowed_paths,
        "depends_on": depends_on,
        "is_blocked": is_blocked,
        "blocked_by": blocked_by,
        "has_dependency_cycle": has_cycle,
        "path_conflicts_with": path_conflicts,
        "worktree_path": worktree_path,
        "receipt": receipt,
        "content": text,
    }


def ensure_backlog_in_task_fence(task_path: Path) -> bool:
    """Upewnia się, że docs/plans/backlog\\.md znajduje się w sekcji ## Dozwolone ścieżki płotu zadania."""
    if not task_path.is_file():
        return False
    text = task_path.read_text(encoding="utf-8")
    if re.search(r"-\s*`[^`]*backlog[^`]*`", text):
        return False
    m = re.search(r"^## Dozwolone ścieżki\s*$", text, re.MULTILINE)
    if not m:
        return False
    insert_pos = m.end()
    updated_text = text[:insert_pos] + "\n- `docs/plans/backlog\\.md`" + text[insert_pos:]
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

    odbiór_pattern = re.compile(r"## Odbiór\s*(?:\([^)]+\))?\s*\n(?:[ \t]*- [^\n]*\n*)*", re.MULTILINE)
    if odbiór_pattern.search(text):
        updated_text = odbiór_pattern.sub(lambda _: new_section, text)
    else:
        updated_text = text.rstrip() + "\n\n" + new_section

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
    text = backlog_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    updated = False
    new_lines: list[str] = []

    badge = f"**ZAMKNIĘTY {actual_date}** (commit {commit_sha})" if commit_sha else f"**ZAMKNIĘTY {actual_date}**"

    for line in lines:
        if "|" in line and re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|", line):
            parts = line.split("|")
            if len(parts) >= 5:
                crit = parts[4].strip()
                if "**ZAMKNIĘT" in crit.upper():
                    new_crit = re.sub(
                        r"\*\*ZAMKNIĘT[^*]*\*\*(?:\s*\(commit\s+[0-9a-fA-F]+\))?",
                        badge,
                        crit,
                        flags=re.IGNORECASE,
                    )
                else:
                    new_crit = f"{badge} — {crit}"
                parts[4] = f" {new_crit} "
                line = "|".join(parts)
                updated = True
        new_lines.append(line)

    if updated:
        atomic_write_text(backlog_path, "\n".join(new_lines) + "\n")

    return updated
