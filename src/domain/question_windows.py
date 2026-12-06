"""Klasyfikacja okna karty workera w stanie `blocked` i wyodrębnianie opcji pytania (AGP-108, AGP-187, AGP-202, AGP-221; czysta logika bez I/O).

Rodzaje okna:
- `question_tool` — narzędzie pytania `agy`: nad ostatnim blokiem opcji (kursor `❯` albo `>`, z pominięciem pustych wierszy)
  stoi `Question N/M: …`, a blok kończy się opcją `N. Write-in...` (tekst własny, pomiar DZ-46 M3, W2 i AGP-202);
- `free_text` — okno `AskUserQuestion` `claude` z opcją `Type something.` (warunek (i)) albo z jedną opcją pod
  separatorem `─` i znacznikiem `Type something.` nad nim (warunek (ii), pomiar AGP-108 M7);
- `options` — inne okno z numerowanymi opcjami (np. zgoda na narzędzie `claude`);
- `none` — brak numerowanych opcji na ekranie.
`Question N/M` dla M > 1 jest niezmierzone i traktowane jak bieżące pytanie `Question 1/1`.

Reguły tekstu pytania (AGP-221): `question_choices` zwraca pary `(numer, etykieta)` w kolejności numerów,
`question_option_numbers` zbiór ich numerów, a `is_yes_no_question` rozpoznaje monit tak/nie (`YES_NO_RE`).
"""
from __future__ import annotations

import re

# Odczyt Herdr liczy wiersze od dołu panelu razem z pustymi pod oknem; 200 to wartość zmierzona (AGP-202):
# `recent_unwrapped` daje cały ekran z historią, `visible` cały ekran; panel wyższy niż 200 wierszy poza zakresem.
SCREEN_READ_LINES = 200

_OPTION_LINE_RE = re.compile(r"^\s*(?:❯\s*)?[1-9]\.\s+\S")
_FREE_TEXT_OPTION_RE = re.compile(r"^\s*(?:❯\s*)?[1-9]\.\s+Type something\.\s*$")
_SEPARATOR_LINE_RE = re.compile(r"^\s*─+\s*$")
_TOOL_OPTION_LINE_RE = re.compile(r"^\s*(?:[❯>]\s*)?([1-9])\.\s+\S")
_WRITE_IN_OPTION_RE = re.compile(r"^\s*(?:[❯>]\s*)?([1-9])\.\s+Write-in\.\.\.\s*$")
_QUESTION_HEADER_RE = re.compile(r"^\s*Question\s+\d+/\d+:\s+\S")
_QUESTION_OPTION_RE = re.compile(r"^([1-9])\. (.*)$")
_OWN_TEXT_OPTIONS = frozenset({"Write-in...", "Type something.", "Chat about this"})
YES_NO_RE = re.compile(r"[\[(](?:y/n|tak/nie|t/n|yes/no)[\])]", re.IGNORECASE)


def _last_block_bounds(lines: list[str], option_re: re.Pattern[str]) -> tuple[int, int] | None:
    """Zakres `(start, end)` ostatniego na ekranie ciągłego bloku linii pasujących do `option_re` albo None."""
    idx = len(lines) - 1
    while idx >= 0 and not option_re.match(lines[idx]):
        idx -= 1
    if idx < 0:
        return None
    end = idx
    while idx >= 0 and option_re.match(lines[idx]):
        idx -= 1
    return idx + 1, end


def _has_marker_above_separator(lines: list[str], idx: int) -> bool:
    """Warunek (ii): bezpośrednio nad jednoelementowym blokiem stoją wyłącznie `─` i znacznik."""
    saw_sep = False
    while idx >= 0 and _SEPARATOR_LINE_RE.match(lines[idx]):
        saw_sep = True
        idx -= 1
    return saw_sep and idx >= 0 and bool(_FREE_TEXT_OPTION_RE.match(lines[idx]))


def write_in_option(screen: str) -> str | None:
    """Numer opcji `Write-in...` okna narzędzia pytania `agy` albo None, gdy ekran nie jest takim oknem."""
    lines = (screen or "").splitlines()
    bounds = _last_block_bounds(lines, _TOOL_OPTION_LINE_RE)
    if bounds is None:
        return None
    start, end = bounds
    match = _WRITE_IN_OPTION_RE.match(lines[end])
    if match is None:
        return None
    idx = start - 1
    while idx >= 0 and not lines[idx].strip():
        idx -= 1
    return match.group(1) if idx >= 0 and _QUESTION_HEADER_RE.match(lines[idx]) else None


def classify_blocked_screen(screen: str) -> str:
    """Klasyfikuje okno `blocked`: `question_tool`, `free_text` (warunek (i) lub (ii)), `options` albo `none`."""
    if write_in_option(screen) is not None:
        return "question_tool"
    lines = (screen or "").splitlines()
    bounds = _last_block_bounds(lines, _OPTION_LINE_RE)
    if bounds is None:
        return "none"
    start, end = bounds
    block = lines[start : end + 1]
    if any(_FREE_TEXT_OPTION_RE.match(line) for line in block):
        return "free_text"
    if len(block) == 1 and _has_marker_above_separator(lines, start - 1):
        return "free_text"
    return "options"


def max_option_number(screen: str) -> int | None:
    """Numer opcji z ostatniej linii ekranu pasującej do `_TOOL_OPTION_LINE_RE` albo `None`."""
    for line in reversed((screen or "").splitlines()):
        match = _TOOL_OPTION_LINE_RE.match(line)
        if match is not None:
            return int(match.group(1))
    return None


def question_choices(question: str) -> list[tuple[str, str]]:
    """Pary `(numer, etykieta)` opcji w kolejności numerów (≥ 2 linie `N. …`, bez opcji tekstu własnego; AGP-221)."""
    options: dict[str, str] = {}
    for line in (question or "").splitlines():
        match = _QUESTION_OPTION_RE.match(line.strip())
        if match is not None:
            options[match.group(1)] = match.group(2).strip()
    if len(options) < 2:
        return []
    return [
        (num, label)
        for num, label in sorted(options.items(), key=lambda item: int(item[0]))
        if label not in _OWN_TEXT_OPTIONS
    ]


def question_option_numbers(question: str) -> frozenset[str]:
    """Numery opcji do wyboru w tekście pytania (reguła `option_reply`: ≥ 2 linie `N. …`, bez opcji tekstu własnego)."""
    return frozenset(num for num, _label in question_choices(question))


def is_yes_no_question(question: str) -> bool:
    """Czy tekst pytania zawiera monit tak/nie (`YES_NO_RE`; AGP-221)."""
    return bool(YES_NO_RE.search(question or ""))
