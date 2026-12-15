"""Wspólne kroki i pomocniki potoku odbioru technicznego zadań (AGP-039, AGP-086, AGP-089, AGP-173)."""
from __future__ import annotations

import logging
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.git.integration import commit_task_signoff, rebase_onto_base
from src.adapters.git.repo_state import detect_base_branch, find_task_branch, is_ancestor
from src.adapters.git.worktree_registry import WorktreePermissionError, resolve_task_worktree, safe_prune_worktrees
from src.adapters.git.worktrees import cleanup_worktree
from src.agent_trust import release_task_dir
from src.api.supervisor.escalation_events import close_escalation_events
from src.api.supervisor.review_events import close_review_events
from src.domain.signoff.messages import (
    permission_hint_backlog,
    permission_hint_commit,
    permission_hint_task_file,
    worktree_locked_message,
)
from src.domain.signoff.request import SignoffRequest
from src.fence_parser import update_backlog, write_task_signoff
from src.git_runner import run_git_read, run_git_write
from src.ideas import mark_linked_ideas_completed
from src.ports.terminal import TerminalPort
from src.scan_cache import invalidate as invalidate_scan_cache
from src.second_brain_sync import commit_second_brain_sync, resolve_second_brain_dir, update_second_brain
from src.signoff_progress import SignoffProgressTrackerPort

logger = logging.getLogger("agentpulse.task_manager")


@dataclass(frozen=True)
class SignoffContext:
    """Kontekst wykonania jednego wywołania potoku odbioru."""

    request: SignoffRequest
    repo: Path
    main_repo: Path
    terminal: TerminalPort | None
    tracker: SignoffProgressTrackerPort
    started_at: float


def close_terminal(terminal: TerminalPort | None, ticket: str, worktree_path: Path | None) -> bool:
    """Zamyka kartę zadania po udanym scaleniu; błąd ⇒ ostrzeżenie i `False`, odbiór trwa dalej."""
    if terminal is None:
        return False
    try:
        closed = bool(terminal.close_task_terminal(ticket, worktree_path))
    except Exception as e:
        logger.warning("Zamknięcie karty terminala zadania %s nie powiodło się: %s", ticket, e)
        return False
    if not closed:
        logger.warning("Karta terminala zadania %s nie została zamknięta.", ticket)
    return closed


def release_worktree_trust(worktree_path: Path) -> None:
    """Usuwa wpis zaufania `claude` i plik sesji `agy` worktree zadania (AGP-039, AGP-071); błąd nie przerywa odbioru."""
    try:
        release_task_dir(worktree_path)
    except Exception as e:
        logger.warning("Nie udało się usunąć wpisu zaufania dla %s: %s", worktree_path, e)


def cleanup_task_worktree(repo_path: Path | str, ticket: str, terminal: TerminalPort | None = None) -> dict[str, Any]:
    """`POST …/cleanup-worktree`: zamyka kartę zadania (tylko gdy gałąź jest scalona), usuwa worktree i zaufanie."""
    repo = Path(repo_path).resolve()
    wt_path = resolve_task_worktree(repo, ticket, repair=False) or (repo.parent / ".worktrees" / f"{repo.name}-{ticket}")
    branch = find_task_branch(repo, ticket)
    merged = branch is None or is_ancestor(repo, branch, detect_base_branch(repo))
    terminal_closed = close_terminal(terminal, ticket, wt_path) if merged else False
    result = cleanup_worktree(repo, ticket)
    release_worktree_trust(wt_path)
    invalidate_scan_cache(repo)
    invalidate_scan_cache(wt_path)
    return {**result, "terminal_closed": terminal_closed}


def remove_merged_worktree(main_repo: Path, worktree_path: Path, task_branch: str | None, base_branch: str) -> str:
    """Usuwa worktree i gałąź scalonego zadania (`run_git_write`, AGP-056); zwraca komunikat, gdy katalog jest zablokowany."""
    res_rm = run_git_write(main_repo, ["worktree", "remove", str(worktree_path)])
    if res_rm.returncode != 0 and "not a working tree" not in (res_rm.stderr or "").lower():
        run_git_write(main_repo, ["worktree", "remove", "--force", str(worktree_path)])
    safe_prune_worktrees(main_repo)
    if worktree_path.exists():
        shutil.rmtree(worktree_path, ignore_errors=True)
    if worktree_path.exists():
        msg = worktree_locked_message(base_branch, worktree_path.name)
        logger.warning(msg)
        return msg
    if task_branch and run_git_write(main_repo, ["branch", "-d", task_branch]).returncode != 0:
        run_git_write(main_repo, ["branch", "-D", task_branch])
    return ""


def is_signoff_commit(repo_path: Path, ticket: str) -> bool:
    """Sprawdza czy HEAD gałęzi roboczej/worktree zawiera stopki commita odbioru (AGP-086)."""
    res = run_git_read(repo_path, ["log", "-1", "--format=%B", "HEAD"])
    body = (res.stdout or "").strip()
    return bool(re.search(rf"^Refs:\s*{re.escape(ticket)}\b", body, re.MULTILINE)) and "Wyrocznia: odbior wlasciciela" in body


def find_task_file(root: Path, ticket: str, in_worktree: bool = False) -> Path:
    """Wyszukuje plik płotu `docs/tasks/<ticket>.md` (lub dopasowanie `*<ticket>*.md`)."""
    tasks_dir = root / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    if task_file.is_file():
        return task_file
    candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
    if candidates:
        return candidates[0]
    where = f"worktree {tasks_dir}" if in_worktree else str(tasks_dir)
    raise FileNotFoundError(f"Nie znaleziono pliku zadania dla ticketu {ticket} w {where}")


def run_rebase_step(tree_path: Path, base_branch: str, task_branch: str | None, ticket: str) -> float:
    """Wykonuje rebase gałęzi zadaniowej na bazową i loguje czas kroku DEBUG."""
    t_step = time.perf_counter()
    if task_branch and task_branch != base_branch:
        rebase_onto_base(
            repo_path=tree_path,
            base_branch=base_branch,
            task_branch=task_branch,
            ticket=ticket,
        )
    rebase_ms = (time.perf_counter() - t_step) * 1000.0
    logger.debug("Odbiór krok [rebase] %s: %.1f ms", ticket, rebase_ms)
    return rebase_ms


def write_task_file_checked(task_file: Path, request: SignoffRequest, wrap_permissions: bool = False) -> None:
    """Zapisuje sekcję `## Odbiór` w pliku zadania; przy `wrap_permissions` zamienia `PermissionError` na `WorktreePermissionError`."""
    try:
        write_task_signoff(
            task_file,
            zmieniono=request.zmieniono,
            zmierzono=request.zmierzono,
            nie_uruchomiono=request.nie_uruchomiono,
            co_by_to_obaliło=request.co_by_to_obaliło,
        )
    except PermissionError as exc:
        if not wrap_permissions:
            raise
        hint_p = str(getattr(exc, "filename", None) or task_file)
        raise WorktreePermissionError(permission_hint_task_file(hint_p)) from exc


def update_backlog_checked(backlog_path: Path, request: SignoffRequest, wrap_permissions: bool = False) -> bool:
    """Aktualizuje `docs/plans/backlog.md`; przy `wrap_permissions` zamienia `PermissionError` na `WorktreePermissionError`."""
    try:
        return update_backlog(backlog_path, request.ticket, date_str=request.date_str)
    except PermissionError as exc:
        if not wrap_permissions:
            raise
        hint_p = str(getattr(exc, "filename", None) or backlog_path)
        raise WorktreePermissionError(permission_hint_backlog(hint_p)) from exc


def commit_signoff_checked(tree_path: Path, task_file: Path, ticket: str, wrap_permissions: bool = False) -> str:
    """Tworzy commit odbioru pliku zadania i backlogu; przy `wrap_permissions` zamienia `PermissionError` na `WorktreePermissionError`."""
    backlog_path = tree_path / "docs" / "plans" / "backlog.md"
    rel_task_path = task_file.relative_to(tree_path).as_posix()
    extra_paths = [backlog_path.relative_to(tree_path).as_posix()] if backlog_path.is_file() else []
    try:
        return commit_task_signoff(
            tree_path,
            ticket,
            task_rel_path=rel_task_path,
            extra_paths=extra_paths,
        )
    except PermissionError as exc:
        if not wrap_permissions:
            raise
        hint_p = str(getattr(exc, "filename", None) or tree_path)
        raise WorktreePermissionError(permission_hint_commit(hint_p)) from exc


def run_herdr_cleanup_step(ctx: SignoffContext, repo_name: str, worktree_path: Path | None) -> tuple[bool, float]:
    """Wykonuje krok `herdr_cleanup` w trackerze i loguje czas zamknięcia karty."""
    ticket = ctx.request.ticket
    with ctx.tracker.step(repo_name, ticket, "herdr_cleanup"):
        t_step = time.perf_counter()
        terminal_closed = close_terminal(ctx.terminal, ticket, worktree_path)
        term_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [zamknięcie karty] %s: %.1f ms", ticket, term_ms)
    return terminal_closed, term_ms


def _commit_sb_readme(sb_base: Path, sb_project_readme: Path, ticket: str, repo_name: str) -> bool:
    if not sb_project_readme.is_file():
        return False
    try:
        rel_readme = sb_project_readme.relative_to(sb_base).as_posix()
        return commit_second_brain_sync(
            second_brain_dir=sb_base,
            readme_rel_path=rel_readme,
            ticket=ticket,
            repo_name=repo_name,
        )
    except Exception as exc:
        logger.warning("Nie udało się scommitować zmian w Second Brain: %s", exc)
        return False


def _mark_sb_ideas(target_repo: Path, ticket: str, sb_base: Path) -> None:
    try:
        mark_linked_ideas_completed(target_repo.name, ticket, repo_path=target_repo, second_brain_dir=sb_base)
    except Exception as exc:
        logger.warning("Błąd aktualizacji powiązanych pomysłów w Second Brain dla %s: %s", ticket, exc)


def run_second_brain_sync(ctx: SignoffContext, target_repo: Path, commit_sha: str) -> tuple[bool, bool, float]:
    """Wykonuje krok `second_brain_sync` (aktualizacja README projektu, commit SB, powiązane pomysły)."""
    ticket = ctx.request.ticket
    with ctx.tracker.step(target_repo.name, ticket, "second_brain_sync"):
        t_step = time.perf_counter()
        sb_base = resolve_second_brain_dir(ctx.request.second_brain_dir)
        sb_project_readme = sb_base / "01_Projects" / target_repo.name / "README.md"
        sb_updated = update_second_brain(sb_project_readme, ticket, commit_sha, date_str=ctx.request.date_str)
        sb_committed = _commit_sb_readme(sb_base, sb_project_readme, ticket, target_repo.name) if sb_updated else False
        _mark_sb_ideas(target_repo, ticket, sb_base)
        sb_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [Second Brain] %s: %.1f ms", ticket, sb_ms)
    return sb_updated, sb_committed, sb_ms


def _close_review_events(repo_name: str, ticket: str) -> None:
    """Odbiór zamyka zdarzenie `READY_FOR_REVIEW` skrzynki Zarządcy (AGP-180); błąd magazynu nie psuje odbioru."""
    try:
        close_review_events(repo_name, ticket)
    except Exception as exc:
        logger.warning("Odbiór %s/%s: nie zamknięto zdarzenia skrzynki Zarządcy: %s", repo_name, ticket, exc)


def _close_escalation_events(repo_name: str, ticket: str) -> None:
    try:
        close_escalation_events(repo_name, ticket)
    except Exception as exc:
        logger.warning("Odbiór %s/%s: nie zamknięto zdarzenia eskalacji QA: %s", repo_name, ticket, exc)


def finalize_signoff(
    ctx: SignoffContext,
    target_repo: Path,
    cache_paths: tuple[Path, ...],
    sb_committed: bool,
    timing_summary: str,
) -> list[dict[str, Any]]:
    """Unieważnia pamięć skanu, kończy wpis w trackerze, zamyka zdarzenie skrzynki Zarządcy, loguje wolny odbiór
    (`> 1.0 s`) i zwraca kroki."""
    for path in cache_paths:
        invalidate_scan_cache(path)
    ticket = ctx.request.ticket
    ctx.tracker.finish_signoff(target_repo.name, ticket, status="done", second_brain_committed=sb_committed)
    _close_review_events(target_repo.name, ticket)
    _close_escalation_events(target_repo.name, ticket)
    snap = ctx.tracker.get_progress(target_repo.name, ticket) or {}
    total_s = time.perf_counter() - ctx.started_at
    if total_s > 1.0:
        logger.info("Odbiór zadania [%s/%s] trwał %.2f s (%s)", target_repo.name, ticket, total_s, timing_summary)
    return snap.get("steps", [])
