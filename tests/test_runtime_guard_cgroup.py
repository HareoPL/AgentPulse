"""Czytniki cgroup i tablicy procesów strażnika zasobów (AGP-098: podział `tests/test_runtime_guard.py`).

Atrapy i pomocniki zostają w `tests/test_runtime_guard.py`.
"""
from __future__ import annotations

import os
from pathlib import Path

from src.adapters.cgroup_reader import CgroupReader
from src.adapters.proc_table import ProcTable
from src.domain.runtime_guard import GIB, MIB


def test_b_cgroup_v1_uses_total_rss_excluding_page_cache(tmp_path: Path) -> None:
    """Wyrocznia (b): cgroup v1 liczy pamięć roboczą z `total_rss` (350 MiB), nie z `usage` (1050 MiB z cache)."""
    mem = tmp_path / "memory"
    pids = tmp_path / "pids"
    mem.mkdir()
    pids.mkdir()
    (mem / "memory.usage_in_bytes").write_text(str(1050 * MIB), encoding="utf-8")
    (mem / "memory.limit_in_bytes").write_text(str(12 * GIB), encoding="utf-8")
    (mem / "memory.stat").write_text(f"total_rss {350 * MIB}\ntotal_cache {700 * MIB}\n", encoding="utf-8")
    (pids / "pids.current").write_text("125\n", encoding="utf-8")
    (pids / "pids.max").write_text("4096\n", encoding="utf-8")

    snap = CgroupReader(tmp_path).read()
    assert snap.available is True and snap.version == 1
    assert snap.memory_working_bytes == 350 * MIB
    assert snap.memory_cache_bytes == 700 * MIB
    assert snap.memory_limit_bytes == 12 * GIB
    assert snap.pids_current == 125 and snap.pids_limit == 4096


def test_b_cgroup_v1_fallback_and_unlimited_limit(tmp_path: Path) -> None:
    """Brak `total_rss` ⇒ `usage - total_cache`; limit >= 1 << 60 ⇒ `None`."""
    mem = tmp_path / "memory"
    mem.mkdir()
    (mem / "memory.usage_in_bytes").write_text(str(1050 * MIB), encoding="utf-8")
    (mem / "memory.limit_in_bytes").write_text(str(1 << 62), encoding="utf-8")
    (mem / "memory.stat").write_text(f"total_cache {700 * MIB}\n", encoding="utf-8")

    snap = CgroupReader(tmp_path).read()
    assert snap.available is True and snap.version == 1
    assert snap.memory_working_bytes == 350 * MIB
    assert snap.memory_limit_bytes is None and snap.pids_limit is None


def test_b_cgroup_v2_subtracts_file_cache_and_handles_max(tmp_path: Path) -> None:
    """Wyrocznia (b): cgroup v2 liczy `current - file` (350 MiB), `memory.max` i `pids.max=max` ⇒ `None`."""
    (tmp_path / "memory.current").write_text(str(1050 * MIB), encoding="utf-8")
    (tmp_path / "memory.max").write_text(str(12 * GIB), encoding="utf-8")
    (tmp_path / "memory.stat").write_text(f"anon {340 * MIB}\nfile {700 * MIB}\n", encoding="utf-8")
    (tmp_path / "pids.current").write_text("64\n", encoding="utf-8")
    (tmp_path / "pids.max").write_text("max\n", encoding="utf-8")

    snap = CgroupReader(tmp_path).read()
    assert snap.available is True and snap.version == 2
    assert snap.memory_working_bytes == 350 * MIB
    assert snap.memory_cache_bytes == 700 * MIB
    assert snap.memory_limit_bytes == 12 * GIB
    assert snap.pids_current == 64 and snap.pids_limit is None


def test_b_cgroup_missing_returns_unavailable_without_exception(tmp_path: Path) -> None:
    snap = CgroupReader(tmp_path / "missing").read()
    assert snap.available is False and snap.version is None
    assert snap.memory_working_bytes == 0 and snap.memory_limit_bytes is None


def test_b_proc_table_parses_rss_from_stat_field_24(tmp_path: Path) -> None:
    """Wyrocznia (b): `ProcTable` mnoży `fields[21]` (pole 24 `/proc/<pid>/stat`) przez `SC_PAGE_SIZE`."""
    pdir = tmp_path / "501"
    pdir.mkdir()
    tail = ["S", "1"] + ["0"] * 17 + ["12345", "999999", "2560"]
    (pdir / "stat").write_text(f"501 (my proc) {' '.join(tail)}\n", encoding="utf-8")
    (pdir / "comm").write_text("my proc\n", encoding="utf-8")
    (pdir / "cmdline").write_bytes(b"/usr/bin/python3\x00app.py\x00")

    short_dir = tmp_path / "502"
    short_dir.mkdir()
    short_tail = ["S", "1"] + ["0"] * 17 + ["12345"]
    (short_dir / "stat").write_text(f"502 (short) {' '.join(short_tail)}\n", encoding="utf-8")

    uid = pdir.stat().st_uid
    records = {r.pid: r for r in ProcTable(root=tmp_path, uid=uid).list_processes()}
    page_size = os.sysconf("SC_PAGE_SIZE")
    assert records[501].rss_bytes == 2560 * page_size > 0
    assert records[502].rss_bytes == 0
