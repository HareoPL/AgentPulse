"""Ścieżka odbioru technicznego dla zadania w dedykowanym drzewie roboczym git worktree (AGP-173)."""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.git.integration import commit_task_signoff
from src.adapters.git.repo_state import detect_base_branch, find_task_branch, head_short_sha, is_ancestor, is_tree_clean
from src.api.signoff.gate_guard import GateGuardTicket, check_gate_before_rebase, verify_gate_after_rebase
from src.api.signoff.steps import (
    SignoffContext,
    close_terminal,
    commit_signoff_checked,
    finalize_signoff,
    find_task_file,
    is_signoff_commit,
    release_worktree_trust,
    remove_merged_worktree,
    run_rebase_step,
    run_second_brain_sync,
    update_backlog_checked,
    write_task_file_checked,
)
from src.domain.signoff.messages import (
    SignoffOutcome,
    base_checkout_failed_message,
    build_worktree_result,
    dirty_main_tree_merge_message,
    dirty_main_tree_precheck_message,
    dirty_task_worktree_message,
    merge_failed_message,
)
from src.fence_parser import parse_task_file, update_backlog, write_task_signoff
from src.git_runner import SignoffError, ensure_repo_git_identity, git_output, run_git_read, run_git_write
from src.io_utils import atomic_write_text

logger = logging.getLogger("agentpulse.task_manager")


@dataclass(frozen=True)
class _WorktreeState:
    worktree_path: Path
    task_branch: str
    base_branch: str
    task_file: Path


@dataclass(frozen=True)
class _CommitResult:
    commit_sha: str
    backlog_updated: bool
    committed_on_task_branch: bool
    rebase_ms: float
    preserved_task_content: str | None = None
    preserved_backlog_content: str | None = None


def _task_worktree_changes(worktree_path: Path, ticket: str) -> list[str]:
    """Wiersze `git status --porcelain` worktree zadania bez plików zapisywanych przez sam odbiór (Recovery Mode)."""
    res = run_git_read(worktree_path, ["status", "--porcelain", "--untracked-files=all"])
    if res.returncode != 0:
        return []
    own = {f"docs/tasks/{ticket}.md", "docs/plans/backlog.md"}
    return [line for line in (res.stdout or "").splitlines() if line.strip() and line[3:].strip('"') not in own]


def _pre_check_worktree(ctx: SignoffContext, worktree_path: Path) -> None:
    with ctx.tracker.step(ctx.main_repo.name, ctx.request.ticket, "pre_check"):
        # AGP-056 (D3): bez tożsamości gita odbiór nie zaczyna żadnej operacji git (także naprawy worktree).
        ensure_repo_git_identity(ctx.repo)
        if not is_tree_clean(ctx.main_repo):
            raise SignoffError(dirty_main_tree_precheck_message(ctx.main_repo.name), reason="dirty_main_tree")
        # AGP-182: niezacommitowana praca workera blokuje odbiór przed rebase, scaleniem i usunięciem worktree.
        changes = _task_worktree_changes(worktree_path, ctx.request.ticket)
        if changes:
            raise SignoffError(dirty_task_worktree_message(worktree_path.name, changes), reason="dirty_task_worktree")


def _resolve_worktree_branch(main_repo: Path, worktree_path: Path, ticket: str) -> str:
    task_branch = find_task_branch(main_repo, ticket)
    if task_branch:
        return task_branch
    res_wt_br = run_git_read(worktree_path, ["rev-parse", "--abbrev-ref", "HEAD"])
    return (res_wt_br.stdout or "").strip()


def _run_herdr_cleanup(ctx: SignoffContext, worktree_path: Path) -> tuple[bool, float]:
    ticket = ctx.request.ticket
    with ctx.tracker.step(ctx.main_repo.name, ticket, "herdr_cleanup"):
        t_step = time.perf_counter()
        terminal_closed = close_terminal(ctx.terminal, ticket, worktree_path)
        term_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [zamknięcie karty] %s: %.1f ms", ticket, term_ms)
    return terminal_closed, term_ms


def _run_worktree_remove_step(ctx: SignoffContext, state: _WorktreeState) -> tuple[str, float]:
    ticket = ctx.request.ticket
    with ctx.tracker.step(ctx.main_repo.name, ticket, "worktree_remove"):
        t_step = time.perf_counter()
        cleanup_msg = remove_merged_worktree(ctx.main_repo, state.worktree_path, state.task_branch, state.base_branch)
        wt_rm_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [worktree remove] %s: %.1f ms", ticket, wt_rm_ms)
    return cleanup_msg, wt_rm_ms


def _finish_already_merged(ctx: SignoffContext, state: _WorktreeState) -> dict[str, Any]:
    ticket = ctx.request.ticket
    ctx.tracker.skip_step(ctx.main_repo.name, ticket, "worktree_commit")
    ctx.tracker.skip_step(ctx.main_repo.name, ticket, "git_merge")

    terminal_closed, term_ms = _run_herdr_cleanup(ctx, state.worktree_path)
    cleanup_msg, wt_rm_ms = _run_worktree_remove_step(ctx, state)

    ctx.tracker.skip_step(ctx.main_repo.name, ticket, "second_brain_sync")
    commit_sha = (run_git_read(ctx.main_repo, ["rev-parse", "HEAD"]).stdout or "").strip()[:7]
    release_worktree_trust(state.worktree_path)
    timing = f"zamkniecie_karty={term_ms:.0f} ms, worktree_remove={wt_rm_ms:.0f} ms"
    steps = finalize_signoff(ctx, ctx.main_repo, (ctx.main_repo, state.worktree_path), False, timing)

    return build_worktree_result(
        SignoffOutcome(
            ticket=ticket,
            repo_name=ctx.main_repo.name,
            commit_sha=commit_sha,
            branch=state.base_branch,
            merged_branch=state.task_branch,
            terminal_closed=terminal_closed,
            backlog_updated=True,
            second_brain_updated=False,
            second_brain_committed=False,
            steps=steps,
            worktree_path=state.worktree_path,
            cleanup_message=cleanup_msg,
        )
    )


def _commit_normal_worktree(
    ctx: SignoffContext, state: _WorktreeState, gate_ticket: GateGuardTicket | None = None,
) -> _CommitResult:
    ticket = ctx.request.ticket
    rebase_ms = run_rebase_step(state.worktree_path, state.base_branch, state.task_branch, ticket)
    verify_gate_after_rebase(state.worktree_path, ticket, gate_ticket)
    write_task_file_checked(state.task_file, ctx.request, wrap_permissions=True)
    backlog_path = state.worktree_path / "docs" / "plans" / "backlog.md"
    backlog_updated = update_backlog_checked(backlog_path, ctx.request, wrap_permissions=True)
    commit_sha = commit_signoff_checked(state.worktree_path, state.task_file, ticket, wrap_permissions=True)
    return _CommitResult(
        commit_sha=commit_sha,
        backlog_updated=backlog_updated,
        committed_on_task_branch=True,
        rebase_ms=rebase_ms,
    )


def _prepare_recovery_worktree(
    ctx: SignoffContext, state: _WorktreeState, gate_ticket: GateGuardTicket | None = None,
) -> _CommitResult:
    ticket = ctx.request.ticket
    rebase_ms = run_rebase_step(state.worktree_path, state.base_branch, state.task_branch, ticket)
    verify_gate_after_rebase(state.worktree_path, ticket, gate_ticket)
    committed = is_signoff_commit(state.worktree_path, ticket)
    commit_sha = head_short_sha(state.worktree_path)
    preserved_task = state.task_file.read_text(encoding="utf-8") if state.task_file.is_file() else None
    wt_backlog = state.worktree_path / "docs" / "plans" / "backlog.md"
    preserved_backlog = wt_backlog.read_text(encoding="utf-8") if wt_backlog.is_file() else None
    return _CommitResult(
        commit_sha=commit_sha,
        backlog_updated=True,
        committed_on_task_branch=committed,
        rebase_ms=rebase_ms,
        preserved_task_content=preserved_task,
        preserved_backlog_content=preserved_backlog,
    )


def _run_worktree_commit_step(
    ctx: SignoffContext,
    state: _WorktreeState,
    recovery_mode: bool,
    gate_ticket: GateGuardTicket | None = None,
) -> _CommitResult:
    with ctx.tracker.step(ctx.main_repo.name, ctx.request.ticket, "worktree_commit"):
        if recovery_mode:
            return _prepare_recovery_worktree(ctx, state, gate_ticket)
        return _commit_normal_worktree(ctx, state, gate_ticket)


def _ff_merge_into_base(main_repo: Path, base_branch: str, task_branch: str) -> None:
    if not is_tree_clean(main_repo):
        raise SignoffError(dirty_main_tree_merge_message(main_repo.name), reason="dirty_main_tree")
    res_curr_main = run_git_read(main_repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    curr_main = (res_curr_main.stdout or "").strip()
    if curr_main != base_branch:
        res_co_main = run_git_write(main_repo, ["checkout", base_branch])
        if res_co_main.returncode != 0:
            raise SignoffError(
                base_checkout_failed_message(base_branch, main_repo.name, git_output(res_co_main)),
                reason="branch_checkout_failed",
            )
    res_merge = run_git_write(main_repo, ["merge", "--ff-only", task_branch])
    if res_merge.returncode != 0:
        raise SignoffError(merge_failed_message(task_branch, git_output(res_merge)), reason="merge_failed")


def _persist_recovery_signoff_on_base(ctx: SignoffContext, state: _WorktreeState, commit_res: _CommitResult) -> str:
    ticket = ctx.request.ticket
    main_task_file = ctx.main_repo / "docs" / "tasks" / state.task_file.name
    if commit_res.preserved_task_content:
        atomic_write_text(main_task_file, commit_res.preserved_task_content)
    else:
        write_task_signoff(
            main_task_file,
            zmieniono=ctx.request.zmieniono,
            zmierzono=ctx.request.zmierzono,
            nie_uruchomiono=ctx.request.nie_uruchomiono,
            co_by_to_obaliło=ctx.request.co_by_to_obaliło,
        )

    main_backlog = ctx.main_repo / "docs" / "plans" / "backlog.md"
    if commit_res.preserved_backlog_content and "ZAMKNIĘTY" in commit_res.preserved_backlog_content:
        atomic_write_text(main_backlog, commit_res.preserved_backlog_content)
    else:
        update_backlog(main_backlog, ticket, date_str=ctx.request.date_str)

    extra_paths = [main_backlog.relative_to(ctx.main_repo).as_posix()] if main_backlog.is_file() else []
    commit_sha = commit_task_signoff(
        ctx.main_repo,
        ticket,
        task_rel_path=main_task_file.relative_to(ctx.main_repo).as_posix(),
        extra_paths=extra_paths,
    )
    logger.info("AGP-086: Recovery Mode utrwalił commit odbioru zadania %s na gałęzi bazowej: %s", ticket, commit_sha)
    return commit_sha


def _run_git_merge_step(
    ctx: SignoffContext,
    state: _WorktreeState,
    commit_res: _CommitResult,
    recovery_mode: bool,
) -> tuple[str, float]:
    ticket = ctx.request.ticket
    commit_sha = commit_res.commit_sha
    with ctx.tracker.step(ctx.main_repo.name, ticket, "git_merge"):
        t_step = time.perf_counter()
        _ff_merge_into_base(ctx.main_repo, state.base_branch, state.task_branch)
        merge_ms = (time.perf_counter() - t_step) * 1000.0
        logger.debug("Odbiór krok [merge] %s: %.1f ms", ticket, merge_ms)

        # AGP-086: Jeśli w trybie recovery commit odbioru nie został utrwalony na gałęzi zadania,
        # utrwalamy zmiany w pliku zadania i backlogu na gałęzi bazowej.
        if recovery_mode and not commit_res.committed_on_task_branch:
            commit_sha = _persist_recovery_signoff_on_base(ctx, state, commit_res)
    return commit_sha, merge_ms


def _load_worktree_state(ctx: SignoffContext, task_worktree_path: Path) -> tuple[_WorktreeState, bool]:
    ticket = ctx.request.ticket
    task_branch = _resolve_worktree_branch(ctx.main_repo, task_worktree_path, ticket)
    task_file = find_task_file(task_worktree_path, ticket, in_worktree=True)
    task_data = parse_task_file(task_file, repo_path=ctx.main_repo)
    base_branch = detect_base_branch(ctx.main_repo)
    state = _WorktreeState(
        worktree_path=task_worktree_path,
        task_branch=task_branch,
        base_branch=base_branch,
        task_file=task_file,
    )
    return state, task_data.get("status") == "CLOSED"


def run_worktree_signoff(ctx: SignoffContext, task_worktree_path: Path) -> dict[str, Any]:
    """Realizuje pełny potok odbioru zadania w dedykowanym drzewie roboczym worktree."""
    ticket = ctx.request.ticket
    _pre_check_worktree(ctx, task_worktree_path)
    state, is_closed = _load_worktree_state(ctx, task_worktree_path)

    recovery_mode = False
    if is_closed:
        if state.task_branch and is_ancestor(ctx.main_repo, state.task_branch, state.base_branch):
            return _finish_already_merged(ctx, state)
        logger.info("Zadanie %s w worktree ma status CLOSED, ale nie jest scalone — uruchomienie Recovery Mode.", ticket)
        recovery_mode = True

    gate_ticket = check_gate_before_rebase(ctx.main_repo, ticket, state.task_branch, state.base_branch)
    commit_res = _run_worktree_commit_step(ctx, state, recovery_mode, gate_ticket)
    commit_sha, merge_ms = _run_git_merge_step(ctx, state, commit_res, recovery_mode)
    # AGP-039: zamknięcie karty zadania następuje dopiero po udanym `merge --ff-only`, przed usunięciem worktree.
    terminal_closed, term_ms = _run_herdr_cleanup(ctx, task_worktree_path)
    cleanup_msg, wt_rm_ms = _run_worktree_remove_step(ctx, state)
    sb_updated, sb_committed, sb_ms = run_second_brain_sync(ctx, ctx.main_repo, commit_sha)

    release_worktree_trust(task_worktree_path)
    timing = (
        f"rebase={commit_res.rebase_ms:.0f} ms, merge={merge_ms:.0f} ms, "
        f"karta={term_ms:.0f} ms, wt_rm={wt_rm_ms:.0f} ms, sb={sb_ms:.0f} ms"
    )
    steps = finalize_signoff(ctx, ctx.main_repo, (ctx.main_repo, task_worktree_path), sb_committed, timing)

    return build_worktree_result(
        SignoffOutcome(
            ticket=ticket, repo_name=ctx.main_repo.name, commit_sha=commit_sha, branch=state.base_branch,
            merged_branch=state.task_branch, terminal_closed=terminal_closed,
            backlog_updated=commit_res.backlog_updated, second_brain_updated=sb_updated,
            second_brain_committed=sb_committed, steps=steps,
            worktree_path=task_worktree_path, cleanup_message=cleanup_msg,
        )
    )
