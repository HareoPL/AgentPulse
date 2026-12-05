"""Porty metryk zasobów kontenera, dysku i retencji strażnika długiej pracy (AGP-134).

Warstwa `ports`: wyłącznie niemutowalne kontrakty danych i protokoły `typing.Protocol`,
bez jakichkolwiek importów z `src`.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class CgroupSnapshot:
    """Migawka limitów i zużycia cgroup v1/v2 kontenera bez odzyskiwalnego page cache."""

    available: bool
    version: int | None
    memory_working_bytes: int
    memory_cache_bytes: int
    memory_limit_bytes: int | None
    pids_current: int
    pids_limit: int | None


@dataclass(frozen=True)
class ApcfgBreakdown:
    """Rozbicie rozmiaru `.apcfg` na logi i katalogi narzędzi (`agy`, `claude`, `herdr`)."""

    gemini_conversations_bytes: int = 0
    gemini_brain_bytes: int = 0
    gemini_logs_bytes: int = 0
    claude_projects_bytes: int = 0
    herdr_bytes: int = 0
    herdr_server_log_bytes: int = 0
    herdr_snapshots_count: int = 0


@dataclass(frozen=True)
class DiskSnapshot:
    """Migawka użycia dysku: szybki pomiar bazy SQLite oraz rzadki skan `/tmp` i `.apcfg`."""

    tmp_bytes: int | None
    db_bytes: int
    apcfg_total_bytes: int | None = None
    apcfg_breakdown: ApcfgBreakdown | None = None
    apcfg_measured_at: str | None = None
    tmp_measured_at: str | None = None


@dataclass(frozen=True)
class RetentionReport:
    """Zbiorczy raport pojedynczego przebiegu bezpiecznej retencji plików i bazy pytań."""

    ran_at: str
    tmp_removed: int = 0
    tmp_freed_bytes: int = 0
    agy_logs_removed: int = 0
    agy_logs_freed_bytes: int = 0
    herdr_snapshots_removed: int = 0
    herdr_snapshots_freed_bytes: int = 0
    questions_purged: int = 0
    tmp_skipped_active_workers: bool = False

    @property
    def total_removed(self) -> int:
        """Łączna liczba usuniętych elementów (katalogi/pliki/wiersze pytań)."""
        return (
            self.tmp_removed
            + self.agy_logs_removed
            + self.herdr_snapshots_removed
            + self.questions_purged
        )


class CgroupReader(Protocol):
    """Port odczytu metryk pamięci i PID-ów z `/sys/fs/cgroup` (v1 i v2)."""

    def read(self) -> CgroupSnapshot: ...


class DiskUsageReader(Protocol):
    """Port pomiaru dysku w dwóch rytmach: szybkim (DB) i wolnym (`/tmp` oraz `.apcfg`)."""

    def read_db(self, db_path: Path) -> int: ...

    def read_tmp(self, tmp_dir: Path) -> int: ...

    def read_apcfg(self, apcfg_dir: Path) -> tuple[int, ApcfgBreakdown]: ...


class RetentionCleaner(Protocol):
    """Port bezpiecznego sprzątania starych plików `/tmp` i logów narzędzi w `.apcfg`."""

    def cleanup_tmp(
        self,
        tmp_dir: Path,
        older_than_days: int,
        active_workers_count: int,
        now: float | None = None,
    ) -> tuple[int, int, bool]: ...

    def cleanup_tool_logs(
        self,
        apcfg_dir: Path,
        retention_days: int,
        max_snapshots: int,
        now: float | None = None,
    ) -> tuple[int, int, int, int]: ...
