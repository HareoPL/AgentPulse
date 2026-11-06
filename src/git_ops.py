"""Moduł operacji Git, zarządzania gałęziami, worktree oraz deterministycznego rebase.

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Definicja portu GitOpsPort (typing.Protocol) dla odwrócenia zależności (DIP)
- Dedykowany adapter SubprocessGitAdapter do operacji systemowych
- Automatyczny rebase z semantycznym scalaniem docs/CHANGELOG.md (AGP-017)
- Bezpieczny fallback przy konfliktach w kodzie (RebaseConflictError)
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from src.io_utils import (
    atomic_write_text,
    merge_changelog_contents,
    parse_changelog,
    render_changelog,
)

logger = logging.getLogger("agentpulse.git_ops")

__all__ = [
    "GitOpsPort",
    "SubprocessGitAdapter",
    "RebaseConflictError",
    "SignoffError",
    "WorktreePathMismatchError",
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
    "get_conflicted_files",
    "is_rebase_in_progress",
    "abort_rebase",
    "resolve_changelog_conflict",
    "rebase_onto_base",
    "merge_changelog_contents",
    "merge_backlog_contents",
    "resolve_backlog_conflict",
    "parse_changelog",
    "render_changelog",
]


class RebaseConflictError(RuntimeError):
    """Wyjątek rzucany w przypadku konfliktu merge/rebase wymagającego interwencji człowieka."""

    def __init__(self, message: str, conflicted_files: list[str] | None = None, ticket: str = "") -> None:
        super().__init__(message)
        self.message = message
        self.conflicted_files = conflicted_files or []
        self.ticket = ticket


@runtime_checkable
class GitOpsPort(Protocol):
    """Port interfejsu operacji Git (odpowiednik interfejsów sterowników z C Embedded)."""

    def is_tree_clean(self, repo_path: Path) -> bool:
        """Sprawdza, czy drzewo robocze repozytorium jest czyste (brak niescommitowanych zmian)."""
        ...

    def create_worktree(self, repo_path: Path, branch: str, target_dir: Path, base_branch: str = "main") -> None:
        """Tworzy odizolowane drzewo robocze git worktree."""
        ...

    def remove_worktree(self, repo_path: Path, target_dir: Path) -> None:
        """Usuwa drzewo robocze git worktree."""
        ...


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
    res = subprocess.run(["git", "-C", str(repo_path), "status", "--porcelain"], capture_output=True, text=True, check=False)
    return res.returncode == 0 and not bool((res.stdout or "").strip())


def is_repo_clean(repo_path: Path | str) -> bool:
    """Sprawdza czystość repozytorium (AGP-016, semantyczny alias is_tree_clean)."""
    return is_tree_clean(repo_path)


def detect_base_branch(repo_path: Path | str) -> str:
    """Deterministycznie wykrywa gałąź bazową repozytorium (main lub master)."""
    res = subprocess.run(["git", "-C", str(repo_path), "branch", "--list"], capture_output=True, text=True, check=False)
    if res.returncode == 0 and res.stdout:
        branches = [re.sub(r"^[*+\s]+", "", l).strip() for l in res.stdout.splitlines() if l.strip()]
        if "main" in branches:
            return "main"
        if "master" in branches:
            return "master"
    return "main"


def find_task_branch(repo_path: Path | str, ticket: str) -> str | None:
    """Odnajduje lokalną gałąź zadaniową dla danego ticketu (np. feat/{ticket}-*, fix/{ticket}-*)."""
    res = subprocess.run(["git", "-C", str(repo_path), "branch", "--list"], capture_output=True, text=True, check=False)
    if res.returncode != 0 or not res.stdout:
        return None
    branches = [re.sub(r"^[*+\s]+", "", l).strip() for l in res.stdout.splitlines() if l.strip()]
    pattern = re.compile(rf"^(feat|fix|refactor|perf|chore)/{re.escape(ticket)}(-.*)?$", re.IGNORECASE)
    for b in branches:
        if pattern.match(b):
            return b
    for b in branches:
        if re.search(rf"\b{re.escape(ticket)}\b", b, re.IGNORECASE):
            return b
    return None


def configure_worktree_hooks(worktree_path: Path) -> None:
    """Zapewnia dostępność i konfigurację hooków Git Standardu 1.8.5 w nowym drzewie roboczym."""
    try:
        subprocess.run(["git", "-C", str(worktree_path), "config", "core.hooksPath", "scripts/hooks"], capture_output=True, check=False)
        subprocess.run(["git", "-C", str(worktree_path), "config", "pull.rebase", "true"], capture_output=True, check=False)
    except Exception as e:
        logger.warning("Nie udało się skonfigurować hooków w worktree %s: %s", worktree_path, e)


def cleanup_worktree(repo_path: Path | str, ticket: str) -> dict[str, Any]:
    """Usuwa odizolowany katalog worktree oraz gałąź zadaniową po zwolnieniu blokad procesów w Windows."""
    repo = Path(repo_path).resolve()
    if (repo / ".git").is_file():
        try:
            res_gcd = subprocess.run(["git", "-C", str(repo), "rev-parse", "--git-common-dir"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
            if res_gcd.returncode == 0 and res_gcd.stdout:
                gcd = Path(res_gcd.stdout.strip())
                if not gcd.is_absolute():
                    gcd = (repo / gcd).resolve()
                if gcd.name == ".git":
                    repo = gcd.parent
        except Exception:
            pass

    worktrees_parent = repo.parent / ".worktrees"
    worktree_path = worktrees_parent / f"{repo.name}-{ticket}"
    ensure_worktree_usable(repo, worktree_path)  # AGP-036: metadane z innego środowiska -> `remove` zadziała po naprawie
    subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree_path)], capture_output=True, text=True, check=False)
    if worktree_path.exists():
        try:
            shutil.rmtree(worktree_path, ignore_errors=True)
        except Exception as e:
            logger.warning("Nie udało się usunąć resztek worktree %s: %s", worktree_path, e)
    safe_prune_worktrees(repo)

    still_exists = worktree_path.exists()
    task_branch = find_task_branch(repo, ticket)
    if not still_exists and task_branch:
        subprocess.run(["git", "-C", str(repo), "branch", "-d", task_branch], capture_output=True, check=False)

    if still_exists:
        raise RuntimeError(f"Katalog worktree '{worktree_path.name}' nadal jest zablokowany. Zamknij terminal lub edytor.")

    return {"status": "ok", "ticket": ticket, "message": f"Drzewo robocze dla zadania {ticket} zostało pomyślnie usunięte."}


def prepare_worktree(repo: Path, ticket: str, title: str, base_branch: str, dry_run: bool = False) -> tuple[Path, str]:
    """Przygotowuje odizolowane drzewo robocze git worktree dla wskazanego zadania."""
    worktrees_parent = repo.parent / ".worktrees"
    worktree_path = worktrees_parent / f"{repo.name}-{ticket}"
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
        if worktree_path.exists():
            shutil.rmtree(worktree_path, ignore_errors=True)
        res_br = subprocess.run(["git", "-C", str(repo), "branch", "--list"], capture_output=True, text=True, check=False)
        branches = [re.sub(r"^[*+\s]+", "", l).strip() for l in (res_br.stdout or "").splitlines() if l.strip()]
        cmd = ["git", "-C", str(repo), "worktree", "add", str(worktree_path), target_branch] if target_branch in branches else ["git", "-C", str(repo), "worktree", "add", "-b", target_branch, str(worktree_path), base_branch]
        res_wt = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res_wt.returncode != 0:
            err = (res_wt.stderr or res_wt.stdout or "").strip()
            raise RuntimeError(f"Błąd tworzenia worktree '{worktree_path}': {err}")
        configure_worktree_hooks(worktree_path)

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


def prepare_branch(repo: Path, ticket: str, title: str, base_branch: str, dry_run: bool = False) -> str:
    """Weryfikuje czystość repozytorium i przełącza na gałąź zadania w trybie bez worktree."""
    if not is_tree_clean(repo):
        raise RuntimeError(f"Drzewo robocze repozytorium '{repo.name}' nie jest czyste (uncommitted changes). Zacommituj lub wycofaj zmiany.")
    target_branch = find_task_branch(repo, ticket) or f"feat/{ticket}-{slugify(title)}"
    res_curr = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    current_branch = (res_curr.stdout or "").strip() if res_curr.returncode == 0 else ""

    if current_branch != target_branch and not dry_run:
        res_br = subprocess.run(["git", "-C", str(repo), "branch", "--list"], capture_output=True, text=True, check=False)
        branches = [re.sub(r"^[*+\s]+", "", l).strip() for l in (res_br.stdout or "").splitlines() if l.strip()]
        if target_branch in branches:
            res_co = subprocess.run(["git", "-C", str(repo), "checkout", target_branch], capture_output=True, text=True, check=False)
            if res_co.returncode != 0:
                raise RuntimeError(f"Błąd 'git checkout {target_branch}': {(res_co.stderr or res_co.stdout or '').strip()}")
        else:
            cmd = ["git", "-C", str(repo), "checkout", "-b", target_branch, base_branch]
            res_co = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if res_co.returncode != 0:
                raise RuntimeError(f"Błąd tworzenia gałęzi {target_branch} z {base_branch}: {(res_co.stderr or res_co.stdout or '').strip()}")
    return target_branch


def resolve_base_repo(path: Path | str) -> Path:
    """Zwraca repozytorium bazowe dla ścieżki worktree (`.git` → `gitdir: <repo>/.git/worktrees/<n>`); inaczej ścieżkę bez zmian (AGP-034)."""
    p = Path(path).resolve()
    git_file = p / ".git"
    if git_file.is_file():
        try:
            line = git_file.read_text(encoding="utf-8").strip()
        except OSError:
            line = ""
        if line.lower().startswith("gitdir:"):
            gitdir = Path(line.split(":", 1)[1].strip())
            gitdir = gitdir if gitdir.is_absolute() else (p / gitdir)
            if gitdir.parent.name == "worktrees" and gitdir.parent.parent.name == ".git" and gitdir.parent.parent.is_dir():
                # AGP-036: ścieżka z innego środowiska (nie istnieje tutaj) -> rozstrzyga konwencja `.worktrees/` niżej.
                return gitdir.parent.parent.parent.resolve()
    if p.parent.name == ".worktrees" and p.parent.parent.is_dir():
        bases = [d for d in p.parent.parent.iterdir() if d.is_dir() and p.name.startswith(f"{d.name}-") and (d / ".git").exists()]
        if bases:
            return max(bases, key=lambda d: len(d.name)).resolve()
    return p


def _task_worktree_path(repo: Path, ticket: str) -> Path:
    return repo.parent / ".worktrees" / f"{repo.name}-{ticket}"


# --- Przenośność worktree między Windows a Docker Appliance (AGP-036) -------------------------------
# Git zapisuje w metadanych worktree bezwzględne ścieżki środowiska, w którym worktree powstał
# (`C:/...` na Windows, `/workspace/...` w kontenerze). W drugim środowisku wpis jest `prunable`,
# a `git worktree prune` go wyrejestrowuje. `git worktree repair <katalog>` wykonany po bieżącej
# stronie naprawia oba kierunki (zmierzone: git 2.39 w kontenerze, 2.45 na Windows).


def list_worktrees(repo: Path | str) -> list[dict[str, Any]]:
    """Wpisy `git worktree list --porcelain`: `path`, `branch` (bez refs/heads/), `prunable`."""
    res = subprocess.run(
        ["git", "-C", str(repo), "worktree", "list", "--porcelain"],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
    )
    entries: list[dict[str, Any]] = []
    for block in (res.stdout or "").strip().split("\n\n") if res.returncode == 0 else []:
        entry: dict[str, Any] = {"path": "", "branch": "", "prunable": False}
        for line in block.splitlines():
            line = line.strip()
            if line.startswith("worktree "):
                entry["path"] = line[len("worktree "):].strip()
            elif line.startswith("branch "):
                entry["branch"] = line[len("branch "):].strip().removeprefix("refs/heads/")
            elif line.startswith("prunable"):
                entry["prunable"] = True
        if entry["path"]:
            entries.append(entry)
    return entries


def _same_path(a: Path | str, b: Path | str) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError:
        return False


def _worktree_head(worktree: Path) -> str | None:
    res = subprocess.run(["git", "-C", str(worktree), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    if res.returncode != 0:
        return None
    return (res.stdout or "").strip() or None


def _registered_here(repo: Path, worktree: Path) -> bool:
    return any(_same_path(e["path"], worktree) and not e["prunable"] for e in list_worktrees(repo))


def ensure_worktree_usable(repo: Path | str, worktree: Path | str, repair: bool = True) -> bool:
    """True, gdy worktree działa w bieżącym środowisku; przy rozjeździe metadanych wykonuje `git worktree repair`."""
    repo_p, wt = Path(repo).resolve(), Path(worktree).resolve()
    if not (wt / ".git").is_file():
        return False
    if _worktree_head(wt) and _registered_here(repo_p, wt):
        return True
    if not repair:
        return False
    res = subprocess.run(["git", "-C", str(repo_p), "worktree", "repair", str(wt)], capture_output=True, text=True, check=False)
    ok = bool(_worktree_head(wt)) and _registered_here(repo_p, wt)
    log = logger.info if ok else logger.warning
    log("git worktree repair %s -> %s (%s)", wt, "OK" if ok else "BŁĄD", (res.stderr or res.stdout or "").strip())
    return ok


class SignoffError(RuntimeError):
    """Błąd odbioru inny niż konflikt rebase; `reason` trafia do `signoff_error_response` (AGP-036)."""

    def __init__(self, message: str, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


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
    subprocess.run(["git", "-C", str(repo_p), "worktree", "prune"], capture_output=True, check=False)


def snapshot_task_workspace(repo: Path, ticket: str) -> dict[str, Any]:
    """Zapamiętuje stan sprzed uruchomienia agenta, by wycofać tylko to, co utworzy bieżące wywołanie (AGP-034)."""
    res_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    return {
        "branch_existed": find_task_branch(repo, ticket) is not None,
        "worktree_existed": (_task_worktree_path(repo, ticket) / ".git").is_file(),
        "previous_branch": (res_head.stdout or "").strip() if res_head.returncode == 0 else "",
    }


def rollback_task_workspace(repo: Path, ticket: str, snapshot: dict[str, Any], target_branch: str, base_branch: str) -> dict[str, bool]:
    """Usuwa worktree i gałąź utworzone przez nieudane uruchomienie agenta.

    Nigdy nie rusza worktree/gałęzi istniejących przed wywołaniem; gałąź jest kasowana tylko
    wtedy, gdy nie ma żadnego commita ponad gałęzią bazową.
    """
    result = {"worktree_removed": False, "branch_deleted": False}
    wt_path = _task_worktree_path(repo, ticket)
    if not snapshot.get("worktree_existed") and wt_path.exists():
        res_rm = subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt_path)], capture_output=True, text=True, check=False)
        safe_prune_worktrees(repo)
        result["worktree_removed"] = res_rm.returncode == 0 and not wt_path.exists()
        if not result["worktree_removed"]:
            logger.warning("Nie udało się usunąć worktree %s: %s", wt_path, (res_rm.stderr or "").strip())

    if snapshot.get("branch_existed") or not target_branch:
        return result
    res_head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
    prev = str(snapshot.get("previous_branch") or "")
    if (res_head.stdout or "").strip() == target_branch:
        if not prev or prev in (target_branch, "HEAD"):
            return result
        subprocess.run(["git", "-C", str(repo), "checkout", prev], capture_output=True, check=False)
    res_cnt = subprocess.run(["git", "-C", str(repo), "rev-list", "--count", f"{base_branch}..{target_branch}"], capture_output=True, text=True, check=False)
    if res_cnt.returncode == 0 and (res_cnt.stdout or "").strip() == "0":
        res_del = subprocess.run(["git", "-C", str(repo), "branch", "-D", target_branch], capture_output=True, text=True, check=False)
        result["branch_deleted"] = res_del.returncode == 0
    else:
        logger.warning("Gałąź %s ma commity ponad %s lub nie da się tego sprawdzić — pozostawiona.", target_branch, base_branch)
    return result


def merge_to_main_if_needed(repo_path: Path, branch_to_merge: str | None = None) -> dict[str, Any]:
    """Przełącza repozytorium na gałąź bazową (main/master) i wykonuje git merge --ff-only."""
    base_branch = detect_base_branch(repo_path)
    res_branch = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    current_branch = (res_branch.stdout or "").strip() if res_branch.returncode == 0 else ""
    target_branch = branch_to_merge or current_branch

    if target_branch and target_branch != base_branch and (
        target_branch.startswith(("feat/", "fix/", "refactor/", "perf/", "chore/")) or branch_to_merge is not None
    ):
        if current_branch != base_branch:
            res_checkout = subprocess.run(["git", "-C", str(repo_path), "checkout", base_branch], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
            if res_checkout.returncode != 0:
                err = (res_checkout.stderr or res_checkout.stdout or "").strip()
                raise RuntimeError(f"Błąd 'git checkout {base_branch}': {err}")

        res_merge = subprocess.run(["git", "-C", str(repo_path), "merge", "--ff-only", target_branch], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if res_merge.returncode != 0:
            err = (res_merge.stderr or res_merge.stdout or "").strip()
            subprocess.run(["git", "-C", str(repo_path), "checkout", target_branch], capture_output=True)
            raise RuntimeError(f"Błąd 'git merge --ff-only {target_branch}': {err}")

        subprocess.run(["git", "-C", str(repo_path), "branch", "-d", target_branch], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        return {"switched": True, "merged_branch": target_branch, "current_branch": base_branch}

    return {"switched": False, "merged_branch": None, "current_branch": current_branch or base_branch}


def commit_task_signoff(
    repo_path: Path,
    ticket: str,
    task_rel_path: str | Path | None = None,
    extra_paths: list[str | Path] | None = None,
) -> str:
    """Tworzy commit Git dla pliku zadania oraz backlogu ze stopkami Refs: i Wyrocznia:."""
    rel_path = str(task_rel_path) if task_rel_path else f"docs/tasks/{ticket}.md"
    paths_to_add: list[str] = [rel_path]
    if extra_paths is not None:
        for p in extra_paths:
            paths_to_add.append(str(p))
    else:
        backlog_rel = Path("docs/plans/backlog.md")
        if (repo_path / backlog_rel).is_file():
            paths_to_add.append(backlog_rel.as_posix())

    res_add = subprocess.run(["git", "-C", str(repo_path), "add"] + paths_to_add, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if res_add.returncode != 0:
        err_msg = (res_add.stderr or res_add.stdout or "").strip()
        raise RuntimeError(f"Błąd 'git add': {err_msg}")

    commit_msg = f"docs(tasks): odbior wlasciciela i zamkniecie zadania {ticket}"
    cmd = ["git", "-C", str(repo_path), "commit", "-m", commit_msg, "--trailer", f"Refs: {ticket}", "--trailer", "Wyrocznia: odbior wlasciciela"]
    res_commit = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    stdout, stderr = res_commit.stdout or "", res_commit.stderr or ""
    if res_commit.returncode != 0:
        if "nothing to commit" not in stdout and "nothing to commit" not in stderr:
            raw_err = stderr.strip() or stdout.strip()
            raise RuntimeError(f"Bramka Gita odrzuciła commit odbioru zadania {ticket}:\n{raw_err}")

    res_sha = subprocess.run(["git", "-C", str(repo_path), "rev-parse", "HEAD"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    return (res_sha.stdout or "").strip()[:7]


def is_ancestor(repo_path: Path | str, ancestor: str, descendant: str) -> bool:
    """Sprawdza czy gałąź/commit `ancestor` jest przodkiem `descendant` (czy descendant zawiera commity ancestor)."""
    res = subprocess.run(
        ["git", "-C", str(repo_path), "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True,
        text=True,
        check=False,
    )
    return res.returncode == 0


def get_conflicted_files(repo_path: Path | str) -> list[str]:
    """Zwraca listę niescalonych plików w stanie konfliktu (diff-filter=U)."""
    res = subprocess.run(
        ["git", "-C", str(repo_path), "diff", "--name-only", "--diff-filter=U"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res.returncode == 0 and res.stdout:
        return [l.strip().replace("\\", "/") for l in res.stdout.splitlines() if l.strip()]
    return []


def is_rebase_in_progress(repo_path: Path | str) -> bool:
    """Sprawdza czy w repozytorium (lub worktree) trwa proces git rebase."""
    for indicator in ("rebase-merge", "rebase-apply"):
        res = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--git-path", indicator],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            p = Path(res.stdout.strip())
            if not p.is_absolute():
                p = Path(repo_path) / p
            if p.exists():
                return True
    return False


def abort_rebase(repo_path: Path | str) -> None:
    """Bezpiecznie wycofuje trwający proces git rebase."""
    subprocess.run(["git", "-C", str(repo_path), "rebase", "--abort"], capture_output=True, check=False)


def resolve_changelog_conflict(repo_path: Path | str) -> bool:
    """Odczytuje wersje CHANGELOG.md z indeksu Git (:2 i :3), scala je semantycznie i dodaje do indeksu."""
    repo = Path(repo_path)
    res_base = subprocess.run(["git", "-C", str(repo), "show", ":2:docs/CHANGELOG.md"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    res_task = subprocess.run(["git", "-C", str(repo), "show", ":3:docs/CHANGELOG.md"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if res_base.returncode != 0 or res_task.returncode != 0:
        logger.warning("Nie udało się odczytać etapów :2 lub :3 docs/CHANGELOG.md")
        return False

    merged_text = merge_changelog_contents(res_base.stdout, res_task.stdout)
    atomic_write_text(repo / "docs" / "CHANGELOG.md", merged_text)
    res_add = subprocess.run(["git", "-C", str(repo), "add", "docs/CHANGELOG.md"], capture_output=True, text=True, check=False)
    return res_add.returncode == 0


def merge_backlog_contents(base_text: str, task_text: str) -> str:
    """Semantycznie scala zawartość docs/plans/backlog.md z gałęzi bazowej i zadaniowej.

    Zachowuje statusy ZAMKNIĘTY z obu gałęzi oraz łączy wiersze tabeli bez konfliktów (AGP-026).
    """
    if not (base_text or "").strip():
        return task_text or ""
    if not (task_text or "").strip():
        return base_text or ""

    base_lines = base_text.splitlines()
    task_lines = task_text.splitlines()

    ticket_pattern = re.compile(r"^\s*\|\s*`?([A-Z][A-Z0-9]+-\d+)`?\s*\|")

    base_header_lines: list[str] = []
    base_rows: dict[str, str] = {}
    base_tickets_order: list[str] = []
    base_trailing_lines: list[str] = []

    in_table = False

    for line in base_lines:
        m = ticket_pattern.match(line)
        if m:
            in_table = True
            t = m.group(1)
            base_rows[t] = line
            base_tickets_order.append(t)
        elif not in_table:
            base_header_lines.append(line)
        else:
            base_trailing_lines.append(line)

    task_rows: dict[str, str] = {}
    task_tickets_order: list[str] = []
    for line in task_lines:
        m = ticket_pattern.match(line)
        if m:
            t = m.group(1)
            task_rows[t] = line
            task_tickets_order.append(t)

    # Połączona unikalna lista ticketów zachowująca kolejność z bazy
    merged_tickets: list[str] = list(base_tickets_order)
    for t in task_tickets_order:
        if t not in merged_tickets:
            merged_tickets.append(t)

    merged_table_rows: list[str] = []
    for t in merged_tickets:
        b_row = base_rows.get(t)
        t_row = task_rows.get(t)

        if b_row is not None and t_row is None:
            chosen = b_row
        elif b_row is None and t_row is not None:
            chosen = t_row
        elif b_row is not None and t_row is not None:
            if b_row == t_row:
                chosen = b_row
            elif "**ZAMKNIĘT" in t_row.upper() and "**ZAMKNIĘT" not in b_row.upper():
                chosen = t_row
            elif "**ZAMKNIĘT" in b_row.upper() and "**ZAMKNIĘT" not in t_row.upper():
                chosen = b_row
            else:
                # W przypadku innych różnic wybieramy wersję z gałęzi zadaniowej
                chosen = t_row
        else:
            continue

        merged_table_rows.append(chosen)

    header = "\n".join(base_header_lines) if base_header_lines else "\n".join(task_lines[:6])
    table_part = "\n".join(merged_table_rows)
    trailing = "\n".join(base_trailing_lines).strip()

    result_parts = [header, table_part]
    if trailing:
        result_parts.append(trailing)

    return "\n".join(result_parts).strip() + "\n"


def resolve_backlog_conflict(repo_path: Path | str) -> bool:
    """Odczytuje wersje docs/plans/backlog.md z indeksu Git (:2 i :3), scala je semantycznie i dodaje do indeksu."""
    repo = Path(repo_path)
    res_base = subprocess.run(["git", "-C", str(repo), "show", ":2:docs/plans/backlog.md"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    res_task = subprocess.run(["git", "-C", str(repo), "show", ":3:docs/plans/backlog.md"], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if res_base.returncode != 0 or res_task.returncode != 0:
        logger.warning("Nie udało się odczytać etapów :2 lub :3 docs/plans/backlog.md")
        return False

    merged_text = merge_backlog_contents(res_base.stdout, res_task.stdout)
    atomic_write_text(repo / "docs" / "plans" / "backlog.md", merged_text)
    res_add = subprocess.run(["git", "-C", str(repo), "add", "docs/plans/backlog.md"], capture_output=True, text=True, check=False)
    return res_add.returncode == 0


def rebase_onto_base(
    repo_path: Path | str,
    base_branch: str,
    task_branch: str | None = None,
    ticket: str = "",
) -> dict[str, Any]:
    """Wykonuje automatyczny rebase gałęzi zadaniowej na bazową z semantycznym scalaniem CHANGELOG i backlog.md (AGP-017, AGP-026)."""
    repo = Path(repo_path)
    current_task_branch = task_branch
    if not current_task_branch:
        res_curr = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=False)
        current_task_branch = (res_curr.stdout or "").strip()

    if not current_task_branch or current_task_branch == base_branch:
        return {"rebased": False, "conflicts_resolved": []}

    if is_ancestor(repo, base_branch, current_task_branch):
        return {"rebased": False, "conflicts_resolved": []}

    res_rb = subprocess.run(["git", "-C", str(repo), "rebase", base_branch], capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
    if res_rb.returncode == 0 and not is_rebase_in_progress(repo):
        return {"rebased": True, "conflicts_resolved": []}

    conflicts_resolved: list[str] = []
    auto_resolvable = {"docs/CHANGELOG.md", "docs/plans/backlog.md"}

    while is_rebase_in_progress(repo):
        conflicts = get_conflicted_files(repo)
        norm_conflicts = [c.replace("\\", "/") for c in conflicts]
        if norm_conflicts and set(norm_conflicts).issubset(auto_resolvable):
            if "docs/CHANGELOG.md" in norm_conflicts:
                ok = resolve_changelog_conflict(repo)
                if not ok:
                    abort_rebase(repo)
                    msg = f"Zadanie {ticket} ukończone, konflikt w CHANGELOG.md do zatwierdzenia przez człowieka." if ticket else "Konflikt w CHANGELOG.md do zatwierdzenia przez człowieka."
                    raise RebaseConflictError(msg, conflicted_files=conflicts, ticket=ticket)
                if "docs/CHANGELOG.md" not in conflicts_resolved:
                    conflicts_resolved.append("docs/CHANGELOG.md")

            if "docs/plans/backlog.md" in norm_conflicts:
                ok = resolve_backlog_conflict(repo)
                if not ok:
                    abort_rebase(repo)
                    msg = f"Zadanie {ticket} ukończone, konflikt w docs/plans/backlog.md do zatwierdzenia przez człowieka." if ticket else "Konflikt w docs/plans/backlog.md do zatwierdzenia przez człowieka."
                    raise RebaseConflictError(msg, conflicted_files=conflicts, ticket=ticket)
                if "docs/plans/backlog.md" not in conflicts_resolved:
                    conflicts_resolved.append("docs/plans/backlog.md")

            env = {**os.environ, "GIT_EDITOR": "true"}
            res_cont = subprocess.run(
                ["git", "-C", str(repo), "-c", "core.editor=true", "rebase", "--continue"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
                check=False,
            )
            if res_cont.returncode != 0:
                out = (res_cont.stderr or "") + (res_cont.stdout or "")
                if "git rebase --skip" in out or "did you forget to use 'git add'" in out:
                    subprocess.run(["git", "-C", str(repo), "rebase", "--skip"], capture_output=True, check=False)
                elif not is_rebase_in_progress(repo):
                    err_msg = (res_cont.stderr or res_cont.stdout or "").strip()
                    raise RuntimeError(f"Błąd 'git rebase --continue': {err_msg}")
        else:
            abort_rebase(repo)
            files_str = ", ".join(conflicts) if conflicts else "plikach kodu"
            msg = f"Zadanie {ticket} ukończone, konflikt w plikach ({files_str}) do zatwierdzenia przez człowieka." if ticket else f"Konflikt w plikach ({files_str}) do zatwierdzenia przez człowieka."
            raise RebaseConflictError(msg, conflicted_files=conflicts, ticket=ticket)

    return {"rebased": True, "conflicts_resolved": conflicts_resolved}
