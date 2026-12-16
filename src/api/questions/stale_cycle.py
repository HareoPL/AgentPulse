"""Krok wycofywania nieaktualnych pytań `PENDING_HUMAN` do stanu `STALE` w cyklu demona (AGP-188, D1)."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol

from src.domain.question_lifecycle import (
    StaleCheckMemory,
    evaluate_stale_questions,
)
from src.question_store import STATE_PENDING_HUMAN

logger = logging.getLogger("agentpulse.questions.stale_cycle")


class HerdrTerminalsPort(Protocol):
    """Port odczytu listy kart Herdr w pojedynczym wywołaniu."""

    def list_terminals(self) -> list[dict[str, Any]]: ...


class StaleQuestionBufferPort(Protocol):
    """Port bufora pytań wymagany przez krok wycofywania nieaktualnych pytań."""

    def items_in_state(self, state: str) -> list[Any]: ...
    def last_questions_by_worker(self) -> dict[str, str]: ...
    def retire_stale(self, question_id: str) -> bool: ...


def _blocked_names_from_terminals(terminals: list[dict[str, Any]]) -> set[str]:
    return {
        str(term.get("name", ""))
        for term in terminals
        if isinstance(term, dict) and str(term.get("state", "")).lower() == "blocked" and term.get("name")
    }


class StaleQuestionCycle:
    """Stanowy krok wycofywania pytań `PENDING_HUMAN`, na które karta workera już nie czeka."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._memory = StaleCheckMemory()
        self._lock = threading.Lock()

    @property
    def memory(self) -> StaleCheckMemory:
        """Bieżąca pamięć sprawdzeń nieaktualnych pytań (do diagnostyki i testów)."""
        with self._lock:
            return self._memory

    def step(self, hc: HerdrTerminalsPort, buf: StaleQuestionBufferPort) -> int:
        """Wykonuje jedno sprawdzenie; bez pytań `PENDING_HUMAN` nie pyta Herdr, pusta lista zeruje pamięć."""
        with self._lock:
            pending = buf.items_in_state(STATE_PENDING_HUMAN)
            if not pending:
                self._memory = StaleCheckMemory()
                return 0

            terminals = hc.list_terminals()
            if not terminals:
                self._memory = StaleCheckMemory()
                return 0

            blocked = _blocked_names_from_terminals(terminals)
            last_questions = buf.last_questions_by_worker()
            to_retire, next_memory = evaluate_stale_questions(
                pending,
                blocked,
                last_questions,
                self._memory,
                self._clock(),
            )
            self._memory = next_memory

        retired = 0
        for q_id in to_retire:
            if buf.retire_stale(q_id):
                retired += 1
        return retired

    def safe_step(self, hc: HerdrTerminalsPort, buf: StaleQuestionBufferPort) -> int:
        """Osłania `step` przed wyjątkami: loguje `WARNING` i nie przerywa głównego cyklu pytań."""
        try:
            return self.step(hc, buf)
        except Exception as exc:
            logger.warning("Krok wycofywania nieaktualnych pytań nie powiódł się: %s", exc)
            return 0
