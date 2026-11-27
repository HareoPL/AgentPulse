"""Czysta logika domenowa parsowania tabeli zadań z `docs/plans/backlog.md` (AGP-174)."""
from __future__ import annotations

import re
from typing import Any

from src.domain.backlog_row import is_closed_row

_HEADER_TOKENS: frozenset[str] = frozenset({"ticket", "ticket id", "zadanie", "klucz"})
_SEPARATOR_CHARS: frozenset[str] = frozenset("-: |")
_TICKET_RE = re.compile(r"([A-Z][A-Z0-9]+-\d+)")


def _parse_backlog_row(line: str) -> dict[str, Any] | None:
    """Parsuje pojedynczy wiersz tabeli markdown backlogu do słownika zadania albo zwraca `None`."""
    line_str = line.strip()
    if not line_str.startswith("|"):
        return None
    cols = [c for p in line_str.split("|") if (c := p.strip()) != ""]
    if len(cols) < 2:
        return None
    raw_ticket = cols[0].strip("`* ")
    if raw_ticket.lower() in _HEADER_TOKENS or set(raw_ticket) <= _SEPARATOR_CHARS:
        return None
    m_ticket = _TICKET_RE.search(raw_ticket)
    if not m_ticket:
        return None
    ticket = m_ticket.group(1)
    title = cols[1].strip("`* ") or ticket
    return {
        "ticket": ticket,
        "title": title,
        "is_closed": is_closed_row(line_str),
    }


def parse_backlog_tasks(backlog_text: str) -> dict[str, dict[str, Any]]:
    """Ekstrahuje wiersze zadań z tabeli markdown w docs/plans/backlog.md."""
    backlog_tasks: dict[str, dict[str, Any]] = {}
    for line in backlog_text.splitlines():
        entry = _parse_backlog_row(line)
        if entry is not None:
            backlog_tasks[entry["ticket"]] = entry
    return backlog_tasks
