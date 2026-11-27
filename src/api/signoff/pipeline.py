"""Punkt wejścia potoku odbioru technicznego zadań (AGP-173)."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from src.adapters.git.worktree_registry import WorktreePathMismatchError, ensure_worktree_usable, resolve_task_worktree
from src.api.signoff.main_tree_flow import run_main_tree_signoff
from src.api.signoff.steps import SignoffContext
from src.api.signoff.worktree_flow import run_worktree_signoff
from src.domain.signoff.messages import worktree_mismatch_message
from src.domain.signoff.request import SignoffRequest
from src.git_runner import run_git_read
from src.ports.terminal import TerminalPort
from src.signoff_progress import SignoffProgressTrackerPort, get_signoff_progress_tracker


def _resolve_main_repo(repo: Path) -> Path:
    if not (repo / ".git").is_file():
        return repo
    res_gcd = run_git_read(repo, ["rev-parse", "--git-common-dir"])
    if res_gcd.returncode != 0 or not res_gcd.stdout:
        return repo
    gcd = Path(res_gcd.stdout.strip())
    if not gcd.is_absolute():
        gcd = (repo / gcd).resolve()
    return gcd.parent if gcd.name == ".git" else repo


def _locate_task_worktree(repo: Path, main_repo: Path, ticket: str) -> Path | None:
    # AGP-036: jedno źródło lokalizacji worktree z naprawą metadanych zapisanych w innym środowisku.
    task_worktree_path = resolve_task_worktree(main_repo, ticket)
    if task_worktree_path is not None:
        return task_worktree_path
    if (repo / ".git").is_file() and repo != main_repo:
        if not ensure_worktree_usable(main_repo, repo):
            raise WorktreePathMismatchError(worktree_mismatch_message(repo))
        return repo
    return None


def run_signoff(
    request: SignoffRequest,
    terminal: TerminalPort | None = None,
    tracker: SignoffProgressTrackerPort | None = None,
) -> dict[str, Any]:
    """Orkiestruje odbiór techniczny zadania, wybierając ścieżkę worktree albo głównego drzewa."""
    started_at = time.perf_counter()
    repo = Path(request.repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")

    active_tracker = tracker if tracker is not None else get_signoff_progress_tracker()
    main_repo = _resolve_main_repo(repo)
    active_tracker.start_signoff(main_repo.name, request.ticket)

    ctx = SignoffContext(
        request=request,
        repo=repo,
        main_repo=main_repo,
        terminal=terminal,
        tracker=active_tracker,
        started_at=started_at,
    )
    try:
        task_worktree_path = _locate_task_worktree(repo, main_repo, request.ticket)
        if task_worktree_path is not None:
            return run_worktree_signoff(ctx, task_worktree_path)
        return run_main_tree_signoff(ctx)
    except Exception as exc:
        active_tracker.finish_signoff(main_repo.name, request.ticket, status="failed", error=str(exc))
        raise
