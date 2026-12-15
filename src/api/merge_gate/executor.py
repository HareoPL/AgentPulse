"""Wykonanie pojedynczego przebiegu bramki scalenia w izolowanym klonie (AGP-111, D-20).

Realizuje klon `--no-hardlinks`, rebase funkcją odbioru `rebase_onto_base`, wyliczenie
skrótu drzewa bez ścieżek D3, diff płotu, wbudowane kontrole `@refs` i `@main-drift`,
bramkę `range` z hookami z `main` oraz bramkę `tests`.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from src.adapters.gate_runner import (
    HostGateExecutor,
    checkout_main_hooks,
    cleanup_work_dir,
    clone_and_rebase,
    make_run_work_dir,
    restore_branch_tree,
)
from src.adapters.git.repo_state import RebaseConflictError
from src.adapters.merge_gate_store import MergeGateStore, RunStartSpec
from src.api.merge_gate.git_state import (
    RepoGateContext,
    is_commit_ancestor,
    read_commits_in_range,
    read_fence_text,
    read_filtered_tree_hash,
    read_initial_fence_text,
)
from src.domain.merge_gate import (
    SUMMARY_ENV_UNAVAILABLE,
    SUMMARY_MAIN_REWRITTEN,
    SUMMARY_REBASE_CONFLICT,
    compute_fence_diff,
    evaluate_gates_status,
    evaluate_main_drift,
    evaluate_refs,
    is_builtin_gate,
    parse_pytest_summary,
)
from src.ports.merge_gate import GateExecutor, GateListSource, GateResult, GateSpec

logger = logging.getLogger("agentpulse.merge_gate")
_PRE_TEST_GATES: frozenset[str] = frozenset({"refs", "main-drift", "range"})


@dataclass(frozen=True)
class RunDeps:
    """Zależności wstrzykiwane do wykonania jednego przebiegu bramki."""

    store: MergeGateStore
    gate_list_source: GateListSource
    executors: Mapping[str, GateExecutor]
    tmp_root: Path
    clock: Callable[[], float]
    is_cancelled: Callable[[], bool]


def _run_refs_gate(clone_repo: Path, ctx: RepoGateContext) -> GateResult:
    t0 = time.monotonic()
    commits = read_commits_in_range(clone_repo, ctx.main_sha, "HEAD", with_files=False)
    ok, summary = evaluate_refs(commits, ctx.ticket)
    dur = int((time.monotonic() - t0) * 1000)
    return GateResult("refs", ctx.branch_sha, "pass" if ok else "fail", 0 if ok else 1, dur, summary)


def _run_main_drift_gate(repo_path: Path, ctx: RepoGateContext, store: MergeGateStore, clock: Callable[[], float]) -> GateResult:
    t0 = time.monotonic()
    anchor = store.get_main_anchor(ctx.repo_name)
    if anchor is None:
        store.set_main_anchor(ctx.repo_name, ctx.main_sha, clock())
        dur = int((time.monotonic() - t0) * 1000)
        return GateResult("main-drift", ctx.branch_sha, "pass", 0, dur, "Zapisano początkowy punkt odniesienia main")
    if not is_commit_ancestor(repo_path, anchor, ctx.main_sha):
        dur = int((time.monotonic() - t0) * 1000)
        return GateResult("main-drift", ctx.branch_sha, "fail", 1, dur, SUMMARY_MAIN_REWRITTEN)
    commits = read_commits_in_range(repo_path, anchor, ctx.main_sha, with_files=True)
    ok, summary = evaluate_main_drift(commits)
    dur = int((time.monotonic() - t0) * 1000)
    return GateResult("main-drift", ctx.branch_sha, "pass" if ok else "fail", 0 if ok else 1, dur, summary)


def _run_builtin_gate(
    spec: GateSpec, repo_path: Path, clone_repo: Path, ctx: RepoGateContext, deps: RunDeps,
) -> GateResult:
    cmd0 = spec.command[0]
    if cmd0 == "@refs":
        return _run_refs_gate(clone_repo, ctx)
    if cmd0 == "@main-drift":
        return _run_main_drift_gate(repo_path, ctx, deps.store, deps.clock)
    return GateResult(spec.id, ctx.branch_sha, "error", None, 0, f"Nieznana kontrola wbudowana: {cmd0}")


def _profiles_missing(executor: GateExecutor) -> bool:
    source_env = getattr(executor, "_source_env", None)
    env_map = os.environ if source_env is None else source_env
    return not bool(env_map.get("AGENTPULSE_PROFILES"))


def _invoke_executor(
    executor: GateExecutor, spec: GateSpec, clone_repo: Path, work_dir: Path, sha: str, extra_env: Mapping[str, str] | None,
) -> GateResult:
    if isinstance(executor, HostGateExecutor):
        return executor.run(spec, clone_repo, sha, home_dir=work_dir / "home", extra_env=extra_env)
    return executor.run(spec, clone_repo, sha)


def _run_external_gate(
    spec: GateSpec, clone_repo: Path, work_dir: Path, ctx: RepoGateContext, deps: RunDeps,
) -> GateResult:
    executor = deps.executors.get(spec.env)
    if executor is None:
        return GateResult(spec.id, ctx.branch_sha, "unavailable", None, 0, SUMMARY_ENV_UNAVAILABLE)

    resolved_cmd = tuple(ctx.main_sha if part == "<main>" else part for part in spec.command)
    effective_spec = GateSpec(
        id=spec.id, env=spec.env, command=resolved_cmd, cwd=spec.cwd, timeout_s=spec.timeout_s, required=spec.required,
    )
    is_range = spec.id == "range" or "<main>" in spec.command
    if is_range:
        checkout_main_hooks(clone_repo, ctx.main_sha)
        try:
            res = _invoke_executor(
                executor, effective_spec, clone_repo, work_dir, ctx.branch_sha, {"SELFTEST_NO_DOCKER": "1"},
            )
        finally:
            restore_branch_tree(clone_repo)
        return res

    res = _invoke_executor(executor, effective_spec, clone_repo, work_dir, ctx.branch_sha, None)
    if spec.id == "tests" and isinstance(executor, HostGateExecutor):
        parsed = parse_pytest_summary(res.log_tail, res.exit_code, profiles_missing=_profiles_missing(executor))
        return GateResult(
            gate_id=res.gate_id, sha=res.sha, status=res.status, exit_code=res.exit_code,
            duration_ms=res.duration_ms, summary=parsed, log_tail=res.log_tail, tool_versions=res.tool_versions,
        )
    return res


def _early_gate_failed(results: list[GateResult]) -> bool:
    return any(r.gate_id in _PRE_TEST_GATES and r.status != "pass" for r in results)


def _record_error_run(deps: RunDeps, ctx: RepoGateContext, summary: str) -> None:
    now = deps.clock()
    deps.store.update_run(
        ctx.repo_name, ctx.ticket, ctx.branch_sha, now=now,
        status="error", tree_hash="", summary=summary, work_dir="", finished_at=now,
    )


def _prepare_clone(repo_path: Path, work_dir: Path, ctx: RepoGateContext, deps: RunDeps) -> Path | None:
    try:
        return clone_and_rebase(
            repo_path, work_dir,
            base_branch=ctx.base_branch, main_sha=ctx.main_sha,
            task_branch=ctx.task_branch or "", branch_sha=ctx.branch_sha, ticket=ctx.ticket,
        )
    except RebaseConflictError:
        _record_error_run(deps, ctx, SUMMARY_REBASE_CONFLICT)
        return None
    except Exception as exc:
        logger.warning("Bramka scalenia %s/%s: błąd klonu lub rebase: %s", ctx.repo_name, ctx.ticket, exc)
        _record_error_run(deps, ctx, f"Błąd klonu lub rebase: {exc}")
        return None


def _run_specs(
    specs: list[GateSpec], repo_path: Path, clone_repo: Path, work_dir: Path, ctx: RepoGateContext, deps: RunDeps,
) -> list[GateResult] | None:
    results: list[GateResult] = []
    for idx, spec in enumerate(specs):
        if deps.is_cancelled():
            return None
        if spec.id == "tests" and _early_gate_failed(results):
            continue
        res = (
            _run_builtin_gate(spec, repo_path, clone_repo, ctx, deps)
            if is_builtin_gate(spec)
            else _run_external_gate(spec, clone_repo, work_dir, ctx, deps)
        )
        results.append(res)
        deps.store.save_gate_result(ctx.repo_name, ctx.ticket, ctx.branch_sha, idx, res)
    return None if deps.is_cancelled() else results


def execute_gate_run(repo_path: Path, ctx: RepoGateContext, deps: RunDeps) -> None:
    """Wykonuje pełny przebieg bramki dla `(repo_path, ctx)` i zapisuje wyniki w magazynie."""
    started = deps.clock()
    work_dir = make_run_work_dir(ctx.repo_name, deps.tmp_root)
    deps.store.create_or_replace_run(RunStartSpec(
        repo=ctx.repo_name, ticket=ctx.ticket, sha=ctx.branch_sha, status="running",
        main_sha=ctx.main_sha, main_filtered_hash=ctx.main_filtered_hash,
        fence_hash=ctx.fence_hash, now=started, work_dir=str(work_dir), started_at=started,
    ))
    try:
        clone_repo = _prepare_clone(repo_path, work_dir, ctx, deps)
        if clone_repo is None:
            return
        tree_hash = read_filtered_tree_hash(clone_repo, "HEAD")
        initial_fence = read_initial_fence_text(repo_path, ctx.base_branch, ctx.task_branch or "", ctx.ticket)
        fence_diff = compute_fence_diff(initial_fence, read_fence_text(repo_path, ctx.main_sha, ctx.ticket), ctx.ticket)
        specs = deps.gate_list_source.gates_for(repo_path, ctx.ticket)
        results = _run_specs(specs, repo_path, clone_repo, work_dir, ctx, deps)
        if results is None:
            return
        final_status = evaluate_gates_status(specs, results)
        finished = deps.clock()
        failed_parts = [f"{r.gate_id}: {r.summary}" for r in results if r.status != "pass"]
        summary = "OK" if final_status == "pass" else ("; ".join(failed_parts) or "Bramki nie przeszły")
        deps.store.update_run(
            ctx.repo_name, ctx.ticket, ctx.branch_sha, now=finished,
            status=final_status, tree_hash=tree_hash, fence_diff=fence_diff,
            summary=summary, work_dir="", finished_at=finished,
        )
        if final_status == "pass":
            deps.store.set_main_anchor(ctx.repo_name, ctx.main_sha, finished)
    finally:
        cleanup_work_dir(work_dir, allowed_root=deps.tmp_root)
