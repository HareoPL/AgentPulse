"""Moduł archiwizacji i przywracania repozytoriów (AGP-077).

Realizuje bezpieczne wycofanie repozytorium do katalogu `.archive/`
oraz jego przywracanie do przestrzeni roboczej z zachowaniem spójności.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.agent_limits import list_repo_workers
from src.db import delete_repositories, open_db
from src.git_ops import head_short_sha, is_tree_clean, list_worktrees
from src.herdr_ops import get_workspace_root
from src.io_utils import atomic_write_text
from src.scanner import scan_tasks
from src.second_brain_sync import resolve_second_brain_dir
from src.workspace_repos import clear_cache, find_repo

logger = logging.getLogger(__name__)
STATUS_LINE_RE = re.compile(r"^>\s*\*\*Status:\*\*.*$", re.MULTILINE)


class ArchivePreconditionsError(Exception):
    """Zgłaszany przy niespełnieniu warunków wstępnych archiwizacji."""

    def __init__(self, blockers: list[str]) -> None:
        super().__init__("; ".join(blockers))
        self.blockers = blockers


def get_repo_worktrees(repo_path: Path) -> list[Path]:
    """Zwraca podłączone katalogi worktree powiązane z repozytorium."""
    worktrees: list[Path] = []
    base = repo_path.resolve()
    for entry in list_worktrees(base):
        p_str = entry.get("path")
        if p_str:
            p = Path(p_str).resolve()
            if p != base and p.is_dir() and p not in worktrees:
                worktrees.append(p)
    wt_parent = base.parent / ".worktrees"
    if wt_parent.is_dir():
        try:
            for cand in wt_parent.glob(f"{base.name}-*"):
                if cand.is_dir() and (cand / ".git").exists() and cand.resolve() not in worktrees:
                    worktrees.append(cand.resolve())
        except OSError:
            pass
    return worktrees


def validate_archive_preconditions(repo_path: Path) -> tuple[bool, list[str]]:
    """Sprawdza 4 warunki wstępne archiwizacji repozytorium (AGP-077)."""
    blockers: list[str] = []
    # 1. Brak aktywnych kart w Herdr
    cards = list_repo_workers(repo_path)
    if cards:
        blockers.append(f"Aktywne karty agenta/terminala w Herdr: {', '.join(sorted(cards))}")
    # 2. Brak worktrees
    worktrees = get_repo_worktrees(repo_path)
    if worktrees:
        blockers.append(f"Wykryto aktywne katalogi worktree: {', '.join(sorted(wt.name for wt in worktrees))}")
    # 3. Czyste drzewo robocze
    if not is_tree_clean(repo_path):
        blockers.append("Główne drzewo robocze repozytorium nie jest czyste (niezatwierdzone zmiany w git)")
    # 4. Brak otwartych zadań
    tasks = scan_tasks(repo_path)
    open_tasks = [t for t in tasks if t.get("status") != "CLOSED"]
    if open_tasks:
        t_list = [f"{t.get('ticket', 'brak')} ({t.get('status', 'OPEN')})" for t in open_tasks]
        blockers.append(f"Otwarte zadania: {', '.join(t_list)}")
    return (len(blockers) == 0, blockers)


def build_archive_plan(repo_name: str, repo_path: Path, archive_path: Path) -> list[str]:
    """Buduje listę kroków planu operacji archiwizacji."""
    return [
        "Weryfikacja 4 warunków wstępnych archiwizacji (karty Herdr, worktrees, czyste drzewo, brak otwartych zadań)",
        f"Zamknięcie przestrzeni Herdr dla repozytorium '{repo_name}'",
        f"Czyszczenie śladów zaufania folderu w AgentPulse ({repo_path})",
        f"Fizyczne przeniesienie na dysku: {repo_path} ➔ {archive_path}",
        f"Usunięcie wpisów repozytorium '{repo_name}' z bazy SQLite",
        f"Usunięcie repozytorium '{repo_name}' z manifestu produktu wielorepo (jeśli w nim występowało)",
        f"Atomowa aktualizacja notatek w Second Brain (przeniesienie do 04_Archive/{repo_name} i wpis w rejestrze)",
    ]


def close_space(repo_name: str) -> bool:
    """Zamyka przestrzeń Herdr dla danego repozytorium (wszystkie jej karty)."""
    try:
        from src.herdr_client import HerdrClient
        from src import herdr_spaces

        client = HerdrClient()
        if not client.is_socket_available():
            return True
        snap = client.get_snapshot()
        ws_id = herdr_spaces.find_space(snap, repo_name) if snap else None
        if not ws_id:
            return True
        for t in [x for x in (snap or {}).get("tabs", []) if isinstance(x, dict) and str(x.get("workspace_id") or "") == ws_id]:
            if t.get("tab_id"):
                client.send_socket_request("tab.close", {"tab_id": str(t["tab_id"])})
        client.send_socket_request("workspace.destroy", {"workspace_id": ws_id})
        return True
    except Exception as exc:
        logger.warning("Błąd podczas zamykania przestrzeni Herdr dla %s: %s", repo_name, exc)
        return False


def clean_repo_trust(repo_path: Path) -> dict[str, bool]:
    """Czyści ślady zaufania repozytorium w konfiguracji claude i agy."""
    cleaned = {"claude": False, "agy": False}
    r_str = str(repo_path.resolve())
    try:
        from src.claude_trust import claude_config_path, _mutate

        def _remove(projects: dict[str, Any]) -> bool:
            del_keys = [k for k in projects if k == r_str or k.startswith(r_str + "/") or k.startswith(r_str + "\\")]
            for k in del_keys:
                del projects[k]
            return bool(del_keys)
        cleaned["claude"] = _mutate(claude_config_path(), _remove)
    except Exception as exc:
        logger.warning("Błąd czyszczenia zaufania claude dla %s: %s", repo_path, exc)
    try:
        from src.agy_trust import session_settings_dir
        sdir = session_settings_dir()
        if sdir.is_dir():
            for f in sdir.glob("*.json"):
                if r_str in f.read_text(encoding="utf-8"):
                    f.unlink()
                    cleaned["agy"] = True
    except Exception as exc:
        logger.warning("Błąd czyszczenia zaufania agy dla %s: %s", repo_path, exc)

    try:
        from src import agent_trust
        agent_trust.sweep_orphans()
    except Exception as exc:
        logger.warning("Błąd sweep_orphans dla %s: %s", repo_path, exc)
    return cleaned


def remove_repo_from_manifests(repo_name: str, second_brain_dir: Path | str | None = None) -> list[str]:
    """Usuwa repozytorium z manifestów produktów (product.json) w Second Brain."""
    modified: list[str] = []
    sb_dir = resolve_second_brain_dir(second_brain_dir)
    if not sb_dir or not (sb_dir / "01_Projects").is_dir():
        return modified
    try:
        for pdir in (sb_dir / "01_Projects").iterdir():
            mfile = pdir / "product.json"
            if mfile.is_file():
                data = json.loads(mfile.read_text(encoding="utf-8"))
                repos = data.get("repos", [])
                if any(isinstance(r, dict) and r.get("name") == repo_name for r in repos):
                    data["repos"] = [r for r in repos if not (isinstance(r, dict) and r.get("name") == repo_name)]
                    atomic_write_text(mfile, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
                    modified.append(pdir.name)
    except Exception as exc:
        logger.warning("Błąd usuwania %s z manifestów produktów: %s", repo_name, exc)
    return modified


def delete_repo_from_db(db: Path | str | sqlite3.Connection | None, repo_name: str) -> bool:
    """Usuwa wpisy repozytorium z bazy SQLite."""
    if db is None:
        return False
    try:
        if isinstance(db, sqlite3.Connection):
            return bool(delete_repositories(db, [repo_name]))
        conn = open_db(db)
        try:
            return bool(delete_repositories(conn, [repo_name]))
        finally:
            conn.close()
    except Exception as exc:
        logger.warning("Błąd usuwania repozytorium %s z SQLite: %s", repo_name, exc)
        return False


def update_second_brain_archive(
    repo_name: str,
    reason: str,
    last_sha: str,
    second_brain_dir: Path | str | None = None,
) -> bool:
    """Przenosi notatki 01_Projects/{repo} i work/{repo} do 04_Archive/{repo}, ustawia status i dodaje wpis w rejestrze."""
    sb_dir = resolve_second_brain_dir(second_brain_dir)
    if not sb_dir or not sb_dir.is_dir():
        return False

    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    proj_src, work_src = sb_dir / "01_Projects" / repo_name, sb_dir / "work" / repo_name
    arch_dest = sb_dir / "04_Archive" / repo_name
    arch_dest.parent.mkdir(parents=True, exist_ok=True)

    if proj_src.is_dir():
        if arch_dest.exists():
            shutil.rmtree(str(arch_dest))
        shutil.move(str(proj_src), str(arch_dest))
    else:
        arch_dest.mkdir(parents=True, exist_ok=True)

    if work_src.is_dir():
        dest_work = arch_dest / "work"
        if dest_work.exists():
            shutil.rmtree(str(dest_work))
        shutil.move(str(work_src), str(dest_work))

    readme_path = arch_dest / "README.md"
    new_status = f"> **Status:** zarchiwizowany {date_str} ({reason}, {last_sha})"
    if readme_path.is_file():
        content = readme_path.read_text(encoding="utf-8")
        new_content = STATUS_LINE_RE.sub(new_status, content, count=1) if STATUS_LINE_RE.search(content) else f"{new_status}\n\n{content}"
        atomic_write_text(readme_path, new_content)
    else:
        atomic_write_text(readme_path, f"# {repo_name}\n\n{new_status}\n")

    reg_path = sb_dir / "04_Archive" / "README.md"
    table_row = f"| {repo_name} | {date_str} | {reason} | {last_sha} |"
    reg_text = reg_path.read_text(encoding="utf-8") if reg_path.is_file() else "# 04_Archive — Archiwum\n\n| Projekt | Data | Powód | Ostatni SHA |\n|---|---|---|---|\n"
    row_pattern = re.compile(rf"^\|\s*{re.escape(repo_name)}\s*\|.*$", re.MULTILINE)
    reg_text = row_pattern.sub(table_row, reg_text) if row_pattern.search(reg_text) else f"{reg_text.rstrip()}\n{table_row}\n"
    atomic_write_text(reg_path, reg_text)
    return True


def update_second_brain_restore(repo_name: str, second_brain_dir: Path | str | None = None) -> bool:
    """Przywraca notatkę z 04_Archive/{repo} do 01_Projects/{repo} i work/{repo} ze statusem aktywny."""
    sb_dir = resolve_second_brain_dir(second_brain_dir)
    if not sb_dir or not sb_dir.is_dir():
        return False

    arch_src = sb_dir / "04_Archive" / repo_name
    proj_dest, work_dest = sb_dir / "01_Projects" / repo_name, sb_dir / "work" / repo_name
    if not arch_src.is_dir():
        return False

    if (arch_src / "work").is_dir():
        work_dest.parent.mkdir(parents=True, exist_ok=True)
        if work_dest.exists():
            shutil.rmtree(str(work_dest))
        shutil.move(str(arch_src / "work"), str(work_dest))

    proj_dest.parent.mkdir(parents=True, exist_ok=True)
    if proj_dest.exists():
        shutil.rmtree(str(proj_dest))
    shutil.move(str(arch_src), str(proj_dest))

    readme_path = proj_dest / "README.md"
    if readme_path.is_file():
        atomic_write_text(readme_path, STATUS_LINE_RE.sub("> **Status:** aktywny", readme_path.read_text(encoding="utf-8"), count=1))

    reg_path = sb_dir / "04_Archive" / "README.md"
    if reg_path.is_file():
        atomic_write_text(reg_path, re.sub(rf"^\|\s*{re.escape(repo_name)}\s*\|.*$\n?", "", reg_path.read_text(encoding="utf-8"), flags=re.MULTILINE))
    return True


def archive_repository(
    repo_name: str,
    workspace_root: Path | str | None = None,
    dry_run: bool = False,
    reason: str = "zarchiwizowany",
    db: Path | str | sqlite3.Connection | None = None,
    second_brain_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Wykonuje operację archiwizacji repozytorium lub zwraca podgląd planu (dry-run)."""
    ws = Path(workspace_root).resolve() if workspace_root else get_workspace_root()
    repo_path = find_repo(repo_name, ws) or (ws / repo_name)
    if not repo_path.is_dir() or not (repo_path / ".git").exists():
        raise FileNotFoundError(f"Repozytorium '{repo_name}' nie zostało znalezione w przestrzeni roboczej {ws}.")

    archive_dir = ws / ".archive"
    target_archive_path = archive_dir / repo_name
    passed, blockers = validate_archive_preconditions(repo_path)
    plan = build_archive_plan(repo_name, repo_path, target_archive_path)

    if dry_run:
        return {
            "status": "ok",
            "dry_run": True,
            "repo": repo_name,
            "preconditions": {"passed": passed, "blockers": blockers},
            "plan": plan,
            "message": "Podgląd planu archiwizacji (dry-run) wygenerowany pomyślnie.",
        }

    if not passed:
        raise ArchivePreconditionsError(blockers)
    if target_archive_path.exists():
        raise FileExistsError(f"Docelowy katalog archiwum '{target_archive_path}' już istnieje.")

    last_sha = head_short_sha(repo_path)
    close_space(repo_name)
    clean_repo_trust(repo_path)
    archive_dir.mkdir(parents=True, exist_ok=True)
    shutil.move(str(repo_path), str(target_archive_path))

    delete_repo_from_db(db, repo_name)
    remove_repo_from_manifests(repo_name, second_brain_dir=second_brain_dir)
    update_second_brain_archive(repo_name, reason=reason, last_sha=last_sha, second_brain_dir=second_brain_dir)
    clear_cache()

    return {
        "status": "ok",
        "archived": True,
        "repo": repo_name,
        "archived_path": str(target_archive_path),
        "last_sha": last_sha,
        "message": f"Repozytorium '{repo_name}' zostało pomyślnie zarchiwizowane do {target_archive_path}.",
    }


def restore_repository(
    repo_name: str,
    workspace_root: Path | str | None = None,
    second_brain_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Przywraca zarchiwizowane repozytorium z .archive/{repo} do przestrzeni roboczej."""
    ws = Path(workspace_root).resolve() if workspace_root else get_workspace_root()
    archive_dir = ws / ".archive"
    source_archive_path = archive_dir / repo_name
    target_repo_path = ws / repo_name

    if not source_archive_path.is_dir() or not (source_archive_path / ".git").exists():
        raise FileNotFoundError(f"Repozytorium '{repo_name}' nie zostało znalezione w archiwum ({source_archive_path}).")
    if target_repo_path.exists():
        raise FileExistsError(f"Docelowy katalog repozytorium '{target_repo_path}' już istnieje w przestrzeni roboczej.")

    shutil.move(str(source_archive_path), str(target_repo_path))
    update_second_brain_restore(repo_name, second_brain_dir=second_brain_dir)
    clear_cache()

    return {
        "status": "ok",
        "restored": True,
        "repo": repo_name,
        "restored_path": str(target_repo_path),
        "message": f"Repozytorium '{repo_name}' zostało pomyślnie przywrócone do {target_repo_path}.",
    }
