"""Zaufanie folderu `claude` dla worktree zadań oraz sprzątanie śladów agenta po odbiorze (AGP-039, AGP-071).

`claude` trzyma zaufanie per ścieżka w `$HOME/.claude.json` (`projects["<ścieżka>"].hasTrustDialogAccepted`).
Moduł dopisuje wpis wyłącznie dla katalogu worktree zadania monitorowanego repozytorium, którego korzeń
Właściciel już zaufał, i usuwa go po odbiorze / wycofaniu. Inne klucze pliku nigdy nie są zmieniane.

Zapis: blokada pliku → odczyt → modyfikacja → walidacja JSON → `.tmp` + `fsync` + `os.replace`;
kopia `.claude.json.bak` przed pierwszą zmianą w danym starcie procesu serwera.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.git_ops import resolve_task_worktree

try:
    import fcntl
except ImportError:  # Windows: wystarcza blokada wątków procesu serwera
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger("agentpulse.claude_trust")

WORKTREES_MARKER = "/.worktrees/"
SUPERVISOR_DIR_SUFFIX = "/.apcfg/supervisor"
TRUST_KEY = "hasTrustDialogAccepted"
DEFAULT_SESSIONS_RETENTION_DAYS = 7
SECONDS_PER_DAY = 86400

_PROCESS_LOCK = threading.Lock()
_BACKED_UP: set[str] = set()


def claude_config_path() -> Path:
    """Plik konfiguracji `claude` bieżącego użytkownika (w appliance po AGP-038: `.apcfg/home/.claude.json`)."""
    return Path.home() / ".claude.json"


def _norm(path: Path | str) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def is_task_worktree_path(path: Path | str) -> bool:
    """True dla ścieżek w katalogu `.worktrees/` (jedyne, dla których moduł zmienia wpisy)."""
    return WORKTREES_MARKER in _norm(path) + "/" and not _norm(path).endswith("/.worktrees")


def is_supervisor_dir_path(path: Path | str) -> bool:
    """True wyłącznie dla katalogu karty Zarządcy `.../.apcfg/supervisor` (AGP-123)."""
    return _norm(path).endswith(SUPERVISOR_DIR_SUFFIX)


@contextmanager
def _locked(config: Path) -> Iterator[None]:
    """Blokada wątków procesu i (POSIX) blokada pliku `<config>.lock` na czas odczyt → zapis."""
    with _PROCESS_LOCK:
        if fcntl is None:
            yield
            return
        lock_path = config.with_name(config.name + ".lock")
        with open(lock_path, "a", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _read_config(config: Path) -> dict[str, Any] | None:
    """Treść pliku jako słownik; None (z ostrzeżeniem), gdy brak pliku lub JSON jest uszkodzony."""
    if not config.is_file():
        return None
    try:
        data = json.loads(config.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Plik %s jest nieczytelny lub uszkodzony (%s) — zaufanie folderu bez zmian.", config, e)
        return None
    if not isinstance(data, dict):
        logger.warning("Plik %s nie zawiera obiektu JSON — zaufanie folderu bez zmian.", config)
        return None
    return data


def _write_config(config: Path, data: dict[str, Any]) -> None:
    """Walidacja (serializacja i ponowny odczyt) → kopia `.bak` raz na proces → atomowa podmiana."""
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    json.loads(text)
    key = str(config.resolve())
    if key not in _BACKED_UP:
        shutil.copy2(config, config.with_name(config.name + ".bak"))
        _BACKED_UP.add(key)
    tmp = config.with_name(config.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, config)


def _mutate(
    config: Path,
    change: Callable[[dict[str, Any]], bool],
    *,
    create_projects: bool = False,
) -> bool:
    """Wykonuje `change` na `projects` pod blokadą; zapis tylko, gdy `change` zgłosi zmianę."""
    with _locked(config):
        data = _read_config(config)
        if data is None:
            return False
        projects = data.get("projects")
        if projects is None and create_projects:
            projects = {}
            data["projects"] = projects
        if not isinstance(projects, dict) or not change(projects):
            return False
        try:
            _write_config(config, data)
        except (OSError, ValueError) as e:
            logger.warning("Nie udało się zapisać %s: %s", config, e)
            return False
        return True


def _is_trusted(projects: dict[str, Any], path: Path | str) -> bool:
    entry = projects.get(_norm(path))
    return isinstance(entry, dict) and entry.get(TRUST_KEY) is True


def task_worktree_refusal(worktree: Path | str, repo: Path | str, ticket: str) -> str | None:
    """Powód odmowy zaufania (None = to worktree zadania `ticket` repozytorium `repo` w `.worktrees/`).

    Wspólny warunek AGP-039 / AGP-071 dla `claude` i `agy`.
    """
    wt = Path(worktree).resolve()
    if not is_task_worktree_path(wt):
        return "ścieżka spoza katalogu .worktrees/."
    try:
        resolved = resolve_task_worktree(repo, ticket, repair=False)
    except RuntimeError as e:
        return f"worktree zadania {ticket} nierozpoznany ({e})."
    if resolved is None or _norm(resolved) != _norm(wt):
        return f"to nie jest worktree zadania {ticket} repozytorium {repo}."
    return None


def is_root_trusted(repo: Path | str, config: Path | None = None) -> bool:
    """True, gdy korzeń `repo` ma `hasTrustDialogAccepted` w konfiguracji `claude` (odczyt bez zmian)."""
    data = _read_config(config or claude_config_path())
    projects = data.get("projects") if data else None
    return isinstance(projects, dict) and _is_trusted(projects, Path(repo).resolve())


def trust_worktree(worktree: Path | str, repo: Path | str, ticket: str, config: Path | None = None) -> bool:
    """Dopisuje zaufanie dla worktree zadania; True tylko, gdy wpis został zapisany.

    Warunki (wszystkie): ścieżka leży w `.worktrees/`, jest katalogiem zwróconym przez
    `resolve_task_worktree(repo, ticket)` i korzeń `repo` jest już zaufany w tym samym pliku.
    """
    cfg = config or claude_config_path()
    wt = Path(worktree).resolve()
    refusal = task_worktree_refusal(wt, repo, ticket)
    if refusal:
        logger.warning("Odmowa zaufania dla %s: %s", wt, refusal)
        return False
    root = Path(repo).resolve()

    def change(projects: dict[str, Any]) -> bool:
        if not _is_trusted(projects, root):
            logger.warning("Korzeń %s nie jest zaufany w %s — worktree %s bez zaufania.", root, cfg, wt)
            return False
        if _is_trusted(projects, wt):
            return False
        entry = projects.get(_norm(wt))
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry[TRUST_KEY] = True
        projects[_norm(wt)] = entry
        return True

    written = _mutate(cfg, change)
    if written:
        logger.info("Zaufanie folderu claude dopisane dla worktree %s.", wt)
    return written


def trust_supervisor_dir(supervisor_dir: Path | str, config: Path | None = None) -> bool:
    """Zapewnia wpis zaufania dla katalogu Zarządcy `<ws>/.apcfg/supervisor` (AGP-123, D-26).

    Tworzy klucz `projects`, gdy go brak w pliku konfiguracyjnym. Zwraca True, gdy wpis został zapisany
    albo był już obecny; False przy błędzie odczytu/zapisu, braku pliku albo ścieżce spoza `.apcfg/supervisor`.
    """
    cfg = config or claude_config_path()
    sup = Path(supervisor_dir).resolve()
    if not is_supervisor_dir_path(sup):
        logger.warning("Odmowa zaufania katalogu Zarządcy %s: ścieżka nie kończy się na %s.", sup, SUPERVISOR_DIR_SUFFIX)
        return False
    key = _norm(sup)
    already_trusted = False

    def change(projects: dict[str, Any]) -> bool:
        nonlocal already_trusted
        if _is_trusted(projects, sup):
            already_trusted = True
            return False
        entry = projects.get(key)
        entry = dict(entry) if isinstance(entry, dict) else {}
        entry[TRUST_KEY] = True
        projects[key] = entry
        return True

    written = _mutate(cfg, change, create_projects=True)
    if written:
        logger.info("Zaufanie folderu claude dopisane dla katalogu Zarządcy %s.", sup)
        return True
    if already_trusted:
        return True
    if not cfg.is_file():
        logger.warning("Brak pliku konfiguracji claude %s — nie można zapisać zaufania dla %s.", cfg, sup)
    return False


def untrust_worktree(worktree: Path | str, config: Path | None = None) -> bool:
    """Usuwa cały wpis `projects["<worktree>"]`; True, gdy wpis istniał i został usunięty."""
    cfg = config or claude_config_path()
    key = _norm(Path(worktree).resolve())
    if not is_task_worktree_path(key):
        return False

    def change(projects: dict[str, Any]) -> bool:
        return projects.pop(key, None) is not None

    return _mutate(cfg, change)


def sweep_orphan_trust(config: Path | None = None) -> list[str]:
    """Usuwa wpisy `projects[...]` spod `.worktrees/`, których katalog nie istnieje; zwraca usunięte klucze."""
    cfg = config or claude_config_path()
    removed: list[str] = []

    def change(projects: dict[str, Any]) -> bool:
        for key in [k for k in projects if is_task_worktree_path(k) and not Path(k).is_dir()]:
            projects.pop(key)
            removed.append(key)
        return bool(removed)

    _mutate(cfg, change)
    return removed


def session_dir_slug(path: Path | str) -> str:
    """Nazwa katalogu sesji `claude` dla ścieżki (`/workspace/.worktrees/R-T` → `-workspace--worktrees-R-T`)."""
    return re.sub(r"[^A-Za-z0-9-]", "-", _norm(path))


def purge_agent_sessions(
    worktrees_root: Path | str,
    retention_days: int = DEFAULT_SESSIONS_RETENTION_DAYS,
    projects_dir: Path | None = None,
    now: float | None = None,
) -> list[str]:
    """Usuwa katalogi sesji `claude` worktree zadań, których worktree już nie istnieje.

    Katalog sesji przestaje się zmieniać, gdy agent zostaje zamknięty przy odbiorze, więc jego czas
    modyfikacji wyznacza początek okresu `retention_days` (`0` = od razu).
    """
    sessions = projects_dir or (Path.home() / ".claude" / "projects")
    root = Path(worktrees_root)
    if not sessions.is_dir():
        return []
    marker = session_dir_slug(f"{_norm(root)}/")
    alive = {session_dir_slug(d) for d in root.iterdir() if d.is_dir()} if root.is_dir() else set()
    cutoff = (now if now is not None else time.time()) - max(0, retention_days) * SECONDS_PER_DAY
    removed: list[str] = []
    for d in sessions.iterdir():
        if not d.is_dir() or not d.name.startswith(marker) or d.name in alive:
            continue
        if d.stat().st_mtime > cutoff:
            continue
        shutil.rmtree(d, ignore_errors=True)
        removed.append(d.name)
        logger.info("Usunięto katalog sesji agenta %s (worktree nie istnieje).", d.name)
    return removed
