"""Porty i kontrakty danych Gate Runnera bramki scalenia (AGP-111, DZ-34, D-20).

Warstwa `ports`: wyłącznie niemutowalne kontrakty danych i protokoły `typing.Protocol`,
bez jakichkolwiek importów z `src`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Protocol

GateEnv = Literal["host", "lab", "ci"]
GateStatus = Literal["pass", "fail", "error", "unavailable"]

GATE_ENVS: tuple[GateEnv, ...] = ("host", "lab", "ci")
GATE_STATUSES: tuple[GateStatus, ...] = ("pass", "fail", "error", "unavailable")
MAX_LOG_TAIL_BYTES = 64 * 1024


@dataclass(frozen=True)
class GateSpec:
    """Deklaracja pojedynczej bramki w liście bramek scalenia (D-20)."""

    id: str
    env: GateEnv
    command: tuple[str, ...]
    cwd: str = "."
    timeout_s: int = 600
    required: bool = True


@dataclass(frozen=True)
class GateResult:
    """Wynik wykonania pojedynczej bramki dla danego SHA gałęzi (D-20)."""

    gate_id: str
    sha: str
    status: GateStatus
    exit_code: int | None
    duration_ms: int
    summary: str
    log_tail: str = ""
    tool_versions: dict[str, str] = field(default_factory=dict)


class GateListSource(Protocol):
    """Port źródła listy bramek dla repozytorium i ticketu (domyślne albo z profilu projektu w AGP-142)."""

    def gates_for(self, repo_path: Path, ticket: str) -> list[GateSpec]: ...


class GateExecutor(Protocol):
    """Port wykonawcy pojedynczej bramki w docelowym środowisku (`host`, `lab`, `ci`)."""

    @property
    def env(self) -> GateEnv: ...

    def run(self, spec: GateSpec, worktree: Path, sha: str) -> GateResult: ...
