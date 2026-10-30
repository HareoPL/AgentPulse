"""Skaner repozytoriów Git, płotów zadań, stopek commitów i kontraktów maszynowych.

Ekstrahuje stan projektów workspace'u dla modułu bazy danych AgentPulse
oraz endpointu GET /api/pulse.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Zapewnienie dostępności głównego katalogu repozytorium w sys.path przy bezpośrednim wywołaniu
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.db import save_repository_scan


def scan_git_status(repo_path: Path) -> tuple[str, bool]:
    """Pobiera aktualną gałąź oraz informację o czystości drzewa roboczego Git."""
    branch = "unknown"
    clean = True

    try:
        res_branch = subprocess.run(
            ["git", "-C", str(repo_path), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res_branch.returncode == 0 and res_branch.stdout.strip():
            branch = res_branch.stdout.strip()
    except Exception:
        # Fallback bezpośrednio do odczytu .git/HEAD
        head_file = repo_path / ".git" / "HEAD"
        if head_file.is_file():
            content = head_file.read_text(encoding="utf-8").strip()
            if content.startswith("ref: refs/heads/"):
                branch = content.replace("ref: refs/heads/", "")

    try:
        res_status = subprocess.run(
            ["git", "-C", str(repo_path), "status", "--porcelain"],
            capture_output=True,
            text=True,
            check=False,
        )
        if res_status.returncode == 0:
            clean = len(res_status.stdout.strip()) == 0
    except Exception:
        clean = True

    return branch, clean


def scan_trailers(repo_path: Path, max_commits: int = 50) -> dict[str, int]:
    """Ekstrahuje i agreguje stopki nawyków seniora z historii Git."""
    oracle_count = 0
    mutation_count = 0
    bench_count = 0
    missing_trailers = 0

    try:
        # Format: SHA \0 SUBJECT \0 BODY \x1e
        res = subprocess.run(
            ["git", "-C", str(repo_path), "log", f"-n{max_commits}", "--pretty=format:%H%x00%s%x00%b%x1e"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            commits = res.stdout.split("\x1e")
            for c in commits:
                c = c.strip()
                if not c:
                    continue
                parts = c.split("\x00")
                if len(parts) < 3:
                    continue
                _sha, subject, body = parts[0], parts[1], parts[2]

                commit_type = ""
                m = re.match(r"^([a-z]+)", subject)
                if m:
                    commit_type = m.group(1)

                is_functional = commit_type in ("feat", "fix", "perf")

                # 1. Wyrocznia
                has_oracle = bool(re.search(r"^Wyrocznia:\s*.{6,}", body, re.MULTILINE))
                if has_oracle:
                    oracle_count += 1
                elif is_functional:
                    missing_trailers += 1

                # 2. Mutacja
                if re.search(r"^Mutacja:\s*.{10,}", body, re.MULTILINE):
                    mutation_count += 1

                # 3. Na-stanowisku / Nie-na-urządzeniu
                if re.search(r"^(Na-stanowisku|Nie-na-urządzeniu):\s*.{10,}", body, re.MULTILINE):
                    bench_count += 1

    except Exception:
        pass

    return {
        "oracle_count": oracle_count,
        "mutation_count": mutation_count,
        "bench_count": bench_count,
        "missing_trailers": missing_trailers,
    }


def scan_committed_tickets(repo_path: Path, max_commits: int = 150) -> set[str]:
    """Ekstrahuje unikalne identyfikatory ticketów ze stopek Refs: w historii Git."""
    tickets: set[str] = set()
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_path), "log", f"-n{max_commits}", "--pretty=format:%b"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
        if res.returncode == 0 and res.stdout:
            for m in re.finditer(r"^Refs:\s*([A-Z][A-Z0-9]+-\d+)", res.stdout, re.MULTILINE):
                tickets.add(m.group(1))
    except Exception:
        pass
    return tickets


def scan_tasks(repo_path: Path) -> list[dict[str, Any]]:
    """Ekstrahuje płoty zadań z docs/tasks/*.md oraz automatycznie wykrywa status (OPEN, IN_PROGRESS, CLOSED)."""
    tasks: list[dict[str, Any]] = []
    tasks_dir = repo_path / "docs" / "tasks"
    if not tasks_dir.is_dir():
        return tasks

    backlog_path = repo_path / "docs" / "plans" / "backlog.md"
    backlog_text = backlog_path.read_text(encoding="utf-8") if backlog_path.is_file() else ""
    committed_tickets = scan_committed_tickets(repo_path)

    for task_file in sorted(tasks_dir.glob("*.md")):
        if task_file.name == "TEMPLATE.md":
            continue

        text = task_file.read_text(encoding="utf-8")
        lines = text.splitlines()
        if not lines:
            continue

        header = lines[0]
        m_ticket = re.search(r"(AGP-\d+|[A-Z][A-Z0-9]+-\d+)", header)
        ticket = m_ticket.group(1) if m_ticket else task_file.stem

        # Wyciągnięcie tytułu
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
                p = line.strip()[2:].strip()
                p = p.strip("`")
                if p:
                    allowed_paths.append(p)

        # Ustalenie statusu (ZAMKNIĘTY w backlogu lub wypełniony odbiór)
        is_closed = False
        if ticket in backlog_text and re.search(
            rf"\|\s*`?{re.escape(ticket)}`?\s*\|[^\n]*\*\*ZAMKNIĘT", backlog_text, re.IGNORECASE
        ):
            is_closed = True
        else:
            # Sprawdzenie sekcji Odbiór w treści płotu
            odbiór_match = re.search(
                r"## Odbiór\s*(?:\([^)]+\))?\s*\r?\n((?:[ \t]*- [^\r\n]+\r?\n?)+)",
                text,
                re.MULTILINE,
            )
            if odbiór_match:
                odbiór_content = odbiór_match.group(1)
                # Jeśli są wypełnione podpunkty ze szczegółami (zmieniono: <treść>)
                filled_points = [
                    l for l in odbiór_content.splitlines()
                    if re.match(r"^-\s*(zmieniono|zmierzono):\s*\S+", l.strip(), re.IGNORECASE)
                ]
                if len(filled_points) >= 2:
                    is_closed = True

        if is_closed:
            status = "CLOSED"
        elif ticket in committed_tickets:
            status = "IN_PROGRESS"
        else:
            status = "OPEN"

        tasks.append(
            {
                "ticket": ticket,
                "title": title,
                "status": status,
                "allowed_paths": allowed_paths,
            }
        )

    return tasks


def scan_contracts(repo_path: Path) -> list[dict[str, Any]]:
    """Ekstrahuje maszynowe kontrakty z contracts/*.json."""
    contracts: list[dict[str, Any]] = []
    contracts_dir = repo_path / "contracts"
    if not contracts_dir.is_dir():
        return contracts

    for contract_file in sorted(contracts_dir.glob("*.json")):
        if contract_file.name.endswith(".schema.json"):
            continue

        try:
            data = json.loads(contract_file.read_text(encoding="utf-8"))
            name = data.get("name", contract_file.stem)
            version = data.get("version", "1.0.0")
            deviations = data.get("deviations", [])
            dev_count = len(deviations)
            status = "CLEAN" if dev_count == 0 else "HAS_DEVIATIONS"

            # Ścieżka relatywna z ukośnikami forward slash
            rel_path = contract_file.relative_to(repo_path).as_posix()

            contracts.append(
                {
                    "name": name,
                    "path": rel_path,
                    "version": version,
                    "status": status,
                    "deviations_count": dev_count,
                }
            )
        except Exception:
            continue

    return contracts


def scan_repository(repo_path: str | Path) -> dict[str, Any]:
    """Wykonuje kompletny skan repozytorium do formatu kontraktu pulse-api."""
    path_obj = Path(repo_path).resolve()
    name = path_obj.name

    # Opcjonalne sprawdzenie nazwy projektu z profilu projektu
    profile_path = path_obj / "docs" / "PROJECT_PROFILE.md"
    if profile_path.is_file():
        profile_text = profile_path.read_text(encoding="utf-8")
        m_name = re.search(r"\|\s*⛔ Nazwa projektu.*?\|\s*([^|\s]+)\s*\|", profile_text)
        if m_name and m_name.group(1):
            name = m_name.group(1)

    branch, clean = scan_git_status(path_obj)
    trailers_summary = scan_trailers(path_obj)
    tasks = scan_tasks(path_obj)
    contracts = scan_contracts(path_obj)

    last_sync = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "name": name,
        "path": path_obj.as_posix(),
        "branch": branch,
        "clean": clean,
        "last_sync": last_sync,
        "trailers_summary": trailers_summary,
        "tasks": tasks,
        "contracts": contracts,
    }


def scan_and_save(
    repo_path: str | Path, conn: Any
) -> dict[str, Any]:
    """Wykonuje skan repozytorium i natychmiast utrwala wyniki w bazie SQLite."""
    repo_data = scan_repository(repo_path)
    save_repository_scan(conn, repo_data)
    return repo_data


def discover_repositories(search_dir: str | Path, max_depth: int = 2) -> list[Path]:
    """Wyszukuje katalogi będące repozytoriami Git (zawierające .git) w zadanym folderze nadrzędnym.

    Args:
        search_dir: Katalog startowy do przeszukania.
        max_depth: Maksymalna głębokość przeszukiwania podfolderów (domyślnie 2).

    Returns:
        Posortowana lista unikalnych ścieżek do wykrytych repozytoriów.
    """
    root = Path(search_dir).resolve()
    if not root.is_dir():
        return []

    # Jeśli sam katalog startowy jest repozytorium
    if (root / ".git").exists():
        return [root]

    discovered: set[Path] = set()

    def _walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            for item in current.iterdir():
                if item.is_dir() and not item.name.startswith("."):
                    if (item / ".git").exists():
                        discovered.add(item.resolve())
                    elif depth < max_depth:
                        _walk(item, depth + 1)
        except (PermissionError, OSError):
            pass

    _walk(root, 1)
    return sorted(discovered)


def scan_multiple_repositories(
    repo_paths: list[str | Path], conn: Any
) -> list[dict[str, Any]]:
    """Skanuje listę repozytoriów i zapisuje ich stan do bazy SQLite."""
    results: list[dict[str, Any]] = []
    for path in repo_paths:
        p = Path(path).resolve()
        if not p.is_dir():
            continue
        try:
            repo_data = scan_and_save(p, conn)
            results.append(repo_data)
        except Exception:
            continue
    return results

