"""Czysta logika domenowa odczytu nagłówka i sekcji `## Dozwolone ścieżki` z płotów zadań (AGP-174)."""
from __future__ import annotations

import re
from collections.abc import Sequence

_HEADER_TICKET_RE = re.compile(r"(AGP-\d+|[A-Z][A-Z0-9]+-\d+)")


def parse_fence_header(lines: Sequence[str], fallback_ticket: str) -> tuple[str, str]:
    """Ekstrahuje parę `(ticket, title)` z pierwszej linii pliku płotu zadania."""
    header = lines[0] if lines else ""
    m_ticket = _HEADER_TICKET_RE.search(header)
    ticket = m_ticket.group(1) if m_ticket else fallback_ticket
    title = header
    if "—" in header:
        title = header.split("—", 1)[1].strip()
    elif "-" in header:
        title = header.split("-", 1)[1].strip()
    return ticket, title


def extract_allowed_paths(lines: Sequence[str]) -> list[str]:
    """Ekstrahuje pozycje sekcji `## Dozwolone ścieżki` zgodnie z bramką `commit-msg`."""
    allowed_paths: list[str] = []
    in_fence = False
    for line in lines:
        if line.startswith("## Dozwolone ścieżki"):
            in_fence = True
        elif in_fence and line.startswith("## "):
            in_fence = False
        elif in_fence and line.startswith("- `"):
            if entry := line[3:].split("`", 1)[0]:
                allowed_paths.append(entry)
    return allowed_paths
