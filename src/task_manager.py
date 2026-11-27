"""Fasada zarządzania zadaniami, sign-offu oraz punkt wejścia modułów domenowych.

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Wzorzec Fasady: importuje i re-eksportuje wyspecjalizowane moduły domenowe dla pełnej kompatybilności wstecznej
- Odwrócenie zależności (DIP) i izolacja operacji I/O (`src/ports/terminal.py`, `src/api/signoff/`)
- Orkiestracja deterministycznego procesu sign-offu (`signoff_task` → `src/api/signoff/pipeline.py`)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

# Re-eksporty z modułów domenowych i podpakietu odbioru (Fasada kompatybilności wstecznej)
from src.agent_trust import release_task_dir
from src.api.signoff.pipeline import run_signoff
from src.api.signoff.steps import cleanup_task_worktree, is_signoff_commit
from src.domain.signoff.request import SignoffRequest
from src.fence_parser import (
    ensure_backlog_in_task_fence,
    format_odbiór_section,
    parse_task_file,
    update_backlog,
    write_task_signoff,
)
from src.git_ops import (
    GitOpsPort,
    RebaseConflictError,
    SignoffError,
    SubprocessGitAdapter,
    WorktreePathMismatchError,
    WorktreePermissionError,
    abort_rebase,
    branch_checked_out_elsewhere,
    cleanup_worktree,
    commit_task_signoff,
    configure_worktree_hooks,
    create_worktree_for_task,
    detect_base_branch,
    ensure_worktree_usable,
    find_task_branch,
    get_conflicted_files,
    head_short_sha,
    is_ancestor,
    is_rebase_in_progress,
    is_repo_clean,
    is_tree_clean,
    merge_changelog_contents,
    merge_to_main_if_needed,
    prepare_branch,
    prepare_worktree,
    rebase_onto_base,
    resolve_changelog_conflict,
    resolve_task_worktree,
    safe_prune_worktrees,
    slugify,
)
from src.git_runner import ensure_repo_git_identity, git_output, run_git_read, run_git_write
from src.ideas import (
    build_idea_prompt,
    delete_idea,
    get_ideas_dir,
    list_ideas,
    mark_linked_ideas_completed,
    save_idea,
    update_idea_status,
)
from src.io_utils import (
    atomic_write_json,
    atomic_write_text,
)
from src.launcher import (
    DEFAULT_AGY_MODELS,
    DEFAULT_CLAUDE_MODELS,
    ROLE_ALIASES,
    AgentCommandBuilder,
    TaskBlockedError,
    build_agent_prompt,
    fetch_available_models,
    launch_agent_cli,
    launch_planner_cli,
    resolve_agent_file,
)
from src.ports.terminal import TerminalPort
from src.scan_cache import invalidate as invalidate_scan_cache
from src.scanner import scan_worktrees  # noqa: F401  re-eksport zgodności wstecznej
from src.second_brain_sync import (
    DEFAULT_SECOND_BRAIN_DIR,
    commit_second_brain_sync,
    resolve_second_brain_dir,
    update_second_brain,
)
from src.signoff_progress import (
    SignoffProgressTrackerPort,
    get_signoff_progress_tracker,
)

logger = logging.getLogger("agentpulse.task_manager")

_is_signoff_commit = is_signoff_commit


def signoff_task(
    repo_path: Path,
    ticket: str,
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
    second_brain_dir: Path | None = None,
    date_str: str | None = None,
    terminal: TerminalPort | None = None,
    tracker: SignoffProgressTrackerPort | None = None,
) -> dict[str, Any]:
    """W 100% deterministyczny branch-aware proces odbioru i zamknięcia zadania wg decyzji D-05 oraz AGP-013 i AGP-015.

    AGP-039: karta zadania (`terminal`) jest zamykana dopiero po udanym `merge --ff-only`, przed `git worktree remove`;
    wpis zaufania `claude` usuwany na końcu. Błąd scalenia ⇒ karta i zaufanie zostają.
    AGP-089: rejestracja postępu 6 etapów w trackerze (pre_check, worktree_commit, git_merge, herdr_cleanup, worktree_remove, second_brain_sync).
    """
    request = SignoffRequest(
        repo_path=repo_path,
        ticket=ticket,
        zmieniono=zmieniono,
        zmierzono=zmierzono,
        nie_uruchomiono=nie_uruchomiono,
        co_by_to_obaliło=co_by_to_obaliło,
        second_brain_dir=second_brain_dir,
        date_str=date_str,
    )
    return run_signoff(request, terminal=terminal, tracker=tracker)
