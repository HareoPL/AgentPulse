"""Wątkowo-bezpieczna pamięć wyników skanu zadań repozytoriów Git (AGP-057).

Kluczuje wynik `scan_tasks` lekkim odciskiem stanu repozytorium:
- `git for-each-ref` (obiekty i nazwy wszystkich refów, w tym gałęzi zadań),
- `HEAD` (bezpośredni odczyt z katalogu Git z fallbackiem do `git rev-parse HEAD`),
- `git worktree list --porcelain` (ścieżki, gałęzie i HEAD wszystkich drzew roboczych),
- nazwa, `mtime_ns` i rozmiar każdego pliku `docs/tasks/*.md` oraz `docs/plans/backlog.md`.

Zgodny ze Standardem Architektury Python:
- Odwrócenie zależności (DIP) przez `typing.Protocol` (brak cyklicznych importów ze skanerem),
- Niemutowalne struktury odcisku (`@dataclass(frozen=True)`),
- Blokada per repozytorium: równoczesne żądania przy zimnej pamięci wykonują jeden skan,
- Logowanie wyłącznie przez moduł `logging`.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from src.git_runner import run_git_read

logger = logging.getLogger("agentpulse.scan_cache")


class TaskScannerPort(Protocol):
    """Port funkcji skanującej zadania pojedynczego repozytorium."""

    def __call__(self, repo_path: Path) -> list[dict[str, Any]]: ...


class FingerprintBuilderPort(Protocol):
    """Port funkcji wyliczającej lekki odcisk stanu repozytorium."""

    def __call__(self, repo_path: Path) -> RepoFingerprint: ...


@dataclass(frozen=True)
class FileStamp:
    """Niemutowalny odcisk metadanych pojedynczego pliku na dysku."""

    name: str
    mtime_ns: int
    size: int


@dataclass(frozen=True)
class RepoFingerprint:
    """Niemutowalny odcisk stanu repozytorium Git oraz plików płotów i backlogu."""

    refs: str
    head: str
    worktrees: str
    task_files: tuple[FileStamp, ...]
    backlog: FileStamp | None
    agents: tuple[FileStamp, ...] = ()


@dataclass(frozen=True)
class _CacheEntry:
    """Pojedynczy wpis w pamięci wyników skanu."""

    fingerprint: RepoFingerprint
    tasks: list[dict[str, Any]]
    generation: int


def _run_git_stdout(repo_path: Path, args: list[str]) -> str:
    """Uruchamia lekką komendę Git wyłącznie do odczytu (`run_git_read`, bez blokady indeksu — AGP-056)."""
    try:
        res = run_git_read(repo_path, args)
        if res.returncode == 0 and res.stdout:
            return res.stdout.strip()
    except OSError as exc:
        logger.debug("Błąd wywołania git %s w %s: %s", args, repo_path, exc)
    return ""


def _read_git_head(repo_path: Path) -> str:
    """Odczytuje stan HEAD bezpośrednio z metadanych .git z fallbackiem do git rev-parse."""
    dot_git = repo_path / ".git"
    try:
        if dot_git.is_dir():
            head_file = dot_git / "HEAD"
            if head_file.is_file():
                return head_file.read_text(encoding="utf-8", errors="replace").strip()
        elif dot_git.is_file():
            raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
            if raw.startswith("gitdir:"):
                gitdir_raw = raw[len("gitdir:"):].strip()
                gitdir = Path(gitdir_raw)
                if not gitdir.is_absolute():
                    gitdir = (repo_path / gitdir).resolve()
                head_file = gitdir / "HEAD"
                if head_file.is_file():
                    return head_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError as exc:
        logger.debug("Nie udało się odczytać pliku HEAD dla %s: %s", repo_path, exc)

    return _run_git_stdout(repo_path, ["rev-parse", "HEAD"])


def _scan_task_file_stamps(tasks_dir: Path) -> tuple[FileStamp, ...]:
    """Zbiera posortowane odciski (nazwa, mtime_ns, rozmiar) plików docs/tasks/*.md."""
    if not tasks_dir.is_dir():
        return ()
    stamps: list[FileStamp] = []
    try:
        with os.scandir(tasks_dir) as it:
            for entry in it:
                if entry.name.endswith(".md") and entry.is_file():
                    st = entry.stat()
                    stamps.append(FileStamp(name=entry.name, mtime_ns=st.st_mtime_ns, size=st.st_size))
    except OSError as exc:
        logger.debug("Błąd odczytu metadanych płotów w %s: %s", tasks_dir, exc)
        return ()
    stamps.sort(key=lambda s: s.name)
    return tuple(stamps)


def _stat_file_stamp(file_path: Path) -> FileStamp | None:
    """Zwraca odcisk pojedynczego pliku lub None, jeśli plik nie istnieje."""
    try:
        st = file_path.stat()
    except OSError:
        return None
    return FileStamp(name=file_path.name, mtime_ns=st.st_mtime_ns, size=st.st_size)


def _scan_agent_file_stamps(agents_dir: Path) -> tuple[FileStamp, ...]:
    """Zbiera posortowane odciski (nazwa, mtime_ns, rozmiar) plików .claude/agents/*.md (AGP-051)."""
    if not agents_dir.is_dir():
        return ()
    stamps: list[FileStamp] = []
    try:
        with os.scandir(agents_dir) as it:
            for entry in it:
                if entry.name.endswith(".md") and entry.is_file():
                    st = entry.stat()
                    stamps.append(FileStamp(name=entry.name, mtime_ns=st.st_mtime_ns, size=st.st_size))
    except OSError as exc:
        logger.debug("Błąd odczytu metadanych agentów w %s: %s", agents_dir, exc)
        return ()
    stamps.sort(key=lambda s: s.name)
    return tuple(stamps)


def compute_repo_fingerprint(repo_path: Path) -> RepoFingerprint:
    """Wylicza odcisk stanu repozytorium na podstawie refów, HEAD, worktree i mtime_ns płotów."""
    resolved = Path(repo_path).resolve()
    has_git = (resolved / ".git").exists()
    refs = _run_git_stdout(resolved, ["for-each-ref", "--format=%(objectname) %(refname)"]) if has_git else ""
    head = _read_git_head(resolved) if has_git else ""
    worktrees = _run_git_stdout(resolved, ["worktree", "list", "--porcelain"]) if has_git else ""
    task_files = _scan_task_file_stamps(resolved / "docs" / "tasks")
    backlog = _stat_file_stamp(resolved / "docs" / "plans" / "backlog.md")
    agents = _scan_agent_file_stamps(resolved / ".claude" / "agents")
    return RepoFingerprint(
        refs=refs,
        head=head,
        worktrees=worktrees,
        task_files=task_files,
        backlog=backlog,
        agents=agents,
    )


def _clone_tasks(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Tworzy bezpieczną kopię listy słowników zadań wraz z wewnętrznymi listami."""
    cloned: list[dict[str, Any]] = []
    for item in tasks:
        copy_item = dict(item)
        for list_key in ("allowed_paths", "depends_on", "blocked_by", "path_conflicts_with"):
            if list_key in copy_item and isinstance(copy_item[list_key], list):
                copy_item[list_key] = list(copy_item[list_key])
        cloned.append(copy_item)
    return cloned


class ScanCache:
    """Wątkowo-bezpieczna pamięć wyników `scan_tasks` z blokadą per repozytorium."""

    def __init__(self, fingerprint_builder: FingerprintBuilderPort | None = None) -> None:
        self._fingerprint_builder: FingerprintBuilderPort = fingerprint_builder or compute_repo_fingerprint
        self._meta_lock = threading.Lock()
        self._repo_locks: dict[str, threading.Lock] = {}
        self._entries: dict[str, _CacheEntry] = {}
        self._generations: dict[str, int] = {}

    @staticmethod
    def _repo_key(repo_path: Path | str) -> str:
        return Path(repo_path).resolve().as_posix()

    def _get_repo_lock(self, key: str) -> threading.Lock:
        with self._meta_lock:
            lock = self._repo_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._repo_locks[key] = lock
            return lock

    def get_or_scan(self, repo_path: Path | str, scanner: TaskScannerPort) -> list[dict[str, Any]]:
        """Zwraca wynik skanu z pamięci dla niezmienionego odcisku lub wykonuje jeden skan pod blokadą."""
        resolved = Path(repo_path).resolve()
        key = resolved.as_posix()
        repo_lock = self._get_repo_lock(key)

        with repo_lock:
            t_fp = time.perf_counter()
            fp = self._fingerprint_builder(resolved)
            fp_ms = (time.perf_counter() - t_fp) * 1000.0

            with self._meta_lock:
                gen = self._generations.get(key, 0)
                entry = self._entries.get(key)

            if entry is not None and entry.generation == gen and entry.fingerprint == fp:
                logger.debug(
                    "Skan krok [odcisk] %s: %.1f ms — trafienie w pamięci (zadań=%d)",
                    resolved.name,
                    fp_ms,
                    len(entry.tasks),
                )
                return _clone_tasks(entry.tasks)

            logger.debug("Skan krok [odcisk] %s: %.1f ms — pamięć zimna lub zmiana stanu", resolved.name, fp_ms)
            tasks = scanner(resolved)
            stored = _clone_tasks(tasks)

            with self._meta_lock:
                if self._generations.get(key, 0) == gen:
                    self._entries[key] = _CacheEntry(fingerprint=fp, tasks=stored, generation=gen)

            return _clone_tasks(stored)

    def peek(self, repo_path: Path | str) -> list[dict[str, Any]] | None:
        """Nieblokująco zwraca ostatni wynik skanu z pamięci (lub None, gdy pamięć jest zimna)."""
        key = self._repo_key(repo_path)
        with self._meta_lock:
            gen = self._generations.get(key, 0)
            entry = self._entries.get(key)
            if entry is not None and entry.generation == gen:
                return _clone_tasks(entry.tasks)
        return None

    def invalidate(self, repo_path: Path | str | None = None) -> None:
        """Jawnie unieważnia pamięć skanu dla wskazanego repozytorium (lub wszystkich, gdy None)."""
        with self._meta_lock:
            if repo_path is None:
                for key in set(self._generations) | set(self._entries) | set(self._repo_locks):
                    self._generations[key] = self._generations.get(key, 0) + 1
                self._entries.clear()
                logger.debug("Pamięć skanu: unieważniono wszystkie wpisy")
                return

            key = self._repo_key(repo_path)
            self._generations[key] = self._generations.get(key, 0) + 1
            self._entries.pop(key, None)
            logger.debug("Pamięć skanu [%s]: unieważniono wpis", Path(repo_path).name)


DEFAULT_SCAN_CACHE = ScanCache()


def get_cached_tasks(repo_path: Path | str, scanner: TaskScannerPort) -> list[dict[str, Any]]:
    """Pobiera listę zadań repozytorium z domyślnej pamięci `DEFAULT_SCAN_CACHE`."""
    return DEFAULT_SCAN_CACHE.get_or_scan(repo_path, scanner)


def peek_cached_tasks(repo_path: Path | str) -> list[dict[str, Any]] | None:
    """Nieblokująco odczytuje ostatnio zapamiętane zadania repozytorium (bez subprocessów)."""
    return DEFAULT_SCAN_CACHE.peek(repo_path)


def invalidate(repo_path: Path | str | None = None) -> None:
    """Jawnie unieważnia wpis repozytorium w `DEFAULT_SCAN_CACHE`."""
    DEFAULT_SCAN_CACHE.invalidate(repo_path)
