"""Porty tabeli procesów i wysyłania sygnałów (AGP-131).

Warstwa `ports`: wyłącznie kontrakty danych i `typing.Protocol`, bez importów z `src`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, Sequence


@dataclass(frozen=True)
class ProcessRecord:
    """Minimalny migawkowy opis procesu z `/proc/<pid>` bez środowiska i argumentów (R15)."""

    pid: int
    ppid: int
    start_time: int
    state: str
    comm: str
    program: str
    herdr_server: bool
    cwd: str
    herdr_pane_id: str | None
    rss_bytes: int = 0


class ProcessTable(Protocol):
    """Port odczytu procesów użytkownika i weryfikacji tożsamości PID (`start_time`, `state`)."""

    def list_processes(self) -> list[ProcessRecord]: ...

    def identity(self, pid: int) -> tuple[int, str] | None: ...


class ProcessSignaller(Protocol):
    """Port bezpiecznego kończenia procesów (SIGTERM → po okresie łaski SIGKILL)."""

    def terminate(self, targets: Sequence[ProcessRecord], grace_s: float = 10.0) -> None: ...


class ProcessClock(Protocol):
    """Port wyznaczania wieku procesu (w sekundach) na podstawie `start_time` z `/proc/<pid>/stat` (AGP-132)."""

    def age_seconds(self, start_time: int) -> float | None: ...
