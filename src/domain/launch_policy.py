"""Polityka domenowa dopuszczalności startu agenta wykonawczego ze stanu zadania (AGP-139, D-28).

Czysta logika domenowa bez I/O: rozstrzyga, czy dla wyliczonego stanu zadania wolno uruchomić
(lub ponownie uruchomić) agenta wykonawczego, i zwraca kod powodu odmowy zgodny z kontraktem `pulse-api`.
"""
from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "FENCE_NOT_COMMITTED_REASON",
    "RELAUNCH_STATUSES",
    "TASK_NOT_LAUNCHABLE_REASON",
    "LaunchDecision",
    "decide_launch",
]

RELAUNCH_STATUSES: frozenset[str] = frozenset({"IN_PROGRESS", "QA_FAILED"})
FENCE_NOT_COMMITTED_REASON = "fence_not_committed"
TASK_NOT_LAUNCHABLE_REASON = "task_not_launchable"


@dataclass(frozen=True)
class LaunchDecision:
    """Wynik decyzji startowej: czy start jest dozwolony oraz powód odmowy (`reason` dla HTTP 409)."""

    allowed: bool
    reason: str | None


def decide_launch(status: str) -> LaunchDecision:
    """Rozstrzyga, czy zadanie w stanie `status` może wystartować jako agent wykonawczy."""
    if status == "FENCED" or status in RELAUNCH_STATUSES:
        return LaunchDecision(allowed=True, reason=None)
    if status == "DRAFT":
        return LaunchDecision(allowed=False, reason=FENCE_NOT_COMMITTED_REASON)
    return LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)
