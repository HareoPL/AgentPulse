"""Scalanie gałęzi, commity odbioru, deterministyczny rebase i semantyczne rozwiązywanie konfliktów (AGP-017, AGP-026, AGP-173)."""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.git.repo_state import (
    AUTO_RESOLVABLE_PATHS,
    IDENTITY_HINT,
    REBASE_FAILED_REASON,
    RebaseConflictError,
    _IDENTITY_ERROR_RE,
    abort_rebase,
    detect_base_branch,
    get_conflicted_files,
    head_short_sha,
    is_ancestor,
    is_rebase_in_progress,
)
from src.git_runner import SignoffError, git_output, run_git_read, run_git_write
from src.io_utils import atomic_write_text, merge_changelog_contents
# Odstępstwo od pkt 3 kb_layer_packages.md przyjęte decyzją Właściciela w płocie docs/tasks/AGP-125.md (AGP-127).
from src.domain.backlog_merge import (
    BacklogMergeConflict,
    merge_backlog_three_way,
    merge_backlog_two_way,
)

logger = logging.getLogger("agentpulse.git_ops")

_TASK_BRANCH_PREFIXES = ("feat/", "fix/", "refactor/", "perf/", "chore/")


@dataclass(frozen=True)
class _RebaseContext:
    repo: Path
    task_branch: str
    base_branch: str
    ticket: str


def _should_merge_branch(target_branch: str, base_branch: str, branch_to_merge: str | None) -> bool:
    if not target_branch or target_branch == base_branch:
        return False
    return target_branch.startswith(_TASK_BRANCH_PREFIXES) or branch_to_merge is not None


def _ff_merge_branch(repo_path: Path, base_branch: str, current_branch: str, target_branch: str) -> dict[str, Any]:
    if current_branch != base_branch:
        res_checkout = run_git_write(repo_path, ["checkout", base_branch])
        if res_checkout.returncode != 0:
            raise RuntimeError(f"Błąd 'git checkout {base_branch}': {git_output(res_checkout)}")

    res_merge = run_git_write(repo_path, ["merge", "--ff-only", target_branch])
    if res_merge.returncode != 0:
        err = git_output(res_merge)
        run_git_write(repo_path, ["checkout", target_branch])
        raise RuntimeError(f"Błąd 'git merge --ff-only {target_branch}': {err}")

    run_git_write(repo_path, ["branch", "-d", target_branch])
    return {"switched": True, "merged_branch": target_branch, "current_branch": base_branch}


def merge_to_main_if_needed(repo_path: Path, branch_to_merge: str | None = None) -> dict[str, Any]:
    """Przełącza repozytorium na gałąź bazową (main/master) i wykonuje git merge --ff-only."""
    base_branch = detect_base_branch(repo_path)
    res_branch = run_git_read(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"])
    current_branch = (res_branch.stdout or "").strip() if res_branch.returncode == 0 else ""
    target_branch = branch_to_merge or current_branch

    if _should_merge_branch(target_branch, base_branch, branch_to_merge):
        return _ff_merge_branch(repo_path, base_branch, current_branch, target_branch)
    return {"switched": False, "merged_branch": None, "current_branch": current_branch or base_branch}


def _collect_signoff_paths(
    repo_path: Path,
    ticket: str,
    task_rel_path: str | Path | None,
    extra_paths: list[str | Path] | None,
) -> list[str]:
    rel_path = str(task_rel_path) if task_rel_path else f"docs/tasks/{ticket}.md"
    paths_to_add: list[str] = [rel_path]
    if extra_paths is not None:
        paths_to_add.extend(str(p) for p in extra_paths)
        return paths_to_add
    backlog_rel = Path("docs/plans/backlog.md")
    if (repo_path / backlog_rel).is_file():
        paths_to_add.append(backlog_rel.as_posix())
    return paths_to_add


def commit_task_signoff(
    repo_path: Path,
    ticket: str,
    task_rel_path: str | Path | None = None,
    extra_paths: list[str | Path] | None = None,
) -> str:
    """Tworzy commit Git dla pliku zadania oraz backlogu ze stopkami Refs: i Wyrocznia:."""
    paths_to_add = _collect_signoff_paths(repo_path, ticket, task_rel_path, extra_paths)
    res_add = run_git_write(repo_path, ["add", *paths_to_add])
    if res_add.returncode != 0:
        raise RuntimeError(f"Błąd 'git add': {git_output(res_add)}")

    commit_msg = f"docs(tasks): odbior wlasciciela i zamkniecie zadania {ticket}"
    commit_args = ["commit", "-m", commit_msg, "--trailer", f"Refs: {ticket}", "--trailer", "Wyrocznia: odbior wlasciciela"]
    res_commit = run_git_write(repo_path, commit_args)
    stdout, stderr = res_commit.stdout or "", res_commit.stderr or ""
    if res_commit.returncode != 0 and "nothing to commit" not in stdout and "nothing to commit" not in stderr:
        raw_err = stderr.strip() or stdout.strip()
        raise RuntimeError(f"Bramka Gita odrzuciła commit odbioru zadania {ticket}:\n{raw_err}")

    return head_short_sha(repo_path)


def resolve_changelog_conflict(repo_path: Path | str) -> bool:
    """Odczytuje wersje CHANGELOG.md z indeksu Git (:2 i :3), scala je semantycznie i dodaje do indeksu."""
    repo = Path(repo_path)
    res_base = run_git_read(repo, ["show", ":2:docs/CHANGELOG.md"])
    res_task = run_git_read(repo, ["show", ":3:docs/CHANGELOG.md"])
    if res_base.returncode != 0 or res_task.returncode != 0:
        logger.warning("Nie udało się odczytać etapów :2 lub :3 docs/CHANGELOG.md")
        return False

    merged_text = merge_changelog_contents(res_base.stdout, res_task.stdout)
    atomic_write_text(repo / "docs" / "CHANGELOG.md", merged_text)
    res_add = run_git_write(repo, ["add", "docs/CHANGELOG.md"])
    return res_add.returncode == 0


def merge_backlog_contents(
    base_text: str,
    task_text: str,
    ancestor_text: str | None = None,
) -> str:
    """Semantycznie scala zawartość docs/plans/backlog.md z gałęzi bazowej i zadaniowej.

    Bez `ancestor_text` zachowuje regułę dwustronną z AGP-026; z `ancestor_text` wykonuje scalanie
    trójstronne w `src.domain.backlog_merge` i przy konflikcie podnosi `BacklogMergeConflict` (AGP-125).
    """
    if ancestor_text is None:
        return merge_backlog_two_way(base_text, task_text)
    result = merge_backlog_three_way(base_text, task_text, ancestor_text)
    if result.conflicts or result.text is None:
        raise BacklogMergeConflict(result.conflicts)
    return result.text


def resolve_backlog_conflict(repo_path: Path | str) -> bool:
    """Odczytuje etapy :1, :2 i :3 docs/plans/backlog.md z indeksu Git, scala je i dodaje do indeksu."""
    repo = Path(repo_path)
    res_base = run_git_read(repo, ["show", ":2:docs/plans/backlog.md"])
    res_task = run_git_read(repo, ["show", ":3:docs/plans/backlog.md"])
    if res_base.returncode != 0 or res_task.returncode != 0:
        logger.warning("Nie udało się odczytać etapów :2 lub :3 docs/plans/backlog.md")
        return False

    res_ancestor = run_git_read(repo, ["show", ":1:docs/plans/backlog.md"])
    if res_ancestor.returncode != 0:
        logger.warning("Brak etapu :1 docs/plans/backlog.md (plik dodany po obu stronach) — scalanie dwustronne")
        merged_text = merge_backlog_two_way(res_base.stdout, res_task.stdout)
    else:
        result = merge_backlog_three_way(res_base.stdout, res_task.stdout, res_ancestor.stdout)
        if result.conflicts or result.text is None:
            logger.warning(
                "Konflikt scalania docs/plans/backlog.md dla pozycji: %s",
                ", ".join(result.conflicts),
            )
            return False
        merged_text = result.text

    atomic_write_text(repo / "docs" / "plans" / "backlog.md", merged_text)
    res_add = run_git_write(repo, ["add", "docs/plans/backlog.md"])
    return res_add.returncode == 0


def _rebase_failed(repo: Path, task_branch: str, base_branch: str, ticket: str, git_text: str) -> SignoffError:
    """Rebase zatrzymany bez skonfliktowanych plików (np. brak tożsamości gita) — uczciwy powód zamiast „konfliktu” (AGP-056)."""
    who = f"Zadanie {ticket}: rebase" if ticket else "Rebase"
    msg = f"{who} gałęzi '{task_branch}' na '{base_branch}' nie powiódł się (bez konfliktów w plikach): {git_text or 'brak komunikatu gita'}"
    if _IDENTITY_ERROR_RE.search(git_text):
        msg += f" {IDENTITY_HINT}"
    logger.warning("Rebase w %s przerwany: %s", repo, git_text)
    return SignoffError(msg, reason=REBASE_FAILED_REASON)


def _conflict_message(ticket: str, where: str) -> str:
    """Komunikat prawdziwego konfliktu rebase (niepusta lista plików)."""
    if ticket:
        return f"Zadanie {ticket} ukończone, konflikt w {where} do zatwierdzenia przez człowieka."
    return f"Konflikt w {where} do zatwierdzenia przez człowieka."


def _resolve_auto_conflicts(repo: Path, conflicts: list[str], ticket: str, resolved: list[str]) -> None:
    """Scala semantycznie konflikty w CHANGELOG.md / backlog.md (AGP-017, AGP-026); porażka ⇒ abort i `RebaseConflictError`."""
    for rel_path, resolver, label in (
        ("docs/CHANGELOG.md", resolve_changelog_conflict, "CHANGELOG.md"),
        ("docs/plans/backlog.md", resolve_backlog_conflict, "docs/plans/backlog.md"),
    ):
        if rel_path not in conflicts:
            continue
        if not resolver(repo):
            abort_rebase(repo)
            raise RebaseConflictError(_conflict_message(ticket, label), conflicted_files=conflicts, ticket=ticket)
        if rel_path not in resolved:
            resolved.append(rel_path)


def _continue_after_auto_resolve(ctx: _RebaseContext, last_text: str) -> str:
    res_cont = run_git_write(
        ctx.repo,
        ["-c", "core.editor=true", "rebase", "--continue"],
        extra_env={"GIT_EDITOR": "true"},
    )
    if res_cont.returncode == 0:
        return last_text
    out = (res_cont.stderr or "") + (res_cont.stdout or "")
    next_text = git_output(res_cont)
    if "git rebase --skip" in out or "did you forget to use 'git add'" in out:
        res_skip = run_git_write(ctx.repo, ["rebase", "--skip"])
        return git_output(res_skip) if res_skip.returncode != 0 else next_text
    if not is_rebase_in_progress(ctx.repo):
        raise _rebase_failed(ctx.repo, ctx.task_branch, ctx.base_branch, ctx.ticket, next_text)
    return next_text


def _process_rebase_loop(ctx: _RebaseContext, initial_text: str) -> list[str]:
    conflicts_resolved: list[str] = []
    last_text = initial_text
    while is_rebase_in_progress(ctx.repo):
        conflicts = [c.replace("\\", "/") for c in get_conflicted_files(ctx.repo)]
        if not conflicts:
            abort_rebase(ctx.repo)
            raise _rebase_failed(ctx.repo, ctx.task_branch, ctx.base_branch, ctx.ticket, last_text)
        if not set(conflicts).issubset(AUTO_RESOLVABLE_PATHS):
            abort_rebase(ctx.repo)
            raise RebaseConflictError(
                _conflict_message(ctx.ticket, f"plikach ({', '.join(conflicts)})"),
                conflicted_files=conflicts,
                ticket=ctx.ticket,
            )
        _resolve_auto_conflicts(ctx.repo, conflicts, ctx.ticket, conflicts_resolved)
        last_text = _continue_after_auto_resolve(ctx, last_text)
    return conflicts_resolved


def rebase_onto_base(
    repo_path: Path | str,
    base_branch: str,
    task_branch: str | None = None,
    ticket: str = "",
) -> dict[str, Any]:
    """Automatyczny rebase gałęzi zadaniowej na bazową z semantycznym scalaniem CHANGELOG i backlog.md (AGP-017, AGP-026).

    `RebaseConflictError` wyłącznie przy niepustej liście skonfliktowanych plików; rebase zatrzymany albo
    nieuruchomiony bez konfliktów ⇒ `abort_rebase` i `SignoffError(reason="rebase_failed")` z treścią gita (AGP-056).
    """
    repo = Path(repo_path)
    current_task_branch = task_branch or (run_git_read(repo, ["rev-parse", "--abbrev-ref", "HEAD"]).stdout or "").strip()
    if not current_task_branch or current_task_branch == base_branch:
        return {"rebased": False, "conflicts_resolved": []}
    if is_ancestor(repo, base_branch, current_task_branch):
        return {"rebased": False, "conflicts_resolved": []}

    res_rb = run_git_write(repo, ["rebase", base_branch])
    if not is_rebase_in_progress(repo):
        if res_rb.returncode == 0:
            return {"rebased": True, "conflicts_resolved": []}
        raise _rebase_failed(repo, current_task_branch, base_branch, ticket, git_output(res_rb))

    ctx = _RebaseContext(repo=repo, task_branch=current_task_branch, base_branch=base_branch, ticket=ticket)
    conflicts_resolved = _process_rebase_loop(ctx, git_output(res_rb))
    return {"rebased": True, "conflicts_resolved": conflicts_resolved}
