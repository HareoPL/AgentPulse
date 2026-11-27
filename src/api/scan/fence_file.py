"""Orkiestracja odczytu pojedynczego pliku płotu zadania z kontekstem skanu i gita (AGP-174)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.fence_commits import uncommitted_fences
from src.adapters.scan.git_reads import scan_task_branches
from src.api.scan.commit_map import scan_commit_ticket_map
from src.api.scan.tasks import scan_tasks
from src.api.scan.verifier import resolve_verifier_kind
from src.domain.backlog_row import is_ticket_closed
from src.domain.fences.paths import extract_allowed_paths, parse_fence_header
from src.domain.fences.receipt import extract_receipt, is_receipt_filled
from src.domain.fences.roles import _role_from_paths, parse_task_roles
from src.domain.fences.status import StatusSignals, summarize_verification, task_status
from src.task_dependencies import parse_dependencies

logger = logging.getLogger("agentpulse.fence_parser")


@dataclass(frozen=True)
class _StatusInputs:
    ticket: str
    has_verifier: bool
    is_closed: bool
    fence_committed: bool
    worktree_path: str | None


def _is_closed_in_backlog(root: Path, ticket: str) -> bool:
    """Sprawdza zamknięcie w kolumnie statusu wiersza ticketu w `docs/plans/backlog.md` katalogu `root`."""
    backlog_path = root / "docs" / "plans" / "backlog.md"
    if not backlog_path.is_file():
        return False
    return is_ticket_closed(backlog_path.read_text(encoding="utf-8"), ticket)


def _resolve_fence_committed(target_repo: Path | None, task_path: Path) -> bool:
    """Sprawdza zacommitowanie pojedynczego płotu w gałęzi bazowej; brak `.git` daje `True` bez wywołania adaptera."""
    if target_repo is None or not target_repo.is_dir() or not (target_repo / ".git").exists():
        return True
    uncommitted = uncommitted_fences(target_repo, [task_path])
    return uncommitted is not None and task_path.name not in uncommitted


def _fallback_status(
    target_repo: Path,
    ticket: str,
    has_verifier: bool,
    worktree_path: str | None,
    *,
    fence_committed: bool | None = None,
) -> tuple[str, int]:
    """Status dla płotu bez wpisu w pamięci skanu — te same flagi git co skaner, ta sama funkcja statusu."""
    if fence_committed is None:
        fence_committed = _resolve_fence_committed(target_repo, target_repo / "docs" / "tasks" / f"{ticket}.md")
    flags = scan_commit_ticket_map(target_repo).get(ticket.upper())
    in_branch = bool(worktree_path)
    if not in_branch:
        try:
            in_branch = ticket in scan_task_branches(target_repo)
        except Exception as exc:
            logger.debug("Brak listy gałęzi zadań w %s: %s", target_repo, exc)
    status = task_status(
        StatusSignals(
            is_closed=False,
            has_fence=True,
            has_verifier=has_verifier,
            commit_flags=flags,
            is_in_branch_or_worktree=in_branch,
            fence_committed=fence_committed,
        )
    )
    _state, rounds = summarize_verification((flags or {}).get("verification_events", ()))
    return status, rounds


def _resolve_target_repo(task_path: Path, repo_path: Path | None) -> tuple[Path | None, Path | None]:
    """Ustala docelowe repozytorium oraz korzeń drzewa pliku zadania."""
    target_repo = repo_path
    task_tree_root = task_path.parents[2] if len(task_path.parents) >= 3 else None
    if not target_repo and task_tree_root is not None:
        if (task_tree_root / ".git").exists() or (task_tree_root / "docs" / "plans" / "backlog.md").is_file():
            target_repo = task_tree_root
    return target_repo, task_tree_root


def _lookup_scanned_task(target_repo: Path | None, ticket: str) -> dict[str, Any]:
    """Pobiera z pamięci skanu istniejący wpis dla `ticket`, logując ostrzeżenie przy błędzie skanu."""
    if not (target_repo and target_repo.is_dir()):
        return {}
    try:
        return next((t for t in scan_tasks(target_repo) if t["ticket"] == ticket), None) or {}
    except Exception as exc:
        logger.warning("Skan zadań %s nie powiódł się przy parsowaniu %s: %s", target_repo, ticket, exc)
        return {}


def _is_task_closed(
    ticket: str,
    found: dict[str, Any],
    is_closed_by_receipt: bool,
    target_repo: Path | None,
    task_tree_root: Path | None,
) -> bool:
    """Łączy status ze skanu, wypełnienie sekcji Odbiór i wpisy backlogu z drzewa roboczego/docelowego."""
    backlog_roots: list[Path] = []
    if task_tree_root is not None and (not target_repo or task_tree_root.resolve() != target_repo.resolve()):
        backlog_roots.append(task_tree_root)
    if not found and target_repo is not None:
        backlog_roots.append(target_repo)
    return (
        found.get("status") == "CLOSED"
        or is_closed_by_receipt
        or any(_is_closed_in_backlog(root, ticket) for root in backlog_roots)
    )


def _resolve_task_status(
    inputs: _StatusInputs,
    found: dict[str, Any],
    target_repo: Path | None,
) -> tuple[str, int]:
    """Wyznacza `(status, verification_round)` ze skanu, ścieżki zapasowej git lub czystych sygnałów."""
    verification_round = int(found.get("verification_round", 0))
    if not inputs.is_closed and "status" in found:
        return found["status"], verification_round
    if not inputs.is_closed and target_repo and target_repo.is_dir():
        return _fallback_status(
            target_repo,
            inputs.ticket,
            inputs.has_verifier,
            inputs.worktree_path,
            fence_committed=inputs.fence_committed,
        )
    status = task_status(
        StatusSignals(
            is_closed=inputs.is_closed,
            has_fence=True,
            has_verifier=inputs.has_verifier,
            commit_flags=None,
            is_in_branch_or_worktree=bool(inputs.worktree_path),
            fence_committed=inputs.fence_committed,
        )
    )
    return status, verification_round


@dataclass(frozen=True)
class _ParsedFenceText:
    ticket: str
    title: str
    allowed_paths: list[str]
    receipt: dict[str, str]
    primary_role: str
    verifier_role: str | None
    depends_on: list[str]
    dep_warnings: list[str]
    content: str


def _parse_fence_text(task_path: Path) -> _ParsedFenceText:
    """Parsuje surową treść pliku płotu (nagłówek, ścieżki, role, zależności, sekcję Odbiór)."""
    text = task_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    ticket, title = parse_fence_header(lines, fallback_ticket=task_path.stem)
    allowed_paths = extract_allowed_paths(lines)
    roles = parse_task_roles(text)
    dependencies = parse_dependencies(text, own_ticket=ticket)
    return _ParsedFenceText(
        ticket=ticket,
        title=title,
        allowed_paths=allowed_paths,
        receipt=extract_receipt(text),
        primary_role=roles.primary or _role_from_paths(allowed_paths),
        verifier_role=roles.verifier,
        depends_on=dependencies.tickets,
        dep_warnings=list(dependencies.warnings),
        content=text,
    )


def parse_task_file(task_path: Path, repo_path: Path | None = None) -> dict[str, Any]:
    """Ekstrahuje metadane, role, płot, status, zawartość oraz sekcję Odbiór z pliku zadania markdown."""
    if not task_path.is_file():
        raise FileNotFoundError(f"Nie znaleziono pliku zadania: {task_path}")

    parsed = _parse_fence_text(task_path)
    target_repo, task_tree_root = _resolve_target_repo(task_path, repo_path)
    agents_root = target_repo or task_tree_root
    verifier_kind = resolve_verifier_kind(
        agents_root / ".claude" / "agents" if agents_root else None, parsed.verifier_role
    )
    found = _lookup_scanned_task(target_repo, parsed.ticket)
    worktree_path: str | None = found.get("worktree_path")
    is_closed = _is_task_closed(parsed.ticket, found, is_receipt_filled(parsed.receipt), target_repo, task_tree_root)
    fence_committed = (
        bool(found["fence_committed"]) if "fence_committed" in found else _resolve_fence_committed(target_repo, task_path)
    )
    inputs = _StatusInputs(parsed.ticket, parsed.verifier_role is not None, is_closed, fence_committed, worktree_path)
    status, verification_round = _resolve_task_status(inputs, found, target_repo)

    return {
        "ticket": parsed.ticket,
        "title": parsed.title,
        "status": status,
        "fence_committed": fence_committed,
        "role": parsed.primary_role,
        "primary_role": parsed.primary_role,
        "verifier_role": parsed.verifier_role,
        "verifier_kind": verifier_kind,
        "verification_round": verification_round,
        "allowed_paths": parsed.allowed_paths,
        "depends_on": parsed.depends_on,
        "dependency_warnings": list(dict.fromkeys([*parsed.dep_warnings, *found.get("dependency_warnings", [])])),
        "is_blocked": bool(found.get("is_blocked", False)),
        "blocked_by": list(found.get("blocked_by", [])),
        "blocked_by_repo": dict(found.get("blocked_by_repo", {})),
        "has_dependency_cycle": bool(found.get("has_dependency_cycle", False)),
        "path_conflicts_with": [] if is_closed else list(found.get("path_conflicts_with", [])),
        "worktree_path": worktree_path,
        "receipt": parsed.receipt,
        "content": parsed.content,
    }
