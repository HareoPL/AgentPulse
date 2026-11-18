"""Testy jednostkowe polityki startowej `src/domain/launch_policy.py` (AGP-139, D-28)."""
from __future__ import annotations

import pytest

from src.domain.launch_policy import (
    FENCE_NOT_COMMITTED_REASON,
    RELAUNCH_STATUSES,
    TASK_NOT_LAUNCHABLE_REASON,
    LaunchDecision,
    decide_launch,
)


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("FENCED", LaunchDecision(allowed=True, reason=None)),
        ("IN_PROGRESS", LaunchDecision(allowed=True, reason=None)),
        ("QA_FAILED", LaunchDecision(allowed=True, reason=None)),
        ("DRAFT", LaunchDecision(allowed=False, reason=FENCE_NOT_COMMITTED_REASON)),
        ("IN_VERIFICATION", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
        ("READY_FOR_REVIEW", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
        ("OPEN", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
        ("NEED_FENCE", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
        ("CLOSED", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
        ("", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
        ("UNKNOWN_STATE", LaunchDecision(allowed=False, reason=TASK_NOT_LAUNCHABLE_REASON)),
    ],
)
def test_decide_launch_table(status: str, expected: LaunchDecision) -> None:
    """Weryfikuje pełną tabelę stanów `decide_launch` wg punktu 5 płotu AGP-139."""
    assert RELAUNCH_STATUSES == frozenset({"IN_PROGRESS", "QA_FAILED"})
    assert decide_launch(status) == expected
