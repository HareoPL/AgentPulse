"""Czysty widok tekstowy pytań `ap-read questions` dla Agenta Zarządcy (AGP-158, AGP-221).

Moduł bez I/O (warstwa `domain/`): wydzielony z `src/domain/supervisor_views.py`, aby utrzymać
jego rozmiar poniżej progu 400 linii. Korzysta wyłącznie ze stałych i pomocników formatowania
z `src.domain.supervisor_views`.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from src.domain.supervisor_views import (
    ID_MAX_LEN,
    QUESTION_MAX_LEN,
    QUESTIONS_ROW_LIMIT,
    _format_created_at,
    _int,
    _limit_rows,
    _mappings,
    _shorten,
    _text,
)


def render_questions(questions: Mapping[str, Any]) -> str:
    """Renderuje zwięzły widok oczekujących pytań bez `raw_output`, `planner_answer` i `human_answer`."""
    pending = questions.get("pending_human")
    rows: list[str] = []
    if isinstance(pending, Mapping):
        for ticket_key, items in pending.items():
            rows.extend(
                f"{_shorten(_text(it, 'ticket', str(ticket_key)), ID_MAX_LEN)} "
                f"{_shorten(_text(it, 'id', '-'), ID_MAX_LEN)} "
                f"{_format_created_at(it.get('created_at'))} — {_shorten(it.get('question'), QUESTION_MAX_LEN)}"
                for it in _mappings(items)
            )
    total_pending = _int(questions, "total_pending_human_count", len(rows))
    herdr_lbl = "dostępny" if questions.get("herdr_available") else "niedostępny"
    lines = [f"PYTANIA ({total_pending})", *_limit_rows(rows, QUESTIONS_ROW_LIMIT, indent="  ")]
    lines.append(
        f"rozwiązane przez Planistę: {_int(questions, 'total_resolved_count')} "
        f"· czeka na Zarządcę: {_int(questions, 'total_pending_supervisor_count')} "
        f"· herdr: {herdr_lbl}"
    )
    return "\n".join(lines) + "\n"
