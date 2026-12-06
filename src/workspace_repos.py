"""Jedno źródło listy monitorowanych repozytoriów — płaskich `<ws>/<repo>` i zagnieżdżonych `<ws>/<produkt>/<repo>` (AGP-066).

Tożsamość repozytorium to nazwa katalogu (klucz `repositories.name`, etykieta przestrzeni Herdr, `work/<repo>/inbox`).
Moduł nie rozstrzyga konfliktów nazw — zgłasza je przez `workspace_warnings` (każde ostrzeżenie trafia do logu raz).

Listy są liczone od nowa po wygaśnięciu krótkiej pamięci (`DEFAULT_MAX_AGE_S`, ≤ interwał skanu), więc repozytorium
dodane w trakcie pracy jest widoczne w następnym cyklu bez restartu, a żądania HTTP nie chodzą po dysku za każdym razem.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from src.db import delete_repositories, list_repository_rows
from src.scanner import discover_repositories

logger = logging.getLogger(__name__)

DEFAULT_MAX_AGE_S = 5.0
"""Czas życia pamięci listy; krótszy niż domyślny interwał skanu (60 s), dłuższy niż seria żądań jednego widoku."""

PROFILE_RELATIVE_PATH = Path("docs") / "PROJECT_PROFILE.md"
_PROFILE_NAME_RE = re.compile(r"\|\s*⛔ Nazwa projektu.*?\|\s*([^|\s]+)\s*\|")
"""Ta sama reguła co w `scanner.scan_repository` — ostrzeżenie dotyczy dokładnie nazwy, którą skaner zapisze do bazy."""

_cache_lock = threading.Lock()
_cache: dict[tuple[Any, ...], tuple[float, list[Path]]] = {}
_logged_warnings: set[str] = set()
_clock: Callable[[], float] = time.monotonic


def clear_cache() -> None:
    """Czyści pamięć list (testy, jawne odświeżenie); zapamiętane ostrzeżenia zostają."""
    with _cache_lock:
        _cache.clear()


def _cached(key: tuple[Any, ...], max_age_s: float, compute: Callable[[], list[Path]]) -> list[Path]:
    now = _clock()
    with _cache_lock:
        hit = _cache.get(key)
        if hit is not None and now - hit[0] < max_age_s:
            return list(hit[1])
    value = compute()
    with _cache_lock:
        _cache[key] = (now, value)
    return list(value)


def _is_repo(path: Path) -> bool:
    try:
        return path.is_dir() and (path / ".git").exists()
    except OSError:
        return False


def _is_ignored_path(path: Path) -> bool:
    """True dla katalogów .archive, które nigdy nie są monitorowane (AGP-077)."""
    return any(part == ".archive" for part in path.parts)


def _resolve_entry(entry: str, source: str) -> Path | None:
    """`Path(entry).resolve()` albo None z jednym ostrzeżeniem na proces, gdy wpis jest wadliwy (pętla symlinków, brak dostępu)."""
    try:
        return Path(entry).resolve()
    except (OSError, RuntimeError) as e:
        _warn_once(f"Pominięto wpis {source} '{entry}': nie da się rozwiązać ścieżki ({e}).")
        return None


def _is_dir_or_false(path: Path) -> bool:
    try:
        return path.is_dir()
    except OSError:
        return False


def _from_repos_option(repos: Iterable[str] | None) -> set[Path]:
    found: set[Path] = set()
    for r in repos or []:
        p = _resolve_entry(r, "--repos")
        if p is not None and _is_dir_or_false(p) and not _is_ignored_path(p):
            found.add(p)
    return found


def _from_config_repositories(config: dict[str, Any]) -> set[Path]:
    found: set[Path] = set()
    for r in config.get("repositories", []):
        p = _resolve_entry(r, "repositories")
        if p is None:
            continue
        if _is_repo(p) and not _is_ignored_path(p):
            found.add(p)
        elif _is_dir_or_false(p):
            _warn_once(f"Pominięto wpis repositories '{r}' ({p}): katalog nie jest repozytorium Git (brak .git).")
    return found


def _from_discovery(discover: Iterable[str] | None, config: dict[str, Any]) -> set[Path]:
    found: set[Path] = set()
    for d in list(discover or []) + list(config.get("discover_directories", [])):
        p = _resolve_entry(d, "discover_directories")
        if p is None:
            continue
        if p == p.parent:
            _warn_once(f"Pominięto wpis discover_directories '{d}': skanowanie w katalogu głównym systemu plików ({p}) jest pomijane.")
            continue
        found.update(discover_repositories(p))
    return found


def _fallback_repo(default_root: Path | None) -> set[Path]:
    fallback = (default_root or Path.cwd()).resolve()
    if _is_repo(fallback) and not _is_ignored_path(fallback):
        return {fallback}
    logger.warning("Brak repozytoriów do monitorowania: katalog bieżący %s nie jest repozytorium Git.", fallback)
    return set()


def _resolve_sources(
    repos: Iterable[str] | None,
    discover: Iterable[str] | None,
    config: dict[str, Any],
    default_root: Path | None,
) -> list[Path]:
    """Reguły AGP-036 w kolejności: `--repos`, `repositories` (tylko z `.git`), `--discover`, `discover_directories`, fallback.

    Wadliwy wpis jest pomijany z jednym ostrzeżeniem na proces (AGP-192) i nie przerywa listy.
    """
    resolved = _from_repos_option(repos) | _from_config_repositories(config) | _from_discovery(discover, config)
    if not resolved:
        resolved = _fallback_repo(default_root)
    result = sorted(p for p in resolved if not _is_ignored_path(p))
    log_workspace_warnings(result)
    return result


def monitored_repos(
    repos: Iterable[str] | None = None,
    discover: Iterable[str] | None = None,
    config: dict[str, Any] | None = None,
    default_root: Path | None = None,
    max_age_s: float = DEFAULT_MAX_AGE_S,
) -> list[Path]:
    """Monitorowane repozytoria wg źródeł serwera (AGP-036), posortowane, bez katalogów `.worktrees`."""
    cfg = config or {}
    key = (
        "sources",
        tuple(repos or ()),
        tuple(discover or ()),
        tuple(cfg.get("repositories", [])),
        tuple(cfg.get("discover_directories", [])),
        str(default_root or Path.cwd()),
    )
    return _cached(key, max_age_s, lambda: _resolve_sources(repos, discover, cfg, default_root))


def _scan_workspace(root: Path) -> list[Path]:
    """Repozytoria `<root>/<repo>` i `<root>/<produkt>/<repo>`; sam `root` i katalogi z kropką są pomijane."""
    found: set[Path] = set()
    if root == root.parent:
        logger.warning("Pominięto skanowanie katalogu głównego systemu plików: %s", root)
        return []
    try:
        children = sorted(root.iterdir())
    except OSError as e:
        logger.warning("Nie odczytano katalogu przestrzeni roboczej %s: %s", root, e)
        return []
    for child in children:
        try:
            if not child.is_dir() or child.name.startswith("."):
                continue
            if (child / ".git").exists():
                found.add(child.resolve())
            else:
                found.update(discover_repositories(child, max_depth=1))
        except OSError as e:
            logger.warning("Pominięto niedostępny podkatalog przestrzeni roboczej %s: %s", child, e)
            continue
    result = sorted(found)
    log_workspace_warnings(result)
    return result


def workspace_monitored_repos(workspace: Path | str, max_age_s: float = DEFAULT_MAX_AGE_S) -> list[Path]:
    """Monitorowane repozytoria przestrzeni roboczej `workspace` (głębokość 1 i 2) — dla Herdr i limitów agentów."""
    root = Path(workspace).resolve()
    if not root.is_dir() or root == root.parent:
        return []
    return _cached(("workspace", str(root)), max_age_s, lambda: _scan_workspace(root))


def find_repo(name: str, workspace: Path | str, max_age_s: float = DEFAULT_MAX_AGE_S) -> Path | None:
    """Repozytorium monitorowane o nazwie katalogu `name`, niezależnie od głębokości; zdublowana nazwa ⇒ pierwsze wg ścieżki.

    Zdublowanie zgłasza `workspace_warnings`; wybór „właściwego” repozytorium nie jest automatyczny (D-11).
    """
    if not name:
        return None
    return next((r for r in workspace_monitored_repos(workspace, max_age_s) if r.name == name), None)


def profile_project_name(repo: Path) -> str | None:
    """Wartość „⛔ Nazwa projektu” z `docs/PROJECT_PROFILE.md` albo None (brak pliku/pola/błąd odczytu)."""
    profile = repo / PROFILE_RELATIVE_PATH
    try:
        if not profile.is_file():
            return None
        match = _PROFILE_NAME_RE.search(profile.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as e:
        logger.warning("Nie odczytano profilu projektu %s: %s", profile, e)
        return None
    return match.group(1) if match else None


def workspace_warnings(repos: Iterable[Path]) -> list[str]:
    """Ostrzeżenia o tożsamości: dwa repozytoria o tej samej nazwie katalogu, „⛔ Nazwa projektu” różna od katalogu."""
    by_name: dict[str, list[Path]] = {}
    for repo in repos:
        by_name.setdefault(repo.name, []).append(repo)
    warnings: list[str] = []
    for name, paths in sorted(by_name.items()):
        if len(paths) > 1:
            listed = ", ".join(p.as_posix() for p in sorted(paths))
            warnings.append(f"Zdublowana nazwa repozytorium '{name}': {listed} — dane w bazie i karty Herdr mogą się mieszać.")
    for repo in sorted(r for paths in by_name.values() for r in paths):
        profile_name = profile_project_name(repo)
        if profile_name and profile_name != repo.name:
            warnings.append(
                f"Repozytorium {repo.as_posix()}: „⛔ Nazwa projektu” '{profile_name}' różna od nazwy katalogu '{repo.name}'."
            )
    return warnings


def log_workspace_warnings(repos: Iterable[Path]) -> list[str]:
    """Liczy `workspace_warnings` i loguje (`WARNING`) tylko te, których jeszcze nie zalogowano w tym procesie."""
    warnings = workspace_warnings(repos)
    with _cache_lock:
        fresh = [w for w in warnings if w not in _logged_warnings]
        _logged_warnings.update(fresh)
    for warning in fresh:
        logger.warning("%s", warning)
    return warnings


EMPTY_LIST_WARNING = "Pusta lista repozytoriów — pomijam czyszczenie bazy."


def is_git_repository(path: Path | str) -> bool | None:
    """True: katalog z `.git`; False: brak katalogu albo brak `.git`; None: stanu nie da się ustalić (błąd dostępu, pusta ścieżka)."""
    if not str(path):
        return None
    p = Path(path)
    try:
        return p.is_dir() and (p / ".git").exists()
    except OSError as e:
        logger.warning("Nie ustalono, czy %s jest repozytorium Git: %s", p, e)
        return None


def _warn_once(message: str) -> None:
    with _cache_lock:
        if message in _logged_warnings:
            return
        _logged_warnings.add(message)
    logger.warning("%s", message)


def _monitored_identity(monitored: list[Path]) -> tuple[set[str], set[str]]:
    """Nazwy (katalog i „⛔ Nazwa projektu”, pod którą skaner zapisuje wiersz) oraz ścieżki POSIX monitorowanych repozytoriów."""
    names = {p.name for p in monitored}
    names.update(n for n in (profile_project_name(p) for p in monitored) if n)
    return names, {p.resolve().as_posix() for p in monitored}


def prune_unmonitored_repositories(conn: sqlite3.Connection, monitored: Iterable[Path]) -> list[str]:
    """Usuwa wiersze repozytoriów niemonitorowanych, których ścieżka nie jest już repozytorium Git (AGP-076, D-14).

    Oba warunki naraz; przy wątpliwości wiersz zostaje: pusta lista ⇒ nic nie usuwamy (`WARNING` w każdym cyklu), wiersz spoza listy ze ścieżką
    nadal będącą repozytorium Git ⇒ zostaje (`WARNING` raz na proces), nieustalony stan ścieżki ⇒ zostaje. Zwraca usunięte nazwy.
    """
    repos = list(monitored)
    if not repos:
        logger.warning("%s", EMPTY_LIST_WARNING)
        return []
    names, paths = _monitored_identity(repos)
    doomed: list[dict[str, str]] = []
    for row in list_repository_rows(conn):
        if row["name"] in names or row["path"] in paths:
            continue
        state = is_git_repository(row["path"])
        if state is False:
            doomed.append(row)
        elif state:
            _warn_once(
                f"Repozytorium '{row['name']}' ({row['path']}) nie jest monitorowane, ale ścieżka nadal jest repozytorium Git — "
                "wiersz w bazie zostaje (niepełne wykrywanie albo zmiana konfiguracji?)."
            )
    deleted = set(delete_repositories(conn, [r["name"] for r in doomed]))
    for row in doomed:
        if row["name"] in deleted:
            logger.info(
                "Usunięto z bazy repozytorium niemonitorowane '%s' (%s, last_sync %s): ścieżka nie jest repozytorium Git.",
                row["name"], row["path"], row["last_sync"],
            )
    return [r["name"] for r in doomed if r["name"] in deleted]
