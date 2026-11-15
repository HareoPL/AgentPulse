"""Czyszczenie skryptu powłoki przed przybliżonymi metrykami: komentarze, literały i dokumenty ``<<``.

Zastępowane spacjami (z zachowaniem nowych linii): komentarze ``#`` na początku słowa, ``'…'``, ``"…"``,
``$'…'``, rozwinięcia ``${…}`` i treść dokumentów w miejscu (``<<EOF`` … ``EOF``). Podstawienia ``$(…)``
i ``\\`…\\``` poza cudzysłowem zostają kodem.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from .clike_lexer import Handler, TextCleaner, run_cleaner

WORD_BREAKS = " \t\n;|&()"
HEREDOC_RE = re.compile(r"<<(-?)[ \t]*(['\"]?)([A-Za-z_\\][\w\\-]*)\2")


class ShellCleaner(TextCleaner):
    def __init__(self, text: str) -> None:
        super().__init__(text)
        self.pending: List[Tuple[str, bool]] = []

    def single_end(self, index: int) -> int:
        end = self.src.find("'", index + 1)
        return self.size if end < 0 else end + 1

    def double_end(self, index: int) -> int:
        pos = index + 1
        while pos < self.size:
            char = self.src[pos]
            if char == "\\":
                pos += 2
            elif char == '"':
                return pos + 1
            elif self.src.startswith("$(", pos):
                pos = self.group_end(pos + 2, "(", ")")
            else:
                pos += 1
        return self.size

    def group_end(self, index: int, opener: str, closer: str) -> int:
        """Koniec grupy ``$( … )`` / ``${ … }`` z zagnieżdżeniem i literałami w środku."""
        depth = 1
        pos = index
        while pos < self.size and depth > 0:
            char = self.src[pos]
            if char == "\\":
                pos += 2
                continue
            if char in "'\"":
                pos = self.single_end(pos) if char == "'" else self.double_end(pos)
                continue
            depth += 1 if char == opener else -1 if char == closer else 0
            pos += 1
        return pos

    def ansi_end(self, index: int) -> int:
        pos = index + 2
        while pos < self.size and self.src[pos] != "'":
            pos += 2 if self.src[pos] == "\\" else 1
        return min(pos + 1, self.size)

    def heredoc_bodies(self, newline: int) -> int:
        """Zamienia na spacje treść oczekujących dokumentów; bez linii końcowej — tekst bez zmian."""
        pos = newline + 1
        for delimiter, strip_tabs in self.pending:
            end = self._terminator_end(pos, delimiter, strip_tabs)
            if end is not None:
                self.blank_to(pos, end)
                pos = end
        self.pending = []
        return pos

    def _terminator_end(self, pos: int, delimiter: str, strip_tabs: bool) -> Optional[int]:
        while pos < self.size:
            end = self.line_end(pos)
            line = self.src[pos:end].rstrip("\r")
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                return end
            pos = end + 1
        return None


def _escape(cleaner: ShellCleaner, index: int) -> int:
    return cleaner.blank_to(index, index + 2)


def _single(cleaner: ShellCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.single_end(index))


def _double(cleaner: ShellCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.double_end(index))


def _comment(cleaner: ShellCleaner, index: int) -> int:
    if index > 0 and cleaner.src[index - 1] not in WORD_BREAKS:
        return index + 1
    return cleaner.blank_to(index, cleaner.line_end(index))


def _parameter(cleaner: ShellCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.group_end(index + 2, "{", "}"))


def _ansi(cleaner: ShellCleaner, index: int) -> int:
    return cleaner.blank_to(index, cleaner.ansi_end(index))


def _newline(cleaner: ShellCleaner, index: int) -> int:
    return cleaner.heredoc_bodies(index) if cleaner.pending else index + 1


def _heredoc(cleaner: ShellCleaner, index: int) -> int:
    match = HEREDOC_RE.match(cleaner.src, index)
    if cleaner.src.startswith("<<<", index) or match is None:
        return index + 2
    cleaner.pending.append((match.group(3).replace("\\", ""), match.group(1) == "-"))
    return match.end()


_TWO_CHARS: Dict[str, Handler] = {"${": _parameter, "$'": _ansi, "<<": _heredoc}
_ONE_CHAR: Dict[str, Handler] = {"\\": _escape, "'": _single, '"': _double, "#": _comment, "\n": _newline}


def clean_shell(text: str) -> str:
    """Skrypt powłoki bez komentarzy, literałów, rozwinięć ``${…}`` i treści dokumentów w miejscu."""
    return run_cleaner(ShellCleaner(text), _TWO_CHARS, _ONE_CHAR)
