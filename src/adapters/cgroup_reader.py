"""Adapter odczytu metryk pamięci i PID-ów z `/sys/fs/cgroup` (v1 i v2, AGP-134).

Warstwa `adapters`: importuje wyłącznie `src.ports` i bibliotekę standardową.
Pamięć robocza nie obejmuje odzyskiwalnego page cache (`total_rss` / `usage - total_cache`
w v1 oraz `current - file` / `anon` w v2), zgodnie z pomiarem `DZ-12`.
"""
from __future__ import annotations

from pathlib import Path

from src.ports.runtime_metrics import CgroupSnapshot

UNLIMITED_V1_THRESHOLD = 1 << 60


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None


def _read_int(path: Path) -> int | None:
    raw = _read_text(path)
    if raw is None or not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _read_limit(path: Path, *, check_v1_threshold: bool = False) -> int | None:
    raw = _read_text(path)
    if raw is None or not raw or raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    if value <= 0 or (check_v1_threshold and value >= UNLIMITED_V1_THRESHOLD):
        return None
    return value


def _read_kv_stat(path: Path) -> dict[str, int]:
    raw = _read_text(path)
    if not raw:
        return {}
    result: dict[str, int] = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        try:
            result[parts[0]] = int(parts[1])
        except ValueError:
            continue
    return result


def _unavailable_snapshot() -> CgroupSnapshot:
    return CgroupSnapshot(
        available=False,
        version=None,
        memory_working_bytes=0,
        memory_cache_bytes=0,
        memory_limit_bytes=None,
        pids_current=0,
        pids_limit=None,
    )


def _read_v2(root: Path) -> CgroupSnapshot | None:
    current = _read_int(root / "memory.current")
    if current is None:
        return None
    stat = _read_kv_stat(root / "memory.stat")
    if "file" in stat:
        cache = max(0, stat["file"])
        working = max(0, current - cache)
    else:
        cache = 0
        working = max(0, stat["anon"]) if "anon" in stat else max(0, current)
    limit = _read_limit(root / "memory.max")
    pids_cur = max(0, _read_int(root / "pids.current") or 0)
    pids_lim = _read_limit(root / "pids.max")
    return CgroupSnapshot(
        available=True,
        version=2,
        memory_working_bytes=working,
        memory_cache_bytes=cache,
        memory_limit_bytes=limit,
        pids_current=pids_cur,
        pids_limit=pids_lim,
    )


def _read_v1(root: Path) -> CgroupSnapshot | None:
    mem_dir = root / "memory"
    usage = _read_int(mem_dir / "memory.usage_in_bytes")
    if usage is None:
        return None
    stat = _read_kv_stat(mem_dir / "memory.stat")
    total_cache = max(0, stat.get("total_cache", 0))
    if "total_rss" in stat:
        working = max(0, stat["total_rss"])
    else:
        working = max(0, usage - total_cache)
    limit = _read_limit(mem_dir / "memory.limit_in_bytes", check_v1_threshold=True)
    pids_dir = root / "pids"
    pids_cur = max(0, _read_int(pids_dir / "pids.current") or 0)
    pids_lim = _read_limit(pids_dir / "pids.max", check_v1_threshold=True)
    return CgroupSnapshot(
        available=True,
        version=1,
        memory_working_bytes=working,
        memory_cache_bytes=total_cache,
        memory_limit_bytes=limit,
        pids_current=pids_cur,
        pids_limit=pids_lim,
    )


class CgroupReader:
    """Implementacja portu `CgroupReader` obsługująca cgroup v2 i cgroup v1."""

    def __init__(self, root: Path = Path("/sys/fs/cgroup")) -> None:
        self._root = Path(root)

    def read(self) -> CgroupSnapshot:
        """Odczytuje metryki cgroup v2 (priorytet) albo v1; brak plików ⇒ `available=False`."""
        if (self._root / "memory.current").is_file():
            snap = _read_v2(self._root)
            if snap is not None:
                return snap
        if (self._root / "memory" / "memory.usage_in_bytes").is_file():
            snap = _read_v1(self._root)
            if snap is not None:
                return snap
        return _unavailable_snapshot()
