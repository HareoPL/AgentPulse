"""Zarządzanie płotami zadań, deterministyczny sign-off oraz launcher Planera CLI.

Zgodny z decyzją D-05 (100% kod bez AI, czysty Python) oraz D-06 (launcher CLI).
Moduł realizuje:
1. Parsowanie i zapis sekcji ## Odbiór w plikach docs/tasks/<KLUCZ>-NNN.md.
2. Automatyczny Git commit z wymaganymi stopkami Refs: i Wyrocznia:.
3. Bezpieczny fast-forward merge gałęzi zadaniowej (feat/*, fix/*) do main.
4. Aktualizację kryterium zamknięcia w docs/plans/backlog.md.
5. Aktualizację profilu projektu w Second Brain (01_Projects/<repo>/README.md).
6. Uruchamianie terminala Planera Second Brain (wt.exe / powershell).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

from src.scanner import (
    extract_task_dependencies,
    extract_task_role,
    has_implementation_commits,
    scan_tasks,
    scan_worktrees,
)

logger = logging.getLogger("agentpulse.task_manager")

DEFAULT_SECOND_BRAIN_DIR = Path(r"C:\.Code\0_AI_Workspace\secound-brain")

DEFAULT_AGY_MODELS: list[dict[str, str]] = [
    {"id": "gemini-4-argon-medium", "name": "Gemini 4 Argon (Medium)"},
    {"id": "gemini-4-argon-high", "name": "Gemini 4 Argon (High)"},
    {"id": "gemini-4-argon-low", "name": "Gemini 4 Argon (Low)"},
    {"id": "gemini-3.8-flash-high", "name": "Gemini 3.8 Flash (High)"},
    {"id": "gemini-3.8-flash-medium", "name": "Gemini 3.8 Flash (Medium)"},
    {"id": "gemini-3.8-flash-low", "name": "Gemini 3.8 Flash (Low)"},
    {"id": "claude-sonnet-5-5-high", "name": "Claude Sonnet 5.5 (High)"},
    {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)"},
]

DEFAULT_CLAUDE_MODELS: list[dict[str, str]] = [
    {"id": "claude-3-7-sonnet", "name": "Claude 3.7 Sonnet"},
    {"id": "claude-3-5-sonnet", "name": "Claude 3.5 Sonnet"},
    {"id": "claude-3-5-haiku", "name": "Claude 3.5 Haiku"},
]


def fetch_available_models(cli_tool: str = "agy") -> list[dict[str, str]]:
    """Zwraca listę dostępnych modeli AI dla wskazanego narzędzia CLI (agy / claude).

    Dla narzędzia agy wykonuje deterministyczną komendę `agy models`, parsując nazwy i etykiety.
    Dla narzędzia claude zwraca predefiniowaną listę modeli Claude (np. 3.7 Sonnet, 3.5 Sonnet, 3.5 Haiku).
    W razie braku narzędzia w PATH zwraca bezpieczną listę modeli domyślnych.
    """
    tool = (cli_tool or "agy").strip().lower()
    if tool == "claude":
        return list(DEFAULT_CLAUDE_MODELS)

    agy_path = shutil.which("agy")
    if not agy_path:
        return list(DEFAULT_AGY_MODELS)

    try:
        res = subprocess.run(
            [agy_path, "models"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            models: list[dict[str, str]] = []
            for line in res.stdout.splitlines():
                line = line.strip()
                if not line or line.startswith("Fetching") or line.startswith("Loading"):
                    continue
                if "\t" in line:
                    parts = line.split("\t", 1)
                    m_id = parts[0].strip()
                    m_name = parts[1].strip() or m_id
                    models.append({"id": m_id, "name": m_name})
                else:
                    parts = line.split(None, 1)
                    if parts:
                        m_id = parts[0].strip()
                        m_name = parts[1].strip() if len(parts) > 1 else m_id
                        models.append({"id": m_id, "name": m_name})
            if models:
                return models
    except Exception as e:
        logger.warning("Błąd podczas pobierania modeli agy: %s", e)

    return list(DEFAULT_AGY_MODELS)


class TaskBlockedError(RuntimeError):
    """Wyjątek rzucany przy próbie uruchomienia zadania zablokowanego przez zależności lub cykl."""


def configure_worktree_hooks(worktree_path: Path) -> None:
    """Zapewnia dostępność i konfigurację hooków Git Standardu 1.8.5 w nowym drzewie roboczym."""
    try:
        subprocess.run(
            ["git", "-C", str(worktree_path), "config", "core.hooksPath", "scripts/hooks"],
            capture_output=True,
            text=True,
            check=False,
        )
        subprocess.run(
            ["git", "-C", str(worktree_path), "config", "pull.rebase", "true"],
            capture_output=True,
            text=True,
            check=False,
        )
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


def format_odbiór_section(
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> str:
    """Formatuje standardową sekcję Odbiór zgodnie z wytycznymi Standardu 1.8.5."""
    return (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        f"- zmieniono: {zmieniono.strip()}\n"
        f"- zmierzono: {zmierzono.strip()}\n"
        f"- nie uruchomiono: {nie_uruchomiono.strip()}\n"
        f"- co by to obaliło: {co_by_to_obaliło.strip()}\n"
    )


def parse_task_file(task_path: Path, repo_path: Path | None = None) -> dict[str, Any]:
    """Ekstrahuje metadane, płot, zawartość oraz sekcję Odbiór z pliku zadania markdown."""
    if not task_path.is_file():
        raise FileNotFoundError(f"Nie znaleziono pliku zadania: {task_path}")

    text = task_path.read_text(encoding="utf-8")
    lines = text.splitlines()

    header = lines[0] if lines else ""
    m_ticket = re.search(r"(AGP-\d+|[A-Z][A-Z0-9]+-\d+)", header)
    ticket = m_ticket.group(1) if m_ticket else task_path.stem

    title = header
    if "—" in header:
        title = header.split("—", 1)[1].strip()
    elif "-" in header:
        title = header.split("-", 1)[1].strip()

    # Ekstrakcja dozwolonych ścieżek
    allowed_paths: list[str] = []
    in_fence = False
    for line in lines:
        if line.startswith("## Dozwolone ścieżki"):
            in_fence = True
            continue
        if in_fence and line.startswith("## "):
            in_fence = False
            continue
        if in_fence and line.strip().startswith("- "):
            p = line.strip()[2:].strip().strip("`")
            if p:
                allowed_paths.append(p)

    # Ekstrakcja sekcji odbioru
    receipt: dict[str, str] = {
        "zmieniono": "",
        "zmierzono": "",
        "nie_uruchomiono": "",
        "co_by_to_obaliło": "",
    }
    odbiór_match = re.search(
        r"## Odbiór\s*(?:\([^)]+\))?\s*\r?\n((?:[ \t]*- [^\r\n]+\r?\n?)+)",
        text,
        re.MULTILINE,
    )
    if odbiór_match:
        for l in odbiór_match.group(1).splitlines():
            l_strip = l.strip()
            if m := re.match(r"^-\s*zmieniono:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["zmieniono"] = m.group(1).strip()
            elif m := re.match(r"^-\s*zmierzono:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["zmierzono"] = m.group(1).strip()
            elif m := re.match(r"^-\s*nie\s*uruchomiono:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["nie_uruchomiono"] = m.group(1).strip()
            elif m := re.match(r"^-\s*co\s*by\s*to\s*obaliło:\s*(.*)$", l_strip, re.IGNORECASE):
                receipt["co_by_to_obaliło"] = m.group(1).strip()

    # Rygorystyczna walidacja niepustych pól odbioru (co najmniej 5 znaków po dwukropku)
    is_closed_by_receipt = (
        len(receipt["zmieniono"].strip()) >= 5 and len(receipt["zmierzono"].strip()) >= 5
    )

    target_repo = repo_path
    if not target_repo and len(task_path.parents) >= 3:
        candidate = task_path.parents[2]
        if (candidate / ".git").is_dir() or (candidate / "docs" / "plans" / "backlog.md").is_file():
            target_repo = candidate

    # Sprawdzenie zamknięcia w docs/plans/backlog.md
    is_closed_in_backlog = False
    if target_repo:
        backlog_path = target_repo / "docs" / "plans" / "backlog.md"
        if backlog_path.is_file():
            backlog_text = backlog_path.read_text(encoding="utf-8")
            if re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|[^\n]*\*\*ZAMKNIĘT", backlog_text, re.IGNORECASE):
                is_closed_in_backlog = True

    # Ekstrakcja roli agenta
    role = extract_task_role(text, allowed_paths)

    # Ekstrakcja zależności zadania (AGP-014)
    depends_on = extract_task_dependencies(text)
    is_blocked = False
    blocked_by: list[str] = []
    has_cycle = False
    path_conflicts: list[str] = []
    worktree_path: str | None = None

    if target_repo and target_repo.is_dir():
        try:
            repo_tasks = scan_tasks(target_repo)
            found = next((t for t in repo_tasks if t["ticket"] == ticket), None)
            if found:
                is_blocked = bool(found.get("is_blocked", False))
                blocked_by = found.get("blocked_by", [])
                has_cycle = bool(found.get("has_dependency_cycle", False))
                path_conflicts = found.get("path_conflicts_with", [])
                worktree_path = found.get("worktree_path")
        except Exception:
            pass

    is_closed = is_closed_in_backlog or is_closed_by_receipt

    if is_closed:
        status = "CLOSED"
    else:
        has_impl_commits = False
        if target_repo and target_repo.is_dir():
            has_impl_commits = has_implementation_commits(target_repo, ticket)

        status = "IN_PROGRESS" if (has_impl_commits or worktree_path) else "FENCED"

    return {
        "ticket": ticket,
        "title": title,
        "status": status,
        "role": role,
        "allowed_paths": allowed_paths,
        "depends_on": depends_on,
        "is_blocked": is_blocked,
        "blocked_by": blocked_by,
        "has_dependency_cycle": has_cycle,
        "path_conflicts_with": path_conflicts,
        "worktree_path": worktree_path,
        "receipt": receipt,
        "content": text,
    }


def ensure_backlog_in_task_fence(task_path: Path) -> bool:
    """Upewnia się, że docs/plans/backlog\\.md znajduje się w sekcji ## Dozwolone ścieżki płotu zadania."""
    if not task_path.is_file():
        return False
    text = task_path.read_text(encoding="utf-8")
    if re.search(r"-\s*`[^`]*backlog[^`]*`", text):
        return False
    m = re.search(r"^## Dozwolone ścieżki\s*$", text, re.MULTILINE)
    if not m:
        return False
    insert_pos = m.end()
    updated_text = text[:insert_pos] + "\n- `docs/plans/backlog\\.md`" + text[insert_pos:]
    task_path.write_text(updated_text, encoding="utf-8")
    return True


def write_task_signoff(
    task_path: Path,
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> None:
    """Zapisuje sekcję Odbiór do pliku zadania docs/tasks/<KLUCZ>-NNN.md."""
    if not (zmieniono.strip() and zmierzono.strip() and nie_uruchomiono.strip() and co_by_to_obaliło.strip()):
        raise ValueError("Wszystkie 4 pola odbioru są wymagane i nie mogą być puste.")

    if not task_path.is_file():
        raise FileNotFoundError(f"Plik zadania nie istnieje: {task_path}")

    text = task_path.read_text(encoding="utf-8")
    new_section = format_odbiór_section(zmieniono, zmierzono, nie_uruchomiono, co_by_to_obaliło)

    # Sprawdzenie czy sekcja ## Odbiór już istnieje
    odbiór_pattern = re.compile(r"## Odbiór\s*(?:\([^)]+\))?\s*\n(?:[ \t]*- [^\n]*\n*)*", re.MULTILINE)
    if odbiór_pattern.search(text):
        # Użycie funkcji lambda zapobiega interpretacji ukośników odwrotnych (\d, \s, ścieżek Windows) jako szablonów re.sub
        updated_text = odbiór_pattern.sub(lambda _: new_section, text)
    else:
        # Dołączenie na końcu pliku
        updated_text = text.rstrip() + "\n\n" + new_section

    task_path.write_text(updated_text, encoding="utf-8")
    ensure_backlog_in_task_fence(task_path)


def commit_task_signoff(
    repo_path: Path,
    ticket: str,
    task_rel_path: str | Path | None = None,
    extra_paths: list[str | Path] | None = None,
) -> str:
    """Tworzy commit Git dla pliku zadania oraz backlogu ze stopkami Refs: i Wyrocznia:.

    Returns:
        Krótki skrót commit SHA (7 znaków) utworzonego commita.
    """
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
        # Jeśli nic się nie zmieniło, pobierz obecny HEAD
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


def detect_base_branch(repo_path: Path) -> str:
    """Deterministycznie wykrywa gałąź bazową repozytorium (main lub master)."""
    res = subprocess.run(
        ["git", "-C", str(repo_path), "branch", "--list"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res.returncode == 0 and res.stdout:
        branches = [
            re.sub(r"^[*+\s]+", "", line).strip()
            for line in res.stdout.splitlines()
            if line.strip()
        ]
        if "main" in branches:
            return "main"
        if "master" in branches:
            return "master"
    return "main"


def find_task_branch(repo_path: Path, ticket: str) -> str | None:
    """Odnajduje lokalną gałąź zadaniową dla danego ticketu (np. feat/{ticket}-*, fix/{ticket}-*)."""
    res = subprocess.run(
        ["git", "-C", str(repo_path), "branch", "--list"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res.returncode != 0 or not res.stdout:
        return None
    branches = [
        re.sub(r"^[*+\s]+", "", line).strip()
        for line in res.stdout.splitlines()
        if line.strip()
    ]
    # 1. Dokładne dopasowanie: (feat|fix|refactor|perf|chore)/<TICKET>(-.*)?
    pattern = re.compile(rf"^(feat|fix|refactor|perf|chore)/{re.escape(ticket)}(-.*)?$", re.IGNORECASE)
    for b in branches:
        if pattern.match(b):
            return b
    # 2. Szersze dopasowanie: granica słowa z ticketem
    for b in branches:
        if re.search(rf"\b{re.escape(ticket)}\b", b, re.IGNORECASE):
            return b
    return None


def merge_to_main_if_needed(repo_path: Path, branch_to_merge: str | None = None) -> dict[str, Any]:
    """Przełącza repozytorium na gałąź bazową (main/master) i wykonuje git merge --ff-only, jeśli pracowano na gałęzi roboczej."""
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
        # Przełączenie na gałąź bazową, jeśli jeszcze na niej nie jesteśmy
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
            # Zabezpieczenie: przy błędzie powrót na gałąź zadania, aby repozytorium nie zostało na gałęzi bazowej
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


def update_backlog(
    backlog_path: Path,
    ticket: str,
    commit_sha: str | None = None,
    date_str: str | None = None,
) -> bool:
    """Aktualizuje wiersz danego zadania w docs/plans/backlog.md dopisując **ZAMKNIĘTY YYYY-MM-DD**."""
    if not backlog_path.is_file():
        return False

    actual_date = date_str or datetime.now().strftime("%Y-%m-%d")
    text = backlog_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    updated = False
    new_lines: list[str] = []

    badge = f"**ZAMKNIĘTY {actual_date}** (commit {commit_sha})" if commit_sha else f"**ZAMKNIĘTY {actual_date}**"

    for line in lines:
        if "|" in line and re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|", line):
            parts = line.split("|")
            # Tabela markdown ma pusty element przed pierwszym i po ostatnim |
            if len(parts) >= 5:
                # parts[4] to kolumna 'Kryterium zamknięcia'
                crit = parts[4].strip()
                if "**ZAMKNIĘT" in crit.upper():
                    # Zamiana istniejącego znacznika
                    new_crit = re.sub(
                        r"\*\*ZAMKNIĘT[^*]*\*\*(?:\s*\(commit\s+[0-9a-fA-F]+\))?",
                        badge,
                        crit,
                        flags=re.IGNORECASE,
                    )
                else:
                    new_crit = f"{badge} — {crit}"
                parts[4] = f" {new_crit} "
                line = "|".join(parts)
                updated = True
        new_lines.append(line)

    if updated:
        backlog_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    return updated


def update_second_brain(
    readme_path: Path,
    ticket: str,
    commit_sha: str,
    date_str: str | None = None,
) -> bool:
    """Aktualizuje profil w Second Brain zamieniając - [ ] **<TICKET>** na - [x] **<TICKET>** (ZAMKNIĘTE YYYY-MM-DD, commit <SHA>)."""
    if not readme_path.is_file():
        return False

    actual_date = date_str or datetime.now().strftime("%Y-%m-%d")
    text = readme_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    updated = False
    new_lines: list[str] = []

    closure_tag = f"(ZAMKNIĘTE {actual_date}, commit {commit_sha})"

    for line in lines:
        # Wzorzec dopasowujący checkbox zadania: - [ ] `TICKET` lub - [ ] **TICKET** lub - [ ] TICKET
        m = re.match(
            rf"^(\s*-\s*\[)[ xX](\]\s*)([`*]*{re.escape(ticket)}[`*]*)(.*)$",
            line,
        )
        if m:
            prefix_box = m.group(1)
            suffix_box = m.group(2)
            ticket_formatted = m.group(3)
            rest = m.group(4)

            # Usunięcie ewentualnego starego znacznika zamknięcia z rest
            rest_clean = re.sub(r"\s*\(ZAMKNIĘTE[^\)]*\)", "", rest)
            rest_clean = re.sub(r"\s*\*\([^\)]*ZAMKNIĘT[^\)]*\)\*", "", rest_clean)

            # Jeśli rest_clean zaczyna się od opisu w nawiasie lub dwukropka
            new_line = f"{prefix_box}x{suffix_box}{ticket_formatted} {closure_tag}{rest_clean}"
            new_lines.append(new_line)
            updated = True
        else:
            new_lines.append(line)

    if updated:
        readme_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")

    return updated


def commit_second_brain_sync(
    second_brain_dir: Path | str,
    readme_rel_path: str,
    ticket: str,
    repo_name: str,
) -> bool:
    """Wykonuje git commit w repozytorium Second Brain synchronizujący zamknięcie zadania."""
    sb_dir = Path(second_brain_dir).resolve()
    if not (sb_dir / ".git").is_dir():
        logger.info("Katalog %s nie jest repozytorium Gita, pomijam commit w Second Brain.", sb_dir)
        return False

    cmd_add = ["git", "-C", str(sb_dir), "add", str(readme_rel_path)]
    res_add = subprocess.run(
        cmd_add,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res_add.returncode != 0:
        err = (res_add.stderr or res_add.stdout or "").strip()
        logger.warning("Błąd git add w Second Brain (%s): %s", sb_dir, err)
        return False

    cmd_diff = ["git", "-C", str(sb_dir), "diff", "--staged", "--name-only"]
    res_diff = subprocess.run(
        cmd_diff,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    staged = (res_diff.stdout or "").strip()
    if not staged:
        logger.info("Brak zmian do scommitowania w Second Brain dla %s (%s).", ticket, sb_dir)
        return False

    commit_subject = f"docs(projects): synchronizacja odbioru zadania {ticket} w {repo_name}"
    commit_trailer = f"Refs: {ticket}"
    cmd_commit = ["git", "-C", str(sb_dir), "commit", "-m", commit_subject, "-m", commit_trailer]
    res_commit = subprocess.run(
        cmd_commit,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if res_commit.returncode != 0:
        err = (res_commit.stderr or res_commit.stdout or "").strip()
        logger.warning("Błąd git commit w Second Brain (%s): %s", sb_dir, err)
        return False

    logger.info("Pomyślnie scommitowano synchronizację zadania %s w Second Brain (%s).", ticket, sb_dir)
    return True


def signoff_task(
    repo_path: Path,
    ticket: str,
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
    second_brain_dir: Path | None = None,
    date_str: str | None = None,
) -> dict[str, Any]:
    """W 100% deterministyczny branch-aware proces odbioru i zamknięcia zadania wg decyzji D-05 oraz AGP-013 i AGP-015."""
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")

    # Sprawdzenie czy repo_path to dedykowany worktree czy główne repozytorium
    main_repo = repo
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
                    main_repo = gcd.parent
        except Exception:
            pass

    # Sprawdzenie czy zadanie pracowało w dedykowanym worktree (AGP-015)
    worktrees = scan_worktrees(main_repo)
    task_worktree_path: Path | None = None
    if ticket in worktrees:
        candidate_wt = Path(worktrees[ticket]).resolve()
        if candidate_wt.is_dir():
            task_worktree_path = candidate_wt
    elif (repo / ".git").is_file() and repo != main_repo:
        task_worktree_path = repo

    if task_worktree_path is not None:
        # --- ŚCIEŻKA DEDYKOWANEGO DRZEWA ROBOCZEGO (GIT WORKTREE) ---
        # Pre-flight check: sprawdzamy czy główne repozytorium jest czyste przed modyfikacją jakichkolwiek plików w worktree
        res_status_main = subprocess.run(
            ["git", "-C", str(main_repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if (res_status_main.stdout or "").strip():
            raise RuntimeError(
                f"Główne drzewo robocze repozytorium '{main_repo.name}' posiada niezatwierdzone zmiany (uncommitted changes). "
                "Uporządkuj lub zabezpiecz zmiany w głównym repozytorium (git stash / commit) przed scaleniem zadania."
            )

        task_branch = find_task_branch(main_repo, ticket)
        if not task_branch:
            res_wt_br = subprocess.run(
                ["git", "-C", str(task_worktree_path), "rev-parse", "--abbrev-ref", "HEAD"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            task_branch = (res_wt_br.stdout or "").strip()

        # Odnalezienie pliku zadania wewnątrz worktree
        tasks_dir = task_worktree_path / "docs" / "tasks"
        task_file = tasks_dir / f"{ticket}.md"
        if not task_file.is_file():
            candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
            if candidates:
                task_file = candidates[0]
            else:
                raise FileNotFoundError(f"Nie znaleziono pliku zadania dla ticketu {ticket} w worktree {tasks_dir}")

        task_data = parse_task_file(task_file, repo_path=task_worktree_path)
        if task_data.get("status") == "CLOSED":
            raise RuntimeError(f"Zadanie {ticket} jest już zamknięte (status: CLOSED).")

        # 1. Zapis sekcji ## Odbiór w pliku zadania wewnątrz worktree
        write_task_signoff(
            task_file,
            zmieniono=zmieniono,
            zmierzono=zmierzono,
            nie_uruchomiono=nie_uruchomiono,
            co_by_to_obaliło=co_by_to_obaliło,
        )

        # 2. Aktualizacja docs/plans/backlog.md wewnątrz worktree
        backlog_path = task_worktree_path / "docs" / "plans" / "backlog.md"
        backlog_updated = update_backlog(backlog_path, ticket, date_str=date_str)

        # 3. Commit wewnątrz worktree
        rel_task_path = task_file.relative_to(task_worktree_path).as_posix()
        extra_paths: list[str] = []
        if backlog_path.is_file():
            extra_paths.append(backlog_path.relative_to(task_worktree_path).as_posix())

        commit_sha = commit_task_signoff(
            task_worktree_path,
            ticket,
            task_rel_path=rel_task_path,
            extra_paths=extra_paths,
        )

        # 4. Synchronizacja gałęzi zadania z bazą (rebase) w worktree, jeśli baza poszła do przodu
        base_branch = detect_base_branch(main_repo)
        if task_branch and task_branch != base_branch:
            res_mb = subprocess.run(
                ["git", "-C", str(task_worktree_path), "merge-base", task_branch, base_branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            res_base_rev = subprocess.run(
                ["git", "-C", str(main_repo), "rev-parse", base_branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            mb = (res_mb.stdout or "").strip()
            base_rev = (res_base_rev.stdout or "").strip()
            if mb and base_rev and mb != base_rev:
                res_rb = subprocess.run(
                    ["git", "-C", str(task_worktree_path), "rebase", base_branch],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )
                if res_rb.returncode != 0:
                    subprocess.run(["git", "-C", str(task_worktree_path), "rebase", "--abort"], capture_output=True)
                    err_rb = (res_rb.stderr or res_rb.stdout or "").strip()
                    raise RuntimeError(
                        f"Gałąź bazowa '{base_branch}' posiada nowe commity, a automatyczny rebase "
                        f"gałęzi '{task_branch}' w worktree napotkał konflikt:\n{err_rb}"
                    )

        # 5. Bezpieczne scalenie do gałęzi bazowej w głównym repozytorium (PRZED usunięciem worktree!)
        # Sprawdzenie czy główne drzewo robocze repozytorium jest czyste
        res_status_main = subprocess.run(
            ["git", "-C", str(main_repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if (res_status_main.stdout or "").strip():
            raise RuntimeError(
                f"Główne drzewo robocze repozytorium '{main_repo.name}' posiada niezatwierdzone zmiany (uncommitted changes). "
                "Uporządkuj lub zabezpiecz zmiany w głównym repozytorium (git stash / commit) przed scaleniem zadania."
            )

        # Weryfikacja i bezpieczne przełączenie na gałąź bazową main
        res_curr_main = subprocess.run(
            ["git", "-C", str(main_repo), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        curr_main = (res_curr_main.stdout or "").strip()
        if curr_main != base_branch:
            res_co_main = subprocess.run(
                ["git", "-C", str(main_repo), "checkout", base_branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res_co_main.returncode != 0:
                err_co = (res_co_main.stderr or res_co_main.stdout or "").strip()
                raise RuntimeError(f"Błąd przełączania na gałąź bazową '{base_branch}' w {main_repo.name}: {err_co}")

        # Merge --ff-only
        res_merge = subprocess.run(
            ["git", "-C", str(main_repo), "merge", "--ff-only", task_branch],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res_merge.returncode != 0:
            err_mg = (res_merge.stderr or res_merge.stdout or "").strip()
            raise RuntimeError(f"Błąd 'git merge --ff-only {task_branch}': {err_mg}")

        # 6. Usunięcie drzewa roboczego worktree po udanym scaleniu do main
        cleanup_pending = False
        cleanup_msg = ""
        res_wt_rm = subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "remove", str(task_worktree_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res_wt_rm.returncode != 0:
            err_first = (res_wt_rm.stderr or res_wt_rm.stdout or "").strip()
            if "not a working tree" not in err_first.lower():
                res_wt_rm = subprocess.run(
                    ["git", "-C", str(main_repo), "worktree", "remove", "--force", str(task_worktree_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    check=False,
                )

        # Czyszczenie rejestru worktrees (prune)
        subprocess.run(
            ["git", "-C", str(main_repo), "worktree", "prune"],
            capture_output=True,
            text=True,
            check=False,
        )

        # Sprzątnięcie katalogu w razie potrzeby
        if task_worktree_path.exists():
            try:
                shutil.rmtree(task_worktree_path, ignore_errors=True)
            except Exception as e_rm:
                logger.warning("Nie udało się usunąć resztek katalogu worktree %s: %s", task_worktree_path, e_rm)

        if task_worktree_path.exists():
            cleanup_pending = True
            cleanup_msg = (
                f"Zadanie zostało pomyślnie scalone do '{base_branch}', lecz katalog worktree "
                f"'{task_worktree_path.name}' jest zablokowany przez otwarty terminal lub proces w systemie Windows. "
                "Zamknij okno terminala agenta i dokończ sprzątanie w AgentPulse."
            )
            logger.warning(cleanup_msg)
        else:
            # Usunięcie gałęzi lokalnej skoro worktree zostało usunięte
            res_del = subprocess.run(
                ["git", "-C", str(main_repo), "branch", "-d", task_branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res_del.returncode != 0:
                subprocess.run(["git", "-C", str(main_repo), "branch", "-D", task_branch], capture_output=True)

        # 7. Aktualizacja Second Brain
        sb_base = Path(second_brain_dir or DEFAULT_SECOND_BRAIN_DIR).resolve()
        sb_project_readme = sb_base / "01_Projects" / main_repo.name / "README.md"
        sb_updated = update_second_brain(sb_project_readme, ticket, commit_sha, date_str=date_str)
        sb_committed = False
        if sb_updated and sb_project_readme.is_file():
            try:
                rel_readme = sb_project_readme.relative_to(sb_base).as_posix()
                sb_committed = commit_second_brain_sync(
                    second_brain_dir=sb_base,
                    readme_rel_path=rel_readme,
                    ticket=ticket,
                    repo_name=main_repo.name,
                )
            except Exception as e:
                logger.warning("Nie udało się scommitować zmian w Second Brain: %s", e)

        return {
            "status": "ok",
            "ticket": ticket,
            "repo": main_repo.name,
            "commit_sha": commit_sha,
            "branch": base_branch,
            "merged_branch": task_branch,
            "worktree_removed": str(task_worktree_path) if not cleanup_pending else None,
            "worktree_cleanup_pending": cleanup_pending,
            "cleanup_message": cleanup_msg,
            "backlog_updated": backlog_updated,
            "second_brain_updated": sb_updated,
            "second_brain_committed": sb_committed,
            "message": cleanup_msg or f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte (worktree posprzątane, gałąź scalona).",
        }

    # --- ŚCIEŻKA GŁÓWNEGO DRZEWA ROBOCZEGO (DOTYCHCZASOWA) ---
    # 1. Automatyczne odnalezienie lokalnej gałęzi zadaniowej (feat/{ticket}-*, fix/{ticket}-*)
    task_branch = find_task_branch(repo, ticket)

    # 2. Weryfikacja bieżącej gałęzi (git rev-parse --abbrev-ref HEAD)
    res_curr = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    current_branch = (res_curr.stdout or "").strip() if res_curr.returncode == 0 else ""

    if task_branch and current_branch != task_branch:
        # Sprawdzenie czy drzewo robocze bieżącej gałęzi jest czyste
        res_status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if (res_status.stdout or "").strip():
            raise RuntimeError(
                f"Bieżąca aktywna gałąź to '{current_branch}' i zawiera niezacommitowane zmiany. "
                f"Wyczyść drzewo robocze przed odbiorem zadania {ticket} na gałęzi '{task_branch}'."
            )
        # Bezpieczne automatyczne przełączenie na gałąź zadania
        res_co = subprocess.run(
            ["git", "-C", str(repo), "checkout", task_branch],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res_co.returncode != 0:
            err = (res_co.stderr or res_co.stdout or "").strip()
            raise RuntimeError(f"Błąd przełączania na gałąź zadania '{task_branch}': {err}")
        current_branch = task_branch

    # Automatyczna synchronizacja gałęzi zadaniowej z bazową (rebase), gdy gałąź bazowa poszła do przodu
    base_branch = detect_base_branch(repo)
    if task_branch and task_branch != base_branch:
        res_mb = subprocess.run(
            ["git", "-C", str(repo), "merge-base", task_branch, base_branch],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        res_base_rev = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", base_branch],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        mb = (res_mb.stdout or "").strip()
        base_rev = (res_base_rev.stdout or "").strip()
        if mb and base_rev and mb != base_rev:
            res_rb = subprocess.run(
                ["git", "-C", str(repo), "rebase", base_branch],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res_rb.returncode != 0:
                subprocess.run(["git", "-C", str(repo), "rebase", "--abort"], capture_output=True)
                err_rb = (res_rb.stderr or res_rb.stdout or "").strip()
                raise RuntimeError(
                    f"Gałąź bazowa '{base_branch}' posiada nowe commity, a automatyczny rebase "
                    f"gałęzi '{task_branch}' napotkał konflikt:\n{err_rb}"
                )

    # 3. Odnalezienie pliku zadania docs/tasks/<ticket>.md
    tasks_dir = repo / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    if not task_file.is_file():
        # Fallback na wyszukanie pliku z pasującym ticketem
        candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
        if candidates:
            task_file = candidates[0]
        else:
            raise FileNotFoundError(f"Nie znaleziono pliku zadania dla ticketu {ticket} w {tasks_dir}")

    # 4. Walidacja stanu zadania: odrzucenie odbioru (RuntimeError), jeżeli zadanie posiada już status CLOSED
    task_data = parse_task_file(task_file, repo_path=repo)
    if task_data.get("status") == "CLOSED":
        raise RuntimeError(f"Zadanie {ticket} jest już zamknięte (status: CLOSED).")

    # 5. Przed commitem: Zapis sekcji ## Odbiór w pliku zadania
    write_task_signoff(
        task_file,
        zmieniono=zmieniono,
        zmierzono=zmierzono,
        nie_uruchomiono=nie_uruchomiono,
        co_by_to_obaliło=co_by_to_obaliło,
    )

    # 6. Przed commitem: Aktualizacja docs/plans/backlog.md (wpis **ZAMKNIĘTY**)
    backlog_path = repo / "docs" / "plans" / "backlog.md"
    backlog_updated = update_backlog(backlog_path, ticket, date_str=date_str)

    # 7. Wykonaj git commit na gałęzi roboczej dodając OBA te pliki
    rel_task_path = task_file.relative_to(repo).as_posix()
    extra_paths: list[str] = []
    if backlog_path.is_file():
        extra_paths.append(backlog_path.relative_to(repo).as_posix())

    commit_sha = commit_task_signoff(
        repo,
        ticket,
        task_rel_path=rel_task_path,
        extra_paths=extra_paths,
    )

    # 8. Dopiero po udanym commicie na gałęzi roboczej: przełączenie na bazę i git merge --ff-only
    merge_info = merge_to_main_if_needed(repo, branch_to_merge=task_branch or current_branch)

    # 9. Na końcu: aktualizacja profilu projektu w Second Brain (01_Projects/<repo>/README.md) oraz Git commit
    sb_base = Path(second_brain_dir or DEFAULT_SECOND_BRAIN_DIR).resolve()
    sb_project_readme = sb_base / "01_Projects" / repo.name / "README.md"
    sb_updated = update_second_brain(sb_project_readme, ticket, commit_sha, date_str=date_str)
    sb_committed = False
    if sb_updated and sb_project_readme.is_file():
        try:
            rel_readme = sb_project_readme.relative_to(sb_base).as_posix()
            sb_committed = commit_second_brain_sync(
                second_brain_dir=sb_base,
                readme_rel_path=rel_readme,
                ticket=ticket,
                repo_name=repo.name,
            )
        except Exception as e:
            logger.warning("Nie udało się scommitować zmian w Second Brain: %s", e)

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "commit_sha": commit_sha,
        "branch": merge_info["current_branch"],
        "merged_branch": merge_info.get("merged_branch"),
        "backlog_updated": backlog_updated,
        "second_brain_updated": sb_updated,
        "second_brain_committed": sb_committed,
        "message": f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte.",
    }


def launch_planner_cli(
    ticket: str = "",
    feature_description: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    repo_name: str = "",
    repo_key: str = "",
    second_brain_dir: Path | str = DEFAULT_SECOND_BRAIN_DIR,
    target_repo_path: Path | str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Uruchamia terminal Planera Second Brain (CLI) w nowym oknie (wzorzec Hub-and-Spoke, AGP-019).

    Preferuje wt.exe (Windows Terminal), a w razie jego braku uruchamia powershell.exe.
    """
    sb_dir = Path(second_brain_dir).resolve()
    target_path = Path(target_repo_path).resolve() if target_repo_path else None
    target_path_str = target_path.as_posix() if target_path else ""
    sb_dir_str = sb_dir.as_posix()

    # Wybór narzędzia: jawny parametr ai_tool lub autodetekcja
    requested_tool = ai_tool.strip().lower() if ai_tool else ""
    if requested_tool in ("agy", "claude"):
        cli_tool = requested_tool
    else:
        cli_tool = "agy" if shutil.which("agy") else ("claude" if shutil.which("claude") else "agy")

    canon_file = "GEMINI.md" if cli_tool == "agy" else "CLAUDE.md"
    # Pre-flight check narzędzia i katalogu Second Brain przed uruchomieniem
    if not dry_run:
        if not shutil.which(cli_tool):
            raise RuntimeError(f"Narzędzie CLI '{cli_tool}' nie zostało odnalezione w zmiennej PATH systemu.")
        if not sb_dir.is_dir():
            raise RuntimeError(f"Katalog Second Brain '{sb_dir}' nie istnieje.")

    target_repo = repo_name or "projektu"
    key_info = f" (klucz: {repo_key})" if repo_key else ""

    sb_note_target = f"{sb_dir_str}/01_Projects/{target_repo}/README.md"
    task_file_target = f"{target_path_str}/docs/tasks/{repo_key or 'KLUCZ'}-NNN.md" if target_path else f"docs/tasks/{repo_key or 'KLUCZ'}-NNN.md"
    backlog_target = f"{target_path_str}/docs/plans/backlog.md" if target_path else "docs/plans/backlog.md"
    contracts_target = f"{target_path_str}/contracts/*.json" if target_path else "contracts/*.json"
    decisions_target = f"{target_path_str}/docs/decisions.md" if target_path else "docs/decisions.md"

    if target_path:
        spoke_section = (
            f"WZORZEC HUB-AND-SPOKE (ŚCIEŻKI BEZWZGLĘDNE):\n"
            f"- HUB (Centrala Second Brain): '{sb_dir_str}'\n"
            f"- NOTATKA ARCHITEKTONICZNA PROJEKTU: '{sb_note_target}'\n"
            f"- REPOZYTORIUM DOCELOWE (SPOKE): '{target_path_str}'\n"
            f"- DOCELOWY PŁOT ZADANIA: '{task_file_target}'\n"
            f"- DOCELOWY BACKLOG: '{backlog_target}'\n"
            f"- DOCELOWE KONTRAKTY: '{contracts_target}'\n"
            f"- DOCELOWY REJESTR DECYZJI: '{decisions_target}'\n\n"
        )
    else:
        spoke_section = (
            f"KONTEKST PROJEKTU:\n"
            f"- Centrala Second Brain: '{sb_dir_str}'\n"
            f"- Profil projektu: '{sb_note_target}'\n\n"
        )

    if feature_description.strip():
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md.\n\n"
            f"{spoke_section}"
            f"Właściciel zgłasza nowy pomysł / feature dla projektu '{target_repo}'{key_info}:\n\n"
            f"POMYSŁ WŁAŚCICIELA:\n{feature_description.strip()}\n\n"
            f"Twoim zadaniem jest przeprowadzenie z Właścicielem ustrukturyzowanego wywiadu metodą 3 Warstw (DLACZEGO -> CO -> JAK):\n"
            f"1. WARSTWA 1 (DLACZEGO): Ustal cel biznesowy i kryteria sukcesu. Wpis D-NN w {decisions_target} zaproponuj WYŁĄCZNIE, jeśli feature wymaga nietrywialnego wyboru technologicznego (alternatywy o wysokim koszcie zmiany), nowego kontraktu lub zmiany procesu Git. Zwykłe zadania i ulepszenia NIE wymagają wpisu D-NN.\n"
            f"2. WARSTWA 2 (CO): Zaprojektuj lub zaktualizuj kontrakty maszynowe w {contracts_target} i ich schematy JSON Schema wraz z testami parzystości.\n"
            f"3. WARSTWA 3 (JAK): Dokonaj dekompozycji na zadania w {backlog_target} i przygotuj Płot Zadania {task_file_target} z przypisaniem roli agenta wykonawczego (> **Rola:** <rola>), zależności (> **Wymaga:** <!-- WYPEŁNIJ: TICKET lub brak -->), bezwzględnym wpisaniem do sekcji '## Dozwolone ścieżki' ścieżek `docs/CHANGELOG\\.md` oraz `docs/plans/backlog\\.md` (ponieważ procedura odbioru w AgentPulse aktualizuje status w backlogu pod stopką Refs: <TICKET>) oraz pustą sekcją odbioru.\n\n"
            f"KONTRAKT WYWIADU ARCHITEKTONICZNEGO:\n"
            f"- Zadając pytania doprecyzowujące, KAŻDE pytanie techniczne i UX sformatuj jako pole wyboru (opcje A, B, C...). Przy najbardziej optymalnej technicznie opcji ZAWSZE dodaj adnotację `(Zalecane)` wraz z 1-zdaniowym uzasadnieniem dlaczego.\n"
            f"- Pytania otwarte umieszczaj na samym końcu i tylko jeśli są absolutnie niezbędne.\n\n"
            f"KROK ZATWIERDZENIA I OBUSTRONNY COMMIT PLANISTY (ZASADA REFS: <KLUCZ>-001):\n"
            f"1. Czekaj na człowieka: W trakcie wywiadu NIE commituj samowolnie. Zaproponuj architekturę i czekaj, aż Właściciel napisze 'Zatwierdzam' (lub wskaże wybrane opcje).\n"
            f"2. Zapis dyskowy: Po uzyskaniu zatwierdzenia FIZYCZNIE zapisz pliki na dysku przy użyciu narzędzi zapisu (nie tylko wyświetl markdown w czacie!):\n"
            f"   * Płot zadania: {task_file_target}\n"
            f"   * Backlog projektu: {backlog_target}\n"
            f"   * Rejestr w Second Brain: {sb_note_target} (sekcja Warstwa 3)\n"
            f"   * Rejestr decyzji: {decisions_target} (jeśli dotyczy).\n"
            f"3. Obustronny commit planistyczny (Hub & Spoke):\n"
            f"   a) W docelowym repozytorium (Spoke) wykonaj commit planowania na gałęzi main ze stopką bazową projektu:\n"
            f"      git -C '{target_path_str or '.'}' add docs/tasks/ docs/plans/backlog.md {('docs/decisions.md' if target_path else '')}\n"
            f"      git -C '{target_path_str or '.'}' commit -m 'docs(tasks): definicja zadan dla nowego feature oraz aktualizacja backlogu' --trailer 'Refs: {repo_key or 'KLUCZ'}-001' --trailer 'Wyrocznia: standard-prowadzenia-projektu-1.8.5'\n"
            f"      (PAMIĘTAJ: Commit planowania ZAWSZE ma stopkę Refs: {repo_key or 'KLUCZ'}-001, niezależnie od tego ile zadań powołał naraz).\n"
            f"   b) W repozytorium Second Brain (Hub) wykonaj commit aktualizacji notatki projektu:\n"
            f"      git -C '{sb_dir_str}' add '01_Projects/{target_repo}/README.md'\n"
            f"      git -C '{sb_dir_str}' commit -m 'docs(projects): synchronizacja zadan {target_repo} w Second Brain'\n"
            f"   (Dzięki temu oba repozytoria pozostają czyste i zsynchronizowane, bez niescommitowanych zmian!).\n\n"
            f"Zadaj Właścicielowi pierwsze ustrukturyzowane pytania precyzujące i rozpocznij wywiad architektoniczny."
        )
    elif ticket:
        repo_ctx = f" dla projektu '{target_repo}'" if repo_name else ""
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md.\n\n"
            f"{spoke_section}"
            f"Zadanie {ticket} zostało zamknięte{repo_ctx}. Zaplanujmy kolejny krok i następne zadanie w backlogu metodą 3 Warstw."
        )
    else:
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md.\n\n"
            f"{spoke_section}"
            f"Zaplanujmy kolejny krok i zadanie architektoniczne dla projektu '{target_repo}'{key_info} metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
        )

    # Sanitizacja podwójnych cudzysłowów w prompcie: uniemożliwia rozbicie argumentów CLI przez CommandLineToArgvW
    sanitized_prompt = prompt_text.replace('"', "'")

    # Zapis dyskowy kopii promptu i opisu Właściciela (gwarancja braku utraty danych)
    backup_file_sb = sb_dir / "docs" / "plans" / ".last_planner_prompt.md"
    backup_file_target = (target_path / "docs" / "plans" / ".last_planner_prompt.md") if target_path and target_path.is_dir() else None

    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    backup_content = (
        f"# Ostatni prompt Planera Second Brain\n\n"
        f"- **Data:** {timestamp}\n"
        f"- **Projekt:** {target_repo}\n"
        f"- **Narzędzie:** {cli_tool}\n"
        f"- **Ticket:** {ticket or 'Nowy feature'}\n\n"
        f"## Oryginalny opis Właściciela\n\n"
        f"{feature_description.strip() or '(brak dodatkowego opisu)'}\n\n"
        f"## Pełny wygenerowany prompt CLI\n\n"
        f"```markdown\n{sanitized_prompt}\n```\n"
    )

    if not dry_run:
        try:
            backup_file_sb.parent.mkdir(parents=True, exist_ok=True)
            backup_file_sb.write_text(backup_content, encoding="utf-8")
            if backup_file_target:
                backup_file_target.parent.mkdir(parents=True, exist_ok=True)
                backup_file_target.write_text(backup_content, encoding="utf-8")
        except Exception as e:
            logger.warning("Nie udało się zapisać kopii zapasowej promptu na dysku: %s", e)

    extra_flags: list[str] = []
    if model:
        extra_flags.extend(["--model", model])
    if mode:
        extra_flags.extend(["--mode", mode])
    if effort:
        extra_flags.extend(["--effort", effort])
    if sandbox:
        extra_flags.append("--sandbox")
    if skip_permissions:
        extra_flags.append("--dangerously-skip-permissions")

    wt_path = shutil.which("wt.exe") or shutil.which("wt")

    if wt_path:
        # Windows Terminal: wt.exe -d "<dir>" agy [flags] -i "<prompt>"
        cmd = [wt_path, "-d", str(sb_dir), cli_tool]
        cmd.extend(extra_flags)
        if cli_tool == "agy":
            prompt_flag = "-i" if interactive else "-p"
            cmd.extend([prompt_flag, sanitized_prompt])
        else:
            cmd.append(sanitized_prompt)
    else:
        # Fallback: powershell.exe
        ps_path = shutil.which("powershell.exe") or "powershell"
        escaped_prompt = sanitized_prompt.replace("'", "''")
        flags_str = (" " + " ".join(extra_flags)) if extra_flags else ""
        if cli_tool == "agy":
            prompt_flag = "-i" if interactive else "-p"
            ps_command = f"cd '{sb_dir}'; {cli_tool}{flags_str} {prompt_flag} '{escaped_prompt}'"
        else:
            ps_command = f"cd '{sb_dir}'; {cli_tool}{flags_str} '{escaped_prompt}'"
        cmd = [ps_path, "-NoExit", "-Command", ps_command]

    if not dry_run:
        try:
            proc = subprocess.Popen(cmd, cwd=str(sb_dir) if sb_dir.is_dir() else None)
            try:
                exit_code = proc.wait(timeout=0.2)
                if exit_code != 0:
                    raise RuntimeError(f"Proces terminala zakończył się błędem natychmiast po uruchomieniu (kod wyjścia: {exit_code}).")
            except subprocess.TimeoutExpired:
                pass
        except Exception as e:
            logger.warning("Nie udało się uruchomić procesu terminala planera: %s", e)
            return {
                "status": "warning",
                "command": cmd,
                "prompt": sanitized_prompt,
                "saved_to": str(backup_file_sb),
                "message": f"Nie udało się otworzyć terminala: {e}. Kopię prompta zachowano na dysku: {backup_file_sb}",
            }

    return {
        "status": "ok",
        "verified": True,
        "command": cmd,
        "prompt": sanitized_prompt,
        "saved_to": str(backup_file_sb),
        "message": f"Uruchomiono terminal Planera Second Brain dla {ticket or repo_name or 'nowego zadania'}. Kopia prompta została zachowana na dysku w docs/plans/.last_planner_prompt.md",
    }


def get_ideas_dir(repo_name: str, second_brain_dir: Path | str | None = None) -> Path:
    """Zwraca ścieżkę do katalogu inbox w Second Brain (work/<repo_name>/inbox)."""
    sb_dir = Path(second_brain_dir or DEFAULT_SECOND_BRAIN_DIR).resolve()
    inbox_dir = sb_dir / "work" / repo_name / "inbox"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    return inbox_dir


def build_idea_prompt(repo_name: str, title: str, filename: str) -> str:
    """Buduje ustandaryzowany prompt dla Architekta w Second Brain."""
    return (
        f"Działasz jako Główny Architekt w Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
        f"Przeanalizuj pomysł '{title}' z pliku 'work/{repo_name}/inbox/{filename}' dla projektu '{repo_name}' "
        f"i przeprowadź ze mną ustrukturyzowany wywiad metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
    )


def list_ideas(repo_name: str, second_brain_dir: Path | str | None = None) -> list[dict[str, Any]]:
    """Zwraca listę zapisanych pomysłów w skrzynce work/<repo_name>/inbox posortowaną od najnowszych."""
    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    if not inbox_dir.is_dir():
        return []

    ideas: list[dict[str, Any]] = []
    for file_path in sorted(inbox_dir.glob("*.md"), reverse=True):
        try:
            content = file_path.read_text(encoding="utf-8")
            title = file_path.stem
            date_str = ""
            status_str = "NOWY_DO_ANALIZY"

            lines = content.splitlines()
            body_lines = []
            is_body = False
            for line in lines:
                if line.startswith("# Pomysł:"):
                    title = line.replace("# Pomysł:", "").strip()
                elif line.startswith("- **Data:**"):
                    date_str = line.replace("- **Data:**", "").strip()
                elif line.startswith("- **Status:**"):
                    status_str = line.replace("- **Status:**", "").strip()
                elif line.startswith("## Opis Właściciela") or line.startswith("## Opis"):
                    is_body = True
                elif is_body:
                    body_lines.append(line)

            raw_body = "\n".join(body_lines).strip() if is_body else content.strip()
            prompt = build_idea_prompt(repo_name, title, file_path.name)

            ideas.append({
                "id": file_path.name,
                "title": title,
                "date": date_str or datetime.fromtimestamp(file_path.stat().st_mtime).strftime("%Y-%m-%d %H:%M"),
                "status": status_str,
                "content": raw_body,
                "file_path": str(file_path),
                "prompt": prompt,
            })
        except Exception as e:
            logger.warning("Błąd odczytu pliku pomysłu %s: %s", file_path, e)

    return ideas


def save_idea(
    repo_name: str,
    title: str,
    content: str,
    idea_id: str | None = None,
    second_brain_dir: Path | str | None = None,
    status: str | None = None,
) -> dict[str, Any]:
    """Zapisuje nowy pomysł lub aktualizuje istniejący w skrzynce work/<repo_name>/inbox."""
    clean_title = title.strip()
    clean_content = content.strip()
    if not clean_title or not clean_content:
        raise ValueError("Tytuł oraz treść pomysłu są wymagane.")

    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    status_str = status.strip() if (status and status.strip()) else ""

    if idea_id and (inbox_dir / idea_id).is_file():
        file_path = inbox_dir / idea_id
        if not status_str:
            try:
                old_content = file_path.read_text(encoding="utf-8")
                for line in old_content.splitlines():
                    if line.startswith("- **Status:**"):
                        extracted = line.replace("- **Status:**", "").strip()
                        if extracted:
                            status_str = extracted
                        break
            except Exception as e:
                logger.warning("Błąd odczytu dotychczasowego statusu z %s: %s", file_path, e)
    else:
        date_prefix = datetime.now().strftime("%Y-%m-%d")
        slug = slugify(clean_title)[:40] or "pomysl"
        filename = f"{date_prefix}_{slug}.md"
        counter = 1
        candidate = filename
        while (inbox_dir / candidate).is_file():
            candidate = f"{date_prefix}_{slug}_{counter}.md"
            counter += 1
        file_path = inbox_dir / candidate

    if not status_str:
        status_str = "NOWY_DO_ANALIZY"

    file_content = (
        f"# Pomysł: {clean_title}\n"
        f"- **Projekt:** {repo_name}\n"
        f"- **Data:** {timestamp}\n"
        f"- **Status:** {status_str}\n\n"
        f"## Opis Właściciela\n"
        f"{clean_content}\n"
    )

    file_path.write_text(file_content, encoding="utf-8")
    prompt = build_idea_prompt(repo_name, clean_title, file_path.name)

    return {
        "id": file_path.name,
        "title": clean_title,
        "date": timestamp,
        "status": status_str,
        "content": clean_content,
        "file_path": str(file_path),
        "prompt": prompt,
    }


def delete_idea(
    repo_name: str,
    idea_id: str,
    second_brain_dir: Path | str | None = None,
) -> bool:
    """Usuwa plik pomysłu z katalogu inbox."""
    inbox_dir = get_ideas_dir(repo_name, second_brain_dir)
    target = inbox_dir / idea_id
    if target.is_file():
        target.unlink()
        return True
    return False


ROLE_ALIASES: dict[str, str] = {
    "studio-backend-developer": "fw-core-developer",
    "backend-developer": "fw-core-developer",
    "studio-ui-developer": "studio-ui-developer",
    "frontend-developer": "ui-developer",
    "embedded-developer": "fw-core-developer",
    "bsp-developer": "fw-bsp-developer",
    "qa-engineer": "qa-hil-engineer",
    "hil-engineer": "qa-hil-engineer",
    "planner": "architect-planner",
    "reviewer": "contract-fence-reviewer",
}


def resolve_agent_file(
    repo: Path,
    role: str,
    second_brain_dir: Path | str = DEFAULT_SECOND_BRAIN_DIR,
) -> tuple[str, str]:
    """Rozwiązuje nazwę roli do efektywnej roli oraz czytelnej ścieżki do pliku profilu agenta.

    Zwraca krotkę: (effective_role, agent_file_display_path).
    Wyszukuje najpierw w .claude/agents/ docelowego repozytorium, następnie w Second Brain.
    """
    clean_role = role.strip().strip("`* ")
    if not clean_role:
        clean_role = "ui-developer"

    alias_role = ROLE_ALIASES.get(clean_role.lower(), clean_role)

    # 1. Próba znalezienia pliku w repozytorium projektu
    repo_agents_dir = repo / ".claude" / "agents"
    candidates_repo = [
        (clean_role, repo_agents_dir / f"{clean_role}.md"),
        (alias_role, repo_agents_dir / f"{alias_role}.md"),
    ]
    if clean_role == "studio-ui-developer":
        candidates_repo.append(("ui-developer", repo_agents_dir / "ui-developer.md"))

    for eff_role, candidate_path in candidates_repo:
        if candidate_path.is_file():
            return eff_role, f".claude/agents/{candidate_path.name}"

    # 2. Próba znalezienia pliku w Second Brain
    sb_path = Path(second_brain_dir).resolve()
    sb_agents_dir = sb_path / ".claude" / "agents"
    candidates_sb = [
        (clean_role, sb_agents_dir / f"{clean_role}.md"),
        (alias_role, sb_agents_dir / f"{alias_role}.md"),
    ]
    if clean_role == "studio-ui-developer":
        candidates_sb.append(("ui-developer", sb_agents_dir / "ui-developer.md"))

    for eff_role, candidate_path in candidates_sb:
        if candidate_path.is_file():
            try:
                rel_to_repo = candidate_path.relative_to(repo)
                return eff_role, rel_to_repo.as_posix()
            except ValueError:
                return eff_role, candidate_path.as_posix()

    # 3. Domyślny fallback: standardowa ścieżka kanoniczna
    effective = alias_role or clean_role or "ui-developer"
    return effective, f".claude/agents/{effective}.md"


def build_agent_prompt(
    ticket: str,
    target_branch: str,
    effective_role: str,
    agent_file_path: str,
    canon_file: str,
    allowed_paths: list[str] | None = None,
) -> str:
    """Buduje ustrukturyzowany, pancerny prompt dla agenta wykonawczego.

    Zawiera ścisłe wytyczne Standardu 1.8.5, ścieżki do profilu i kanonu oraz
    twarde zakazy (HARD GUARDRAILS) dotyczące sekcji ## Odbiór i zamykania backlog.md.
    """
    paths_str = ", ".join(f"`{p}`" for p in allowed_paths) if allowed_paths else f"zadeklarowanych w docs/tasks/{ticket}.md"

    prompt_text = (
        f"Zrealizuj zadanie zdefiniowane w płocie docs/tasks/{ticket}.md "
        f"zgodnie ze Standardem 1.8.5.\n\n"
        f"INSTRUKCJE ROLI I ZASADY:\n"
        f"1. Twoja rola to '{effective_role}'. Bezwzględnie załaduj i stosuj instrukcje z pliku profilu agenta: {agent_file_path} "
        f"oraz nadrzędne zasady z pliku kanonu: {canon_file}.\n"
        f"2. Płot zadania: Realizuj wyłącznie zadanie techniczne w ramach dozwolonych ścieżek: {paths_str}. Zmiany poza płotem zostaną odrzucone przez bramkę git!\n"
        f"3. Wyrocznia i testy: Upewnij się, że wszystkie testy jednostkowe/kontraktowe są w 100% zielone ('Wyrocznia').\n"
        f"4. Dokumentacja i Changelog: Przed wykonaniem commita bezwzględnie zaktualizuj `docs/CHANGELOG.md`, opisując wprowadzone zmiany wraz z identyfikatorem ticketu ({ticket}).\n"
        f"5. Commit: Wykonaj commit zmian na gałęzi {target_branch} ze sprawdzalnymi stopkami:\n"
        f"   - Refs: {ticket}\n"
        f"   - Wyrocznia: <kontrakt | pomiar | norma | specyfikacja>\n"
        f"   - Mutacja: <opis próby zepsucia kodu i zachowania testu> (jeśli dodano lub zmodyfikowano testy)\n\n"
        f"BEZWZGLĘDNE ZAKAZY DLA AGENTA WYKONAWCZEGO (STANDARD 1.8.5, REGUŁA 8):\n"
        f"- ZAKAZ wypełniania sekcji '## Odbiór (po zmianie, pisze człowiek)' w docs/tasks/{ticket}.md — tę sekcję wypełnia WYŁĄCZNIE CZŁOWIEK w panelu GUI AgentPulse!\n"
        f"- ZAKAZ oznaczania zadania jako ZAMKNIĘTY w docs/plans/backlog.md — zamknięcia dokonuje wyłącznie Właściciel podczas odbioru technicznego w AgentPulse!\n"
        f"- ZAKAZ wykonywania commita ze stopką 'Wyrocznia: odbiór właściciela' — to prawo przysługuje wyłącznie człowiekowi.\n"
        f"- ZAKAZ wychodzenia poza dozwolone ścieżki płotu zadania."
    )
    return prompt_text


def launch_agent_cli(
    repo_path: Path | str,
    ticket: str,
    role: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    second_brain_dir: Path | str = DEFAULT_SECOND_BRAIN_DIR,
    dry_run: bool = False,
    use_worktree: bool = True,
) -> dict[str, Any]:
    """Weryfikuje stan zadania, izoluje w git worktree lub weryfikuje czystość repozytorium, tworzy gałąź roboczą i uruchamia terminal agenta."""
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")

    # 1. Weryfikacja istnienia pliku płotu docs/tasks/<ticket>.md — blokada przy braku płotu (stan NEED_FENCE)
    tasks_dir = repo / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    if not task_file.is_file():
        candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
        if candidates:
            task_file = candidates[0]
        else:
            raise RuntimeError(
                f"Zadanie {ticket} nie posiada pliku płotu (stan: NEED_FENCE). "
                "Wymagane wcześniejsze zaplanowanie płotu przez Planera."
            )

    # 2. Weryfikacja stanu zadania w oparciu o parse_task_file — blokada przy CLOSED
    task_data = parse_task_file(task_file, repo_path=repo)
    if task_data.get("status") == "CLOSED":
        raise RuntimeError(
            f"Zadanie {ticket} posiada już status CLOSED. Nie można uruchomić agenta."
        )

    # Weryfikacja blokad zależności grafu DAG oraz cykli (AGP-014)
    if task_data.get("has_dependency_cycle"):
        raise TaskBlockedError(
            f"Zadanie {ticket} posiada cykl w grafie zależności. Nie można uruchomić agenta."
        )
    if task_data.get("is_blocked"):
        blocked_by = task_data.get("blocked_by", [])
        blocked_str = ", ".join(blocked_by) if blocked_by else "niezamknięte zadania nadrzędne"
        raise TaskBlockedError(
            f"Zadanie {ticket} jest zablokowane przez niezamknięte zadania: {blocked_str}. "
            "Wymagane wcześniejsze zamknięcie poprzedników."
        )

    # Weryfikacja kolizji dozwolonych ścieżek płotu z aktywnymi zadaniami IN_PROGRESS (AGP-015)
    conflicts = task_data.get("path_conflicts_with", [])
    if conflicts:
        conflicts_str = ", ".join(conflicts)
        raise TaskBlockedError(
            f"Zadanie {ticket} posiada konflikt dozwolonych ścieżek z aktywnym zadaniem: {conflicts_str}. "
            "Nie można uruchomić agenta równolegle."
        )

    text = task_file.read_text(encoding="utf-8")
    title = task_data.get("title", ticket)
    allowed_paths = task_data.get("allowed_paths", [])
    task_role = role or task_data.get("role") or extract_task_role(text, allowed_paths) or "ui-developer"

    # Rozwiązanie roli i ścieżki do profilu agenta
    effective_role, agent_file_display = resolve_agent_file(repo, task_role, second_brain_dir=second_brain_dir)

    # 3. Wykrycie gałęzi bazowej oraz stanu głównego drzewa roboczego
    base_branch = detect_base_branch(repo)
    res_curr = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    current_branch = (res_curr.stdout or "").strip() if res_curr.returncode == 0 else ""

    # Sprawdzenie czy główne drzewo robocze repozytorium realizuje inne zadanie IN_PROGRESS
    repo_tasks = scan_tasks(repo)
    other_in_progress = [
        t for t in repo_tasks
        if t["ticket"] != ticket and t.get("status") == "IN_PROGRESS"
    ]
    in_progress_tickets = {t["ticket"] for t in other_in_progress}

    # Sprawdzenie czy główne drzewo robocze repozytorium posiada niezatwierdzone zmiany (uncommitted changes)
    res_status_check = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    is_main_dirty = bool((res_status_check.stdout or "").strip())

    is_other_task_branch = bool(current_branch and any(t in current_branch for t in in_progress_tickets))
    is_main_busy = bool(is_main_dirty or is_other_task_branch or (current_branch and current_branch != base_branch and ticket not in current_branch))

    # Domyślna izolacja zadania w dedykowanym git worktree (lub praca w głównym drzewie przy jawnym use_worktree=False)
    if use_worktree is False:
        should_use_worktree = False
    else:
        should_use_worktree = True

    # 4. Sprawdzenie i przygotowanie nazwy gałęzi zadaniowej
    target_branch = find_task_branch(repo, ticket)
    if not target_branch:
        slug = slugify(title)
        target_branch = f"feat/{ticket}-{slug}"

    worktree_path: Path | None = None

    if should_use_worktree:
        # --- TRYB IZOLACJI W GIT WORKTREE (AGP-015) ---
        worktrees_parent = repo.parent / ".worktrees"
        worktree_path = worktrees_parent / f"{repo.name}-{ticket}"
        worktrees_parent.mkdir(parents=True, exist_ok=True)

        existing_worktrees = scan_worktrees(repo)
        wt_is_active = (
            ticket in existing_worktrees
            or worktree_path.resolve() in [Path(p).resolve() for p in existing_worktrees.values()]
        ) and (worktree_path / ".git").is_file()

        if not wt_is_active and not dry_run:
            if worktree_path.exists():
                try:
                    shutil.rmtree(worktree_path, ignore_errors=True)
                except Exception:
                    pass

            res_branches = subprocess.run(
                ["git", "-C", str(repo), "branch", "--list"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            existing_branches = [
                re.sub(r"^[*+\s]+", "", line).strip()
                for line in (res_branches.stdout or "").splitlines()
                if line.strip()
            ]

            if target_branch in existing_branches:
                cmd_wt = ["git", "-C", str(repo), "worktree", "add", str(worktree_path), target_branch]
            else:
                cmd_wt = ["git", "-C", str(repo), "worktree", "add", "-b", target_branch, str(worktree_path), base_branch]

            res_wt = subprocess.run(
                cmd_wt,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
            if res_wt.returncode != 0:
                err_wt = (res_wt.stderr or res_wt.stdout or "").strip()
                raise RuntimeError(f"Błąd tworzenia worktree '{worktree_path}': {err_wt}")

            # Zapewnienie dostępności i konfiguracji hooków Git Standardu 1.8.5
            configure_worktree_hooks(worktree_path)

        target_dir = worktree_path
    else:
        # --- TRYB GŁÓWNEGO DRZEWA ROBOCZEGO ---
        res_status = subprocess.run(
            ["git", "-C", str(repo), "status", "--porcelain"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res_status.returncode != 0:
            err = (res_status.stderr or res_status.stdout or "").strip()
            raise RuntimeError(f"Błąd 'git status': {err}")
        if (res_status.stdout or "").strip():
            raise RuntimeError(
                f"Drzewo robocze repozytorium '{repo.name}' nie jest czyste (uncommitted changes). "
                "Zacommituj lub wycofaj zmiany przed uruchomieniem agenta."
            )

        res_branches = subprocess.run(
            ["git", "-C", str(repo), "branch", "--list"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        existing_branches = [
            re.sub(r"^[*+\s]+", "", line).strip()
            for line in (res_branches.stdout or "").splitlines()
            if line.strip()
        ]

        if current_branch != target_branch:
            if not dry_run:
                if target_branch in existing_branches:
                    res_co = subprocess.run(
                        ["git", "-C", str(repo), "checkout", target_branch],
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    if res_co.returncode != 0:
                        err = (res_co.stderr or res_co.stdout or "").strip()
                        raise RuntimeError(f"Błąd 'git checkout {target_branch}': {err}")
                else:
                    cmd_co = ["git", "-C", str(repo), "checkout", "-b", target_branch, base_branch]
                    res_co = subprocess.run(
                        cmd_co,
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        check=False,
                    )
                    if res_co.returncode != 0:
                        err = (res_co.stderr or res_co.stdout or "").strip()
                        raise RuntimeError(f"Błąd tworzenia gałęzi {target_branch} z {base_branch}: {err}")

        target_dir = repo

    # 5. Przygotowanie polecenia terminala z promptem dedykowanego agenta
    requested_tool = ai_tool.strip().lower() if ai_tool else ""
    if requested_tool in ("agy", "claude"):
        cli_tool = requested_tool
    else:
        cli_tool = "agy" if shutil.which("agy") else ("claude" if shutil.which("claude") else "agy")

    if cli_tool == "agy":
        canon_file = "GEMINI.md" if (target_dir / "GEMINI.md").is_file() else ("CLAUDE.md" if (target_dir / "CLAUDE.md").is_file() else "GEMINI.md")
    else:
        canon_file = "CLAUDE.md" if (target_dir / "CLAUDE.md").is_file() else ("GEMINI.md" if (target_dir / "GEMINI.md").is_file() else "CLAUDE.md")

    prompt_text = build_agent_prompt(
        ticket=ticket,
        target_branch=target_branch,
        effective_role=effective_role,
        agent_file_path=agent_file_display,
        canon_file=canon_file,
        allowed_paths=allowed_paths,
    )

    extra_flags: list[str] = []
    if model:
        extra_flags.extend(["--model", model])
    if mode:
        extra_flags.extend(["--mode", mode])
    if effort:
        extra_flags.extend(["--effort", effort])
    if sandbox:
        extra_flags.append("--sandbox")
    if skip_permissions:
        extra_flags.append("--dangerously-skip-permissions")

    wt_path = shutil.which("wt.exe") or shutil.which("wt")
    if wt_path:
        cmd = [wt_path, "-d", str(target_dir), cli_tool]
        cmd.extend(extra_flags)
        if cli_tool == "agy":
            prompt_flag = "-i" if interactive else "-p"
            cmd.extend([prompt_flag, prompt_text])
        else:
            cmd.append(prompt_text)
    else:
        ps_path = shutil.which("powershell.exe") or "powershell"
        escaped_prompt = prompt_text.replace("'", "''")
        flags_str = (" " + " ".join(extra_flags)) if extra_flags else ""
        if cli_tool == "agy":
            prompt_flag = "-i" if interactive else "-p"
            ps_command = f"cd '{target_dir}'; {cli_tool}{flags_str} {prompt_flag} '{escaped_prompt}'"
        else:
            ps_command = f"cd '{target_dir}'; {cli_tool}{flags_str} '{escaped_prompt}'"
        cmd = [ps_path, "-NoExit", "-Command", ps_command]

    if not dry_run:
        try:
            subprocess.Popen(cmd, cwd=str(target_dir))
        except Exception as e:
            logger.warning("Nie udało się uruchomić procesu terminala: %s", e)
            return {
                "status": "warning",
                "ticket": ticket,
                "repo": repo.name,
                "branch": target_branch,
                "role": effective_role,
                "command": cmd,
                "worktree_path": str(worktree_path.as_posix()) if worktree_path else None,
                "message": f"Przełączono na gałąź {target_branch}, lecz nie udało się otworzyć terminala: {e}",
            }

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "branch": target_branch,
        "role": effective_role,
        "agent_file": agent_file_display,
        "canon_file": canon_file,
        "cli_tool": cli_tool,
        "prompt": prompt_text,
        "command": cmd,
        "worktree_path": str(worktree_path.as_posix()) if worktree_path else None,
        "message": (
            f"Uruchomiono terminal Agenta Wykonawczego ({effective_role}) dla zadania {ticket} w dedykowanym worktree ({worktree_path.name})."
            if should_use_worktree and worktree_path
            else f"Uruchomiono terminal Agenta Wykonawczego ({effective_role}) dla zadania {ticket} na gałęzi {target_branch}."
        ),
    }
