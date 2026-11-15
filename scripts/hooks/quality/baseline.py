"""Lista startowa i stopki ``Wyjątek-jakości:`` (format ustala płot SB-020).

Lista startowa — plik tekstowy: jedna pozycja na linię, ``ścieżka`` albo ``ścieżka::nazwa_kwalifikowana``;
linia zaczynająca się od ``#`` = komentarz, puste linie pomijane. Stopka:
``Wyjątek-jakości: <ścieżka>[::<nazwa_kwalifikowana>] — <powód>`` (wiele, jedna na linię, powód niepusty).
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

TRAILER_RE = re.compile(r"^Wyjątek-jakości:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
TRAILER_BODY_RE = re.compile(r"^(?P<target>\S+)(?:\s+(?:—|–|--|-)(?:\s+(?P<reason>.*))?)?$")
HEADER = "# Lista startowa check_quality: pozycje ponad progiem ostrzeżenia (--write-baseline)"


def normalize_entry(entry: str) -> str:
    entry = entry.strip()
    return entry[2:] if entry.startswith("./") else entry


def parse_list(text: Optional[str]) -> List[str]:
    """Pozycje listy startowej w kolejności pliku (bez komentarzy i pustych linii)."""
    if text is None:
        return []
    entries = []
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            entries.append(normalize_entry(line))
    return entries


@dataclass
class Exceptions:
    """Poprawne wyjątki (pozycja → powód) i stopki odrzucone (pozycja albo surowy tekst → problem)."""

    valid: Dict[str, str] = field(default_factory=dict)
    invalid: Dict[str, str] = field(default_factory=dict)


def parse_exceptions(message: Optional[str]) -> Exceptions:
    result = Exceptions()
    for match in TRAILER_RE.finditer(message or ""):
        body = TRAILER_BODY_RE.match(match.group(1))
        if body is None:
            result.invalid[match.group(1) or "(pusta stopka)"] = "stopka niezgodna z formatem <pozycja> — <powód>"
            continue
        target = normalize_entry(body.group("target"))
        reason = (body.group("reason") or "").strip()
        if reason:
            result.valid[target] = reason
        else:
            result.invalid[target] = "stopka Wyjątek-jakości: bez powodu (wymagane: <pozycja> — <powód>)"
    return result


def render_list(entries: Iterable[str]) -> str:
    lines = [HEADER, *sorted(set(entries))]
    return "\n".join(lines) + "\n"


def write_list_atomic(path: str, entries: Iterable[str]) -> int:
    """Zapis listy przez plik ``.tmp`` + ``fsync`` + ``os.replace``; zwraca liczbę pozycji."""
    content = render_list(entries)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)
    return content.count("\n") - 1
