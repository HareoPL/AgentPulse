"""Cykl skrzynki Zarządcy w kroku pytań demona: routing nowych pytań, zapas Planisty i budzik (AGP-048, D-26).

- `Z1` bez pytań `PENDING_SUPERVISOR`: wyłącznie `process_pending_questions_cycle(hc, buffer=buf)` jak przed skrzynką;
- `Z2`: nowe pytanie przy obecnej karcie Zarządcy trafia do skrzynki (`route`), a budzik wpisuje jedną linię
  „📥 …” do karty `idle` / `done` (`pane.send_input`, ponowne `agent.get`, dopiero potem `pane.send_keys ["enter"]`);
  budzik liczy pytania i zdarzenia `READY_FOR_REVIEW` (AGP-180) jedną listą;
- zapas na każdym poziomie: pytanie ze skrzynki po 300 s, bez karty Zarządcy albo po powrocie do `Z1` idzie do
  konsultacji Planisty, ale tylko gdy karta workera jest w tym cyklu w `blocked` — inaczej trafia do Właściciela.

Pamięć zapowiedzianych zdarzeń i czasu ostatniego wpisania żyje w procesie serwera (`_WAKE_MEMORY`).
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from src import herdr_ops, planner_consultant
from src.adapters.escalation_store import EscalationStore, get_escalation_store
from src.adapters.review_store import ReviewStore, get_review_store
from src.adapters.supervisor_config import read_supervisor_level
from src.domain.supervisor_inbox import (
    LEVEL_Z2,
    WORKER_NOT_WAITING_REASON,
    can_type_into_card,
    fallback_reason,
    parse_agent_info,
    routes_to_supervisor,
    select_single_tab_pane,
    should_wake,
    unannounced_ids,
    wake_line,
)
from src.domain.supervisor_agy import SUPPORTED_SUPERVISOR_TOOLS
from src.domain.supervisor_session import ap_read_path
from src.herdr_client import supervisor_tab_id
from src.question_buffer import QuestionBuffer, QuestionItem
from src.question_store import STATE_PENDING_PLANNER, STATE_PENDING_SUPERVISOR

logger = logging.getLogger("agentpulse.supervisor_inbox")

Clock = Callable[[], float]


class HerdrInboxPort(Protocol):
    """Część klienta Herdr używana przez skrzynkę (strukturalnie `src.herdr_client.HerdrClient`)."""

    def get_snapshot(self) -> dict[str, Any] | None: ...

    def agent_get(self, target: str) -> dict[str, Any] | None: ...

    def send_socket_request(
        self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1",
    ) -> dict[str, Any] | None: ...

    def get_blocked_terminals(self) -> list[dict[str, Any]]: ...


@dataclass
class WakeMemory:
    """Zdarzenia już zapowiedziane linią budzika i czas ostatniego pełnego wpisania (tekst + Enter)."""

    announced: set[str] = field(default_factory=set)
    last_wake_at: float | None = None


_WAKE_MEMORY = WakeMemory()


@dataclass
class CycleDeps:
    """Zależności wstrzykiwane cyklu: przestrzeń, zegar, pamięć budzika, konsultacja, `spawn` i magazyn zdarzeń (testy).

    `reviews` `None` ⇒ `get_review_store()` dopiero w budziku `Z2` (demon woła cykl z domyślnym `CycleDeps()`).
    """

    ws: Path | None = None
    clock: Clock = time.time
    memory: WakeMemory | None = None
    consult: planner_consultant.ConsultFn | None = None
    spawn: planner_consultant.SpawnFn | None = None
    reviews: ReviewStore | None = None
    escalations: EscalationStore | None = None

    def consult_kwargs(self) -> dict[str, Callable[..., Any]]:
        """`consult` / `spawn` tylko, gdy podane — wywołanie przy `Z1` zostaje `(hc, buffer=buf)`."""
        return {k: v for k, v in (("consult", self.consult), ("spawn", self.spawn)) if v is not None}


class SupervisorPane:
    """Leniwe, jednorazowe w cyklu wyszukanie panelu karty Zarządcy z `claude` albo `agy` (snapshot + `agent.get`)."""

    def __init__(self, hc: HerdrInboxPort) -> None:
        self._hc = hc
        self._resolved = False
        self._pane_id: str | None = None

    def pane_id(self) -> str | None:
        if not self._resolved:
            self._resolved = True
            self._pane_id = find_supervisor_pane(self._hc)
        return self._pane_id


def find_supervisor_pane(hc: HerdrInboxPort) -> str | None:
    """Panel karty Zarządcy: jeden panel karty `supervisor_tab_id`, którego `agent.get` daje `claude` albo `agy` (AGP-226)."""
    snap = hc.get_snapshot()
    if not isinstance(snap, dict):
        return None
    pane_id = select_single_tab_pane(snap, supervisor_tab_id(snap))
    if pane_id is None:
        return None
    agent, _status = parse_agent_info(hc.agent_get(pane_id))
    return pane_id if agent in SUPPORTED_SUPERVISOR_TOOLS else None


def make_route(level: str, pane: SupervisorPane) -> Callable[[QuestionItem], str]:
    """Funkcja `route` dla `process_pending_questions_cycle`: stan nowego pytania wg poziomu i karty Zarządcy."""

    def _route(_item: QuestionItem) -> str:
        if routes_to_supervisor(level, pane.pane_id() is not None):
            return STATE_PENDING_SUPERVISOR
        return STATE_PENDING_PLANNER

    return _route


def _request_ok(response: dict[str, Any] | None) -> bool:
    return isinstance(response, dict) and "error" not in response


@dataclass
class InboxCycle:
    """Jeden krok pytań demona ze skrzynką Zarządcy dla ustalonego poziomu i klienta Herdr."""

    hc: HerdrInboxPort
    buf: QuestionBuffer
    level: str
    deps: CycleDeps

    def __post_init__(self) -> None:
        self.pane = SupervisorPane(self.hc)
        self.runner = planner_consultant.ConsultationRunner(consult=self.deps.consult, spawn=self.deps.spawn)

    def _escalate_not_waiting(self, item: QuestionItem) -> None:
        if self.buf.claim_for_consultation(item.id, from_states=(STATE_PENDING_SUPERVISOR,)):
            self.buf.mark_escalated_to_human(item.id, reason=WORKER_NOT_WAITING_REASON)
            logger.info("Zapas skrzynki: pytanie %s (%s) do Właściciela — %s.", item.id, item.ticket, WORKER_NOT_WAITING_REASON)

    def fallback(self) -> int:
        """Zapas: pytania `PENDING_SUPERVISOR` z powodem `timeout` / `no_supervisor` / `level_z1` do Planisty."""
        pending = self.buf.items_in_state(STATE_PENDING_SUPERVISOR)
        if not pending:
            return 0
        blocked = {str(t.get("name", "")): t for t in self.hc.get_blocked_terminals()}
        now = self.deps.clock()
        started = 0
        for item in pending:
            present = self.level == LEVEL_Z2 and self.pane.pane_id() is not None
            reason = fallback_reason(self.level, present, now - item.created_at)
            if reason is None:
                continue
            term = blocked.get(item.worker_name)
            if term is None:
                self._escalate_not_waiting(item)
                continue
            if not self.buf.claim_for_consultation(item.id, from_states=(STATE_PENDING_SUPERVISOR,)):
                continue
            logger.info("Zapas skrzynki: pytanie %s (%s) do konsultacji Planisty, powód: %s.", item.id, item.ticket, reason)
            self.runner.start(self.hc, self.buf, item, str(term.get("cwd", "")))
            started += 1
        return started

    def wake(self, ws: Path, memory: WakeMemory) -> bool:
        """Budzik: jedna linia „📥 N nowych zdarzeń” i Enter; Enter wyłącznie po tekście i ponownym `idle` / `done`.

        Zdarzenia to pytania `PENDING_SUPERVISOR` i zdarzenia `READY_FOR_REVIEW` `PENDING_SUPERVISOR` magazynu.
        """
        reviews = self.deps.reviews if self.deps.reviews is not None else get_review_store()
        escalations = self.deps.escalations if self.deps.escalations is not None else get_escalation_store()
        pending_now = self.deps.clock()
        pending_ids = [item.id for item in self.buf.items_in_state(STATE_PENDING_SUPERVISOR)]
        pending_ids += [str(row["id"]) for row in reviews.pending(pending_now)]
        pending_ids += [str(row["id"]) for row in escalations.pending(pending_now)]
        memory.announced &= set(pending_ids)
        new_ids = unannounced_ids(pending_ids, memory.announced)
        pane_id = self.pane.pane_id() if new_ids else None
        if pane_id is None:
            return False
        now = self.deps.clock()
        _agent, status = parse_agent_info(self.hc.agent_get(pane_id))
        if not should_wake(self.level, status, len(new_ids), memory.last_wake_at, now):
            return False
        if not self._type_line(pane_id, wake_line(len(new_ids), ap_read_path(ws))):
            return False
        memory.announced.update(new_ids)
        memory.last_wake_at = now
        logger.info("Budzik Zarządcy: zapowiedziano %d nowych zdarzeń w karcie %s.", len(new_ids), pane_id)
        return True

    def _type_line(self, pane_id: str, text: str) -> bool:
        if not _request_ok(self.hc.send_socket_request("pane.send_input", {"pane_id": pane_id, "text": text})):
            logger.info("Budzik Zarządcy: Herdr nie przyjął tekstu dla %s — ponowienie w kolejnym cyklu.", pane_id)
            return False
        _agent, status = parse_agent_info(self.hc.agent_get(pane_id))
        if not can_type_into_card(status):
            logger.info("Budzik Zarządcy: karta %s w stanie %s po tekście — bez Enter, ponowienie w kolejnym cyklu.", pane_id, status)
            return False
        return _request_ok(self.hc.send_socket_request("pane.send_keys", {"pane_id": pane_id, "keys": ["enter"]}))


def run_question_cycle(hc: HerdrInboxPort, buf: QuestionBuffer, deps: CycleDeps | None = None) -> int:
    """Krok pytań demona ze skrzynką Zarządcy; zwraca liczbę pytań przekazanych w tym cyklu do konsultacji."""
    d = deps if deps is not None else CycleDeps()
    ws_root = d.ws if d.ws is not None else herdr_ops.get_workspace_root()
    cycle = InboxCycle(hc, buf, read_supervisor_level(ws_root), d)
    pcq = planner_consultant.process_pending_questions_cycle
    if cycle.level != LEVEL_Z2:
        return pcq(hc, buffer=buf, **d.consult_kwargs()) + cycle.fallback()
    route = make_route(cycle.level, cycle.pane)
    started = pcq(hc, buffer=buf, route=route, **d.consult_kwargs())
    started += cycle.fallback()
    cycle.wake(ws_root, d.memory if d.memory is not None else _WAKE_MEMORY)
    return started
