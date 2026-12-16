"""Asynchroniczny, bezblokujący bufor pytań agentów (Question Buffer) z grupowaniem per worker (AGP-029, AGP-043).

Zapewnia nieblokującą obsługę pytań wielu równoległych agentów w runtime Herdr:
- Pytania rozwiązane przez Planistę (Second Brain) trafiają do historii z cytatem.
- Pytania oczekujące na Właściciela są buforowane i grupowane per ticket/worker.
- Każde pytanie konsultowane jest z Planistą najwyżej raz: przejęcie `claim_for_consultation` jest atomowe,
  a stan `CONSULTING` jest wewnętrzny (nie trafia do zestawienia GUI) (AGP-058).
- Odcisk ostatniego pytania per karta: ten sam, wciąż widoczny tekst nie rejestruje się ponownie, dopóki karta
  nie wyjdzie ze stanu `blocked` (`release_workers_except`) albo nie pokaże innego pytania (AGP-058).
- Trwałość danych w SQLite WAL poprzez integrację z QuestionStore (AGP-043, D-02, D-15).
"""
from __future__ import annotations

import logging
import os
import threading
import time
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from src.domain.question_lifecycle import (
    CLAIM_NOT_FOUND,
    CLAIM_NOT_PENDING,
    CLAIM_OK,
    INTERRUPTED_ANSWER_REASON,
    restart_recovery_reason,
)
from src.domain.supervisor_inbox import summarize_pending_supervisor, summarize_resolved_by_supervisor
from src.io_utils import resolve_apcfg_path
from src.question_store import (
    STATE_ACTIVE_STATES,
    STATE_CONSULTING,
    STATE_HUMAN_ANSWERING,
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_PENDING_SUPERVISOR,
    STATE_RESOLVED_BY_HUMAN,
    STATE_RESOLVED_BY_PLANNER,
    STATE_RESOLVED_BY_SUPERVISOR,
    STATE_STALE,
    STATE_SUPERVISOR_ANSWERING,
    QuestionItem,
    QuestionStore,
    QuestionStoreProtocol,
)

logger = logging.getLogger("agentpulse.question_buffer")

_ACTIVE_STATES = STATE_ACTIVE_STATES
_HUMAN_ANSWERABLE_STATES = (STATE_PENDING_HUMAN, STATE_PENDING_SUPERVISOR)
ESCALATION_PREFIX = "[Eskalacja]: "


class QuestionBuffer:
    """Wątkowo-bezpieczny bufor i fasada pytań z trwałą retencją SQLite WAL."""

    def __init__(
        self,
        store: QuestionStoreProtocol | None = None,
        db_path: str | Path | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, QuestionItem] = {}
        self._last_question_by_worker: dict[str, str] = {}
        if store is not None:
            self._store: QuestionStoreProtocol = store
        elif db_path is not None:
            self._store = QuestionStore(db_path=db_path)
        elif "PYTEST_CURRENT_TEST" in os.environ:
            self._store = QuestionStore(db_path=":memory:")
        else:
            self._store = QuestionStore(db_path=resolve_apcfg_path(None, "agentpulse.db"))
        self._load_from_store()

    @property
    def store(self) -> QuestionStoreProtocol:
        """Zwraca powiązany magazyn pytań."""
        return self._store

    def _record_loaded_item(self, item: QuestionItem) -> None:
        self._items[item.id] = item
        if item.state == STATE_STALE:
            self._last_question_by_worker.pop(item.worker_name, None)
        else:
            self._last_question_by_worker[item.worker_name] = item.question

    def _load_from_store(self) -> None:
        """Inicjalizuje stan w pamięci na podstawie trwałego magazynu SQLite WAL."""
        with self._lock:
            try:
                for item in self._store.list_questions():
                    self._record_loaded_item(item)
            except Exception as e:
                logger.error("Błąd ładowania pytań z QuestionStore: %s", e)
            self._recover_interrupted_answers()

    def _recover_interrupted_answers(self) -> None:
        """Pytania przerwane restartem (`SUPERVISOR_ANSWERING`, `CONSULTING`, `HUMAN_ANSWERING`) wracają do Właściciela."""
        for item in list(self._items.values()):
            reason = restart_recovery_reason(item.state)
            if reason is None:
                continue
            prev_state = item.state
            try:
                self._escalate_locked(item, reason)
                logger.warning("Pytanie %s: %s — do Właściciela.", item.id, reason)
            except Exception as e:
                logger.error("Nie odzyskano pytania %s z %s: %s", item.id, prev_state, e)

    def _escalate_locked(self, item: QuestionItem, reason: str) -> None:
        item.state = STATE_PENDING_HUMAN
        item.planner_answer = ESCALATION_PREFIX + reason
        item.updated_at = time.time()
        self._store.update_answer(item.id, reason, by="ESCALATE")

    def add_or_update(
        self,
        ticket: str,
        worker_name: str,
        question: str,
        raw_output: str = "",
        initial_state: str = STATE_PENDING_PLANNER,
    ) -> QuestionItem:
        """Dodaje nowe pytanie albo zwraca istniejące o tej samej treści."""
        text = question.strip()
        with self._lock:
            existing = self._find_existing(ticket, worker_name, text)
            if existing is not None:
                existing.updated_at = time.time()
                if raw_output:
                    existing.raw_output = raw_output
                self._last_question_by_worker[worker_name] = text
                self._store.save_question(existing)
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
            self._store.save_question(item)
            logger.info("Zarejestrowano nowe pytanie %s od workera %s (%s): %s", q_id, worker_name, ticket, question[:80])
            return item

    def _find_existing(self, ticket: str, worker_name: str, text: str) -> QuestionItem | None:
        is_repeat_on_card = self._last_question_by_worker.get(worker_name) == text
        newest: QuestionItem | None = None
        for item in self._items.values():
            if item.state == STATE_STALE or item.question != text:
                continue
            if item.ticket == ticket and item.state in _ACTIVE_STATES:
                return item
            if is_repeat_on_card and item.worker_name == worker_name:
                if newest is None or item.created_at >= newest.created_at:
                    newest = item
        return newest

    def claim_for_consultation(
        self,
        question_id: str,
        *,
        from_states: tuple[str, ...] = (STATE_PENDING_PLANNER,),
        to_state: str = STATE_CONSULTING,
    ) -> bool:
        """Atomowo przenosi pytanie z jednego ze stanów `from_states` do `to_state`; `True` tylko dla jednego wywołującego.

        Domyślnie: `PENDING_PLANNER` ⇒ `CONSULTING` (AGP-058); zapas skrzynki Zarządcy podaje
        `from_states=(STATE_PENDING_SUPERVISOR,)` wprost (AGP-048).
        """
        with self._lock:
            item = self._items.get(question_id)
            if item is None or item.state not in from_states:
                return False
            item.state = to_state
            item.updated_at = time.time()
            self._store.save_question(item)
            return True

    def items_in_state(self, state: str) -> list[QuestionItem]:
        """Kopie pytań w stanie `state`, najstarsze pierwsze (skrzynka Zarządcy, zapas, budzik; AGP-048)."""
        with self._lock:
            found = [replace(item) for item in self._items.values() if item.state == state]
        return sorted(found, key=lambda item: item.created_at)

    def release_workers_except(self, blocked_workers: set[str]) -> None:
        """Zapomina odcisk pytania kart, które nie są już w stanie `blocked` — kolejne pytanie znów się rejestruje."""
        with self._lock:
            for worker in [w for w in self._last_question_by_worker if w not in blocked_workers]:
                del self._last_question_by_worker[worker]

    def last_questions_by_worker(self) -> dict[str, str]:
        """Kopia mapy ostatnich odczytanych tekstów pytań per karta workera."""
        with self._lock:
            return dict(self._last_question_by_worker)

    def retire_stale(self, question_id: str) -> bool:
        """Wycofuje pytanie z `PENDING_HUMAN` do `STALE`, gdy karta workera już nie czeka (AGP-188)."""
        with self._lock:
            item = self._items.get(question_id)
            if item is None or item.state != STATE_PENDING_HUMAN:
                return False
            item.state = STATE_STALE
            item.updated_at = time.time()
            self._store.save_question(item)
            logger.info("Pytanie %s (%s) wycofane do STALE: worker już nie czeka na to pytanie.", item.id, item.worker_name)
            return True

    def claim_for_human_answer(self, question_id: str, answer: str) -> str:
        """Atomowo przejmuje pytanie z `PENDING_HUMAN` / `PENDING_SUPERVISOR` do `HUMAN_ANSWERING` i zapisuje `human_answer`."""
        with self._lock:
            item = self._items.get(question_id)
            if item is None:
                item = self._store.get_question(question_id)
                if item is None:
                    return CLAIM_NOT_FOUND
                self._items[question_id] = item
            if item.state not in _HUMAN_ANSWERABLE_STATES:
                return CLAIM_NOT_PENDING
            item.state = STATE_HUMAN_ANSWERING
            item.human_answer = answer
            item.updated_at = time.time()
            self._store.save_question(item)
            return CLAIM_OK

    def get_item(self, question_id: str) -> QuestionItem | None:
        """Pobiera pytanie z pamięci podręcznej bufora lub bezpośrednio z magazynu."""
        with self._lock:
            item = self._items.get(question_id)
            if item is None:
                item = self._store.get_question(question_id)
                if item is not None:
                    self._items[question_id] = item
            return item

    def mark_resolved_by_planner(self, question_id: str, answer: str) -> bool:
        """Oznacza pytanie jako rozwiązane autonomicznie przez Planistę z Second Brain."""
        with self._lock:
            item = self._items.get(question_id)
            if not item:
                return False
            item.state = STATE_RESOLVED_BY_PLANNER
            item.planner_answer = answer
            item.updated_at = time.time()
            self._store.update_answer(question_id, answer, by="PLANNER")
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
            self._store.update_answer(question_id, reason, by="ESCALATE")
            logger.info("Pytanie %s eskalowane do człowieka (powód: %s)", question_id, reason[:80] or "brak wiedzy w Second Brain")
            return True

    def mark_resolved_by_human(self, question_id: str, answer: str) -> bool:
        """Oznacza pytanie jako rozwiązane przez Człowieka z poziomu przeglądarki."""
        with self._lock:
            item = self._items.get(question_id)
            if not item:
                item = self._store.get_question(question_id)
                if not item:
                    return False
                self._items[question_id] = item
            item.state = STATE_RESOLVED_BY_HUMAN
            item.human_answer = answer
            item.updated_at = time.time()
            self._store.update_answer(question_id, answer, by="HUMAN")
            logger.info("Pytanie %s rozwiązane przez człowieka: %s", question_id, answer[:80])
            return True

    def record_supervisor_outcome(
        self, question_id: str, expected: str, state: str, payload: str | None, escalation: str = "",
    ) -> bool:
        """Wynik Zarządcy zapisany wyłącznie ze stanu `expected` jedną sekcją pod blokadą (AGP-185).

        `escalation` ⇒ powód „[Eskalacja]: …” jak w `mark_escalated_to_human`. Inny stan (np. `RESOLVED_BY_HUMAN`
        po odpowiedzi Właściciela z GUI w trakcie dostarczania) ⇒ `False` bez zmian.
        """
        with self._lock:
            item = self._items.get(question_id)
            if item is None or item.state != expected:
                actual = item.state if item is not None else "brak"
                logger.info("Wynik Zarządcy dla %s pominięty: stan %s zamiast %s.", question_id, actual, expected)
                return False
            if escalation:
                self._escalate_locked(item, escalation)
            item.state = state
            item.supervisor_payload = payload
            item.updated_at = time.time()
            self._store.set_supervisor_outcome(question_id, state, payload)
            return True

    def is_latest_active_question(self, question_id: str) -> bool:
        """Czy pytanie jest najnowszym aktywnym pytaniem swojego workera (AGP-185)."""
        with self._lock:
            item = self._items.get(question_id)
            if item is None:
                return False
            return not any(
                other.worker_name == item.worker_name and other.state in _ACTIVE_STATES
                and other.created_at > item.created_at
                for other in self._items.values()
            )

    def get_grouped_summary(self) -> dict[str, Any]:
        """Generuje ustrukturyzowane zestawienie pytań: rozwiązane przez Planistę vs oczekujące na Człowieka."""
        with self._lock:
            resolved_planner: list[dict[str, Any]] = []
            pending_human: dict[str, list[dict[str, Any]]] = {}

            sorted_items = sorted(self._items.values(), key=lambda x: x.created_at)

            for item in sorted_items:
                if item.state == STATE_RESOLVED_BY_PLANNER:
                    resolved_planner.append(item.to_dict())
                elif item.state == STATE_PENDING_HUMAN:
                    if item.ticket not in pending_human:
                        pending_human[item.ticket] = []
                    pending_human[item.ticket].append(item.to_dict())

            return {
                "resolved_by_planner": resolved_planner[-20:],
                "pending_human": pending_human,
                "total_pending_human_count": sum(len(qs) for qs in pending_human.values()),
                "total_resolved_count": len(resolved_planner),
                **summarize_pending_supervisor(sorted_items, STATE_PENDING_SUPERVISOR),
                **summarize_resolved_by_supervisor(sorted_items, STATE_RESOLVED_BY_SUPERVISOR),
            }

    def clear(self) -> None:
        """Czyści zawartość bufora oraz trwałego magazynu (przydatne w testach jednostkowych)."""
        with self._lock:
            self._items.clear()
            self._last_question_by_worker.clear()
            self._store.clear()


_GLOBAL_BUFFER: QuestionBuffer | None = None
_BUFFER_INIT_LOCK = threading.Lock()


def get_question_buffer(
    db_path: str | Path | None = None,
    store: QuestionStoreProtocol | None = None,
) -> QuestionBuffer:
    """Zwraca globalną instancję singletona bufora pytań."""
    global _GLOBAL_BUFFER
    with _BUFFER_INIT_LOCK:
        if _GLOBAL_BUFFER is None:
            _GLOBAL_BUFFER = QuestionBuffer(store=store, db_path=db_path)
        elif store is not None:
            _GLOBAL_BUFFER = QuestionBuffer(store=store)
        elif db_path is not None:
            current_store = getattr(_GLOBAL_BUFFER, "_store", None)
            current_db = getattr(current_store, "db_path", None)
            if current_db is not None and str(current_db) != str(db_path):
                _GLOBAL_BUFFER = QuestionBuffer(db_path=db_path)
        return _GLOBAL_BUFFER


def reset_global_question_buffer() -> None:
    """Resetuje globalną instancję bufora pytań (dla testów jednostkowych)."""
    global _GLOBAL_BUFFER
    with _BUFFER_INIT_LOCK:
        _GLOBAL_BUFFER = None
