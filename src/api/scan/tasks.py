"""Orkiestracja skanu zadań, pamięci skanu, grafu DAG i ostrzeżeń repozytorium (AGP-174)."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.fence_commits import uncommitted_fences
from src.adapters.scan.git_reads import scan_task_branches, scan_worktrees
from src.api.scan.commit_map import scan_commit_ticket_map
from src.api.scan.verifier import resolve_verifier_kind
from src.domain.backlog_row import is_ticket_closed
from src.domain.fences.paths import extract_allowed_paths, parse_fence_header
from src.domain.fences.receipt import extract_receipt, is_receipt_filled
from src.domain.fences.roles import extract_task_role, parse_task_roles
from src.domain.fences.status import ACTIVE_STATUSES, StatusSignals, summarize_verification, task_status
from src.domain.scan.backlog import parse_backlog_tasks
from src.domain.scan.graph import detect_task_cycles
from src.domain.scan.paths import paths_overlap
from src.scan_cache import get_cached_tasks
from src.task_dependencies import parse_dependencies, unknown_dependency_warnings

logger = logging.getLogger("agentpulse.scanner")

# AGP-082: stan ostrzeżeń repozytoriów z ostatniego skanu
_scan_warnings: dict[Path, list[str]] = {}
_known_backlog_tickets: dict[Path, set[str]] = {}
_disappeared_backlog_tickets: dict[Path, set[str]] = {}
_last_logged_warnings: dict[Path, list[str]] = {}


@dataclass(frozen=True)
class _GitScanContext:
    worktrees: dict[str, str]
    commit_tickets: dict[str, dict[str, Any]]
    task_branches: set[str]
    wt_ms: float
    git_ms: float


@dataclass(frozen=True)
class _BacklogContext:
    backlog_path: Path
    backlog_text: str
    backlog_tasks: dict[str, dict[str, Any]]
    agents_dir: Path
    uncommitted: frozenset[str] | None


def _collect_git_context(repo_path: Path, has_git: bool) -> _GitScanContext:
    """Odczytuje w jednym przebiegu stan worktree, historię commitów i gałęzie zadaniowe."""
    t_wt0 = time.perf_counter()
    worktrees = scan_worktrees(repo_path) if has_git else {}
    wt_ms = (time.perf_counter() - t_wt0) * 1000.0
    logger.debug("Skan krok [worktree] %s: %.1f ms (worktrees=%d)", repo_path.name, wt_ms, len(worktrees))

    t_git0 = time.perf_counter()
    commit_tickets = scan_commit_ticket_map(repo_path) if has_git else {}
    task_branches = scan_task_branches(repo_path) if has_git else set()
    git_ms = (time.perf_counter() - t_git0) * 1000.0
    logger.debug("Skan krok [git log] %s: %.1f ms (ticketów=%d)", repo_path.name, git_ms, len(commit_tickets))
    return _GitScanContext(worktrees, commit_tickets, task_branches, wt_ms, git_ms)


def _is_fence_closed(ticket: str, text: str, backlog_ctx: _BacklogContext) -> bool:
    """Ustala, czy zadanie z pliku płotu jest zamknięte w backlogu albo w sekcji Odbiór."""
    if ticket in backlog_ctx.backlog_tasks and backlog_ctx.backlog_tasks[ticket]["is_closed"]:
        return True
    if backlog_ctx.backlog_text and is_ticket_closed(backlog_ctx.backlog_text, ticket):
        return True
    return is_receipt_filled(extract_receipt(text))


def _build_fence_task(
    task_file: Path,
    git_ctx: _GitScanContext,
    backlog_ctx: _BacklogContext,
) -> dict[str, Any] | None:
    """Buduje słownik zadania dla pojedynczego pliku płotu `docs/tasks/*.md`."""
    text = task_file.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines:
        return None

    ticket, title = parse_fence_header(lines, fallback_ticket=task_file.stem)
    allowed_paths = extract_allowed_paths(lines)
    is_closed = _is_fence_closed(ticket, text, backlog_ctx)
    roles = parse_task_roles(text)
    primary_role = extract_task_role(text, allowed_paths)
    flags = git_ctx.commit_tickets.get(ticket.upper())
    fence_committed = backlog_ctx.uncommitted is not None and task_file.name not in backlog_ctx.uncommitted
    status = task_status(
        StatusSignals(
            is_closed=is_closed,
            has_fence=True,
            has_verifier=roles.verifier is not None,
            commit_flags=flags,
            is_in_branch_or_worktree=ticket in git_ctx.worktrees or ticket in git_ctx.task_branches,
            fence_committed=fence_committed,
        )
    )
    _state, verification_round = summarize_verification((flags or {}).get("verification_events", ()))
    dependencies = parse_dependencies(text, own_ticket=ticket)
    return {
        "ticket": ticket,
        "title": title,
        "status": status,
        "fence_committed": fence_committed,
        "role": primary_role,
        "primary_role": primary_role,
        "verifier_role": roles.verifier,
        "verifier_kind": resolve_verifier_kind(backlog_ctx.agents_dir, roles.verifier),
        "verification_round": verification_round,
        "allowed_paths": allowed_paths,
        "depends_on": dependencies.tickets,
        "dependency_warnings": dependencies.warnings,
        "worktree_path": git_ctx.worktrees.get(ticket, None),
    }


def _build_backlog_only_task(
    b_ticket: str,
    b_info: dict[str, Any],
    git_ctx: _GitScanContext,
) -> dict[str, Any]:
    """Buduje słownik zadania obecnego wyłącznie w tabeli backlogu (bez pliku płotu)."""
    status = task_status(
        StatusSignals(
            is_closed=bool(b_info["is_closed"]),
            has_fence=False,
            has_verifier=False,
            commit_flags=git_ctx.commit_tickets.get(b_ticket.upper()),
            is_in_branch_or_worktree=b_ticket in git_ctx.worktrees or b_ticket in git_ctx.task_branches,
        )
    )
    return {
        "ticket": b_ticket,
        "title": b_info["title"],
        "status": status,
        "role": "architect-planner",
        "primary_role": "architect-planner",
        "verifier_role": None,
        "verifier_kind": None,
        "verification_round": 0,
        "allowed_paths": [],
        "depends_on": [],
        "dependency_warnings": [],
        "worktree_path": git_ctx.worktrees.get(b_ticket, None),
    }


def _track_disappeared_backlog_tickets(repo_key: Path, current_tickets: set[str]) -> set[str]:
    """Śledzi tickety, które zniknęły z backlogu względem poprzednich skanów repozytorium."""
    if repo_key in _known_backlog_tickets:
        newly_disappeared = _known_backlog_tickets[repo_key] - current_tickets
        disappeared = (_disappeared_backlog_tickets.get(repo_key, set()) | newly_disappeared) - current_tickets
    else:
        disappeared = set()
    _disappeared_backlog_tickets[repo_key] = disappeared
    _known_backlog_tickets[repo_key] = set(current_tickets)
    return disappeared


def _record_scan_warnings(
    repo_path: Path,
    backlog_path: Path,
    fence_tickets: set[str],
    backlog_tasks: dict[str, dict[str, Any]],
) -> None:
    """Wyznacza, zapamiętuje i loguje (przy zmianie) ostrzeżenia backlogu i płotów (AGP-082)."""
    repo_key = repo_path.resolve()
    warnings: list[str] = []
    if not backlog_path.is_file():
        if fence_tickets:
            warnings.append("brak docs/plans/backlog.md")
    else:
        current_tickets = set(backlog_tasks.keys())
        fences_without_backlog = sorted(fence_tickets - current_tickets)
        if fences_without_backlog:
            warnings.append(f"płot bez wiersza w backlogu: {', '.join(fences_without_backlog)}")
        disappeared = _track_disappeared_backlog_tickets(repo_key, current_tickets)
        if disappeared:
            warnings.append(f"z backlogu zniknęły wiersze: {', '.join(sorted(disappeared))}")

    _scan_warnings[repo_key] = warnings
    if warnings != _last_logged_warnings.get(repo_key):
        for w in warnings:
            logger.warning("[%s] %s", repo_path.name, w)
        _last_logged_warnings[repo_key] = list(warnings)


def _path_conflicts_for_task(
    task: dict[str, Any],
    in_progress_tasks: list[dict[str, Any]],
) -> list[str]:
    """Wyznacza posortowaną listę ticketów aktywnych z nakładającymi się ścieżkami (AGP-025)."""
    if task.get("status") == "CLOSED":
        return []
    return sorted(
        other["ticket"]
        for other in in_progress_tasks
        if other["ticket"] != task["ticket"]
        and paths_overlap(task.get("allowed_paths", []), other.get("allowed_paths", []))
    )


def _annotate_single_task(
    task: dict[str, Any],
    status_by_ticket: dict[str, str],
    cycle_tickets: set[str],
    in_progress_tasks: list[dict[str, Any]],
) -> None:
    """Uzupełnia pola zależności, cykli i kolizji ścieżek na pojedynczym słowniku zadania."""
    deps = task.get("depends_on", [])
    blocked_by = [dep for dep in deps if status_by_ticket.get(dep) != "CLOSED"]
    has_cycle = task["ticket"] in cycle_tickets
    task["blocked_by"] = blocked_by
    # Nieznana zależność nadal blokuje (zachowanie bezpieczne); ostrzeżenie pokazuje powód na karcie (AGP-063)
    task["dependency_warnings"] = [
        *task.get("dependency_warnings", []),
        *unknown_dependency_warnings(deps, status_by_ticket),
    ]
    task["has_dependency_cycle"] = has_cycle
    task["is_blocked"] = bool(blocked_by) or has_cycle
    task["blocked_by_repo"] = {}
    task["path_conflicts_with"] = _path_conflicts_for_task(task, in_progress_tasks)


def _annotate_dag_and_conflicts(
    tasks: list[dict[str, Any]],
    backlog_tasks: dict[str, dict[str, Any]],
) -> None:
    """Wzbogaca zadania o blokady DAG, cykle, kolizje ścieżek oraz kolejność z backlogu."""
    status_by_ticket = {t["ticket"]: t["status"] for t in tasks}
    adj = {t["ticket"]: t.get("depends_on", []) for t in tasks}
    cycle_tickets = detect_task_cycles(adj)
    in_progress_tasks = [t for t in tasks if t.get("status") in ACTIVE_STATUSES]

    for task in tasks:
        _annotate_single_task(task, status_by_ticket, cycle_tickets, in_progress_tasks)

    if backlog_tasks:
        backlog_order = {ticket: idx for idx, ticket in enumerate(backlog_tasks.keys())}
        tasks.sort(key=lambda t: backlog_order.get(t["ticket"], 9999))


def _scan_tasks_uncached(repo_path: Path) -> list[dict[str, Any]]:
    """Wykonuje pełny skan płotów zadań, backlogu, historii Git (jedno przejście) i grafu DAG."""
    t_start = time.perf_counter()
    has_git = (repo_path / ".git").exists()
    git_ctx = _collect_git_context(repo_path, has_git)

    t_fences0 = time.perf_counter()
    backlog_path = repo_path / "docs" / "plans" / "backlog.md"
    backlog_text = backlog_path.read_text(encoding="utf-8") if backlog_path.is_file() else ""
    backlog_tasks = parse_backlog_tasks(backlog_text) if backlog_text else {}

    tasks_dir = repo_path / "docs" / "tasks"
    tasks_files = sorted(tasks_dir.glob("*.md")) if tasks_dir.is_dir() else []
    fence_files = [f for f in tasks_files if f.name != "TEMPLATE.md"]
    uncommitted: frozenset[str] | None = uncommitted_fences(repo_path, fence_files) if has_git else frozenset()
    if has_git and uncommitted is None:
        logger.warning("[%s] nie udało się ustalić zacommitowania płotów w gałęzi bazowej", repo_path.name)

    backlog_ctx = _BacklogContext(backlog_path, backlog_text, backlog_tasks, repo_path / ".claude" / "agents", uncommitted)
    tasks, seen_tickets, fence_tickets = _collect_fence_and_backlog_tasks(fence_files, git_ctx, backlog_ctx)
    _record_scan_warnings(repo_path, backlog_path, fence_tickets, backlog_tasks)
    fences_ms = (time.perf_counter() - t_fences0) * 1000.0
    logger.debug("Skan krok [parsowanie płotów] %s: %.1f ms (zadań=%d)", repo_path.name, fences_ms, len(tasks))

    t_dag0 = time.perf_counter()
    _annotate_dag_and_conflicts(tasks, backlog_tasks)
    dag_ms = (time.perf_counter() - t_dag0) * 1000.0
    total_s = time.perf_counter() - t_start
    logger.debug("Skan krok [DAG] %s: %.1f ms", repo_path.name, dag_ms)
    if total_s > 1.0:
        logger.info(
            "Skan zadań [%s] trwał %.2f s (worktree=%.0f ms, git_log=%.0f ms, ploty=%.0f ms, dag=%.0f ms, zadan=%d)",
            repo_path.name, total_s, git_ctx.wt_ms, git_ctx.git_ms, fences_ms, dag_ms, len(tasks),
        )
    return tasks


def _collect_fence_and_backlog_tasks(
    fence_files: list[Path],
    git_ctx: _GitScanContext,
    backlog_ctx: _BacklogContext,
) -> tuple[list[dict[str, Any]], set[str], set[str]]:
    """Zbiera zadania z plików płotów oraz brakujące wiersze wyłącznie z backlogu."""
    tasks: list[dict[str, Any]] = []
    seen_tickets: set[str] = set()
    fence_tickets: set[str] = set()

    for task_file in fence_files:
        entry = _build_fence_task(task_file, git_ctx, backlog_ctx)
        if entry is None:
            continue
        ticket = entry["ticket"]
        fence_tickets.add(ticket)
        seen_tickets.add(ticket)
        tasks.append(entry)

    for b_ticket, b_info in backlog_ctx.backlog_tasks.items():
        if b_ticket in seen_tickets:
            continue
        seen_tickets.add(b_ticket)
        tasks.append(_build_backlog_only_task(b_ticket, b_info, git_ctx))

    return tasks, seen_tickets, fence_tickets


def scan_tasks(repo_path: Path) -> list[dict[str, Any]]:
    """Ekstrahuje płoty zadań z docs/tasks/*.md oraz wiersze z docs/plans/backlog.md z wykorzystaniem pamięci skanu."""
    return get_cached_tasks(Path(repo_path), _scan_tasks_uncached)


def peek_scan_warnings(repo_path: Path | str) -> list[str]:
    """Zwraca ostrzeżenia repozytorium z ostatniego skanu (AGP-082)."""
    try:
        p = Path(repo_path).resolve()
        return list(_scan_warnings.get(p, []))
    except Exception:
        return []


def _clear_scan_warnings() -> None:
    """Czyści stan ostrzeżeń skanera (wyłącznie dla izolacji testów jednostkowych)."""
    _scan_warnings.clear()
    _known_backlog_tickets.clear()
    _disappeared_backlog_tickets.clear()
    _last_logged_warnings.clear()
