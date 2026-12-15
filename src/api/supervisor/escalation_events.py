"""Zdarzenia `QA_FAILED` skrzynki Zarządcy: zapis po eskalacji QA i zamknięcie po nowej rundzie albo odbiorze (AGP-222)."""
from __future__ import annotations

import logging
import secrets
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

from src.adapters.escalation_store import EscalationStore, get_escalation_store
from src.adapters.qa_fix_order import VerdictCommit, find_fail_verdict_commit
from src.domain.supervisor_escalation import EscalationListener, is_valid_escalation_id, new_escalation_id

logger = logging.getLogger("agentpulse.supervisor_escalation_events")
ESCALATION_TOKEN_BYTES = 3
Clock = Callable[[], float]
VerdictFinder = Callable[[Path | str, str], VerdictCommit | None]


class EscalationListenerTarget(Protocol):
    def set_escalation_listener(self, fn: EscalationListener | None) -> None: ...


class SupervisorEscalationListener:
    """Słuchacz `QASupervisor`: zdarzenie `QA_FAILED` raz na rundę (bez gita w kolejnych cyklach) i zamknięcie przy nowej rundzie."""

    def __init__(
        self, store: EscalationStore | None = None, clock: Clock = time.time, find_verdict: VerdictFinder = find_fail_verdict_commit,
    ) -> None:
        self._store, self._clock, self._find_verdict = store, clock, find_verdict

    def _target_store(self) -> EscalationStore:
        return self._store if self._store is not None else get_escalation_store()

    def escalated(self, repo: str, ticket: str, round: int, worktree_path: str | None) -> None:
        store = self._target_store()
        if store.last_round(repo, ticket) == round:
            return
        verdict = self._find_verdict(worktree_path, ticket) if worktree_path else None
        if verdict is None or not verdict.sha:
            logger.warning("Skrzynka Zarządcy: pominięto QA_FAILED dla %s/%s runda %d (brak commita FAIL).", repo, ticket, round)
            return
        new_id = new_escalation_id(ticket, secrets.token_hex(ESCALATION_TOKEN_BYTES))
        if not is_valid_escalation_id(new_id):
            logger.warning("Skrzynka Zarządcy: pominięto QA_FAILED dla %s/%s (ticket spoza wzorca).", repo, ticket)
            return
        event_id = store.record_escalated(repo, ticket, round, verdict.sha, self._clock(), new_id)
        if event_id:
            logger.info("Skrzynka Zarządcy: QA_FAILED %s dla %s/%s runda %d @ %s.", event_id, repo, ticket, round, verdict.sha)

    def round_started(self, repo: str, ticket: str, round: int) -> None:
        self._target_store().close_before_round(repo, ticket, round, self._clock())


def close_escalation_events(repo: str, ticket: str, store: EscalationStore | None = None, clock: Clock = time.time) -> None:
    (store or get_escalation_store()).close(repo, ticket, clock())


def install_escalation_events(qa_supervisor: EscalationListenerTarget, db_path: str | Path) -> EscalationStore:
    store = get_escalation_store(db_path=db_path)
    qa_supervisor.set_escalation_listener(SupervisorEscalationListener())
    return store
