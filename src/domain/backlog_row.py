"""Czysta logika odczytu kolumny statusu i rozpoznawania zamknięcia w wierszu backlogu (AGP-129)."""
from __future__ import annotations

import re

CLOSED_MARKER = "**ZAMKNIĘT"


def status_cell(row: str) -> str:
    """Zwraca zawartość czwartej kolumny wiersza tabeli markdown albo pusty napis."""
    stripped = row.lstrip()
    if not stripped.startswith("|"):
        return ""
    parts = stripped.split("|")
    if len(parts) <= 4:
        return ""
    return parts[4].strip()


def is_closed_row(row: str) -> bool:
    """Zwraca `True`, gdy komórka statusu wiersza zaczyna się od znacznika `**ZAMKNIĘT`."""
    return status_cell(row).lstrip().upper().startswith(CLOSED_MARKER)


def is_ticket_closed(backlog_text: str, ticket: str) -> bool:
    """Zwraca `True`, gdy którykolwiek wiersz `ticket` w backlogu ma zamkniętą komórkę statusu."""
    if not backlog_text or not ticket:
        return False
    row_re = re.compile(rf"^\s*\|\s*`?{re.escape(ticket)}`?\s*\|")
    return any(is_closed_row(line) for line in backlog_text.splitlines() if row_re.search(line))
