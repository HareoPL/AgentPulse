"""Adapter pomiaru dysku (`/tmp`, `.apcfg`, DB), retencji logów narzędzi i rotacji `herdr-server.log` (AGP-134).

Warstwa `adapters`: importuje wyłącznie `src.ports` i bibliotekę standardową.
Przejścia używają `os.scandir` z `follow_symlinks=False`, a usuwanie ogranicza się do zamkniętych
białych list z obowiązkowym marginesem 24 h (nigdy `conversations/`, `brain/`, `conversation_summaries.db`,
`session.json` ani otwarty `herdr-server.log`).
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from src.ports.runtime_metrics import ApcfgBreakdown

logger = logging.getLogger("agentpulse.runtime_retention")

SECONDS_PER_DAY = 86400.0
DEFAULT_HERDR_LOG_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_HERDR_LOG_KEEP = 3

TMP_PLAYWRIGHT_RE = re.compile(r"^(playwright([-_].*)?|pw-.*|chromium[-_].*)$")
AGY_LOG_RE = re.compile(r"^cli-\d{8}_\d{6}\.log$")
HERDR_SNAPSHOT_RE = re.compile(r"^session-[A-Za-z0-9._-]+\.json$")


def _scandir_safe(path: Path) -> list[os.DirEntry[str]]:
    if path.is_symlink() or not path.is_dir():
        return []
    try:
        with os.scandir(path) as it:
            return list(it)
    except OSError:
        return []


def _entry_stat(entry: os.DirEntry[str]) -> os.stat_result | None:
    try:
        return entry.stat(follow_symlinks=False)
    except OSError:
        return None


def _dir_size_bytes(root: Path) -> int:
    try:
        return 0 if root.is_symlink() or not root.is_dir() else _subtree_mtime_and_size(root)[1]
    except OSError:
        return 0


def default_tmp_dir() -> Path:
    """Domyślny katalog tymczasowy Strażnika: `tempfile.gettempdir()` (w kontenerze bez `TMPDIR` to `/tmp`)."""
    return Path(tempfile.gettempdir())


def read_db_disk(db_path: Path) -> int:
    """Mierzy rozmiar bazy SQLite (`db`, `-wal`, `-shm`) z `follow_symlinks=False`."""
    db_bytes = 0
    base = str(db_path)
    for suffix in ("", "-wal", "-shm"):
        candidate = Path(f"{base}{suffix}")
        try:
            if not candidate.is_symlink() and candidate.is_file():
                db_bytes += candidate.stat(follow_symlinks=False).st_size
        except OSError:
            continue
    return db_bytes


def read_tmp_disk(tmp_dir: Path) -> int:
    """Mierzy rozmiar katalogu tymczasowego przez przejście całego drzewa (wolny rytm Strażnika)."""
    return _dir_size_bytes(Path(tmp_dir))


def _record_apcfg_file(
    entry: os.DirEntry[str],
    cur: Path,
    bucket: str | None,
    state: dict[str, Any],
) -> None:
    st = _entry_stat(entry) if entry.is_file(follow_symlinks=False) else None
    if st is None:
        return
    state["total"] += st.st_size
    if bucket is not None:
        state["totals"][bucket] += st.st_size
    if Path(entry.path) == state["herdr_log"]:
        state["herdr_log_bytes"] = st.st_size
    elif cur == state["snap_dir"] and HERDR_SNAPSHOT_RE.match(entry.name):
        state["snapshots_count"] += 1


def read_apcfg_disk(apcfg_dir: Path) -> tuple[int, ApcfgBreakdown]:
    """Jednoprzebiegowo mierzy rozmiar `.apcfg` i rozbicie na logi oraz katalogi narzędzi."""
    root = Path(apcfg_dir)
    if root.is_symlink() or not root.is_dir():
        return 0, ApcfgBreakdown()
    home = root / "home"
    gemini, herdr = home / ".gemini" / "antigravity-cli", home / ".config" / "herdr"
    buckets = {
        gemini / "conversations": "gemini_conversations_bytes", gemini / "brain": "gemini_brain_bytes",
        gemini / "log": "gemini_logs_bytes", home / ".claude" / "projects": "claude_projects_bytes", herdr: "herdr_bytes",
    }
    state: dict[str, Any] = {
        "total": 0, "herdr_log_bytes": 0, "snapshots_count": 0,
        "herdr_log": herdr / "herdr-server.log", "snap_dir": herdr / "session-snapshots",
        "totals": {name: 0 for name in buckets.values()},
    }
    stack: list[tuple[Path, str | None]] = [(root, None)]
    while stack:
        cur, bucket = stack.pop()
        for entry in _scandir_safe(cur):
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                path = Path(entry.path)
                stack.append((path, buckets.get(path, bucket)))
            else:
                _record_apcfg_file(entry, cur, bucket, state)
    return state["total"], ApcfgBreakdown(**state["totals"], herdr_server_log_bytes=state["herdr_log_bytes"], herdr_snapshots_count=state["snapshots_count"])


def _subtree_mtime_and_size(target: Path) -> tuple[float, int]:
    st = target.lstat()
    latest = st.st_mtime
    if target.is_symlink() or not target.is_dir():
        return latest, st.st_size
    total = 0
    stack: list[Path] = [target]
    while stack:
        for entry in _scandir_safe(stack.pop()):
            est = _entry_stat(entry)
            if est is None:
                continue
            latest = max(latest, est.st_mtime)
            if entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                stack.append(Path(entry.path))
            elif entry.is_file(follow_symlinks=False):
                total += est.st_size
    return latest, total


def _collect_tmp_candidates(tmp_dir: Path) -> list[Path]:
    found: list[Path] = []
    for entry in _scandir_safe(tmp_dir):
        if entry.is_symlink():
            continue
        path = Path(entry.path)
        if entry.name.startswith("pytest-of-") and entry.is_dir(follow_symlinks=False):
            found.extend(
                Path(c.path)
                for c in _scandir_safe(path)
                if not c.is_symlink() and c.name.startswith("pytest-") and c.is_dir(follow_symlinks=False)
            )
        elif TMP_PLAYWRIGHT_RE.match(entry.name):
            found.append(path)
    return found


def cleanup_tmp_artifacts(tmp_dir: Path, older_than_days: int, active_workers_count: int, now: float | None = None) -> tuple[int, int, bool]:
    """Sprząta stare katalogi `pytest-*` w `pytest-of-*` i artefakty Playwright/Chromium w `/tmp`."""
    if active_workers_count > 0:
        return 0, 0, True
    now_ts = time.time() if now is None else float(now)
    cutoff = now_ts - max(1, int(older_than_days)) * SECONDS_PER_DAY
    removed = freed = 0
    for target in _collect_tmp_candidates(Path(tmp_dir)):
        try:
            if target.is_symlink():
                continue
            latest, size = _subtree_mtime_and_size(target)
            if latest >= cutoff:
                continue
            shutil.rmtree(target) if target.is_dir() else target.unlink()
            removed += 1
            freed += size
        except OSError as exc:
            logger.debug("Pominięto usuwanie %s: %s", target, exc)
    return removed, freed, False


def _matching_regular_files(directory: Path, pattern: re.Pattern[str]) -> list[tuple[float, int, Path]]:
    found: list[tuple[float, int, Path]] = []
    for entry in _scandir_safe(directory):
        if entry.is_symlink() or not pattern.match(entry.name) or not entry.is_file(follow_symlinks=False):
            continue
        st = _entry_stat(entry)
        if st is not None:
            found.append((st.st_mtime, st.st_size, Path(entry.path)))
    return found


def _unlink_safe(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except OSError:
        return False


def cleanup_tool_logs(apcfg_dir: Path, retention_days: int, max_snapshots: int, now: float | None = None) -> tuple[int, int, int, int]:
    """Usuwa stare logi `agy` (`cli-*.log`) i migawki Herdr (`session-*.json`) z marginesem 24 h."""
    root = Path(apcfg_dir)
    now_ts = time.time() if now is None else float(now)
    safe_24h = now_ts - SECONDS_PER_DAY
    cutoff = now_ts - max(1, int(retention_days)) * SECONDS_PER_DAY
    agy_rem = agy_freed = snap_rem = snap_freed = 0
    agy_dir = root / "home" / ".gemini" / "antigravity-cli" / "log"
    for mtime, size, path in _matching_regular_files(agy_dir, AGY_LOG_RE):
        if mtime < cutoff and _unlink_safe(path):
            agy_rem += 1
            agy_freed += size
    snap_dir = root / "home" / ".config" / "herdr" / "session-snapshots"
    snaps = sorted(_matching_regular_files(snap_dir, HERDR_SNAPSHOT_RE), key=lambda x: (x[0], x[2].name), reverse=True)
    keep = max(1, int(max_snapshots))
    for idx, (mtime, size, path) in enumerate(snaps):
        if mtime < safe_24h and (mtime < cutoff or idx >= keep) and _unlink_safe(path):
            snap_rem += 1
            snap_freed += size
    return agy_rem, agy_freed, snap_rem, snap_freed


def rotate_herdr_server_log(
    herdr_dir: Path,
    max_bytes: int = DEFAULT_HERDR_LOG_MAX_BYTES,
    keep: int = DEFAULT_HERDR_LOG_KEEP,
) -> bool:
    """Rotuje `herdr-server.log` przez `os.replace` tuż przed startem `herdr server`, gdy rozmiar ≥ `max_bytes`."""
    base_dir = Path(herdr_dir)
    log_path = base_dir / "herdr-server.log"
    try:
        if log_path.is_symlink() or not log_path.is_file():
            return False
        if log_path.stat(follow_symlinks=False).st_size < max_bytes:
            return False
        for idx in range(max(1, int(keep)) - 1, 0, -1):
            src, dst = base_dir / f"herdr-server.log.{idx}", base_dir / f"herdr-server.log.{idx + 1}"
            if src.is_file() and not src.is_symlink():
                os.replace(src, dst)
        os.replace(log_path, base_dir / "herdr-server.log.1")
        return True
    except OSError as exc:
        logger.warning("Nie udało się zrotować %s: %s", log_path, exc)
        return False


class FilesystemDiskUsageReader:
    """Produkcyjna implementacja portu `DiskUsageReader`."""

    read_db = staticmethod(read_db_disk)
    read_tmp = staticmethod(read_tmp_disk)
    read_apcfg = staticmethod(read_apcfg_disk)


class FilesystemRetentionCleaner:
    """Produkcyjna implementacja portu `RetentionCleaner`."""

    cleanup_tmp = staticmethod(cleanup_tmp_artifacts)
    cleanup_tool_logs = staticmethod(cleanup_tool_logs)
