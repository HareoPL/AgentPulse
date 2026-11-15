"""Czyszczenie kodu JS i C przed przybliżonymi metrykami: komentarze i literały zastąpione spacjami.

Norma (``quality-limits.md``, „Definicje liczenia”): słowa w komentarzach i literałach się nie liczą. Tekst
wynikowy ma tę samą długość i te same znaki nowej linii co źródło, więc pozycje i numery linii się zgadzają.
"""

from __future__ import annotations

from typing import Callable, Dict, List

REGEX_PREFIX_CHARS = set("(,=:[!&|?{};+-*%<>~^")
REGEX_PREFIX_WORDS = {
    "return", "typeof", "case", "do", "else", "in", "of", "new", "delete", "void", "throw", "instanceof",
    "yield", "await",
}


class TextCleaner:
    """Bufor tekstu z zamianą zakresów na spacje (z zachowaniem nowych linii)."""

    def __init__(self, text: str) -> None:
        self.src = text
        self.size = len(text)
        self.out: List[str] = list(text)

    def blank_to(self, start: int, end: int) -> int:
        end = min(max(end, start + 1), self.size)
        for index in range(start, end):
            if self.out[index] != "\n":
                self.out[index] = " "
        return end

    def result(self) -> str:
        return "".join(self.out)

    def line_end(self, index: int) -> int:
        end = self.src.find("\n", index)
        return self.size if end < 0 else end

    def block_comment_end(self, index: int) -> int:
        end = self.src.find("*/", index + 2)
        return self.size if end < 0 else end + 2

    def quoted_end(self, index: int) -> int:
        """Koniec literału ``'…'`` / ``"…"`` z ucieczkami; literał kończy się też na nowej linii."""
        quote = self.src[index]
        pos = index + 1
        while pos < self.size:
            char = self.src[pos]
            if char == "\\":
                pos += 2
                continue
            if char == quote or char == "\n":
                return pos + 1
            pos += 1
        return self.size


Handler = Callable[["TextCleaner", int], int]


def run_cleaner(cleaner: TextCleaner, two_char: Dict[str, Handler], one_char: Dict[str, Handler]) -> str:
    """Przechodzi tekst, wywołując obsługę dla prefiksu dwuznakowego albo znaku; reszta bez zmian."""
    index = 0
    while index < cleaner.size:
        handler = two_char.get(cleaner.src[index:index + 2]) or one_char.get(cleaner.src[index])
        index = handler(cleaner, index) if handler else index + 1
    return cleaner.result()


class JsCleaner(TextCleaner):
    """Komentarze ``//`` i ``/* */``, literały tekstowe, szablonowe i wyrażenia regularne JS."""

    def template_end(self, index: int) -> int:
        pos = index + 1
        while pos < self.size:
            char = self.src[pos]
            if char == "\\":
                pos += 2
            elif char == "`":
                return pos + 1
            elif self.src.startswith("${", pos):
                pos = self.code_brace_end(pos + 2)
            else:
                pos += 1
        return self.size

    def code_brace_end(self, index: int) -> int:
        """Koniec wyrażenia ``${…}`` w literale szablonowym (z zagnieżdżonymi literałami)."""
        depth = 1
        pos = index
        while pos < self.size and depth > 0:
            char = self.src[pos]
            if char in "'\"":
                pos = self.quoted_end(pos)
                continue
            if char == "`":
                pos = self.template_end(pos)
                continue
            depth += {"{": 1, "}": -1}.get(char, 0)
            pos += 1
        return pos

    def regex_allowed(self, index: int) -> bool:
        pos = index - 1
        while pos >= 0 and self.out[pos].isspace():
            pos -= 1
        if pos < 0 or self.out[pos] in REGEX_PREFIX_CHARS:
            return True
        start = pos
        while start >= 0 and (self.out[start].isalnum() or self.out[start] in "_$"):
            start -= 1
        return "".join(self.out[start + 1:pos + 1]) in REGEX_PREFIX_WORDS

    def regex_end(self, index: int) -> int:
        """Koniec literału ``/…/flagi``; brak zamknięcia w tej linii = to nie literał (sam znak ``/``)."""
        pos = index + 1
        in_class = False
        while pos < self.size and self.src[pos] != "\n":
            char = self.src[pos]
            if char == "\\":
                pos += 2
                continue
            if char == "/" and not in_class:
                return self._flags_end(pos + 1)
            in_class = (in_class or char == "[") and char != "]"
            pos += 1
        return index + 1

    def _flags_end(self, pos: int) -> int:
        while pos < self.size and self.src[pos].isalnum():
            pos += 1
        return pos


def _line_comment(cleaner: TextCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.line_end(index))


def _block_comment(cleaner: TextCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.block_comment_end(index))


def _quoted(cleaner: TextCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.quoted_end(index))


def _template(cleaner: JsCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.template_end(index))


def _slash(cleaner: JsCleaner, index: int) -> int:
    if not cleaner.regex_allowed(index):
        return index + 1
    return cleaner.blank_to(index, cleaner.regex_end(index))


def _preprocessor(cleaner: TextCleaner, index: int) -> int:
    """Dyrektywa preprocesora C od ``#`` na początku linii do końca linii logicznej (z ``\\``)."""
    line_start = cleaner.src.rfind("\n", 0, index) + 1
    if cleaner.src[line_start:index].strip():
        return index + 1
    end = cleaner.line_end(index)
    while end < cleaner.size and cleaner.src[max(end - 2, 0):end].rstrip("\r").endswith("\\"):
        end = cleaner.line_end(end + 1)
    return cleaner.blank_to(index, end)


_COMMENTS: Dict[str, Handler] = {"//": _line_comment, "/*": _block_comment}
_JS_CHARS: Dict[str, Handler] = {"'": _quoted, '"': _quoted, "`": _template, "/": _slash}
_C_CHARS: Dict[str, Handler] = {"'": _quoted, '"': _quoted, "#": _preprocessor}


def clean_js(text: str) -> str:
    """Kod JS bez komentarzy, literałów tekstowych, szablonowych i wyrażeń regularnych."""
    return run_cleaner(JsCleaner(text), _COMMENTS, _JS_CHARS)


def clean_c(text: str) -> str:
    """Kod C bez komentarzy, literałów i dyrektyw preprocesora."""
    return run_cleaner(TextCleaner(text), _COMMENTS, _C_CHARS)
