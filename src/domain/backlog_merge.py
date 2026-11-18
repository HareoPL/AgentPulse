"""Czysta logika dwustronnego i trójstronnego scalania zawartości backlogu (AGP-125).

Moduł warstwy domenowej bez I/O i zależności zewnętrznych: podział tekstu na blok nagłówka,
wiersze tabeli ticketów oraz blok stopki, a także reguły scalania trójstronnego
(`ours`, `theirs`, `ancestor`) i zgodnościowego scalania dwustronnego.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from src.domain.backlog_row import CLOSED_MARKER, is_closed_row

TICKET_ROW_RE = re.compile(r"^\s*\|\s*`?([A-Z][A-Z0-9]+-\d+)`?\s*\|")
HEADER_CONFLICT_KEY = "naglowek"
FOOTER_CONFLICT_KEY = "stopka"


class BacklogMergeConflict(RuntimeError):
    """Wyjątek rzucany przy nierozwiązywalnym konflikcie scalania backlogu."""

    def __init__(self, conflicts: tuple[str, ...] | list[str], message: str = "") -> None:
        self.conflicts: tuple[str, ...] = tuple(conflicts)
        msg = message or f"Konflikt scalania backlogu dla pozycji: {', '.join(self.conflicts)}"
        super().__init__(msg)


@dataclass(frozen=True)
class BacklogMergeResult:
    """Wynik trójstronnego scalenia backlogu: tekst wynikowy albo lista pozycji w konflikcie."""

    text: str | None
    conflicts: tuple[str, ...] = ()

    @property
    def has_conflicts(self) -> bool:
        """Zwraca `True`, gdy scalenie wykryło co najmniej jeden konflikt."""
        return bool(self.conflicts)


@dataclass(frozen=True)
class _ParsedBacklog:
    """Strukturalna reprezentacja dokumentu backlogu po podziale na bloki i wiersze ticketów."""

    header_lines: tuple[str, ...]
    rows: dict[str, str]
    order: tuple[str, ...]
    trailing: str

    @property
    def header(self) -> str:
        return "\n".join(self.header_lines)


def _parse_backlog(text: str) -> _ParsedBacklog:
    """Dzieli tekst backlogu na nagłówek przed tabelą, wiersze ticketów i blok po tabeli."""
    header_lines: list[str] = []
    rows: dict[str, str] = {}
    order: list[str] = []
    trailing_lines: list[str] = []
    in_table = False

    for line in (text or "").splitlines():
        match = TICKET_ROW_RE.match(line)
        if match:
            in_table = True
            ticket = match.group(1)
            if ticket not in rows:
                order.append(ticket)
            rows[ticket] = line
        elif not in_table:
            header_lines.append(line)
        else:
            trailing_lines.append(line)

    return _ParsedBacklog(
        header_lines=tuple(header_lines),
        rows=rows,
        order=tuple(order),
        trailing="\n".join(trailing_lines).strip(),
    )


def _has_closed_marker(row: str) -> bool:
    return is_closed_row(row)


def _resolve_closed_conflict(ours_row: str, theirs_row: str) -> str | None:
    """Zwraca wiersz z wyłącznym znacznikiem `**ZAMKNIĘT` albo `None` przy braku rozstrzygnięcia."""
    ours_closed = _has_closed_marker(ours_row)
    theirs_closed = _has_closed_marker(theirs_row)
    if theirs_closed and not ours_closed:
        return theirs_row
    if ours_closed and not theirs_closed:
        return ours_row
    return None


def _ordered_tickets(base_doc: _ParsedBacklog, task_doc: _ParsedBacklog) -> list[str]:
    """Kolejność ticketów: najpierw z bazy (`ours`), potem nowe z `theirs`."""
    seen = set(base_doc.order)
    return list(base_doc.order) + [ticket for ticket in task_doc.order if ticket not in seen]


def _render_backlog(header: str, rows: list[str], trailing: str) -> str:
    """Składa scalone bloki nagłówka, wierszy tabeli i stopki w tekst kończący się jednym `\\n`."""
    table_part = "\n".join(rows)
    parts = [part for part in (header, table_part, trailing) if part]
    if not parts:
        return ""
    return "\n".join(parts).strip() + "\n"


def _merge_row_two_way(base_row: str | None, task_row: str | None) -> str | None:
    """Reguła dwustronnego scalania pojedynczego wiersza (zgodność z AGP-026)."""
    if base_row is None:
        return task_row
    if task_row is None or base_row == task_row:
        return base_row
    chosen = _resolve_closed_conflict(base_row, task_row)
    return chosen if chosen is not None else task_row


def merge_backlog_two_way(base_text: str, task_text: str) -> str:
    """Semantycznie scala zawartość backlogu z dwóch wersji bez wspólnego przodka (AGP-026)."""
    if not (base_text or "").strip():
        return task_text or ""
    if not (task_text or "").strip():
        return base_text or ""

    base_doc = _parse_backlog(base_text)
    task_doc = _parse_backlog(task_text)
    merged_rows = [
        row
        for ticket in _ordered_tickets(base_doc, task_doc)
        if (row := _merge_row_two_way(base_doc.rows.get(ticket), task_doc.rows.get(ticket))) is not None
    ]
    header = base_doc.header if base_doc.header_lines else "\n".join(task_text.splitlines()[:6])
    return _render_backlog(header, merged_rows, base_doc.trailing)


def _merge_block_three_way(ours: str, theirs: str, ancestor: str) -> tuple[str | None, bool]:
    """Scala blok nagłówka lub stopki regułą trójstronną; zwraca `(tekst, czy_konflikt)`."""
    if ours == theirs or theirs == ancestor:
        return ours, False
    if ours == ancestor:
        return theirs, False
    return None, True


def _merge_new_row(ours_row: str | None, theirs_row: str | None) -> tuple[str | None, bool]:
    """Scala wiersz nieobecny u wspólnego przodka (dodany po jednej albo obu stronach)."""
    if ours_row is None:
        return theirs_row, False
    if theirs_row is None:
        return ours_row, False
    chosen = _resolve_closed_conflict(ours_row, theirs_row)
    if chosen is None:
        return None, True
    return chosen, False


def _merge_row_three_way(
    ours_row: str | None,
    theirs_row: str | None,
    ancestor_row: str | None,
) -> tuple[str | None, bool]:
    """Scala pojedynczy wiersz ticketu trójstronnie; zwraca `(wiersz_lub_None, czy_konflikt)`."""
    if ours_row == theirs_row:
        return ours_row, False
    if ancestor_row is None:
        return _merge_new_row(ours_row, theirs_row)
    if theirs_row == ancestor_row:
        return ours_row, False
    if ours_row == ancestor_row:
        return theirs_row, False
    if ours_row is None or theirs_row is None:
        return None, True
    chosen = _resolve_closed_conflict(ours_row, theirs_row)
    if chosen is None:
        return None, True
    return chosen, False


def _merge_rows_three_way(
    ours_doc: _ParsedBacklog,
    theirs_doc: _ParsedBacklog,
    ancestor_doc: _ParsedBacklog,
) -> tuple[list[str], list[str]]:
    """Scala wszystkie wiersze ticketów trójstronnie; zwraca `(wiersze, tickety_w_konflikcie)`."""
    merged_rows: list[str] = []
    conflicts: list[str] = []
    for ticket in _ordered_tickets(ours_doc, theirs_doc):
        row, is_conflict = _merge_row_three_way(
            ours_doc.rows.get(ticket),
            theirs_doc.rows.get(ticket),
            ancestor_doc.rows.get(ticket),
        )
        if is_conflict:
            conflicts.append(ticket)
        elif row is not None:
            merged_rows.append(row)
    return merged_rows, conflicts


def merge_backlog_three_way(ours: str, theirs: str, ancestor: str) -> BacklogMergeResult:
    """Scala trójstronnie tekst backlogu; przy konflikcie zwraca `text=None` i listę pozycji."""
    ours_doc = _parse_backlog(ours)
    theirs_doc = _parse_backlog(theirs)
    ancestor_doc = _parse_backlog(ancestor)

    conflicts: list[str] = []
    header, header_conflict = _merge_block_three_way(ours_doc.header, theirs_doc.header, ancestor_doc.header)
    if header_conflict:
        conflicts.append(HEADER_CONFLICT_KEY)

    merged_rows, row_conflicts = _merge_rows_three_way(ours_doc, theirs_doc, ancestor_doc)
    conflicts.extend(row_conflicts)

    trailing, trailing_conflict = _merge_block_three_way(ours_doc.trailing, theirs_doc.trailing, ancestor_doc.trailing)
    if trailing_conflict:
        conflicts.append(FOOTER_CONFLICT_KEY)

    if conflicts:
        return BacklogMergeResult(text=None, conflicts=tuple(conflicts))
    return BacklogMergeResult(text=_render_backlog(header or "", merged_rows, trailing or ""))
