"""Asynchroniczny, bezblokujący bufor pytań agentów (Question Buffer) z grupowaniem per worker (AGP-029).

Zapewnia nieblokującą obsługę pytań wielu równoległych agentów w runtime Herdr:
- Pytania rozwiązane przez Planistę (Second Brain) trafiają do historii z cytatem.
- Pytania oczekujące na Właściciela są buforowane i grupowane per ticket/worker.
- Każde pytanie konsultowane jest z Planistą najwyżej raz: przejęcie `claim_for_consultation` jest atomowe,
  a stan `CONSULTING` jest wewnętrzny (nie trafia do zestawienia GUI) (AGP-058).
- Odcisk ostatniego pytania per karta: ten sam, wciąż widoczny tekst nie rejestruje się ponownie, dopóki karta
  nie wyjdzie ze stanu `blocked` (`release_workers_except`) albo nie pokaże innego pytania (AGP-058).
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

logger = logging.getLogger("agentpulse.question_buffer")

STATE_PENDING_PLANNER = "PENDING_PLANNER"
STATE_CONSULTING = "CONSULTING"
STATE_RESOLVED_BY_PLANNER = "RESOLVED_BY_PLANNER"
STATE_PENDING_HUMAN = "PENDING_HUMAN"
STATE_RESOLVED_BY_HUMAN = "RESOLVED_BY_HUMAN"
_ACTIVE_STATES = (STATE_PENDING_PLANNER, STATE_CONSULTING, STATE_PENDING_HUMAN)


@dataclass
class QuestionItem:
    """Reprezentacja pojedynczego pytania zgłoszonego przez pracującego workera."""
    id: str
    ticket: str
    worker_name: str
    question: str
    raw_output: str = ""
    state: str = STATE_PENDING_PLANNER
    planner_answer: str | None = None
    human_answer: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class QuestionBuffer:
    """Wątkowo-bezpieczny bufor i dyspozytor pytań dla orkiestratora Herdr."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, QuestionItem] = {}
        self._last_question_by_worker: dict[str, str] = {}

    def add_or_update(
        self,
        ticket: str,
        worker_name: str,
        question: str,
        raw_output: str = "",
        initial_state: str = STATE_PENDING_PLANNER,
    ) -> QuestionItem:
        """Dodaje nowe pytanie albo zwraca istniejące o tej samej treści.

        Istniejące = aktywne pytanie tego ticketu albo ostatnie pytanie tej karty (dowolny stan), gdy karta od
        tamtej pory nie wyszła ze stanu `blocked`. Wywołujący rozpoznaje powtórkę po stanie innym niż
        `PENDING_PLANNER`.
        """
        text = question.strip()
        with self._lock:
            existing = self._find_existing(ticket, worker_name, text)
            if existing is not None:
                existing.updated_at = time.time()
                if raw_output:
                    existing.raw_output = raw_output
                return existing

            q_id = f"q-{ticket}-{uuid.uuid4().hex[:6]}"
            now = time.time()
            item = QuestionItem(
                id=q_id,
                ticket=ticket,
                worker_name=worker_name,
                question=text,
                raw_output=raw_output,
                state=initial_state,
                created_at=now,
                updated_at=now,
            )
            self._items[q_id] = item
            self._last_question_by_worker[worker_name] = text
            logger.info("Zarejestrowano nowe pytanie %s od workera %s (%s): %s", q_id, worker_name, ticket, question[:80])
            return item

    def _find_existing(self, ticket: str, worker_name: str, text: str) -> QuestionItem | None:
        is_repeat_on_card = self._last_question_by_worker.get(worker_name) == text
        newest: QuestionItem | None = None
        for item in self._items.values():
            if item.question != text:
                continue
            if item.ticket == ticket and item.state in _ACTIVE_STATES:
                return item
            if is_repeat_on_card and item.worker_name == worker_name:
                if newest is None or item.created_at >= newest.created_at:
                    newest = item
        return newest

    def claim_for_consultation(self, question_id: str) -> bool:
        """Atomowo przejmuje pytanie `PENDING_PLANNER` do konsultacji; `True` wyłącznie dla jednego wywołującego."""
        with self._lock:
            item = self._items.get(question_id)
            if item is None or item.state != STATE_PENDING_PLANNER:
                return False
            item.state = STATE_CONSULTING
            item.updated_at = time.time()
            return True

    def release_workers_except(self, blocked_workers: set[str]) -> None:
        """Zapomina odcisk pytania kart, które nie są już w stanie `blocked` — kolejne pytanie znów się rejestruje."""
        with self._lock:
            for worker in [w for w in self._last_question_by_worker if w not in blocked_workers]:
                del self._last_question_by_worker[worker]

    def get_item(self, question_id: str) -> QuestionItem | None:
        with self._lock:
            return self._items.get(question_id)

    def mark_resolved_by_planner(self, question_id: str, answer: str) -> bool:
        """Oznacza pytanie jako rozwiązane autonomicznie przez Planistę z Second Brain."""
        with self._lock:
            item = self._items.get(question_id)
            if not item:
                return False
            item.state = STATE_RESOLVED_BY_PLANNER
            item.planner_answer = answer
            item.updated_at = time.time()
            logger.info("Pytanie %s rozwiązane autonomicznie przez Planistę: %s", question_id, answer[:80])
            return True

    def mark_escalated_to_human(self, question_id: str, reason: str = "") -> bool:
        """Oznacza pytanie jako eskalowane do Właściciela (Planista nie znał odpowiedzi w faktach)."""
        with self._lock:
            item = self._items.get(question_id)
            if not item:
                return False
            item.state = STATE_PENDING_HUMAN
            if reason:
                item.planner_answer = f"[Eskalacja]: {reason}"
            item.updated_at = time.time()
            logger.info("Pytanie %s eskalowane do człowieka (powód: %s)", question_id, reason[:80] or "brak wiedzy w Second Brain")
            return True

    def mark_resolved_by_human(self, question_id: str, answer: str) -> bool:
        """Oznacza pytanie jako rozwiązane przez Człowieka z poziomu przeglądarki."""
        with self._lock:
            item = self._items.get(question_id)
            if not item:
                return False
            item.state = STATE_RESOLVED_BY_HUMAN
            item.human_answer = answer
            item.updated_at = time.time()
            logger.info("Pytanie %s rozwiązane przez człowieka: %s", question_id, answer[:80])
            return True

    def get_grouped_summary(self) -> dict[str, Any]:
        """Generuje ustrukturyzowane zestawienie pytań: rozwiązane przez Planistę vs oczekujące na Człowieka."""
        with self._lock:
            resolved_planner: list[dict[str, Any]] = []
            pending_human: dict[str, list[dict[str, Any]]] = {}

            # Sortowanie chronologiczne
            sorted_items = sorted(self._items.values(), key=lambda x: x.created_at)

            for item in sorted_items:
                if item.state == STATE_RESOLVED_BY_PLANNER:
                    resolved_planner.append(item.to_dict())
                elif item.state == STATE_PENDING_HUMAN:
                    if item.ticket not in pending_human:
                        pending_human[item.ticket] = []
                    pending_human[item.ticket].append(item.to_dict())

            return {
                "resolved_by_planner": resolved_planner[-20:],  # Ostatnie 20
                "pending_human": pending_human,
                "total_pending_human_count": sum(len(qs) for qs in pending_human.values()),
                "total_resolved_count": len(resolved_planner),
            }

    def clear(self) -> None:
        """Czyści zawartość bufora (przydatne w testach jednostkowych)."""
        with self._lock:
            self._items.clear()
            self._last_question_by_worker.clear()

_GLOBAL_BUFFER: QuestionBuffer | None = None
_BUFFER_INIT_LOCK = threading.Lock()


def get_question_buffer() -> QuestionBuffer:
    """Zwraca globalną instancję singletona bufora pytań."""
    global _GLOBAL_BUFFER
    if _GLOBAL_BUFFER is None:
        with _BUFFER_INIT_LOCK:
            if _GLOBAL_BUFFER is None:
                _GLOBAL_BUFFER = QuestionBuffer()
    return _GLOBAL_BUFFER
