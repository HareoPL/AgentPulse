"""Tokeny oczyszczonego kodu JS / C, pary nawiasów i hierarchia definicji (nazwy kwalifikowane).

Wspólne dla przybliżonych metryk JS, C i powłoki: definicja to zakres indeksów tokenów, a nazwa
kwalifikowana powstaje z zawierania zakresów (``Klasa.metoda``, ``zewnetrzna.wewnetrzna``).
"""

from __future__ import annotations

import bisect
import re
from dataclasses import dataclass
from typing import Dict, Iterator, List, Optional, Sequence, Tuple

TOKEN_RE = re.compile(
    r"#?[A-Za-z_$][\w$]*|\d[\w.]*|=>|&&=|\|\|=|\?\?=|&&|\|\||\?\?|\?\.(?!\d)|\.\.\.|->|\S"
)
OPENERS = {"(": ")", "{": "}", "[": "]"}
CLOSERS = {")": "(", "}": "{", "]": "["}
ANON_TEMPLATE = "<anon>@{line}"


@dataclass(frozen=True)
class Token:
    text: str
    line: int


@dataclass
class Definition:
    """Funkcja albo klasa: ``head`` .. ``end`` to indeksy tokenów (włącznie), ``body`` — początek ciała."""

    name: str
    head: int
    body: int
    end: int
    params: Optional[int]
    is_function: bool = True


def line_index(text: str) -> List[int]:
    return [pos for pos, char in enumerate(text) if char == "\n"]


def line_of(newlines: Sequence[int], pos: int) -> int:
    return bisect.bisect_left(newlines, pos) + 1


def tokenize(text: str) -> List[Token]:
    newlines = line_index(text)
    return [Token(m.group(0), line_of(newlines, m.start())) for m in TOKEN_RE.finditer(text)]


def bracket_pairs(tokens: Sequence[Token]) -> Tuple[Dict[int, int], Dict[int, int]]:
    """Pary nawiasów ``(`` ``{`` ``[``: otwierający → zamykający i odwrotnie; niesparowane pominięte."""
    pairs: Dict[int, int] = {}
    stack: List[int] = []
    for index, token in enumerate(tokens):
        if token.text in OPENERS:
            stack.append(index)
        elif token.text in CLOSERS and stack and tokens[stack[-1]].text == CLOSERS[token.text]:
            pairs[stack.pop()] = index
    return pairs, {close: open_ for open_, close in pairs.items()}


def text_at(tokens: Sequence[Token], index: int) -> str:
    return tokens[index].text if 0 <= index < len(tokens) else ""


def qualify(definitions: Sequence[Definition]) -> List[Tuple[Definition, str]]:
    """Nazwy kwalifikowane z zawierania zakresów, w kolejności początku definicji."""
    ordered = sorted(definitions, key=lambda item: (item.head, -item.end))
    stack: List[Tuple[Definition, str]] = []
    result: List[Tuple[Definition, str]] = []
    for definition in ordered:
        while stack and stack[-1][0].end < definition.head:
            stack.pop()
        prefix = stack[-1][1] + "." if stack else ""
        entry = (definition, prefix + definition.name)
        result.append(entry)
        stack.append(entry)
    return result


def own_indices(definition: Definition, definitions: Sequence[Definition]) -> Iterator[int]:
    """Indeksy tokenów ciała definicji bez funkcji zagnieżdżonych (liczonych osobno)."""
    nested = sorted(
        (other.head, other.end) for other in definitions
        if other.is_function and other is not definition and definition.head < other.head <= definition.end
    )
    index = definition.body
    for start, end in nested:
        if end < index:
            continue
        yield from range(index, min(start, definition.end + 1))
        index = max(index, end + 1)
    yield from range(index, definition.end + 1)


def count_top_level_items(tokens: Sequence[Token], open_index: int, close_index: int) -> int:
    """Liczba elementów listy między nawiasami: przecinki na poziomie 0 (+1), pusta lista = 0."""
    inner = tokens[open_index + 1:close_index]
    if not inner:
        return 0
    depth = 0
    commas = 0
    for token in inner:
        depth += 1 if token.text in OPENERS else -1 if token.text in CLOSERS else 0
        commas += int(token.text == "," and depth == 0)
    trailing = int(inner[-1].text == ",")
    return commas + 1 - trailing
