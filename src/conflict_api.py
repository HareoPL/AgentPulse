"""Moduł REST API dla wizualnego rozwiązywania konfliktów scalania i rebase (AGP-085).

Standard Second Brain:
- SRP: wydzielona obsługa inspekcji, edycji, zapisu i kontynuacji rebase dla worktree zadania.
- Granulacja: moduł zwięzły (<350 linii kodu).
- Odporność: atomowy zapis przez `atomic_write_text`, ochrona przed path traversal, deterministyczny rebase --continue.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from src.git_ops import (
    abort_rebase,
    detect_base_branch,
    find_task_branch,
    get_conflicted_files,
    is_rebase_in_progress,
    resolve_task_worktree,
    run_git_write,
)
from src.io_utils import atomic_write_text

logger = logging.getLogger("agentpulse.conflict_api")

CONFLICT_START_RE = re.compile(r"^<{7}\s*(.*)$", re.MULTILINE)
CONFLICT_MID_RE = re.compile(r"^={7}\s*$", re.MULTILINE)
CONFLICT_END_RE = re.compile(r"^>{7}\s*(.*)$", re.MULTILINE)


def count_conflict_markers(text: str) -> int:
    """Zwraca liczbę wystąpień markerów początku konfliktu `<<<<<<<`."""
    return len(CONFLICT_START_RE.findall(text))


def parse_conflict_blocks(text: str) -> list[dict[str, Any]]:
    """Wyodrębnia bloki konfliktu (HEAD vs Incoming) z tekstu pliku wraz z pozycjami linii."""
    lines = text.splitlines(keepends=True)
    blocks: list[dict[str, Any]] = []

    in_conflict = False
    in_incoming = False
    start_line = 0
    current_lines: list[str] = []
    incoming_lines: list[str] = []
    current_marker = ""
    incoming_marker = ""

    for idx, line in enumerate(lines, start=1):
        stripped = line.rstrip("\r\n")
        if not in_conflict:
            m_start = CONFLICT_START_RE.match(stripped)
            if m_start:
                in_conflict = True
                in_incoming = False
                start_line = idx
                current_marker = m_start.group(1).strip()
                current_lines = []
                incoming_lines = []
        elif not in_incoming:
            if CONFLICT_MID_RE.match(stripped):
                in_incoming = True
            else:
                current_lines.append(line)
        else:
            m_end = CONFLICT_END_RE.match(stripped)
            if m_end:
                incoming_marker = m_end.group(1).strip()
                blocks.append(
                    {
                        "id": len(blocks) + 1,
                        "start_line": start_line,
                        "end_line": idx,
                        "current_marker": current_marker,
                        "incoming_marker": incoming_marker,
                        "current_change": "".join(current_lines),
                        "incoming_change": "".join(incoming_lines),
                    }
                )
                in_conflict = False
                in_incoming = False
            else:
                incoming_lines.append(line)

    return blocks


def handle_conflicts_api(
    repo_id: str,
    ticket: str,
    action: str | None,
    method: str,
    query: dict[str, str],
    body: dict[str, Any] | None,
    main_repo: Path,
) -> tuple[int, dict[str, Any]]:
    """Obsługuje zapytania REST do /api/tasks/{repo_id}/{ticket}/conflicts/*."""
    task_worktree = resolve_task_worktree(main_repo, ticket)
    if task_worktree is None or not task_worktree.is_dir():
        # Fallback na katalog konwencyjny worktree
        fallback_wt = main_repo.parent / ".worktrees" / f"{main_repo.name}-{ticket}"
        if fallback_wt.is_dir():
            task_worktree = fallback_wt
        else:
            logger.warning("Nie znaleziono aktywnego worktree dla zadania %s w %s", ticket, main_repo.name)
            return 404, {
                "status": "error",
                "message": f"Nie znaleziono aktywnego drzewa roboczego (worktree) dla zadania {ticket}.",
            }

    base_branch = detect_base_branch(main_repo)
    task_branch = find_task_branch(main_repo, ticket)

    # 1. POST /conflicts/prepare — inicjacja stanu rebase z markerami
    if (action == "prepare" or action is None) and method == "POST":
        if not is_rebase_in_progress(task_worktree):
            res_rb = run_git_write(task_worktree, ["rebase", base_branch])
            if res_rb.returncode == 0 and not is_rebase_in_progress(task_worktree):
                return 200, {
                    "status": "ok",
                    "rebased": True,
                    "conflicted_files": [],
                    "base_branch": base_branch,
                    "task_branch": task_branch or "",
                    "message": "Gałąź nie wymaga rozwiązywania konfliktów (czysty rebase).",
                }

        conflicts = [c.replace("\\", "/") for c in get_conflicted_files(task_worktree)]
        return 200, {
            "status": "conflict" if conflicts else "ok",
            "rebased": False,
            "conflicted_files": conflicts,
            "base_branch": base_branch,
            "task_branch": task_branch or "",
            "message": f"Wykryto {len(conflicts)} skonfliktowanych plików." if conflicts else "Brak konfliktów.",
        }

    # 2. GET /conflicts/file?path=<path> — odczyt pliku i bloków
    if action == "file" and method == "GET":
        rel_path = query.get("path", "").strip()
        if not rel_path:
            return 400, {"status": "error", "message": "Brak wymaganego parametru query 'path'."}

        target_file = (task_worktree / rel_path).resolve()
        try:
            target_file.relative_to(task_worktree.resolve())
        except ValueError:
            return 403, {"status": "error", "message": "Niedozwolona ścieżka pliku (poza worktree)."}

        if not target_file.is_file():
            return 404, {"status": "error", "message": f"Plik '{rel_path}' nie istnieje w worktree."}

        try:
            content = target_file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return 415, {"status": "error", "message": "Plik binarny nie jest obsługiwany przez edytor tekstu."}

        blocks = parse_conflict_blocks(content)
        markers_count = count_conflict_markers(content)
        return 200, {
            "status": "ok",
            "path": rel_path.replace("\\", "/"),
            "content": content,
            "conflicts": blocks,
            "remaining_markers_count": markers_count,
        }

    # 3. POST /conflicts/file — zapis pliku
    if action == "file" and method == "POST":
        body_data = body or {}
        rel_path = str(body_data.get("path", "")).strip()
        new_content = body_data.get("content")
        if not rel_path or new_content is None:
            return 400, {"status": "error", "message": "Wymagane pola 'path' oraz 'content' w ciele zapytania."}

        target_file = (task_worktree / rel_path).resolve()
        try:
            target_file.relative_to(task_worktree.resolve())
        except ValueError:
            return 403, {"status": "error", "message": "Niedozwolona ścieżka pliku (poza worktree)."}

        atomic_write_text(target_file, str(new_content))
        remaining = count_conflict_markers(str(new_content))

        # Jeśli brak markerów konfliktu, automatycznie oznacz jako git add
        if remaining == 0:
            run_git_write(task_worktree, ["add", rel_path])

        return 200, {
            "status": "ok",
            "path": rel_path.replace("\\", "/"),
            "remaining_markers_count": remaining,
            "staged": remaining == 0,
        }

    # 4. POST /conflicts/continue — git add i rebase --continue
    if action == "continue" and method == "POST":
        conflicts = [c.replace("\\", "/") for c in get_conflicted_files(task_worktree)]
        for f in conflicts:
            f_path = task_worktree / f
            if f_path.is_file():
                content = f_path.read_text(encoding="utf-8", errors="replace")
                rem = count_conflict_markers(content)
                if rem > 0:
                    return 400, {
                        "status": "error",
                        "message": f"Plik '{f}' wciąż zawiera {rem} nierozwiązanych markerów konfliktu.",
                        "conflicted_file": f,
                        "remaining_markers_count": rem,
                    }
                run_git_write(task_worktree, ["add", f])

        res_cont = run_git_write(
            task_worktree,
            ["-c", "core.editor=true", "rebase", "--continue"],
            extra_env={"GIT_EDITOR": "true"},
        )

        if not is_rebase_in_progress(task_worktree):
            if res_cont.returncode == 0:
                return 200, {
                    "status": "ok",
                    "rebased": True,
                    "conflicted_files": [],
                    "message": "Rebase zakończony sukcesem. Gałąź zsynchronizowana.",
                }
            out = (res_cont.stderr or "") + (res_cont.stdout or "")
            if "git rebase --skip" in out or "did you forget to use 'git add'" in out:
                run_git_write(task_worktree, ["rebase", "--skip"])
                if not is_rebase_in_progress(task_worktree):
                    return 200, {
                        "status": "ok",
                        "rebased": True,
                        "conflicted_files": [],
                        "message": "Rebase zakończony sukcesem (pominięto pusty commit).",
                    }

        new_conflicts = [c.replace("\\", "/") for c in get_conflicted_files(task_worktree)]
        return 200, {
            "status": "conflict",
            "rebased": False,
            "conflicted_files": new_conflicts,
            "message": f"Kolejny commit wymaga rozwiązania konfliktów: {', '.join(new_conflicts)}",
        }

    # 5. POST /conflicts/abort — git rebase --abort
    if action == "abort" and method == "POST":
        if is_rebase_in_progress(task_worktree):
            abort_rebase(task_worktree)
        return 200, {"status": "ok", "message": "Operacja rebase została wycofana."}

    return 404, {"status": "error", "message": f"Nieznana akcja konfliktów: {action}"}
