"""Parsowanie pola „Wymaga” w płotach zadań (`docs/tasks/KLUCZ-NNN.md`) — czyste funkcje (AGP-063).

Reguła kanonu: linia `> **Wymaga:**` zawiera wyłącznie identyfikatory oddzielone przecinkami albo `brak`.
Płoty pisane przed tą regułą mają w linii objaśnienia (nawiasy, komentarz po `;` lub myślniku), które nie mogą
tworzyć fałszywych blokad. Problemy z polem trafiają do `warnings`, żeby karta zadania pokazała ich przyczynę
zamiast cichej, wiecznej blokady.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

TICKET_RE = re.compile(r"\b([A-Z][A-Z0-9]+-\d+)\b")
_REQUIRES_LINE_RE = re.compile(r"^[ \t]*>\s*\*\*Wymaga:\*\*[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
_TITLE_TICKET_RE = re.compile(r"^#[ \t]+([A-Z][A-Z0-9]+-\d+)\b", re.MULTILINE)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_UNCLOSED_COMMENT_RE = re.compile(r"<!--.*$")
_INNER_BRACKETS_RE = re.compile(r"\([^()]*\)|\[[^\[\]]*\]")
_UNCLOSED_BRACKET_RE = re.compile(r"[(\[].*$")
_COMMENT_SEPARATOR_RE = re.compile(r";| — | – ")
_NO_DEPENDENCY_RE = re.compile(r"^(?:brak|none|n/a|-)(?=$|[\s(\[;,—–])", re.IGNORECASE)

WARNING_EXPLANATION_IDS = "pominięto identyfikatory w objaśnieniu: {tickets}"
WARNING_SELF_REFERENCE = "pole Wymaga wskazuje samo zadanie"
WARNING_UNKNOWN_TICKET = "nie znaleziono {ticket} w tym repozytorium"


@dataclass(frozen=True)
class DependencyParse:
    """Wynik parsowania pola „Wymaga”: rzeczywiste zależności i ostrzeżenia dla karty zadania."""

    tickets: list[str]
    warnings: list[str]


def _unique(items: Iterable[str]) -> list[str]:
    """Zwraca elementy bez powtórzeń z zachowaniem kolejności pierwszego wystąpienia."""
    return list(dict.fromkeys(items))


def _strip_brackets(value: str) -> tuple[str, list[str]]:
    """Usuwa treść w nawiasach `(...)` i `[...]` (także zagnieżdżoną i niedomkniętą).

    Zwraca wartość bez objaśnień oraz identyfikatory, które w nich były.
    """
    skipped: list[str] = []
    previous = None
    while previous != value:
        previous = value
        for match in _INNER_BRACKETS_RE.finditer(value):
            skipped.extend(TICKET_RE.findall(match.group(0)))
        value = _INNER_BRACKETS_RE.sub(" ", value)
    unclosed = _UNCLOSED_BRACKET_RE.search(value)
    if unclosed:
        skipped.extend(TICKET_RE.findall(unclosed.group(0)))
        value = value[: unclosed.start()]
    return value, skipped


def find_own_ticket(text: str) -> str | None:
    """Zwraca numer zadania z tytułu płotu `# KLUCZ-NNN — …` albo None."""
    match = _TITLE_TICKET_RE.search(text)
    return match.group(1) if match else None


def parse_dependencies(text: str, own_ticket: str | None = None) -> DependencyParse:
    """Parsuje linię `> **Wymaga:**` płotu zadania.

    Kolejność: komentarze `<!-- -->` → treść w nawiasach (identyfikatory z niej dają ostrzeżenie) → obcięcie
    na pierwszym `;`, ` — ` lub ` – ` → `brak`/`none`/`-`/`n/a` na początku → identyfikatory bez powtórzeń.
    Numer własnego zadania (z `own_ticket` albo z tytułu) jest pomijany z ostrzeżeniem o samoodwołaniu.
    """
    match = _REQUIRES_LINE_RE.search(text)
    if not match:
        return DependencyParse(tickets=[], warnings=[])
    value = _HTML_COMMENT_RE.sub(" ", match.group(1))
    value = _UNCLOSED_COMMENT_RE.sub("", value).strip()
    if not value or _NO_DEPENDENCY_RE.match(value):
        return DependencyParse(tickets=[], warnings=[])

    own = own_ticket or find_own_ticket(text)
    is_self_referenced = own is not None and own in TICKET_RE.findall(value)

    value, skipped = _strip_brackets(value)
    value = _COMMENT_SEPARATOR_RE.split(value, maxsplit=1)[0]
    tickets = [t for t in _unique(TICKET_RE.findall(value)) if t != own]

    warnings: list[str] = []
    skipped_reported = [t for t in _unique(skipped) if t != own]
    if skipped_reported:
        warnings.append(WARNING_EXPLANATION_IDS.format(tickets=", ".join(skipped_reported)))
    if is_self_referenced:
        warnings.append(WARNING_SELF_REFERENCE)
    return DependencyParse(tickets=tickets, warnings=warnings)


def unknown_dependency_warnings(depends_on: Iterable[str], known_tickets: Iterable[str]) -> list[str]:
    """Ostrzeżenia o zależnościach spoza zbioru zadań repozytorium (płoty + backlog).

    Zadanie z taką zależnością pozostaje zablokowane (zachowanie bezpieczne) — ostrzeżenie pokazuje powód.
    """
    known = set(known_tickets)
    return [WARNING_UNKNOWN_TICKET.format(ticket=dep) for dep in _unique(depends_on) if dep not in known]
