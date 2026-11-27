"""Fasada operacji Git, zarządzania gałęziami, worktree oraz deterministycznego rebase (AGP-173).

Zgodna ze Standardem Architektury Second Brain (`Python_Architecture_Standards.md`, `kb_layer_packages.md`):
- Re-eksportuje port `GitOpsPort` (`src/ports/git.py`) i adaptery z podpakietu `src/adapters/git/`
- Zachowuje 100% zgodności wstecznej wszystkich importów i `__all__`
"""
from __future__ import annotations

from src.adapters.git.integration import (
    commit_task_signoff,
    merge_backlog_contents,
    merge_to_main_if_needed,
    rebase_onto_base,
    resolve_backlog_conflict,
    resolve_changelog_conflict,
)
from src.adapters.git.repo_state import (
    IDENTITY_HINT,
    REBASE_FAILED_REASON,
    RebaseConflictError,
    abort_rebase,
    configure_worktree_hooks,
    detect_base_branch,
    find_task_branch,
    get_conflicted_files,
    head_short_sha,
    is_ancestor,
    is_rebase_in_progress,
    is_repo_clean,
    is_tree_clean,
    slugify,
)
from src.adapters.git.worktree_registry import (
    WorktreePathMismatchError,
    WorktreePermissionError,
    branch_checked_out_elsewhere,
    check_worktree_permissions,
    ensure_worktree_usable,
    list_worktrees,
    resolve_task_worktree,
    safe_prune_worktrees,
)
from src.adapters.git.worktrees import (
    SubprocessGitAdapter,
    cleanup_worktree,
    create_worktree_for_task,
    prepare_branch,
    prepare_worktree,
    resolve_base_repo,
    rollback_task_workspace,
    snapshot_task_workspace,
)
from src.domain.backlog_merge import BacklogMergeConflict
from src.git_runner import GitLockedError, SignoffError, run_git_write
from src.io_utils import merge_changelog_contents, parse_changelog, render_changelog
from src.ports.git import GitOpsPort

__all__ = [
    "GitOpsPort",
    "SubprocessGitAdapter",
    "RebaseConflictError",
    "SignoffError",
    "GitLockedError",
    "REBASE_FAILED_REASON",
    "IDENTITY_HINT",
    "WorktreePathMismatchError",
    "WorktreePermissionError",
    "check_worktree_permissions",
    "list_worktrees",
    "ensure_worktree_usable",
    "resolve_task_worktree",
    "branch_checked_out_elsewhere",
    "safe_prune_worktrees",
    "slugify",
    "is_tree_clean",
    "is_repo_clean",
    "detect_base_branch",
    "find_task_branch",
    "configure_worktree_hooks",
    "cleanup_worktree",
    "prepare_worktree",
    "create_worktree_for_task",
    "prepare_branch",
    "merge_to_main_if_needed",
    "commit_task_signoff",
    "is_ancestor",
    "head_short_sha",
    "get_conflicted_files",
    "is_rebase_in_progress",
    "abort_rebase",
    "resolve_changelog_conflict",
    "rebase_onto_base",
    "merge_changelog_contents",
    "BacklogMergeConflict",
    "merge_backlog_contents",
    "resolve_backlog_conflict",
    "parse_changelog",
    "render_changelog",
]
