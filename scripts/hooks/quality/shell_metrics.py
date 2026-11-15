"""Przybliżone metryki funkcji powłoki z oczyszczonego skryptu (słowa kluczowe w pozycji polecenia).

Definicje wg ``quality-shell.md`` i ``quality-limits.md``: funkcja = ``nazwa() { … }`` (także ``function nazwa``),
złożoność = 1 + ``if`` / ``elif`` / ``for`` / ``while`` / ``until`` / ``select`` + wzorce ``case`` poza ``*)``
+ ``&&`` / ``||``; liczba parametrów w powłoce nie dotyczy. Metryki tylko ostrzegają (przybliżenie).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

from .model import COMPLEXITY, FUNC_LINES, NESTING, FunctionMetrics
from .tokens import Definition, line_index, line_of, own_indices, qualify

SH_TOKEN_RE = re.compile(r"\n|;;&|;;|;&|&&|\|\||[;&|()]|[^\s;&|()]+")
NAME_RE = re.compile(r"^[A-Za-z_][\w.:-]*$")
SEPARATORS = {"\n", ";", "&&", "||", "|", "&", "(", ")", ";;", ";&", ";;&"}
LEADS_COMMAND = {"then", "do", "else", "elif", "if", "while", "until", "{", "}", "!", "time"}
CASE_END = {";;", ";&", ";;&"}
RESERVED = {
    "if", "then", "else", "elif", "fi", "for", "while", "until", "do", "done", "case", "esac", "in",
    "function", "select", "time", "{", "}", "!", "[[", "]]",
}
DECISION_WORDS = {"if", "elif", "for", "while", "until", "select"}
DECISION_OPERATORS = {"&&", "||"}
BLOCK_OPEN = {"if": "fi", "for": "done", "while": "done", "until": "done", "select": "done", "case": "esac"}
BLOCK_CLOSE = set(BLOCK_OPEN.values())
CMD, ARG, OP, CLAUSE = "cmd", "arg", "op", "clause"


@dataclass(frozen=True)
class ShellToken:
    text: str
    line: int
    role: str


class _Annotator:
    """Rola tokenu: polecenie (pozycja polecenia), argument, operator albo wzorzec ``case`` (``clause``)."""

    def __init__(self) -> None:
        self.out: List[ShellToken] = []
        self.command_position = True
        self.cases: List[str] = []
        self.pattern: List[str] = []

    def feed(self, text: str, line: int) -> None:
        state = self.cases[-1] if self.cases else "body"
        getattr(self, "_" + state)(text, line)

    def _emit(self, text: str, line: int, role: str) -> None:
        self.out.append(ShellToken(text, line, role))

    def _head(self, text: str, line: int) -> None:
        self._emit(text, line, ARG)
        if text == "in":
            self.cases[-1] = "pattern"

    def _pattern(self, text: str, line: int) -> None:
        if text == "esac":
            self.cases.pop()
            self._emit(text, line, CMD)
            self.command_position = False
        elif text == ")":
            self._emit(" ".join(self.pattern), line, CLAUSE)
            self.pattern = []
            self.cases[-1] = "body"
            self.command_position = True
        elif text != "\n" and not (text == "(" and not self.pattern):
            self.pattern.append(text)

    def _body(self, text: str, line: int) -> None:
        if self.cases and text in CASE_END:
            self._emit(text, line, OP)
            self.cases[-1] = "pattern"
        elif text in SEPARATORS:
            self._emit(text, line, OP)
            self.command_position = True
        elif not self.command_position:
            self._emit(text, line, ARG)
        else:
            self._command(text, line)

    def _command(self, text: str, line: int) -> None:
        self._emit(text, line, CMD)
        if text == "case":
            self.cases.append("head")
        elif text == "esac" and self.cases:
            self.cases.pop()
        self.command_position = text in LEADS_COMMAND


def shell_tokens(clean_text: str) -> List[ShellToken]:
    newlines = line_index(clean_text)
    annotator = _Annotator()
    for match in SH_TOKEN_RE.finditer(clean_text):
        annotator.feed(match.group(0), line_of(newlines, match.start()))
    return annotator.out


def shell_functions(clean_text: str) -> List[FunctionMetrics]:
    tokens = shell_tokens(clean_text)
    definitions = [found for found in (_definition_at(tokens, i) for i in range(len(tokens))) if found]
    result: List[FunctionMetrics] = []
    for definition, qualified in qualify(definitions):
        own = list(own_indices(definition, definitions))
        values = {
            COMPLEXITY: 1 + sum(_points(tokens[index]) for index in own),
            NESTING: _nesting(tokens, own),
            FUNC_LINES: tokens[definition.end].line - tokens[definition.head].line + 1,
        }
        result.append(FunctionMetrics(qualified, tokens[definition.head].line, values, True))
    return result


def _text(tokens: Sequence[ShellToken], index: int) -> str:
    return tokens[index].text if 0 <= index < len(tokens) else ""


def _definition_at(tokens: Sequence[ShellToken], index: int) -> Optional[Definition]:
    header = _function_header(tokens, index)
    if header is None:
        return None
    name, pos = header
    if _text(tokens, pos) == "(" and _text(tokens, pos + 1) == ")":
        pos += 2
    while _text(tokens, pos) == "\n":
        pos += 1
    if _text(tokens, pos) != "{":
        return None
    return Definition(name, index, pos, _brace_end(tokens, pos), None)


def _function_header(tokens: Sequence[ShellToken], index: int) -> Optional[Tuple[str, int]]:
    """Nazwa funkcji i pozycja za nią: ``function nazwa`` albo ``nazwa (`` w pozycji polecenia."""
    token = tokens[index]
    if token.role != CMD:
        return None
    if token.text == "function" and NAME_RE.match(_text(tokens, index + 1)):
        return _text(tokens, index + 1), index + 2
    if NAME_RE.match(token.text) and token.text not in RESERVED and _text(tokens, index + 1) == "(":
        return token.text, index + 1
    return None


def _brace_end(tokens: Sequence[ShellToken], start: int) -> int:
    depth = 1
    for index in range(start + 1, len(tokens)):
        token = tokens[index]
        if token.role == CMD and token.text in ("{", "}"):
            depth += 1 if token.text == "{" else -1
        if depth == 0:
            return index
    return len(tokens) - 1


def _points(token: ShellToken) -> int:
    if token.role == CMD:
        return int(token.text in DECISION_WORDS)
    if token.role == OP:
        return int(token.text in DECISION_OPERATORS)
    return int(token.role == CLAUSE and token.text != "*")


def _nesting(tokens: Sequence[ShellToken], own: Sequence[int]) -> int:
    stack: List[str] = []
    best = 0
    for index in own:
        token = tokens[index]
        if token.role != CMD:
            continue
        if token.text in BLOCK_OPEN:
            stack.append(BLOCK_OPEN[token.text])
            best = max(best, len(stack))
        elif token.text in BLOCK_CLOSE and token.text in stack:
            del stack[len(stack) - 1 - stack[::-1].index(token.text):]
    return best
