"""Parser frontmattera ``SKILL.md``: podzbiór YAML 1.1 bez zależności spoza biblioteki standardowej.

Obsługuje skalary jednoliniowe (zwykłe i w cudzysłowach ``'...'`` / ``"..."``), skalary blokowe ``>``, ``>-``,
``|``, ``|-``, mapy zagnieżdżone wcięciem, listy ``- element`` i komentarze ``#``. Zwykłym skalarom nadaje rodzaj
tak, jak parser YAML 1.1 (``2026-10-16`` to data, ``1.0`` liczba, ``true`` boolean) — walidator blokuje je tam,
gdzie specyfikacja wymaga napisu. Konstrukcje spoza podzbioru są błędem składni (ustalenie ``BLOCK``), nie zgadywaniem.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .model import (
    KIND_BOOL,
    KIND_DATE,
    KIND_FLOW,
    KIND_NULL,
    KIND_NUMBER,
    KIND_STR,
    FrontMatter,
    Node,
    Scalar,
)

FENCE = "---"
BLOCK_HEADERS = (">", ">-", "|", "|-")
KEY_RE = re.compile(r"^( *)([A-Za-z0-9_][A-Za-z0-9_.-]*):(?:[ \t]+(.*))?$")
DATE_RE = re.compile(r"^\d{4}-\d{1,2}-\d{1,2}([Tt ].*)?$")
NUMBER_RE = re.compile(r"^[-+]?(\d[\d_]*(\.\d*)?|\.\d+)([eE][-+]?\d+)?$|^0x[0-9A-Fa-f]+$")
BOOL_WORDS = {"true", "false", "yes", "no", "on", "off", "y", "n"}
NULL_WORDS = {"null", "~", ""}
PLAIN_COMMENT_RE = re.compile(r"[ \t]+#.*$")
RESERVED_START = "@`&*!%"
# Numer linii pliku: linia 1 to otwierające ``---``, więc linia frontmattera o indeksie i leży w linii i + 2.
LINE_OFFSET = 2


def classify_plain(text: str) -> Scalar:
    """Rodzaj zwykłego (niecytowanego) skalara wg rozpoznawania typów YAML 1.1."""
    lowered = text.lower()
    if lowered in NULL_WORDS:
        return Scalar(text, KIND_NULL)
    if lowered in BOOL_WORDS:
        return Scalar(text, KIND_BOOL)
    if DATE_RE.match(text):
        return Scalar(text, KIND_DATE)
    if NUMBER_RE.match(text):
        return Scalar(text, KIND_NUMBER)
    if text.startswith(("[", "{")):
        return Scalar(text, KIND_FLOW)
    return Scalar(text, KIND_STR)


def _unquote(raw: str) -> Optional[str]:
    """Treść jednoliniowego skalara w cudzysłowie albo ``None``, gdy cudzysłów nie zamyka się w tej linii."""
    quote = raw[0]
    match = re.match(r"^'((?:[^']|'')*)'" if quote == "'" else r'^"((?:[^"\\]|\\.)*)"', raw)
    if match is None or PLAIN_COMMENT_RE.sub("", raw[match.end():]).strip():
        return None
    inner = match.group(1)
    if quote == "'":
        return inner.replace("''", "'")
    escapes = {"\\n": "\n", "\\t": "\t", '\\"': '"', "\\\\": "\\", "\\/": "/"}
    return re.sub(r"\\.", lambda m: escapes.get(m.group(0), m.group(0)), inner)


def _fold(lines: List[str], header: str) -> str:
    """Składa skalar blokowy: ``|`` zachowuje podziały linii, ``>`` łączy je spacją (pusta linia = podział)."""
    if header.startswith("|"):
        text = "\n".join(lines)
    else:
        parts: List[str] = []
        for line in lines:
            if not line:
                parts.append("\n")
            elif parts and not parts[-1].endswith("\n"):
                parts.append(" " + line)
            else:
                parts.append(line)
        text = "".join(parts)
    text = text.rstrip("\n")
    return text if header.endswith("-") or not text else text + "\n"


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _ends_block(line: str, indent: int) -> bool:
    """Niepusta linia o wcięciu nie większym niż klucz kończy skalar blokowy."""
    return bool(line.strip()) and _indent(line) <= indent


def _dedent(lines: List[str]) -> List[str]:
    """Linie skalara blokowego bez wspólnego wcięcia i bez końcowych pustych linii."""
    while lines and not lines[-1].strip():
        lines = lines[:-1]
    widths = [_indent(line) for line in lines if line.strip()]
    cut = min(widths) if widths else 0
    return [line[cut:] if line.strip() else "" for line in lines]


def _is_skippable(line: str) -> bool:
    stripped = line.strip()
    return not stripped or stripped.startswith("#")


class _Reader:
    """Czytnik linii frontmattera z błędami w postaci ``linia N: opis``."""

    def __init__(self, lines: List[str]) -> None:
        self.lines = lines
        self.pos = 0
        self.errors: List[str] = []

    def error(self, index: int, message: str) -> None:
        self.errors.append(f"linia {index + LINE_OFFSET}: {message}")

    def next_content(self) -> Optional[int]:
        index = self.pos
        while index < len(self.lines) and _is_skippable(self.lines[index]):
            index += 1
        return index if index < len(self.lines) else None

    def mapping(self, indent: int) -> Dict[str, Node]:
        result: Dict[str, Node] = {}
        index = self.next_content()
        while index is not None:
            self.pos = index
            line = self.lines[index]
            if _indent(line) < indent:
                break
            match = KEY_RE.match(line)
            if _indent(line) > indent or match is None:
                self.error(self.pos, f"nieobsługiwana składnia albo nieoczekiwane wcięcie: {line.strip()[:60]!r}")
                self.pos += 1
            else:
                self.add_entry(result, match, indent)
            index = self.next_content()
        return result

    def add_entry(self, result: Dict[str, Node], match: "re.Match[str]", indent: int) -> None:
        key = match.group(2)
        if key in result:
            self.error(self.pos, f"zdublowany klucz {key!r}")
        self.pos += 1
        result[key] = self.value((match.group(3) or "").strip(), indent)

    def value(self, raw: str, indent: int) -> Node:
        if raw in BLOCK_HEADERS:
            return Scalar(self.block_scalar(raw, indent))
        if raw.startswith(("'", '"')):
            return self.quoted(raw)
        plain = PLAIN_COMMENT_RE.sub("", raw).strip()
        if not plain:
            return self.nested(indent)
        return self.plain(plain)

    def quoted(self, raw: str) -> Scalar:
        text = _unquote(raw)
        if text is None:
            self.error(self.pos - 1, "cudzysłów nie zamyka się w tej samej linii (obsługiwane są skalary jednoliniowe)")
            return Scalar(raw)
        return Scalar(text)

    def plain(self, text: str) -> Scalar:
        if text[0] in RESERVED_START:
            self.error(self.pos - 1, f"niecytowana wartość zaczyna się od znaku specjalnego YAML {text[0]!r}")
        elif ": " in text:
            self.error(self.pos - 1, "niecytowana wartość zawiera ': ' (w YAML to błąd składni) — ujmij ją w cudzysłów")
        return classify_plain(text)

    def nested(self, indent: int) -> Node:
        index = self.next_content()
        if index is None or _indent(self.lines[index]) <= indent:
            return Scalar("", KIND_NULL)
        self.pos = index
        child = _indent(self.lines[index])
        if self.lines[index].strip().startswith("-"):
            return self.sequence(child)
        return self.mapping(child)

    def sequence(self, indent: int) -> List[Node]:
        items: List[Node] = []
        index = self.next_content()
        while index is not None and _indent(self.lines[index]) == indent and self.lines[index].strip().startswith("-"):
            self.pos = index + 1
            items.append(classify_plain(self.lines[index].strip()[1:].strip()))
            index = self.next_content()
        return items

    def block_scalar(self, header: str, indent: int) -> str:
        collected: List[str] = []
        while self.pos < len(self.lines) and not _ends_block(self.lines[self.pos], indent):
            collected.append(self.lines[self.pos])
            self.pos += 1
        return _fold(_dedent(collected), header)


def split_frontmatter(text: str) -> Tuple[Optional[List[str]], int]:
    """Linie między ogranicznikami ``---`` i numer pierwszej linii treści; ``None``, gdy frontmattera nie ma."""
    lines = [line.rstrip("\r") for line in text.lstrip("﻿").split("\n")]
    if not lines or lines[0].rstrip() != FENCE:
        return None, 1
    for index in range(1, len(lines)):
        if lines[index].rstrip() == FENCE:
            return lines[1:index], index + 2
    return None, 1


def parse_frontmatter(text: str) -> FrontMatter:
    """Parsuje frontmatter ``SKILL.md``; brak ograniczników albo konstrukcja spoza podzbioru = wpis w ``errors``."""
    lines, body_line = split_frontmatter(text)
    if lines is None:
        return FrontMatter(errors=["brak frontmattera YAML ograniczonego liniami '---' na początku pliku"])
    reader = _Reader(lines)
    for index, line in enumerate(lines):
        if line[:len(line) - len(line.lstrip())].count("\t"):
            reader.error(index, "tabulator we wcięciu (YAML dopuszcza tylko spacje)")
    fields = reader.mapping(0)
    return FrontMatter(fields=fields, body_line=body_line, errors=reader.errors)
