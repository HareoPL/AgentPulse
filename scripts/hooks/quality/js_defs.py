"""Wyszukiwanie definicji funkcji i klas JS w tokenach oczyszczonego kodu (przybliżenie bez parsera).

Funkcja JS wg ``quality-js-html-css.md``: deklaracja ``function``, wyrażenie funkcyjne, funkcja strzałkowa
i metoda klasy lub obiektu; funkcja bez nazwy ma nazwę ``<anon>@linia``. Nazwa wyrażenia przypisanego
(``const f = () => …``, ``klucz: function …``) jest nazwą funkcji.
"""

from __future__ import annotations

from typing import Callable, Dict, List, Optional, Sequence

from .tokens import ANON_TEMPLATE, Definition, Token, count_top_level_items, text_at

KEYWORDS = {
    "if", "for", "while", "switch", "catch", "with", "function", "return", "typeof", "new", "delete", "void",
    "await", "yield", "do", "else", "try", "finally", "in", "of", "instanceof", "class", "extends", "super",
    "import", "export", "case", "default", "throw", "var", "let", "const",
}
METHOD_PREFIX = {"", "{", "}", ";", ",", "static", "async", "get", "set", "*"}
EXPRESSION_END = {",", ";", ")", "]", "}"}
CONTINUATION = {
    "+", "-", "*", "/", "%", "&&", "||", "??", "?", ":", "=", "=>", ",", ".", "(", "[", "{", "<", ">", "!",
    "&", "|", "^",
}


class _Finder:
    """Zestaw tokenów z parami nawiasów; każda metoda ``at_*`` rozpoznaje jedną postać definicji."""

    def __init__(self, tokens: Sequence[Token], pairs: Dict[int, int], reverse: Dict[int, int]) -> None:
        self.tokens = tokens
        self.pairs = pairs
        self.reverse = reverse

    def text(self, index: int) -> str:
        return text_at(self.tokens, index)

    def is_name(self, index: int) -> bool:
        word = self.text(index)
        return bool(word) and (word[0].isalpha() or word[0] in "_$#") and word not in KEYWORDS

    def anon(self, head: int) -> str:
        return ANON_TEMPLATE.format(line=self.tokens[head].line)

    def inferred_name(self, head: int) -> Optional[str]:
        if self.text(head - 1) in ("=", ":") and self.is_name(head - 2) and self.text(head - 3) != ".":
            return self.text(head - 2)
        return None

    def block(self, start: int) -> Optional[int]:
        return self.pairs.get(start) if self.text(start) == "{" else None

    def at_function(self, index: int) -> Optional[Definition]:
        pos = index + 1 + int(self.text(index + 1) == "*")
        name = self.text(pos) if self.is_name(pos) else None
        pos += int(name is not None)
        close = self.pairs.get(pos) if self.text(pos) == "(" else None
        end = self.block(close + 1) if close is not None else None
        if end is None:
            return None
        head = index - 1 if self.text(index - 1) == "async" else index
        label = name or self.inferred_name(head) or self.anon(head)
        return Definition(label, head, close + 1, end, count_top_level_items(self.tokens, pos, close))

    def at_arrow(self, index: int) -> Optional[Definition]:
        previous = index - 1
        if self.text(previous) == ")" and previous in self.reverse:
            head = self.reverse[previous]
            params = count_top_level_items(self.tokens, head, previous)
        elif self.is_name(previous):
            head, params = previous, 1
        else:
            return None
        head -= int(self.text(head - 1) == "async")
        end = self.block(index + 1)
        if end is None:
            end = self.expression_end(index + 1)
        label = self.inferred_name(head) or self.anon(head)
        return Definition(label, head, index + 1, end, params)

    def expression_end(self, start: int) -> int:
        """Koniec ciała wyrażeniowego funkcji strzałkowej: separator na poziomie 0 albo nowa linia."""
        pos = start
        while pos < len(self.tokens):
            text = self.text(pos)
            if text in EXPRESSION_END:
                break
            if pos > start and self._ends_line(pos):
                break
            pos = self.pairs.get(pos, pos) + 1
        return max(start, pos - 1)

    def _ends_line(self, pos: int) -> bool:
        new_line = self.tokens[pos].line != self.tokens[pos - 1].line
        return new_line and self.text(pos - 1) not in CONTINUATION and self.text(pos) not in CONTINUATION

    def at_method(self, index: int) -> Optional[Definition]:
        if not self.is_name(index) or self.text(index - 1) not in METHOD_PREFIX:
            return None
        if self.text(index - 1) == "*" and self.text(index - 2) == "function":
            return None
        close = self.pairs.get(index + 1) if self.text(index + 1) == "(" else None
        end = self.block(close + 1) if close is not None else None
        if end is None:
            return None
        params = count_top_level_items(self.tokens, index + 1, close)
        return Definition(self.text(index), index, close + 1, end, params)

    def at_class(self, index: int) -> Optional[Definition]:
        if self.text(index - 1) == ".":
            return None
        name = self.text(index + 1) if self.is_name(index + 1) else None
        pos = index + 1
        while pos < len(self.tokens) and self.text(pos) not in ("{", ";"):
            pos = self.pairs.get(pos, pos) + 1
        end = self.block(pos)
        if end is None:
            return None
        label = name or self.inferred_name(index) or self.anon(index)
        return Definition(label, index, pos + 1, end, None, is_function=False)


_DISPATCH: Dict[str, Callable[[_Finder, int], Optional[Definition]]] = {
    "function": _Finder.at_function,
    "=>": _Finder.at_arrow,
    "class": _Finder.at_class,
}


def js_definitions(tokens: Sequence[Token], pairs: Dict[int, int], reverse: Dict[int, int]) -> List[Definition]:
    """Wszystkie definicje funkcji i klas JS (także zagnieżdżone)."""
    finder = _Finder(tokens, pairs, reverse)
    found: List[Definition] = []
    for index, token in enumerate(tokens):
        handler = _DISPATCH.get(token.text, _Finder.at_method)
        definition = handler(finder, index)
        if definition is not None:
            found.append(definition)
    return found
