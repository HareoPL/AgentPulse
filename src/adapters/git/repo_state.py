"""Zapytania o stan repozytorium Git, konfiguracja hooków i obsługa stanu rebase (AGP-173).

Moduł bazowy podpakietu `src/adapters/git/`: nie importuje innych modułów tego podpakietu ani fasad.
"""
from __future__ import annotations

import logging
import re
import subprocess
from pathlib import Path

from src.git_runner import git_output, run_git_read, run_git_write

logger = logging.getLogger("agentpulse.git_ops")

REBASE_FAILED_REASON = "rebase_failed"
IDENTITY_HINT = "Ustaw nazwę i e-mail do commitów w Ustawieniach → Git / Tożsamość."
AUTO_RESOLVABLE_PATHS = frozenset({"docs/CHANGELOG.md", "docs/plans/backlog.md"})
_IDENTITY_ERROR_RE = re.compile(r"Please tell me who you are|identity unknown|unable to auto-detect email", re.IGNORECASE)


class RebaseConflictError(RuntimeError):
    """Wyjątek rzucany w przypadku konfliktu merge/rebase wymagającego interwencji człowieka."""

    def __init__(self, message: str, conflicted_files: list[str] | None = None, ticket: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.conflicted_files = conflicted_files or []
        self.ticket = ticket


def _task_worktree_path(repo: Path, ticket: str) -> Path:
    return repo.parent / ".worktrees" / f"{repo.name}-{ticket}"


def slugify(text: str, max_words: int = 4, max_len: int = 35) -> str:
    """Konwertuje tekst tytułu zadania na bezpieczny slug gałęzi Git."""
    tr = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzACELNOSZZ")
    s = text.translate(tr).lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    if not s:
        return "work"
    words = [w for w in s.split("-") if w]
    slug = "-".join(words[:max_words])
    if len(slug) > max_len:
        slug = slug[:max_len].rstrip("-")
    return slug or "work"


def is_tree_clean(repo_path: Path | str) -> bool:
    """Sprawdza, czy repozytorium nie zawiera niezacommitowanych zmian."""
    res = run_git_read(repo_path, ["status", "--porcelain"])
    return res.returncode == 0 and not bool((res.stdout or "").strip())


def is_repo_clean(repo_path: Path | str) -> bool:
    """Sprawdza czystość repozytorium (AGP-016, semantyczny alias is_tree_clean)."""
    return is_tree_clean(repo_path)


def detect_base_branch(repo_path: Path | str) -> str:
    """Deterministycznie wykrywa gałąź bazową repozytorium (main lub master)."""
    res = run_git_read(repo_path, ["branch", "--list"])
    if res.returncode == 0 and res.stdout:
        branches = [re.sub(r"^[*+\s]+", "", line).strip() for line in res.stdout.splitlines() if line.strip()]
        if "main" in branches:
            return "main"
        if "master" in branches:
            return "master"
    return "main"


def find_task_branch(repo_path: Path | str, ticket: str) -> str | None:
    """Odnajduje lokalną gałąź zadaniową dla danego ticketu (np. feat/{ticket}-*, fix/{ticket}-*)."""
    res = run_git_read(repo_path, ["branch", "--list"])
    if res.returncode != 0 or not res.stdout:
        return None
    branches = [re.sub(r"^[*+\s]+", "", line).strip() for line in res.stdout.splitlines() if line.strip()]
    pattern = re.compile(rf"^(feat|fix|refactor|perf|chore)/{re.escape(ticket)}(-.*)?$", re.IGNORECASE)
    for b in branches:
        if pattern.match(b):
            return b
    for b in branches:
        if re.search(rf"\b{re.escape(ticket)}\b", b, re.IGNORECASE):
            return b
    return None


def configure_worktree_hooks(worktree_path: Path) -> None:
    """Zapewnia dostępność i konfigurację hooków Git Standardu Prowadzenia Projektu w nowym drzewie roboczym."""
    try:
        subprocess.run(
            ["git", "-C", str(worktree_path), "config", "core.hooksPath", "scripts/hooks"],
            capture_output=True,
            check=False,
        )
        subprocess.run(
            ["git", "-C", str(worktree_path), "config", "pull.rebase", "true"],
            capture_output=True,
            check=False,
        )
    except Exception as e:
        logger.warning("Nie udało się skonfigurować hooków w worktree %s: %s", worktree_path, e)


def head_short_sha(repo_path: Path | str) -> str:
    """Skrócony SHA `HEAD`; brak `HEAD` ⇒ `RuntimeError` z treścią gita."""
    res_sha = run_git_read(repo_path, ["rev-parse", "HEAD"])
    if res_sha.returncode != 0:
        raise RuntimeError(f"Błąd 'git rev-parse HEAD' w {repo_path}: {git_output(res_sha)}")
    return (res_sha.stdout or "").strip()[:7]


def is_ancestor(repo_path: Path | str, ancestor: str, descendant: str) -> bool:
    """Sprawdza czy gałąź/commit `ancestor` jest przodkiem `descendant` (czy descendant zawiera commity ancestor)."""
    return run_git_read(repo_path, ["merge-base", "--is-ancestor", ancestor, descendant]).returncode == 0


def get_conflicted_files(repo_path: Path | str) -> list[str]:
    """Zwraca listę niescalonych plików w stanie konfliktu (diff-filter=U)."""
    res = run_git_read(repo_path, ["diff", "--name-only", "--diff-filter=U"])
    if res.returncode == 0 and res.stdout:
        return [line.strip().replace("\\", "/") for line in res.stdout.splitlines() if line.strip()]
    return []


def is_rebase_in_progress(repo_path: Path | str) -> bool:
    """Sprawdza czy w repozytorium (lub worktree) trwa proces git rebase."""
    for indicator in ("rebase-merge", "rebase-apply"):
        res = run_git_read(repo_path, ["rev-parse", "--git-path", indicator])
        if res.returncode == 0 and res.stdout.strip():
            p = Path(res.stdout.strip())
            if not p.is_absolute():
                p = Path(repo_path) / p
            if p.exists():
                return True
    return False


def abort_rebase(repo_path: Path | str) -> None:
    """Bezpiecznie wycofuje trwający proces git rebase."""
    res = run_git_write(repo_path, ["rebase", "--abort"])
    if res.returncode != 0:
        logger.warning("git rebase --abort w %s nie powiódł się: %s", repo_path, git_output(res))
