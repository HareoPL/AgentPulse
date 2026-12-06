"""Orkiestracja pełnego skanu repozytorium i zapisu do bazy SQLite AgentPulse (AGP-174)."""
from __future__ import annotations

import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.adapters.scan.files import git_repository_state, scan_contracts
from src.adapters.scan.git_reads import scan_git_status, scan_trailers
from src.api.scan.tasks import scan_tasks
from src.db import list_repository_rows, save_repository_scan

logger = logging.getLogger("agentpulse.scanner")

_PROJECT_NAME_RE = re.compile(r"\|\s*⛔ Nazwa projektu.*?\|\s*([^|\s]+)\s*\|")

_conflict_lock = threading.Lock()
_logged_conflicts: set[tuple[str, str]] = set()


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


def _registered_path(conn: Any, name: str) -> str | None:
    """Ścieżka wiersza `repositories` o nazwie `name` albo None (połączenie z `open_db`, `row_factory = Row`)."""
    return next((row["path"] for row in list_repository_rows(conn) if row["name"] == name), None)


def _keeps_registered_path(name: str, new_path: str, registered: str) -> bool:
    """True, gdy wiersz `name` zostaje przy zarejestrowanej ścieżce `registered` (AGP-192).

    Zarejestrowana ścieżka przegrywa tylko, gdy nie jest już repozytorium Git (stan `False`) albo gdy tylko nowa
    ścieżka ma nazwę katalogu równą nazwie projektu (tożsamość repozytorium to nazwa katalogu).
    """
    if registered == new_path or git_repository_state(Path(registered)) is False:
        return False
    return not (Path(new_path).name == name and Path(registered).name != name)


def _save_unless_name_conflict(conn: Any, repo_data: dict[str, Any]) -> bool:
    """Zapisuje skan, chyba że wiersz o tej nazwie należy do innej, nadal żywej ścieżki; zwraca, czy zapisano."""
    name, new_path = repo_data["name"], repo_data["path"]
    registered = _registered_path(conn, name)
    if registered is not None and _keeps_registered_path(name, new_path, registered):
        with _conflict_lock:
            is_new = (name, new_path) not in _logged_conflicts
            _logged_conflicts.add((name, new_path))
        if is_new:
            logger.warning(
                "Pominięto zapis skanu %s: nazwa projektu '%s' należy do repozytorium %s (wiersz w bazie zostaje).",
                new_path, name, registered,
            )
        return False
    save_repository_scan(conn, repo_data)
    return True


def scan_and_save(repo_path: str | Path, conn: Any) -> dict[str, Any]:
    """Wykonuje skan repozytorium i utrwala wyniki w bazie SQLite; konflikt nazw projektu pomija zapis (dane skanu wracają)."""
    repo_data = scan_repository(repo_path)
    _save_unless_name_conflict(conn, repo_data)
    return repo_data


def scan_multiple_repositories(
    repo_paths: list[str | Path], conn: Any
) -> list[dict[str, Any]]:
    """Skanuje listę repozytoriów i zapisuje ich stan do bazy SQLite; pomija zapisy zablokowane konfliktem nazw."""
    results: list[dict[str, Any]] = []
    for path in repo_paths:
        p = Path(path).resolve()
        if not p.is_dir():
            continue
        try:
            repo_data = scan_repository(p)
            if _save_unless_name_conflict(conn, repo_data):
                results.append(repo_data)
        except Exception:
            continue
    return results
