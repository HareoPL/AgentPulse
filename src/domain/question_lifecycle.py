"""Czyste reguły cyklu życia pytań workerów: wycofywanie nieaktualnych (`STALE`), przejęcie odpowiedzi i odzyskiwanie po restarcie (AGP-188).

Warstwa `domain`: zero I/O, importy wyłącznie z biblioteki standardowej.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, field
from typing import Protocol

STALE_AFTER_S: float = 60.0
MAX_CHECK_GAP_S: float = 120.0

CLAIM_OK = "claimed"
CLAIM_NOT_FOUND = "not_found"
CLAIM_NOT_PENDING = "not_pending"

REASON_QUESTION_NOT_FOUND = "question_not_found"
REASON_QUESTION_NOT_PENDING = "question_not_pending"

CHANNEL_ERROR_MESSAGE = "Odpowiedź niedostarczona — błąd kanału Herdr. Sprawdź kartę przed ponowną odpowiedzią."

INTERRUPTED_ANSWER_REASON = "dostarczenie odpowiedzi Zarządcy przerwane restartem serwera"
INTERRUPTED_CONSULTING_REASON = "konsultacja Planisty przerwana restartem serwera"
INTERRUPTED_HUMAN_ANSWER_REASON = (
    "dostarczenie odpowiedzi Właściciela przerwane restartem serwera — sprawdź kartę przed ponowną odpowiedzią"
)

RESTART_RECOVERY_REASONS: Mapping[str, str] = {
    "SUPERVISOR_ANSWERING": INTERRUPTED_ANSWER_REASON,
    "CONSULTING": INTERRUPTED_CONSULTING_REASON,
    "HUMAN_ANSWERING": INTERRUPTED_HUMAN_ANSWER_REASON,
}


class QuestionSnapshot(Protocol):
    """Minimalny widok pytania wymagany przez regułę wycofywania nieaktualnych pytań."""

    id: str
    worker_name: str
    question: str
    created_at: float


@dataclass(frozen=True)
class StaleCheckMemory:
    """Niemutowalna pamięć czasu „od kiedy karta nie czeka” między kolejnymi sprawdzeniami demona."""

    first_unwaited_at: Mapping[str, float] = field(default_factory=dict)
    last_check_at: float | None = None


def restart_recovery_reason(state: str) -> str | None:
    """Powód eskalacji do Właściciela dla stanu przerwanego restartem serwera albo `None`."""
    return RESTART_RECOVERY_REASONS.get(state)


def _latest_ids_per_worker_question(pending_human: Sequence[QuestionSnapshot]) -> dict[tuple[str, str], str]:
    """Dla każdej pary `(worker_name, question)` wybiera identyfikator najnowszego pytania."""
    best: dict[tuple[str, str], tuple[float, int, str]] = {}
    for idx, item in enumerate(pending_human):
        key = (item.worker_name, item.question)
        rank = (item.created_at, idx, item.id)
        prev = best.get(key)
        if prev is None or (rank[0], rank[1]) >= (prev[0], prev[1]):
            best[key] = rank
    return {key: entry[2] for key, entry in best.items()}


def _card_waits_for_question(
    item: QuestionSnapshot,
    blocked_workers: AbstractSet[str],
    last_question_by_worker: Mapping[str, str],
    latest_id_by_key: Mapping[tuple[str, str], str],
) -> bool:
    """Karta czeka na pytanie, gdy jest `blocked`, ostatni tekst jest nieznany albo równy i pytanie jest najnowsze."""
    if item.worker_name not in blocked_workers:
        return False
    last_text = last_question_by_worker.get(item.worker_name)
    if last_text is not None and last_text != item.question:
        return False
    return latest_id_by_key.get((item.worker_name, item.question)) == item.id


def evaluate_stale_questions(
    pending_human: Sequence[QuestionSnapshot],
    blocked_workers: AbstractSet[str],
    last_question_by_worker: Mapping[str, str],
    memory: StaleCheckMemory,
    now: float,
) -> tuple[list[str], StaleCheckMemory]:
    """Wyznacza identyfikatory pytań `PENDING_HUMAN` do wycofania do `STALE` oraz nową pamięć sprawdzeń (D1)."""
    if not pending_human:
        return [], StaleCheckMemory()

    gap_exceeded = memory.last_check_at is not None and (now - memory.last_check_at) > MAX_CHECK_GAP_S
    prev_unwaited: Mapping[str, float] = {} if gap_exceeded else memory.first_unwaited_at
    latest_by_key = _latest_ids_per_worker_question(pending_human)

    to_retire: list[str] = []
    next_unwaited: dict[str, float] = {}
    for item in pending_human:
        if _card_waits_for_question(item, blocked_workers, last_question_by_worker, latest_by_key):
            continue
        first_seen = prev_unwaited.get(item.id)
        if first_seen is None:
            next_unwaited[item.id] = now
        elif (now - first_seen) >= STALE_AFTER_S:
            to_retire.append(item.id)
        else:
            next_unwaited[item.id] = first_seen

    return to_retire, StaleCheckMemory(first_unwaited_at=next_unwaited, last_check_at=now)
