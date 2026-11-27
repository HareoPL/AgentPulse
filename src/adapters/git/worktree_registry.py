"""Rejestr drzew roboczych Git worktree, naprawa przenośności i kontrola uprawnień (AGP-036, AGP-086, AGP-173).

Git zapisuje w metadanych worktree bezwzględne ścieżki środowiska, w którym worktree powstał
(katalog workspace na hoście vs `/workspace/...` w kontenerze). W drugim środowisku wpis jest
`prunable`, a `git worktree prune` go wyrejestrowuje. `git worktree repair <katalog>` wykonany po
bieżącej stronie naprawia oba kierunki.
"""
from __future__ import annotations

import logging
import os
import re
import subprocess
from pathlib import Path
from typing import Any

from src.adapters.git.repo_state import _task_worktree_path
from src.git_runner import SignoffError, run_git_read, run_git_write

logger = logging.getLogger("agentpulse.git_ops")


def _parse_worktree_block(block: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"path": "", "branch": "", "prunable": False}
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if line.startswith("worktree "):
            entry["path"] = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            entry["branch"] = line[len("branch "):].strip().removeprefix("refs/heads/")
        elif line.startswith("prunable"):
            entry["prunable"] = True
    return entry


def list_worktrees(repo: Path | str) -> list[dict[str, Any]]:
    """Wpisy `git worktree list --porcelain`: `path`, `branch` (bez refs/heads/), `prunable`."""
    res = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        return []
    entries: list[dict[str, Any]] = []
    for block in res.stdout.strip().split("\n\n"):
        entry = _parse_worktree_block(block)
        if entry["path"]:
            entries.append(entry)
    return entries


def _same_path(a: Path | str, b: Path | str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _worktree_head(worktree: Path) -> str | None:
    res = subprocess.run(
        ["git", "-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode != 0:
        return None
    return (res.stdout or "").strip() or None


def _registered_here(repo: Path, worktree: Path) -> bool:
    return any(_same_path(e["path"], worktree) and not e["prunable"] for e in list_worktrees(repo))


class WorktreePermissionError(SignoffError):
    """Brak uprawnień do zapisu w worktree lub metadanych gita w .git/worktrees (AGP-086)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason="worktree_permission_denied")


def _gitdir_from_dot_git(wt: Path) -> Path | None:
    git_file = wt / ".git"
    if not git_file.is_file():
        return None
    try:
        content = git_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not content.startswith("gitdir:"):
        return None
    raw = content.split("gitdir:", 1)[1].strip()
    cand = Path(raw)
    if not cand.is_absolute():
        cand = (wt / cand).resolve()
    return cand if cand.exists() else None


def _resolve_git_common_dir(repo: Path) -> Path:
    common_dir = repo / ".git"
    if not common_dir.is_file():
        return common_dir
    try:
        res = run_git_read(repo, ["rev-parse", "--git-common-dir"])
    except OSError:
        return common_dir
    if res.returncode != 0 or not res.stdout:
        return common_dir
    gcd = Path(res.stdout.strip())
    return gcd if gcd.is_absolute() else (repo / gcd).resolve()


def _find_worktree_git_dir(wt: Path, repo: Path) -> Path | None:
    wt_git_dir = _gitdir_from_dot_git(wt)
    if wt_git_dir is not None:
        return wt_git_dir
    cand = _resolve_git_common_dir(repo) / "worktrees" / wt.name
    return cand if cand.exists() else None


def check_worktree_permissions(worktree_path: Path | str, repo_path: Path | str) -> tuple[bool, str]:
    """Weryfikuje prawa zapisu (os.W_OK) do katalogu drzewa roboczego oraz skojarzonego katalogu .git/worktrees/<wt> (AGP-086).

    Zwraca (True, "") gdy katalogi są zapisywalne, lub (False, komunikat_z_chown) przy braku praw zapisu.
    """
    wt = Path(worktree_path).resolve()
    repo = Path(repo_path).resolve()

    if wt.exists() and not os.access(wt, os.W_OK):
        msg = (
            f"Brak uprawnień do zapisu w katalogu worktree '{wt}'. "
            f"Napraw uprawnienia poleceniem:\ndocker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {wt.as_posix()}"
        )
        return False, msg

    wt_git_dir = _find_worktree_git_dir(wt, repo)
    if wt_git_dir and wt_git_dir.exists() and not os.access(wt_git_dir, os.W_OK):
        msg = (
            f"Brak uprawnień do zapisu w katalogu metadanych gita '{wt_git_dir}'. "
            f"Napraw uprawnienia poleceniem:\ndocker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {wt_git_dir.as_posix()}"
        )
        return False, msg

    return True, ""


def _run_worktree_repair(repo_p: Path, wt: Path) -> bool:
    res = subprocess.run(
        ["git", "-C", str(repo_p), "worktree", "repair", str(wt)],
        capture_output=True,
        text=True,
        check=False,
    )
    ok = bool(_worktree_head(wt)) and _registered_here(repo_p, wt)
    log = logger.info if ok else logger.warning
    detail = (res.stderr or res.stdout or "").strip()
    log("git worktree repair %s -> %s (%s)", wt, "OK" if ok else "BŁĄD", detail)
    return ok


def ensure_worktree_usable(repo: Path | str, worktree: Path | str, repair: bool = True) -> bool:
    """True, gdy worktree działa w bieżącym środowisku; przy rozjeździe metadanych wykonuje `git worktree repair`."""
    repo_p, wt = Path(repo).resolve(), Path(worktree).resolve()
    if not (wt / ".git").is_file():
        return False
    ok_perm, perm_msg = check_worktree_permissions(wt, repo_p)
    if not ok_perm:
        raise WorktreePermissionError(perm_msg)
    if _worktree_head(wt) and _registered_here(repo_p, wt):
        return True
    if not repair:
        return False
    return _run_worktree_repair(repo_p, wt)


class WorktreePathMismatchError(SignoffError):
    """Worktree zadania istnieje, ale nie da się go naprawić w bieżącym środowisku (AGP-036)."""

    def __init__(self, message: str) -> None:
        super().__init__(message, reason="worktree_path_mismatch")


def _ticket_re(ticket: str) -> re.Pattern[str]:
    return re.compile(rf"(?<![A-Za-z0-9]){re.escape(ticket)}(?![0-9])", re.IGNORECASE)


def resolve_task_worktree(repo: Path | str, ticket: str, repair: bool = True) -> Path | None:
    """Jedno źródło lokalizacji worktree zadania (AGP-036).

    Kolejno: (a) wpis `git worktree list` dla gałęzi/katalogu ticketu, jeśli istnieje w bieżącym środowisku;
    (b) katalog konwencji `<rodzic repo>/.worktrees/<repo>-<TICKET>` z plikiem `.git` (po `repair`).
    None — zadanie nie ma worktree. WorktreePathMismatchError — katalog jest, ale naprawa się nie udała.
    """
    repo_p = Path(repo).resolve()
    pattern = _ticket_re(ticket)
    for entry in list_worktrees(repo_p):
        if _same_path(entry["path"], repo_p):
            continue
        if not (pattern.search(entry["branch"]) or pattern.search(Path(entry["path"]).name)):
            continue
        candidate = Path(entry["path"])
        if candidate.is_dir() and ensure_worktree_usable(repo_p, candidate, repair=repair):
            return candidate.resolve()
    conventional = _task_worktree_path(repo_p, ticket)
    if (conventional / ".git").is_file():
        if ensure_worktree_usable(repo_p, conventional, repair=repair):
            return conventional.resolve()
        raise WorktreePathMismatchError(
            f"Worktree zadania {ticket} ('{conventional}') ma metadane gita z innego środowiska i nie dało się ich naprawić "
            f"(git worktree repair). Uruchom ręcznie: git -C {repo_p.as_posix()} worktree repair {conventional.as_posix()}."
        )
    return None


def branch_checked_out_elsewhere(repo: Path | str, branch: str) -> str | None:
    """Ścieżka innego worktree, w którym wybrana jest gałąź `branch` (także z obcego środowiska); None, gdy brak."""
    repo_p = Path(repo).resolve()
    for entry in list_worktrees(repo_p):
        if entry["branch"] == branch and not _same_path(entry["path"], repo_p):
            return str(entry["path"])
    return None


def safe_prune_worktrees(repo: Path | str) -> None:
    """`git worktree prune`, który nie wyrejestrowuje żywych worktree z obcego środowiska (AGP-036).

    Wpis `prunable`, którego katalog konwencji (`.worktrees/<nazwa>`) istnieje z plikiem `.git`, jest najpierw
    naprawiany; usuwane są wyłącznie wpisy bez katalogu na dysku.
    """
    repo_p = Path(repo).resolve()
    for entry in list_worktrees(repo_p):
        if entry["prunable"]:
            local = repo_p.parent / ".worktrees" / Path(entry["path"]).name
            if (local / ".git").is_file():
                ensure_worktree_usable(repo_p, local)
    run_git_write(repo_p, ["worktree", "prune"])
