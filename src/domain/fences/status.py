"""Czysta logika domenowa statusów zadań i zdarzeń weryfikacji QA (AGP-174).

Jedno źródło prawdy dla `ACTIVE_STATUSES`, zwijania zdarzeń weryfikacji (`summarize_verification`)
oraz wyznaczania statusu zadania z pakietu `StatusSignals` (`task_status`, decyzja D-09).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("agentpulse.fence_parser")

ACTIVE_STATUSES: frozenset[str] = frozenset({"IN_PROGRESS", "IN_VERIFICATION", "QA_FAILED", "READY_FOR_REVIEW"})
"""Stany z żywą gałęzią pracy agenta (limit współbieżności demona, kolizje ścieżek, liczniki `/api/pulse`)."""

EVENT_READY = "ready"
EVENT_PASS = "pass"
EVENT_FAIL = "fail"
EVENT_IMPL = "impl"
"""Commit z kodem bez `Etap: implementacja-gotowa` (AGP-182); liczy się tylko po wcześniejszym PASS."""

_STAGE_READY_RE = re.compile(r"^Etap:[ \t]*implementacja-gotowa[ \t]*$", re.MULTILINE | re.IGNORECASE)
_VERDICT_RE = re.compile(r"^Weryfikacja:[ \t]*(PASS|FAIL)\b", re.MULTILINE | re.IGNORECASE)
_REVIEWER_RE = re.compile(r"^Recenzent:[ \t]*\S+", re.MULTILINE | re.IGNORECASE)


@dataclass(frozen=True)
class StatusSignals:
    """Niemutowalny zestaw sygnałów wejściowych wyznaczania statusu zadania."""

    is_closed: bool
    has_fence: bool
    has_verifier: bool
    commit_flags: Mapping[str, Any] | None
    is_in_branch_or_worktree: bool
    fence_committed: bool = True


def extract_verification_events(commit_body: str) -> list[str]:
    """Zdarzenia weryfikacji ze stopek jednego commita w kolejności: gotowość, potem werdykt."""
    events: list[str] = []
    if _STAGE_READY_RE.search(commit_body):
        events.append(EVENT_READY)
    m_verdict = _VERDICT_RE.search(commit_body)
    if m_verdict:
        if m_verdict.group(1).upper() == "FAIL":
            events.append(EVENT_FAIL)
        elif _REVIEWER_RE.search(commit_body):
            events.append(EVENT_PASS)
        else:
            logger.debug("Pominięto 'Weryfikacja: PASS' bez stopki 'Recenzent:'")
    return events


def keep_impl_after_pass(events: Sequence[str]) -> list[str]:
    """Zostawia zdarzenia `impl` wyłącznie po wcześniejszym `pass` (mapa zadań bez PASS bez zmian, AGP-182)."""
    kept: list[str] = []
    seen_pass = False
    for event in events:
        seen_pass = seen_pass or event == EVENT_PASS
        if event != EVENT_IMPL or seen_pass:
            kept.append(event)
    return kept


def summarize_verification(events: Sequence[str]) -> tuple[str | None, int]:
    """Zwija chronologiczne zdarzenia w (stan weryfikacji, numer rundy); werdykt liczy się tylko w trwającej rundzie.

    AGP-182: `impl` (commit z kodem) po PASS otwiera kolejną rundę jak `ready`; w innych stanach nic nie zmienia.
    """
    state: str | None = None
    rounds = 0
    for event in events:
        reopens = event == EVENT_READY or (event == EVENT_IMPL and state == "READY_FOR_REVIEW")
        if reopens and state != "IN_VERIFICATION":
            rounds += 1
            state = "IN_VERIFICATION"
        elif state == "IN_VERIFICATION" and event == EVENT_PASS:
            state = "READY_FOR_REVIEW"
        elif state == "IN_VERIFICATION" and event == EVENT_FAIL:
            state = "QA_FAILED"
    return state, rounds


def _verified_task_status(
    flags: Mapping[str, Any],
    is_in_branch_or_worktree: bool,
    ready_status: str,
) -> str:
    """Wyznacza status zadania z zadeklarowanym recenzentem (D-09)."""
    state, _rounds = summarize_verification(flags.get("verification_events", ()))
    if state:
        return state
    if flags.get("has_impl") or is_in_branch_or_worktree:
        return "IN_PROGRESS"
    return ready_status


def task_status(signals: StatusSignals) -> str:
    """Wyznacza status zadania z pakietu sygnałów (D-09: z recenzentem stan wyznaczają stopki commitów)."""
    if signals.is_closed:
        return "CLOSED"
    flags = signals.commit_flags or {}
    ready_status = "FENCED" if signals.fence_committed else "DRAFT"
    if signals.has_fence and signals.has_verifier:
        return _verified_task_status(flags, signals.is_in_branch_or_worktree, ready_status)
    if flags.get("has_impl"):
        return "READY_FOR_REVIEW"
    if signals.is_in_branch_or_worktree:
        return "IN_PROGRESS"
    return ready_status if signals.has_fence else "NEED_FENCE"
