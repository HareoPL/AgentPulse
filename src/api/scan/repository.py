"""Orkiestracja pełnego skanu repozytorium i zapisu do bazy SQLite AgentPulse (AGP-174)."""
from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.adapters.scan.files import scan_contracts
from src.adapters.scan.git_reads import scan_git_status, scan_trailers
from src.api.scan.tasks import scan_tasks
from src.db import save_repository_scan

_PROJECT_NAME_RE = re.compile(r"\|\s*⛔ Nazwa projektu.*?\|\s*([^|\s]+)\s*\|")


def _read_project_name(path_obj: Path) -> str:
    """Odczytuje nazwę projektu z `docs/PROJECT_PROFILE.md` albo zwraca nazwę katalogu."""
    profile_path = path_obj / "docs" / "PROJECT_PROFILE.md"
    if not profile_path.is_file():
        return path_obj.name
    profile_text = profile_path.read_text(encoding="utf-8")
    m_name = _PROJECT_NAME_RE.search(profile_text)
    if m_name and m_name.group(1):
        return m_name.group(1)
    return path_obj.name


def scan_repository(repo_path: str | Path) -> dict[str, Any]:
    """Wykonuje kompletny skan repozytorium do formatu kontraktu pulse-api."""
    path_obj = Path(repo_path).resolve()
    name = _read_project_name(path_obj)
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


def scan_and_save(repo_path: str | Path, conn: Any) -> dict[str, Any]:
    """Wykonuje skan repozytorium i natychmiast utrwala wyniki w bazie SQLite."""
    repo_data = scan_repository(repo_path)
    save_repository_scan(conn, repo_data)
    return repo_data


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
