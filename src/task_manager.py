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

from src.scanner import extract_task_role, has_implementation_commits

logger = logging.getLogger("agentpulse.task_manager")

DEFAULT_SECOND_BRAIN_DIR = Path(r"C:\.Code\0_AI_Workspace\secound-brain")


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

    is_closed = is_closed_in_backlog or is_closed_by_receipt

    if is_closed:
        status = "CLOSED"
    else:
        has_impl_commits = False
        if target_repo and target_repo.is_dir():
            has_impl_commits = has_implementation_commits(target_repo, ticket)

        status = "IN_PROGRESS" if has_impl_commits else "FENCED"

    return {
        "ticket": ticket,
        "title": title,
        "status": status,
        "role": role,
        "allowed_paths": allowed_paths,
        "receipt": receipt,
        "content": text,
    }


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
        updated_text = odbiór_pattern.sub(new_section, text)
    else:
        # Dołączenie na końcu pliku
        updated_text = text.rstrip() + "\n\n" + new_section

    task_path.write_text(updated_text, encoding="utf-8")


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
        check=False,
    )
    if res_add.returncode != 0:
        raise RuntimeError(f"Błąd 'git add': {res_add.stderr.strip()}")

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
        check=False,
    )
    if res_commit.returncode != 0:
        # Jeśli nic się nie zmieniło, pobierz obecny HEAD
        if "nothing to commit" in res_commit.stdout or "nothing to commit" in res_commit.stderr:
            pass
        else:
            raise RuntimeError(f"Błąd 'git commit': {res_commit.stderr.strip() or res_commit.stdout.strip()}")

    # 3. Pobranie SHA commita
    res_sha = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    full_sha = res_sha.stdout.strip()
    return full_sha[:7]


def merge_to_main_if_needed(repo_path: Path) -> dict[str, Any]:
    """Przełącza repozytorium na gałąź main i wykonuje git merge --ff-only, jeśli pracowano na feat/* lub fix/*."""
    res_branch = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    current_branch = res_branch.stdout.strip() if res_branch.returncode == 0 else ""

    if current_branch.startswith(("feat/", "fix/", "refactor/", "perf/", "chore/")):
        # Przełączenie na main
        res_checkout = subprocess.run(
            ["git", "-C", str(repo_path), "checkout", "main"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res_checkout.returncode != 0:
            raise RuntimeError(f"Błąd 'git checkout main': {res_checkout.stderr.strip()}")

        # Merge --ff-only
        res_merge = subprocess.run(
            ["git", "-C", str(repo_path), "merge", "--ff-only", current_branch],
            capture_output=True,
            text=True,
            check=False,
        )
        if res_merge.returncode != 0:
            raise RuntimeError(f"Błąd 'git merge --ff-only {current_branch}': {res_merge.stderr.strip()}")

        # Usunięcie scalonej gałęzi
        subprocess.run(
            ["git", "-C", str(repo_path), "branch", "-d", current_branch],
            capture_output=True,
            text=True,
            check=False,
        )

        return {
            "switched": True,
            "merged_branch": current_branch,
            "current_branch": "main",
        }

    return {
        "switched": False,
        "merged_branch": None,
        "current_branch": current_branch,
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
    """W 100% deterministyczny proces odbioru i zamknięcia zadania wg decyzji D-05."""
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")

    # 1. Odnalezienie pliku zadania docs/tasks/<ticket>.md
    tasks_dir = repo / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    if not task_file.is_file():
        # Fallback na wyszukanie pliku z pasującym ticketem
        candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
        if candidates:
            task_file = candidates[0]
        else:
            raise FileNotFoundError(f"Nie znaleziono pliku zadania dla ticketu {ticket} w {tasks_dir}")

    # 2. Przed commitem: Zapis sekcji ## Odbiór w pliku zadania
    write_task_signoff(
        task_file,
        zmieniono=zmieniono,
        zmierzono=zmierzono,
        nie_uruchomiono=nie_uruchomiono,
        co_by_to_obaliło=co_by_to_obaliło,
    )

    # 3. Przed commitem: Aktualizacja docs/plans/backlog.md (wpis **ZAMKNIĘTY**)
    backlog_path = repo / "docs" / "plans" / "backlog.md"
    backlog_updated = update_backlog(backlog_path, ticket, date_str=date_str)

    # 4. Wykonaj git commit na gałęzi roboczej dodając OBA te pliki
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

    # 5. Dopiero po udanym commicie na gałęzi roboczej: przełączenie na main i git merge --ff-only
    merge_info = merge_to_main_if_needed(repo)

    # 6. Na końcu: aktualizacja profilu projektu w Second Brain (01_Projects/<repo>/README.md)
    sb_base = second_brain_dir or DEFAULT_SECOND_BRAIN_DIR
    sb_project_readme = sb_base / "01_Projects" / repo.name / "README.md"
    sb_updated = update_second_brain(sb_project_readme, ticket, commit_sha, date_str=date_str)

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "commit_sha": commit_sha,
        "branch": merge_info["current_branch"],
        "merged_branch": merge_info.get("merged_branch"),
        "backlog_updated": backlog_updated,
        "second_brain_updated": sb_updated,
        "message": f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte.",
    }


def launch_planner_cli(
    ticket: str = "",
    feature_description: str = "",
    ai_tool: str = "",
    repo_name: str = "",
    repo_key: str = "",
    second_brain_dir: Path | str = DEFAULT_SECOND_BRAIN_DIR,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Uruchamia terminal Planera Second Brain (CLI) w nowym oknie.

    Preferuje wt.exe (Windows Terminal), a w razie jego braku uruchamia powershell.exe.
    """
    sb_dir = Path(second_brain_dir).resolve()

    # Wybór narzędzia: jawny parametr ai_tool lub autodetekcja
    requested_tool = ai_tool.strip().lower() if ai_tool else ""
    if requested_tool in ("agy", "claude"):
        cli_tool = requested_tool
    else:
        cli_tool = "agy" if shutil.which("agy") else ("claude" if shutil.which("claude") else "agy")

    canon_file = "GEMINI.md" if cli_tool == "agy" else "CLAUDE.md"
    target_repo = repo_name or "projektu"
    key_info = f" (klucz: {repo_key})" if repo_key else ""

    if feature_description.strip():
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md. "
            f"Właściciel zgłasza nowy pomysł / feature dla projektu '{target_repo}'{key_info}:\n\n"
            f"POMYSŁ WŁAŚCICIELA:\n{feature_description.strip()}\n\n"
            f"Twoim zadaniem jest przeprowadzenie z Właścicielem ustrukturyzowanego wywiadu metodą 3 Warstw (DLACZEGO -> CO -> JAK):\n"
            f"1. WARSTWA 1 (DLACZEGO): Ustal cel biznesowy, kryteria sukcesu i zaproponuj wpis w rejestrze decyzji D-NN.\n"
            f"2. WARSTWA 2 (CO): Zaprojektuj lub zaktualizuj kontrakty maszynowe w contracts/*.json i ich schematy JSON Schema.\n"
            f"3. WARSTWA 3 (JAK): Dokonaj dekompozycji na zadania w backlog.md i przygotuj Płot Zadania docs/tasks/{repo_key or 'KLUCZ'}-NNN.md z przypisaniem roli agenta wykonawczego (> **Rola:** <rola>) oraz pustą sekcją odbioru.\n\n"
            f"Zadaj Właścicielowi pierwsze pytania precyzujące i rozpocznij wywiad architektoniczny."
        )
    elif ticket:
        repo_ctx = f" dla projektu '{target_repo}'" if repo_name else ""
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md. "
            f"Zadanie {ticket} zostało zamknięte{repo_ctx}. Zaplanujmy kolejny krok i następne zadanie w backlogu."
        )
    else:
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md. "
            f"Zaplanujmy kolejny krok i zadanie architektoniczne dla projektu '{target_repo}'{key_info} metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
        )

    wt_path = shutil.which("wt.exe") or shutil.which("wt")

    if wt_path:
        # Windows Terminal: wt.exe -d "<dir>" agy -i "<prompt>"
        if cli_tool == "agy":
            cmd = [wt_path, "-d", str(sb_dir), cli_tool, "-i", prompt_text]
        else:
            cmd = [wt_path, "-d", str(sb_dir), cli_tool, prompt_text]
    else:
        # Fallback: powershell.exe
        ps_path = shutil.which("powershell.exe") or "powershell"
        escaped_prompt = prompt_text.replace("'", "''")
        if cli_tool == "agy":
            ps_command = f"cd '{sb_dir}'; {cli_tool} -i '{escaped_prompt}'"
        else:
            ps_command = f"cd '{sb_dir}'; {cli_tool} '{escaped_prompt}'"
        cmd = [ps_path, "-NoExit", "-Command", ps_command]

    if not dry_run:
        try:
            # Uruchomienie jako proces potomny bez blokowania serwera
            subprocess.Popen(cmd, cwd=str(sb_dir) if sb_dir.is_dir() else None)
        except Exception as e:
            logger.warning("Nie udało się uruchomić procesu terminala planera: %s", e)
            return {
                "status": "warning",
                "command": cmd,
                "message": f"Nie udało się otworzyć terminala: {e}",
            }

    return {
        "status": "ok",
        "command": cmd,
        "message": f"Uruchomiono terminal Planera Second Brain dla {ticket or repo_name or 'nowego zadania'}.",
    }


def launch_agent_cli(
    repo_path: Path | str,
    ticket: str,
    role: str = "",
    dry_run: bool = False,
) -> dict[str, Any]:
    """Weryfikuje czystość repozytorium, tworzy gałąź roboczą feat/<TICKET>-<slug> od main i uruchamia terminal agenta."""
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")

    # 1. Wyszukanie pliku zadania lub wiersza w backlogu
    tasks_dir = repo / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    title = ticket
    allowed_paths: list[str] = []
    task_role = role

    if task_file.is_file():
        text = task_file.read_text(encoding="utf-8")
        task_data = parse_task_file(task_file, repo_path=repo)
        title = task_data.get("title", ticket)
        allowed_paths = task_data.get("allowed_paths", [])
        if not task_role:
            task_role = task_data.get("role") or extract_task_role(text, allowed_paths)
    else:
        candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
        if candidates:
            task_file = candidates[0]
            text = task_file.read_text(encoding="utf-8")
            task_data = parse_task_file(task_file, repo_path=repo)
            title = task_data.get("title", ticket)
            allowed_paths = task_data.get("allowed_paths", [])
            if not task_role:
                task_role = task_data.get("role") or extract_task_role(text, allowed_paths)
        else:
            # Sprawdzenie backlog.md
            backlog_path = repo / "docs" / "plans" / "backlog.md"
            if backlog_path.is_file():
                backlog_text = backlog_path.read_text(encoding="utf-8")
                for line in backlog_text.splitlines():
                    if "|" in line and re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|", line):
                        parts = [p.strip() for p in line.split("|") if p.strip()]
                        if len(parts) > 1:
                            title = parts[1].strip("`* ")
                        break
            if not task_role:
                task_role = "architect-planner"

    if not task_role:
        task_role = "ui-developer"

    # 2. Weryfikacja czystości drzewa roboczego Git
    res_status = subprocess.run(
        ["git", "-C", str(repo), "status", "--porcelain"],
        capture_output=True,
        text=True,
        check=False,
    )
    if res_status.returncode != 0:
        raise RuntimeError(f"Błąd 'git status': {res_status.stderr.strip()}")
    if res_status.stdout.strip():
        raise RuntimeError(
            f"Drzewo robocze repozytorium '{repo.name}' nie jest czyste (uncommitted changes). "
            "Zacommituj lub wycofaj zmiany przed uruchomieniem agenta."
        )

    # 3. Sprawdzenie i przygotowanie gałęzi zadaniowej (feat/<TICKET>-<slug>)
    res_branches = subprocess.run(
        ["git", "-C", str(repo), "branch", "--list"],
        capture_output=True,
        text=True,
        check=False,
    )
    existing_branches = [
        line.strip().lstrip("* ").strip()
        for line in res_branches.stdout.splitlines()
        if line.strip()
    ]

    target_branch = None
    for b in existing_branches:
        if re.search(rf"\b{re.escape(ticket)}\b", b, re.IGNORECASE) or ticket.lower() in b.lower():
            target_branch = b
            break

    if not target_branch:
        slug = slugify(title)
        target_branch = f"feat/{ticket}-{slug}"

    # 4. Przełączenie / utworzenie gałęzi
    res_curr = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    current_branch = res_curr.stdout.strip() if res_curr.returncode == 0 else ""

    if current_branch != target_branch:
        if not dry_run:
            if target_branch in existing_branches:
                res_co = subprocess.run(
                    ["git", "-C", str(repo), "checkout", target_branch],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                if res_co.returncode != 0:
                    raise RuntimeError(f"Błąd 'git checkout {target_branch}': {res_co.stderr.strip()}")
            else:
                base_branch = "main" if "main" in existing_branches else ""
                cmd_co = ["git", "-C", str(repo), "checkout", "-b", target_branch]
                if base_branch:
                    cmd_co.append(base_branch)
                res_co = subprocess.run(cmd_co, capture_output=True, text=True, check=False)
                if res_co.returncode != 0:
                    raise RuntimeError(f"Błąd tworzenia gałęzi {target_branch}: {res_co.stderr.strip()}")

    # 5. Przygotowanie polecenia terminala z promptem dedykowanego agenta
    cli_tool = "agy" if shutil.which("agy") else ("claude" if shutil.which("claude") else "agy")
    prompt_text = (
        f"Przełącz się na gałąź {target_branch} i zrealizuj zadanie zdefiniowane w płocie docs/tasks/{ticket}.md "
        f"zgodnie ze Standardem 1.8.5 jako {task_role}."
    )

    wt_path = shutil.which("wt.exe") or shutil.which("wt")
    if wt_path:
        if cli_tool == "agy":
            cmd = [wt_path, "-d", str(repo), cli_tool, "-i", prompt_text]
        else:
            cmd = [wt_path, "-d", str(repo), cli_tool, prompt_text]
    else:
        ps_path = shutil.which("powershell.exe") or "powershell"
        escaped_prompt = prompt_text.replace("'", "''")
        if cli_tool == "agy":
            ps_command = f"cd '{repo}'; {cli_tool} -i '{escaped_prompt}'"
        else:
            ps_command = f"cd '{repo}'; {cli_tool} '{escaped_prompt}'"
        cmd = [ps_path, "-NoExit", "-Command", ps_command]

    if not dry_run:
        try:
            subprocess.Popen(cmd, cwd=str(repo))
        except Exception as e:
            logger.warning("Nie udało się uruchomić procesu terminala: %s", e)
            return {
                "status": "warning",
                "ticket": ticket,
                "repo": repo.name,
                "branch": target_branch,
                "role": task_role,
                "command": cmd,
                "message": f"Przełączono na gałąź {target_branch}, lecz nie udało się otworzyć terminala: {e}",
            }

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "branch": target_branch,
        "role": task_role,
        "command": cmd,
        "message": f"Uruchomiono terminal Agenta Wykonawczego ({task_role}) dla zadania {ticket} na gałęzi {target_branch}.",
    }
