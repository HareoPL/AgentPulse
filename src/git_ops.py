"""Moduł operacji Git, zarządzania gałęziami oraz odizolowanymi drzewami roboczymi (worktree).

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Definicja portu GitOpsPort (typing.Protocol) dla odwrócenia zależności (DIP) i szybkiego testowania
- Dedykowany adapter SubprocessGitAdapter do operacji systemowych
- Bezpieczne funkcje pomocnicze do weryfikacji czystości, gałęzi i sprzątania worktree
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("agentpulse.git_ops")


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
        subprocess.run(["git", "-C", str(repo_path), "worktree", "prune"], capture_output=True, check=False)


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
            res_gcd = subprocess.run(
                ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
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

    # Próba usunięcia przez git worktree remove
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "remove", "--force", str(worktree_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    if worktree_path.exists():
        try:
            shutil.rmtree(worktree_path, ignore_errors=True)
        except Exception as e:
            logger.warning("Nie udało się usunąć resztek worktree %s: %s", worktree_path, e)

    subprocess.run(["git", "-C", str(repo), "worktree", "prune"], capture_output=True, check=False)

    still_exists = worktree_path.exists()
    task_branch = find_task_branch(repo, ticket)
    if not still_exists and task_branch:
        subprocess.run(["git", "-C", str(repo), "branch", "-d", task_branch], capture_output=True, check=False)

    if still_exists:
        raise RuntimeError(
            f"Katalog worktree '{worktree_path.name}' nadal jest zablokowany. "
            "Upewnij się, że okno terminala lub edytor korzystający z tego folderu zostały zamknięte."
        )

    return {
        "status": "ok",
        "ticket": ticket,
        "message": f"Drzewo robocze dla zadania {ticket} zostało pomyślnie usunięte.",
    }


def prepare_worktree(
    repo: Path,
    ticket: str,
    title: str,
    base_branch: str,
    dry_run: bool = False,
) -> tuple[Path, str]:
    """Przygotowuje odizolowane drzewo robocze git worktree dla wskazanego zadania."""
    worktrees_parent = repo.parent / ".worktrees"
    worktree_path = worktrees_parent / f"{repo.name}-{ticket}"
    worktrees_parent.mkdir(parents=True, exist_ok=True)

    target_branch = find_task_branch(repo, ticket) or f"feat/{ticket}-{slugify(title)}"
    res_list = subprocess.run(["git", "-C", str(repo), "worktree", "list", "--porcelain"], capture_output=True, text=True, check=False)
    active = (worktree_path.as_posix() in (res_list.stdout or "").replace("\\", "/")) and (worktree_path / ".git").is_file()

    if not active and not dry_run:
        if worktree_path.exists():
            shutil.rmtree(worktree_path, ignore_errors=True)
        res_br = subprocess.run(["git", "-C", str(repo), "branch", "--list"], capture_output=True, text=True, check=False)
        branches = [re.sub(r"^[*+\s]+", "", l).strip() for l in (res_br.stdout or "").splitlines() if l.strip()]
        cmd = (
            ["git", "-C", str(repo), "worktree", "add", str(worktree_path), target_branch]
            if target_branch in branches
            else ["git", "-C", str(repo), "worktree", "add", "-b", target_branch, str(worktree_path), base_branch]
        )
        res_wt = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res_wt.returncode != 0:
            err = (res_wt.stderr or res_wt.stdout or "").strip()
            raise RuntimeError(f"Błąd tworzenia worktree '{worktree_path}': {err}")
        configure_worktree_hooks(worktree_path)

    return worktree_path, target_branch


def prepare_branch(
    repo: Path,
    ticket: str,
    title: str,
    base_branch: str,
    dry_run: bool = False,
) -> str:
    """Weryfikuje czystość repozytorium i przełącza na gałąź zadania w trybie bez worktree."""
    if not is_tree_clean(repo):
        raise RuntimeError(
            f"Drzewo robocze repozytorium '{repo.name}' nie jest czyste (uncommitted changes). "
            "Zacommituj lub wycofaj zmiany przed uruchomieniem agenta."
        )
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




def merge_to_main_if_needed(repo_path: Path, branch_to_merge: str | None = None) -> dict[str, Any]:
    """Przełącza repozytorium na gałąź bazową (main/master) i wykonuje git merge --ff-only."""
    base_branch = detect_base_branch(repo_path)

    res_branch = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    current_branch = (res_branch.stdout or "").strip() if res_branch.returncode == 0 else ""
    target_branch = branch_to_merge or current_branch

    if target_branch and target_branch != base_branch and (
        target_branch.startswith(("feat/", "fix/", "refactor/", "perf/", "chore/"))
        or branch_to_merge is not None
    ):
        if current_branch != base_branch:
            res_checkout = subprocess.run(
                ["git", "-C", str(repo_path), "checkout", base_branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res_checkout.returncode != 0:
                err = (res_checkout.stderr or res_checkout.stdout or "").strip()
                raise RuntimeError(f"Błąd 'git checkout {base_branch}': {err}")

        # Merge --ff-only
        res_merge = subprocess.run(
            ["git", "-C", str(repo_path), "merge", "--ff-only", target_branch],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res_merge.returncode != 0:
            err = (res_merge.stderr or res_merge.stdout or "").strip()
            subprocess.run(["git", "-C", str(repo_path), "checkout", target_branch], capture_output=True)
            raise RuntimeError(f"Błąd 'git merge --ff-only {target_branch}': {err}")

        # Usunięcie scalonej gałęzi
        subprocess.run(
            ["git", "-C", str(repo_path), "branch", "-d", target_branch],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )

        return {
            "switched": True,
            "merged_branch": target_branch,
            "current_branch": base_branch,
        }

    return {
        "switched": False,
        "merged_branch": None,
        "current_branch": current_branch or base_branch,
    }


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

    # 1. Dodanie plików do indeksu Git
    res_add = subprocess.run(
        ["git", "-C", str(repo_path), "add"] + paths_to_add,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res_add.returncode != 0:
        err_msg = (res_add.stderr or res_add.stdout or "").strip()
        raise RuntimeError(f"Błąd 'git add': {err_msg}")

    # 2. Sformatowanie wiadomości commita zgodnej ze Standardem 1.8.5
    commit_msg = f"docs(tasks): odbior wlasciciela i zamkniecie zadania {ticket}"

    cmd = [
        "git",
        "-C",
        str(repo_path),
        "commit",
        "-m",
        commit_msg,
        "--trailer",
        f"Refs: {ticket}",
        "--trailer",
        "Wyrocznia: odbior wlasciciela",
    ]

    res_commit = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    stdout = res_commit.stdout or ""
    stderr = res_commit.stderr or ""
    if res_commit.returncode != 0:
        if "nothing to commit" in stdout or "nothing to commit" in stderr:
            pass
        else:
            raw_err = stderr.strip() or stdout.strip()
            raise RuntimeError(f"Bramka Gita odrzuciła commit odbioru zadania {ticket}:\n{raw_err}")

    # 3. Pobranie SHA commita
    res_sha = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    full_sha = (res_sha.stdout or "").strip()
    return full_sha[:7]
