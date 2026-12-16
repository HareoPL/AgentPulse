"""Adapter odczytu tabeli procesów z `/proc` (AGP-131).

Warstwa `adapters`: importuje wyłącznie `src.ports` i bibliotekę standardową.
Z `environ` odczytywana jest wyłącznie wartość `HERDR_PANE_ID`, a z `cmdline` tylko
nazwa programu i znacznik `herdr server` — reszta danych nie jest przechowywana ani logowana (R15).
"""
from __future__ import annotations

import math
import os
from pathlib import Path

from src.ports.processes import ProcessRecord

_PANE_ENV_PREFIX = b"HERDR_PANE_ID="
_STAT_STARTTIME_INDEX = 19  # pole 22 w /proc/<pid>/stat (0-based po ostatnim ')')
_STAT_RSS_INDEX = 21  # pole 24 w /proc/<pid>/stat: RSS w stronach pamięci (AGP-134)


def _page_size() -> int:
    try:
        size = int(os.sysconf("SC_PAGE_SIZE"))
        return size if size > 0 else 0
    except (OSError, ValueError, AttributeError):
        return 0


def _parse_rss_bytes(fields: list[str]) -> int:
    if len(fields) <= _STAT_RSS_INDEX:
        return 0
    try:
        pages = int(fields[_STAT_RSS_INDEX])
    except ValueError:
        return 0
    return max(0, pages) * _page_size()


def _parse_stat(raw: str) -> tuple[str, str, int, int, int] | None:
    """Parsuje `/proc/<pid>/stat` po ostatnim `)` ⇒ `(comm, state, ppid, start_time, rss_bytes)` albo `None`."""
    lparen = raw.find("(")
    rparen = raw.rfind(")")
    if lparen < 0 or rparen <= lparen:
        return None
    comm = raw[lparen + 1 : rparen]
    fields = raw[rparen + 2 :].split()
    if len(fields) <= _STAT_STARTTIME_INDEX:
        return None
    try:
        state = fields[0]
        ppid = int(fields[1])
        start_time = int(fields[_STAT_STARTTIME_INDEX])
    except ValueError:
        return None
    return comm, state, ppid, start_time, _parse_rss_bytes(fields)


def _read_program_and_herdr(entry: Path, comm: str) -> tuple[str, bool]:
    """Odczytuje z `cmdline` wyłącznie nazwę pliku pierwszego argumentu i znacznik `herdr server`."""
    try:
        raw = (entry / "cmdline").read_bytes()
    except OSError:
        return comm, False
    if not raw:
        return comm, False
    parts = raw.split(b"\x00")
    first = parts[0].decode("utf-8", errors="replace") if parts[0] else ""
    program = os.path.basename(first) if first else comm
    second = parts[1].decode("utf-8", errors="replace") if len(parts) > 1 else ""
    herdr_server = comm == "herdr" and second == "server"
    return program, herdr_server


def _read_herdr_pane_id(entry: Path) -> str | None:
    """Odczytuje z `environ` wyłącznie wartość `HERDR_PANE_ID` (bez przechowywania innych zmiennych)."""
    try:
        raw = (entry / "environ").read_bytes()
    except OSError:
        return None
    for item in raw.split(b"\x00"):
        if item.startswith(_PANE_ENV_PREFIX):
            val = item[len(_PANE_ENV_PREFIX) :].decode("utf-8", errors="replace").strip()
            return val or None
    return None


def _read_cwd(entry: Path) -> str:
    try:
        return os.readlink(entry / "cwd")
    except OSError:
        return ""


def _read_comm(entry: Path, fallback: str) -> str:
    try:
        text = (entry / "comm").read_text(encoding="utf-8", errors="replace").strip()
        return text or fallback
    except OSError:
        return fallback


class ProcTable:
    """Implementacja `ProcessTable` czytająca katalogi liczbowe `/proc` należące do jednego `uid`."""

    def __init__(self, root: Path = Path("/proc"), uid: int | None = None) -> None:
        self._root = Path(root)
        self._uid = os.getuid() if uid is None else int(uid)

    def _is_owned(self, entry: Path) -> bool:
        try:
            return entry.stat().st_uid == self._uid
        except OSError:
            return False

    def _read_process(self, entry: Path, pid: int) -> ProcessRecord | None:
        if not self._is_owned(entry):
            return None
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        parsed = _parse_stat(stat_text)
        if parsed is None:
            return None
        stat_comm, state, ppid, start_time, rss_bytes = parsed
        comm = _read_comm(entry, stat_comm)
        program, herdr_server = _read_program_and_herdr(entry, comm)
        cwd = _read_cwd(entry)
        pane_id = _read_herdr_pane_id(entry)
        return ProcessRecord(
            pid=pid,
            ppid=ppid,
            start_time=start_time,
            state=state,
            comm=comm,
            program=program,
            herdr_server=herdr_server,
            cwd=cwd,
            herdr_pane_id=pane_id,
            rss_bytes=rss_bytes,
        )

    def list_processes(self) -> list[ProcessRecord]:
        """Zwraca wszystkie czytelne procesy należące do `self._uid`; błędy pojedynczych PID pomija."""
        try:
            entries = list(self._root.iterdir())
        except OSError:
            return []
        records: list[ProcessRecord] = []
        for entry in entries:
            if not entry.name.isdigit():
                continue
            record = self._read_process(entry, int(entry.name))
            if record is not None:
                records.append(record)
        return records

    def identity(self, pid: int) -> tuple[int, str] | None:
        """Zwraca `(start_time, state)` procesu `pid` należącego do `self._uid` albo `None`."""
        entry = self._root / str(pid)
        if not self._is_owned(entry):
            return None
        try:
            stat_text = (entry / "stat").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
        parsed = _parse_stat(stat_text)
        if parsed is None:
            return None
        _, state, _, start_time, _ = parsed
        return start_time, state


def _clock_ticks() -> int | None:
    try:
        ticks = int(os.sysconf("SC_CLK_TCK"))
        return ticks if ticks > 0 else None
    except (OSError, ValueError, AttributeError):
        return None


def _read_uptime_seconds(root: Path) -> float | None:
    try:
        raw = (root / "uptime").read_text(encoding="utf-8", errors="replace").split()
        uptime = float(raw[0])
    except (OSError, ValueError, IndexError):
        return None
    if not math.isfinite(uptime) or uptime < 0.0:
        return None
    return uptime


class ProcClock:
    """Implementacja `ProcessClock` licząca wiek procesu z `/proc/uptime` i `SC_CLK_TCK` (AGP-132)."""

    def __init__(self, root: Path = Path("/proc")) -> None:
        self._root = Path(root)

    def age_seconds(self, start_time: int) -> float | None:
        """Zwraca wiek procesu w sekundach (≥ 0) albo `None` przy błędzie odczytu `/proc/uptime` lub `SC_CLK_TCK`."""
        if isinstance(start_time, bool) or not isinstance(start_time, int) or start_time < 0:
            return None
        uptime = _read_uptime_seconds(self._root)
        ticks = _clock_ticks()
        if uptime is None or ticks is None:
            return None
        age = uptime - (start_time / ticks)
        return round(max(0.0, age), 1)
