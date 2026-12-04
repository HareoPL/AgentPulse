"""Czyste operacje na sekcji `## Odbiór`, dopisywaniu backlogu do płotu i znakowaniu wiersza backlogu (AGP-174).

Wszystkie funkcje są czystymi przekształceniami tekstu (bez operacji dyskowych).
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

_RECEIPT_HEADER_RE = re.compile(r"^## Odbiór\b[^\r\n]*", re.MULTILINE)
_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)

_FIELD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("zmieniono", re.compile(r"^-\s*zmieniono:\s*(.*)$", re.IGNORECASE)),
    ("zmierzono", re.compile(r"^-\s*zmierzono:\s*(.*)$", re.IGNORECASE)),
    ("nie_uruchomiono", re.compile(r"^-\s*nie[\s_]*uruchomiono:\s*(.*)$", re.IGNORECASE)),
    ("co_by_to_obaliło", re.compile(r"^-\s*co[\s_]*by[\s_]*to[\s_]*obali[łl]o:\s*(.*)$", re.IGNORECASE)),
)


@dataclass(frozen=True)
class TaskReceipt:
    """Niemutowalna sekcja Odbiór w płocie zadania."""

    zmieniono: str
    zmierzono: str
    nie_uruchomiono: str
    co_by_to_obaliło: str


CONTINUATION_INDENT = "  "
"""Wcięcie wierszy kontynuacji pola odbioru: w Markdown kolejne wiersze zostają w punkcie listy (AGP-195)."""

_LIST_MARKER_RE = re.compile(r"^(?:[-*+]|\d+[.)])(?:\s|$)")


def _format_receipt_field(label: str, value: str) -> str:
    """Pole `- <label>:` z wartością; wartość zaczynająca się listą — od nowej linii, cała z wcięciem."""
    lines = [line.rstrip() for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    if not lines:
        return f"- {label}:"
    lines[0] = lines[0].lstrip()
    if _LIST_MARKER_RE.match(lines[0]):
        head, rest = f"- {label}:", lines
    else:
        head, rest = f"- {label}: {lines[0]}", lines[1:]
    return "\n".join([head, *(CONTINUATION_INDENT + line if line else "" for line in rest)])


def format_odbiór_section(
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> str:
    """Formatuje sekcję Odbiór; wiersze kontynuacji pól z wcięciem `CONTINUATION_INDENT` (AGP-195)."""
    fields = (
        ("zmieniono", zmieniono),
        ("zmierzono", zmierzono),
        ("nie uruchomiono", nie_uruchomiono),
        ("co by to obaliło", co_by_to_obaliło),
    )
    body = "\n".join(_format_receipt_field(label, value) for label, value in fields)
    return f"## Odbiór (po zmianie, pisze człowiek)\n{body}\n"


def find_receipt_bounds(text: str) -> tuple[int, int] | None:
    """Zwraca (start, end) granic sekcji ## Odbiór w tekście płotu albo None (AGP-082)."""
    m_header = _RECEIPT_HEADER_RE.search(text)
    if not m_header:
        return None
    start = m_header.start()
    after_header = m_header.end()
    m_next = _SECTION_HEADER_RE.search(text, pos=after_header)
    end = m_next.start() if m_next else len(text)
    return start, end


def _match_receipt_field(stripped: str) -> tuple[str, str] | None:
    """Dopasowuje linię listy sekcji Odbiór do `(klucz_pola, pierwsza_wartość)`."""
    if not stripped.startswith("-"):
        return None
    for field_key, pat in _FIELD_PATTERNS:
        m = pat.match(stripped)
        if m:
            return field_key, m.group(1).strip()
    return None


def _strip_continuation_indent(line: str) -> str:
    """Wiersz kontynuacji traci najwyżej `CONTINUATION_INDENT` spacji; głębsze wcięcie (lista) zostaje."""
    if not line.strip():
        return ""
    spaces = len(line) - len(line.lstrip(" "))
    return line[min(spaces, len(CONTINUATION_INDENT)):]


def extract_receipt(text: str) -> dict[str, str]:
    """Ekstrahuje pola sekcji `## Odbiór` z płotu zadania (pełna obsługa pól wielowierszowych wg AGP-082)."""
    receipt: dict[str, str] = {
        "zmieniono": "",
        "zmierzono": "",
        "nie_uruchomiono": "",
        "co_by_to_obaliło": "",
    }
    bounds = find_receipt_bounds(text)
    if not bounds:
        return receipt

    m_header = _RECEIPT_HEADER_RE.search(text)
    assert m_header is not None
    body_text = text[m_header.end():bounds[1]]
    cleaned_body = re.sub(r"<!--.*?-->", "", body_text, flags=re.DOTALL)

    field_lines: dict[str, list[str]] = {k: [] for k in receipt}
    current_field: str | None = None

    for raw_line in cleaned_body.splitlines():
        matched = _match_receipt_field(raw_line.strip())
        if matched is not None:
            current_field, first_val = matched
            if first_val:
                field_lines[current_field].append(first_val)
        elif current_field is not None:
            field_lines[current_field].append(_strip_continuation_indent(raw_line))

    return {k: "\n".join(lines).strip() for k, lines in field_lines.items()}


_extract_receipt = extract_receipt


def is_receipt_filled(receipt: Mapping[str, str]) -> bool:
    """Zwraca `True`, gdy sekcja Odbiór ma wypełnione pola `zmieniono` i `zmierzono` (≥ 5 znaków)."""
    return len(receipt["zmieniono"]) >= 5 and len(receipt["zmierzono"]) >= 5


def insert_backlog_in_fence_text(text: str) -> str | None:
    """Dopisuje `docs/plans/backlog\\.md` pod `## Dozwolone ścieżki`, albo zwraca `None` bez zmian."""
    if re.search(r"-\s*`[^`]*backlog[^`]*`", text):
        return None
    m = re.search(r"^## Dozwolone ścieżki\s*$", text, re.MULTILINE)
    if not m:
        return None
    insert_pos = m.end()
    return text[:insert_pos] + "\n- `docs/plans/backlog\\.md`" + text[insert_pos:]


def replace_receipt_section_text(text: str, new_section: str) -> str:
    """Podmienia istniejącą sekcję `## Odbiór` w tekście płotu albo dopisuje ją na końcu."""
    bounds = find_receipt_bounds(text)
    if not bounds:
        return text.rstrip() + "\n\n" + new_section.rstrip() + "\n"
    start, end = bounds
    rest = text[end:].lstrip("\r\n")
    if rest:
        return text[:start].rstrip() + "\n\n" + new_section.rstrip() + "\n\n" + rest
    return text[:start].rstrip() + "\n\n" + new_section.rstrip() + "\n"


def _update_backlog_line(line: str, ticket_re: re.Pattern[str], badge: str) -> tuple[str, bool]:
    """Aktualizuje czwartą kolumnę pasującego wiersza backlogu o znacznik zamknięcia."""
    if "|" not in line or not ticket_re.search(line):
        return line, False
    parts = line.split("|")
    if len(parts) < 5:
        return line, False
    crit = parts[4].strip()
    if "**ZAMKNIĘT" in crit.upper():
        new_crit = re.sub(
            r"\*\*ZAMKNIĘT[^*]*\*\*(?:\s*\(commit\s+[0-9a-fA-F]+\))?",
            badge,
            crit,
            flags=re.IGNORECASE,
        )
    else:
        new_crit = f"{badge} — {crit}"
    parts[4] = f" {new_crit} "
    return "|".join(parts), True


def mark_backlog_ticket_closed_text(
    text: str,
    ticket: str,
    date_str: str,
    commit_sha: str | None = None,
) -> tuple[str, bool]:
    """Dopisuje lub aktualizuje znacznik `**ZAMKNIĘTY YYYY-MM-DD**` w wierszu ticketu backlogu."""
    badge = f"**ZAMKNIĘTY {date_str}** (commit {commit_sha})" if commit_sha else f"**ZAMKNIĘTY {date_str}**"
    ticket_re = re.compile(rf"\|\s*`?{re.escape(ticket)}`?\s*\|")
    updated = False
    new_lines: list[str] = []
    for line in text.splitlines():
        new_line, changed = _update_backlog_line(line, ticket_re, badge)
        if changed:
            updated = True
        new_lines.append(new_line)
    if not updated:
        return text, False
    return "\n".join(new_lines) + "\n", True
