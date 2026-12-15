"""Odczyty stanu Git dla bramki scalenia (AGP-111, D-20, D3).

Wyznacza gałąź zadania tą samą regułą co odbiór, efektywne SHA (rodzic dla commita odbioru),
filtrowany skrót drzewa bez ścieżek Planisty D3, płot z `main` i ze startu gałęzi oraz
listy commitów dla kontroli `@refs` i `@main-drift`.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from src.adapters.git.repo_state import detect_base_branch, find_task_branch
from src.adapters.git.worktree_registry import resolve_task_worktree
from src.domain.merge_gate import (
    CommitInfo,
    compute_filtered_tree_hash,
    hash_text,
    is_signoff_commit_body,
)
from src.git_runner import run_git_read

_ZERO_SHA = "0" * 40


@dataclass(frozen=True)
class RepoGateContext:
    """Spójna migawka gałęzi zadania i gałęzi bazowej w repozytorium."""

    repo_name: str
    ticket: str
    base_branch: str
    task_branch: str | None
    applicable: bool
    branch_sha: str
    main_sha: str
    main_filtered_hash: str
    fence_hash: str
    worktree_path: Path | None = None


def resolve_task_branch_for_gate(repo_path: Path, ticket: str) -> tuple[str | None, str, Path | None]:
    """Reguła odbioru: `find_task_branch`, a bez niej gałąź drzewa zadania; bazowa ⇒ `(None, base, wt)`."""
    base_branch = detect_base_branch(repo_path)
    wt_path = resolve_task_worktree(repo_path, ticket, repair=False)
    branch = find_task_branch(repo_path, ticket)
    if not branch:
        tree = wt_path if wt_path is not None and wt_path.is_dir() else repo_path
        res = run_git_read(tree, ["rev-parse", "--abbrev-ref", "HEAD"])
        cand = (res.stdout or "").strip() if res.returncode == 0 else ""
        if cand and cand != "HEAD":
            branch = cand
    if not branch or branch == base_branch:
        return None, base_branch, wt_path
    return branch, base_branch, wt_path


def _is_ticket_signoff_commit(repo_path: Path, sha: str, ticket: str) -> bool:
    res = run_git_read(repo_path, ["log", "-1", "--format=%B", sha])
    if res.returncode != 0:
        return False
    body = (res.stdout or "").strip()
    has_ticket = bool(re.search(rf"^Refs:\s*{re.escape(ticket)}\b", body, re.MULTILINE | re.IGNORECASE))
    return has_ticket and is_signoff_commit_body(body)


def resolve_effective_head(repo_path: Path, ref: str, ticket: str) -> str:
    """Pełne SHA `ref`; jeśli `ref` to commit odbioru tego ticketu, zwraca SHA jego rodzica."""
    res = run_git_read(repo_path, ["rev-parse", "--verify", f"{ref}^{{commit}}"])
    if res.returncode != 0:
        return ""
    sha = (res.stdout or "").strip()
    if not sha:
        return ""
    if _is_ticket_signoff_commit(repo_path, sha, ticket):
        parent = run_git_read(repo_path, ["rev-parse", "--verify", f"{sha}^"])
        if parent.returncode == 0 and (parent.stdout or "").strip():
            return (parent.stdout or "").strip()
    return sha


def read_filtered_tree_hash(repo_path: Path, ref: str) -> str:
    """SHA-256 drzewa `ref` po wykluczeniu ścieżek Planisty D3."""
    if not ref:
        return ""
    res = run_git_read(repo_path, ["-c", "core.quotepath=off", "ls-tree", "-r", "-z", ref])
    if res.returncode != 0:
        return ""
    entries: list[tuple[str, str, str]] = []
    for chunk in (res.stdout or "").split("\0"):
        if not chunk or "\t" not in chunk:
            continue
        meta, rel_path = chunk.split("\t", 1)
        parts = meta.split()
        if len(parts) >= 3:
            entries.append((parts[0], parts[2], rel_path))
    return compute_filtered_tree_hash(entries)


def read_fence_text(repo_path: Path, ref: str, ticket: str) -> str | None:
    """Odczytuje `docs/tasks/<ticket>.md` z rewizji `ref` albo `None`, gdy brak."""
    if not ref:
        return None
    res = run_git_read(repo_path, ["show", f"{ref}:docs/tasks/{ticket}.md"])
    return res.stdout if res.returncode == 0 else None


def read_initial_fence_text(repo_path: Path, base_branch: str, task_branch: str, ticket: str) -> str | None:
    """Płot z chwili utworzenia gałęzi (najstarszy wpis reflogu gałęzi, a gdy go nie ma — `merge-base`)."""
    reflog = run_git_read(repo_path, ["reflog", "show", "--format=%H", f"refs/heads/{task_branch}"])
    if reflog.returncode == 0:
        shas = [line.strip() for line in (reflog.stdout or "").splitlines() if line.strip() and line.strip() != _ZERO_SHA]
        if shas:
            oldest = read_fence_text(repo_path, shas[-1], ticket)
            if oldest is not None:
                return oldest
    mb = run_git_read(repo_path, ["merge-base", base_branch, task_branch])
    if mb.returncode == 0 and (mb.stdout or "").strip():
        return read_fence_text(repo_path, (mb.stdout or "").strip(), ticket)
    return None


def is_commit_ancestor(repo_path: Path, ancestor: str, descendant: str) -> bool:
    """True, gdy `ancestor` jest przodkiem `descendant` w repozytorium."""
    if not ancestor or not descendant:
        return False
    return run_git_read(repo_path, ["merge-base", "--is-ancestor", ancestor, descendant]).returncode == 0


def read_commits_in_range(
    repo_path: Path, base_ref: str, head_ref: str, *, with_files: bool = False,
) -> list[CommitInfo]:
    """Zwraca commity zakresu `base_ref..head_ref` od najstarszego wraz z opcjonalną listą plików."""
    rev = run_git_read(repo_path, ["rev-list", "--reverse", f"{base_ref}..{head_ref}"])
    if rev.returncode != 0:
        return []
    commits: list[CommitInfo] = []
    for sha in (line.strip() for line in (rev.stdout or "").splitlines() if line.strip()):
        subj = (run_git_read(repo_path, ["log", "-1", "--format=%s", sha]).stdout or "").strip()
        body = (run_git_read(repo_path, ["log", "-1", "--format=%B", sha]).stdout or "").strip()
        files: tuple[str, ...] = ()
        if with_files:
            dt = run_git_read(repo_path, ["-c", "core.quotepath=off", "diff-tree", "--no-commit-id", "--name-only", "-r", "--root", sha])
            files = tuple(line.strip() for line in (dt.stdout or "").splitlines() if line.strip())
        commits.append(CommitInfo(sha=sha, subject=subj, body=body, files=files))
    return commits


def read_repo_context(repo_path: Path, ticket: str, *, explicit_branch: str | None = None) -> RepoGateContext:
    """Zbiera kompletny stan gałęzi zadania i gałęzi bazowej dla oceny bramki."""
    if explicit_branch is not None:
        base_branch = detect_base_branch(repo_path)
        wt_path = resolve_task_worktree(repo_path, ticket, repair=False)
        task_branch = explicit_branch if (explicit_branch and explicit_branch != base_branch) else None
    else:
        task_branch, base_branch, wt_path = resolve_task_branch_for_gate(repo_path, ticket)
    main_res = run_git_read(repo_path, ["rev-parse", "--verify", f"{base_branch}^{{commit}}"])
    main_sha = (main_res.stdout or "").strip() if main_res.returncode == 0 else ""
    main_filtered_hash = read_filtered_tree_hash(repo_path, main_sha) if main_sha else ""
    fence_hash = hash_text(read_fence_text(repo_path, main_sha, ticket)) if main_sha else ""
    if not task_branch:
        return RepoGateContext(
            repo_name=repo_path.name, ticket=ticket, base_branch=base_branch, task_branch=None,
            applicable=False, branch_sha="", main_sha=main_sha,
            main_filtered_hash=main_filtered_hash, fence_hash=fence_hash, worktree_path=wt_path,
        )
    branch_sha = resolve_effective_head(repo_path, task_branch, ticket)
    return RepoGateContext(
        repo_name=repo_path.name, ticket=ticket, base_branch=base_branch, task_branch=task_branch,
        applicable=bool(branch_sha), branch_sha=branch_sha, main_sha=main_sha,
        main_filtered_hash=main_filtered_hash, fence_hash=fence_hash, worktree_path=wt_path,
    )
