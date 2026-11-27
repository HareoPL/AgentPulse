"""Zakładanie, sprzątanie, migawka i wycofywanie drzew roboczych Git worktree i gałęzi (AGP-173)."""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

from src.adapters.git.repo_state import (
    _task_worktree_path,
    configure_worktree_hooks,
    detect_base_branch,
    find_task_branch,
    is_tree_clean,
    slugify,
)
from src.adapters.git.worktree_registry import (
    WorktreePathMismatchError,
    WorktreePermissionError,
    ensure_worktree_usable,
    safe_prune_worktrees,
)
from src.git_runner import GitLockedError, git_output, run_git_read, run_git_write

logger = logging.getLogger("agentpulse.git_ops")


class SubprocessGitAdapter:
    """Produkcyjny adapter portu GitOpsPort wykonujący polecenia Git przez subprocess."""

    def is_tree_clean(self, repo_path: Path) -> bool:
        return is_tree_clean(repo_path)

    def create_worktree(self, repo_path: Path, branch: str, target_dir: Path, base_branch: str = "main") -> None:
        cmd = ["git", "-C", str(repo_path), "worktree", "add", "-b", branch, str(target_dir), base_branch]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"Błąd tworzenia worktree '{target_dir}': {err}")
        configure_worktree_hooks(target_dir)

    def remove_worktree(self, repo_path: Path, target_dir: Path) -> None:
        res = subprocess.run(
            ["git", "-C", str(repo_path), "worktree", "remove", "--force", str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or res.stdout or "").strip()
            raise RuntimeError(f"Błąd usuwania worktree '{target_dir}': {err}")
        safe_prune_worktrees(repo_path)


def _resolve_common_repo(repo: Path) -> Path:
    if not (repo / ".git").is_file():
        return repo
    try:
        res_gcd = run_git_read(repo, ["rev-parse", "--git-common-dir"])
    except OSError as exc:
        logger.debug("Nie udało się odczytać --git-common-dir dla %s: %s", repo, exc)
        return repo
    if res_gcd.returncode != 0 or not res_gcd.stdout:
        return repo
    gcd = Path(res_gcd.stdout.strip())
    if not gcd.is_absolute():
        gcd = (repo / gcd).resolve()
    return gcd.parent if gcd.name == ".git" else repo


def _remove_leftover_dir(worktree_path: Path) -> None:
    if not worktree_path.exists():
        return
    try:
        shutil.rmtree(worktree_path, ignore_errors=True)
    except Exception as e:
        logger.warning("Nie udało się usunąć resztek worktree %s: %s", worktree_path, e)


def cleanup_worktree(repo_path: Path | str, ticket: str) -> dict[str, Any]:
    """Usuwa odizolowany katalog worktree oraz gałąź zadaniową po zwolnieniu blokad procesów."""
    repo = _resolve_common_repo(Path(repo_path).resolve())
    worktree_path = _task_worktree_path(repo, ticket)
    ensure_worktree_usable(repo, worktree_path)  # AGP-036: metadane z innego środowiska -> `remove` zadziała po naprawie
    run_git_write(repo, ["worktree", "remove", "--force", str(worktree_path)])
    _remove_leftover_dir(worktree_path)
    safe_prune_worktrees(repo)

    still_exists = worktree_path.exists()
    task_branch = find_task_branch(repo, ticket)
    if not still_exists and task_branch:
        run_git_write(repo, ["branch", "-d", task_branch])

    if still_exists:
        raise RuntimeError(f"Katalog worktree '{worktree_path.name}' nadal jest zablokowany. Zamknij terminal lub edytor.")

    return {"status": "ok", "ticket": ticket, "message": f"Drzewo robocze dla zadania {ticket} zostało pomyślnie usunięte."}


def _list_branches(repo: Path) -> list[str]:
    """Lokalne gałęzie (`git branch --list`) odczytem bez blokady indeksu (AGP-079)."""
    res = run_git_read(repo, ["branch", "--list"])
    return [re.sub(r"^[*+\s]+", "", line).strip() for line in (res.stdout or "").splitlines() if line.strip()]


def _discard_partial_worktree(repo: Path, worktree_path: Path, branch: str, branch_existed: bool) -> None:
    """Po `git_locked` usuwa to, co zdążyło powstać: katalog worktree i nową gałąź (AGP-079); `*.lock` nietknięte."""
    try:
        if worktree_path.exists():
            run_git_write(repo, ["worktree", "remove", "--force", str(worktree_path)])
            shutil.rmtree(worktree_path, ignore_errors=True)
        safe_prune_worktrees(repo)
        if not branch_existed and branch in _list_branches(repo):
            run_git_write(repo, ["branch", "-D", branch])
    except GitLockedError as exc:
        logger.warning("Nie udało się wycofać częściowego worktree %s (repozytorium zajęte): %s", worktree_path, exc.git_text)


def _check_worktrees_parent_writable(worktrees_parent: Path) -> None:
    if worktrees_parent.exists() and not os.access(worktrees_parent, os.W_OK):
        raise WorktreePermissionError(
            f"Brak uprawnień do zapisu w katalogu drzew roboczych '{worktrees_parent}'. "
            f"Napraw uprawnienia poleceniem:\ndocker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {worktrees_parent.as_posix()}"
        )


def _create_worktree_checked(repo: Path, worktree_path: Path, target_branch: str, base_branch: str) -> None:
    if worktree_path.exists():
        shutil.rmtree(worktree_path, ignore_errors=True)
    branch_existed = target_branch in _list_branches(repo)
    args = (
        ["worktree", "add", str(worktree_path), target_branch]
        if branch_existed
        else ["worktree", "add", "-b", target_branch, str(worktree_path), base_branch]
    )
    try:
        res_wt = run_git_write(repo, args)
    except GitLockedError:
        _discard_partial_worktree(repo, worktree_path, target_branch, branch_existed)
        raise
    if res_wt.returncode != 0:
        raise RuntimeError(f"Błąd tworzenia worktree '{worktree_path}': {git_output(res_wt)}")
    configure_worktree_hooks(worktree_path)


def prepare_worktree(repo: Path, ticket: str, title: str, base_branch: str, dry_run: bool = False) -> tuple[Path, str]:
    """Przygotowuje odizolowane drzewo robocze git worktree dla wskazanego zadania.

    AGP-079: gałąź i worktree powstają przez kolejkę `run_git_write`; po wyczerpaniu ponowień na `*.lock`
    częściowy stan jest wycofywany, a `GitLockedError` idzie do wywołującego (launcher ⇒ 409 `git_locked`).
    """
    worktrees_parent = repo.parent / ".worktrees"
    worktree_path = worktrees_parent / f"{repo.name}-{ticket}"
    if not dry_run:
        _check_worktrees_parent_writable(worktrees_parent)
    worktrees_parent.mkdir(parents=True, exist_ok=True)

    target_branch = find_task_branch(repo, ticket) or f"feat/{ticket}-{slugify(title)}"
    # AGP-036: istniejący katalog z `.git` to żywy worktree (może mieć niezacommitowaną pracę agenta) —
    # nigdy go nie usuwamy; metadane z innego środowiska naprawiamy po bieżącej stronie.
    active = (worktree_path / ".git").is_file()
    if active and not dry_run and not ensure_worktree_usable(repo, worktree_path):
        raise WorktreePathMismatchError(
            f"Worktree '{worktree_path}' istnieje, ale jego metadane gita nie dają się naprawić w tym środowisku "
            f"(git worktree repair). Katalog pozostawiono nietknięty."
        )
    if not active and not dry_run:
        _create_worktree_checked(repo, worktree_path, target_branch, base_branch)
    return worktree_path, target_branch


def create_worktree_for_task(
    repo_path: Path | str,
    ticket: str,
    title: str = "",
    base_branch: str = "",
    dry_run: bool = False,
) -> tuple[Path, str]:
    """Tworzy lub konfiguruje odizolowane drzewo robocze git worktree dla wskazanego zadania (AGP-016)."""
    repo = Path(repo_path).resolve()
    base = base_branch or detect_base_branch(repo)
    return prepare_worktree(repo, ticket, title or ticket, base, dry_run=dry_run)


def _checkout_task_branch(repo: Path, target_branch: str, base_branch: str) -> None:
    if target_branch in _list_branches(repo):
        res_co = run_git_write(repo, ["checkout", target_branch])
        if res_co.returncode != 0:
            raise RuntimeError(f"Błąd 'git checkout {target_branch}': {git_output(res_co)}")
        return
    res_co = run_git_write(repo, ["checkout", "-b", target_branch, base_branch])
    if res_co.returncode != 0:
        raise RuntimeError(f"Błąd tworzenia gałęzi {target_branch} z {base_branch}: {git_output(res_co)}")


def prepare_branch(repo: Path, ticket: str, title: str, base_branch: str, dry_run: bool = False) -> str:
    """Weryfikuje czystość repozytorium i przełącza na gałąź zadania w trybie bez worktree.

    AGP-079: `checkout` przez kolejkę `run_git_write`, odczyty przez `run_git_read`; `GitLockedError` idzie wyżej
    (git przy blokadzie indeksu nie tworzy gałęzi ani nie przełącza HEAD).
    """
    if not is_tree_clean(repo):
        raise RuntimeError(f"Drzewo robocze repozytorium '{repo.name}' nie jest czyste (uncommitted changes). Zacommituj lub wycofaj zmiany.")
    target_branch = find_task_branch(repo, ticket) or f"feat/{ticket}-{slugify(title)}"
    res_curr = run_git_read(repo, ["rev-parse", "--abbrev-ref", "HEAD"])
    current_branch = (res_curr.stdout or "").strip() if res_curr.returncode == 0 else ""

    if current_branch != target_branch and not dry_run:
        _checkout_task_branch(repo, target_branch, base_branch)
    return target_branch


def _base_from_gitfile(p: Path) -> Path | None:
    git_file = p / ".git"
    if not git_file.is_file():
        return None
    try:
        line = git_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not line.lower().startswith("gitdir:"):
        return None
    gitdir = Path(line.split(":", 1)[1].strip())
    gitdir = gitdir if gitdir.is_absolute() else (p / gitdir)
    if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git" and gitdir.parent.parent.is_dir():
        # AGP-036: ścieżka z innego środowiska (nie istnieje tutaj) -> rozstrzyga konwencja `.worktrees/` niżej.
        return gitdir.parent.parent.parent.resolve()
    return None


def _base_from_worktrees_dir(p: Path) -> Path | None:
    if p.parent.name != ".worktrees" or not p.parent.parent.is_dir():
        return None
    bases = [d for d in p.parent.parent.iterdir() if d.is_dir() and p.name.startswith(f"{d.name}-") and (d / ".git").exists()]
    return max(bases, key=lambda d: len(d.name)).resolve() if bases else None


def resolve_base_repo(path: Path | str) -> Path:
    """Zwraca repozytorium bazowe dla ścieżki worktree (`.git` → `gitdir: <repo>/.git/worktrees/<n>`); inaczej ścieżkę bez zmian (AGP-034)."""
    p = Path(path).resolve()
    return _base_from_gitfile(p) or _base_from_worktrees_dir(p) or p


def snapshot_task_workspace(repo: Path, ticket: str) -> dict[str, Any]:
    """Zapamiętuje stan sprzed uruchomienia agenta, by wycofać tylko to, co utworzy bieżące wywołanie (AGP-034)."""
    res_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    return {
        "branch_existed": find_task_branch(repo, ticket) is not None,
        "worktree_existed": (_task_worktree_path(repo, ticket) / ".git").is_file(),
        "previous_branch": (res_head.stdout or "").strip() if res_head.returncode == 0 else "",
    }


def _rollback_worktree(repo: Path, wt_path: Path) -> bool:
    res_rm = subprocess.run(
        ["git", "-C", str(repo), "worktree", "remove", "--force", str(wt_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    safe_prune_worktrees(repo)
    removed = res_rm.returncode == 0 and not wt_path.exists()
    if not removed:
        logger.warning("Nie udało się usunąć worktree %s: %s", wt_path, (res_rm.stderr or "").strip())
    return removed


def _rollback_branch(repo: Path, snapshot: dict[str, Any], target_branch: str, base_branch: str) -> bool:
    res_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    prev = str(snapshot.get("previous_branch") or "")
    if (res_head.stdout or "").strip() == target_branch:
        if not prev or prev in (target_branch, "HEAD"):
            return False
        subprocess.run(["git", "-C", str(repo), "checkout", prev], capture_output=True, check=False)
    res_cnt = subprocess.run(["git", "-C", str(repo), "rev-list", "--count", f"{base_branch}..{target_branch}"], capture_output=True, text=True, check=False)
    if res_cnt.returncode == 0 and (res_cnt.stdout or "").strip() == "0":
        res_del = subprocess.run(["git", "-C", str(repo), "branch", "-D", target_branch], capture_output=True, text=True, check=False)
        return res_del.returncode == 0
    logger.warning("Gałąź %s ma commity ponad %s lub nie da się tego sprawdzić — pozostawiona.", target_branch, base_branch)
    return False


def rollback_task_workspace(repo: Path, ticket: str, snapshot: dict[str, Any], target_branch: str, base_branch: str) -> dict[str, bool]:
    """Usuwa worktree i gałąź utworzone przez nieudane uruchomienie agenta.

    Nigdy nie rusza worktree/gałęzi istniejących przed wywołaniem; gałąź jest kasowana tylko
    wtedy, gdy nie ma żadnego commita ponad gałęzią bazową.
    """
    result = {"worktree_removed": False, "branch_deleted": False}
    wt_path = _task_worktree_path(repo, ticket)
    if not snapshot.get("worktree_existed") and wt_path.exists():
        result["worktree_removed"] = _rollback_worktree(repo, wt_path)
    if snapshot.get("branch_existed") or not target_branch:
        return result
    result["branch_deleted"] = _rollback_branch(repo, snapshot, target_branch, base_branch)
    return result
