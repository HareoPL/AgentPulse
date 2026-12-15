"""Ścieżka odbioru technicznego dla zadania w głównym drzewie roboczym repozytorium (AGP-173)."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.git.integration import merge_to_main_if_needed
from src.adapters.git.repo_state import detect_base_branch, find_task_branch, head_short_sha, is_ancestor, is_tree_clean
from src.adapters.git.worktree_registry import WorktreePathMismatchError, branch_checked_out_elsewhere
from src.api.signoff.gate_guard import GateGuardTicket, check_gate_before_rebase, verify_gate_after_rebase
from src.api.signoff.steps import (
    SignoffContext,
    commit_signoff_checked,
    finalize_signoff,
    find_task_file,
    run_herdr_cleanup_step,
    run_rebase_step,
    run_second_brain_sync,
    update_backlog_checked,
    write_task_file_checked,
)
from src.domain.signoff.messages import (
    SignoffOutcome,
    already_closed_message,
    branch_elsewhere_message,
    build_main_tree_result,
    dirty_branch_checkout_message,
    task_checkout_failed_message,
)
from src.fence_parser import parse_task_file
from src.git_runner import SignoffError, ensure_repo_git_identity, git_output, run_git_read, run_git_write

logger = logging.getLogger("agentpulse.task_manager")


@dataclass(frozen=True)
class _MainTreeState:
    task_branch: str | None
    current_branch: str
    base_branch: str
    task_file: Path
    recovery_mode: bool
    gate_ticket: GateGuardTicket | None = None


def _switch_to_task_branch(repo: Path, ticket: str, task_branch: str, current_branch: str) -> str:
    elsewhere = branch_checked_out_elsewhere(repo, task_branch)
    if elsewhere:
        # AGP-036: gałąź jest wybrana w innym worktree spoza tego środowiska — checkout zawsze by się nie udał.
        raise WorktreePathMismatchError(branch_elsewhere_message(repo, ticket, task_branch, elsewhere))
    if not is_tree_clean(repo):
        raise SignoffError(
            dirty_branch_checkout_message(current_branch, ticket, task_branch),
            reason="dirty_main_tree",
        )
    res_co = run_git_write(repo, ["checkout", task_branch])
    if res_co.returncode != 0:
        raise SignoffError(task_checkout_failed_message(task_branch, git_output(res_co)), reason="branch_checkout_failed")
    return task_branch


def _resolve_main_tree_recovery(
    repo: Path,
    ticket: str,
    task_data: dict[str, Any],
    task_branch: str | None,
    base_branch: str,
) -> bool:
    if task_data.get("status") != "CLOSED":
        return False
    if task_branch and task_branch != base_branch and not is_ancestor(repo, task_branch, base_branch):
        logger.info("Zadanie %s na gałęzi %s ma status CLOSED, ale nie jest scalone — Recovery Mode.", ticket, task_branch)
        return True
    raise SignoffError(already_closed_message(ticket), reason="already_closed")


def _pre_check_main_tree(ctx: SignoffContext) -> _MainTreeState:
    repo = ctx.repo
    ticket = ctx.request.ticket
    with ctx.tracker.step(repo.name, ticket, "pre_check"):
        ensure_repo_git_identity(repo)
        task_branch = find_task_branch(repo, ticket)
        res_curr = run_git_read(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
        current_branch = (res_curr.stdout or "").strip() if res_curr.returncode == 0 else ""
        base_branch = detect_base_branch(repo)
        gate_ticket = check_gate_before_rebase(repo, ticket, task_branch or current_branch, base_branch)

        if task_branch and current_branch != task_branch:
            current_branch = _switch_to_task_branch(repo, ticket, task_branch, current_branch)

        task_file = find_task_file(repo, ticket, in_worktree=False)
        task_data = parse_task_file(task_file, repo_path=repo)
        recovery_mode = _resolve_main_tree_recovery(repo, ticket, task_data, task_branch, base_branch)

    return _MainTreeState(
        task_branch=task_branch,
        current_branch=current_branch,
        base_branch=base_branch,
        task_file=task_file,
        recovery_mode=recovery_mode,
        gate_ticket=gate_ticket,
    )


def _run_main_tree_commit_step(ctx: SignoffContext, state: _MainTreeState) -> tuple[str, bool, float]:
    repo = ctx.repo
    ticket = ctx.request.ticket
    with ctx.tracker.step(repo.name, ticket, "worktree_commit"):
        rebase_ms = run_rebase_step(repo, state.base_branch, state.task_branch, ticket)
        verify_gate_after_rebase(repo, ticket, state.gate_ticket)
        if state.recovery_mode:
            return head_short_sha(repo), True, rebase_ms
        write_task_file_checked(state.task_file, ctx.request)
        backlog_updated = update_backlog_checked(repo / "docs" / "plans" / "backlog.md", ctx.request)
        commit_sha = commit_signoff_checked(repo, state.task_file, ticket)
    return commit_sha, backlog_updated, rebase_ms


def _run_main_tree_merge_step(ctx: SignoffContext, state: _MainTreeState) -> tuple[dict[str, Any], float]:
    repo = ctx.repo
    ticket = ctx.request.ticket
    with ctx.tracker.step(repo.name, ticket, "git_merge"):
        t_step = time.perf_counter()
        merge_info = merge_to_main_if_needed(repo, branch_to_merge=state.task_branch or state.current_branch)
        merge_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [merge] %s: %.1f ms", ticket, merge_ms)
    return merge_info, merge_ms


def run_main_tree_signoff(ctx: SignoffContext) -> dict[str, Any]:
    """Realizuje pełny potok odbioru zadania w głównym drzewie roboczym repozytorium."""
    repo = ctx.repo
    ticket = ctx.request.ticket
    state = _pre_check_main_tree(ctx)
    commit_sha, backlog_updated, rebase_ms = _run_main_tree_commit_step(ctx, state)
    merge_info, merge_ms = _run_main_tree_merge_step(ctx, state)
    terminal_closed, term_ms = run_herdr_cleanup_step(ctx, repo.name, None)

    ctx.tracker.skip_step(repo.name, ticket, "worktree_remove")
    logger.debug("Odbiór krok [worktree remove] %s: 0.0 ms (brak worktree)", ticket)

    sb_updated, sb_committed, sb_ms = run_second_brain_sync(ctx, repo, commit_sha)
    timing = f"rebase={rebase_ms:.0f} ms, merge={merge_ms:.0f} ms, karta={term_ms:.0f} ms, sb={sb_ms:.0f} ms"
    steps = finalize_signoff(ctx, repo, (repo,), sb_committed, timing)

    return build_main_tree_result(
        SignoffOutcome(
            ticket=ticket,
            repo_name=repo.name,
            commit_sha=commit_sha,
            branch=merge_info["current_branch"],
            merged_branch=merge_info.get("merged_branch"),
            terminal_closed=terminal_closed,
            backlog_updated=backlog_updated,
            second_brain_updated=sb_updated,
            second_brain_committed=sb_committed,
            steps=steps,
        )
    )
