"""Zakres plików normy jakości kodu i rozpoznanie języka pliku.

Zakres wg ``02_Areas/Code_Quality/quality-new-vs-existing.md`` („Zakres”): ``.py``, ``.js``, ``.mjs``, ``.html``,
``.css``, ``.sh``, pliki bez rozszerzenia z linią ``#!`` powłoki, ``.c``, ``.h``. Poza zakresem: ``.md``,
``*.min.js``, ``contracts/vendor/``, pliki blokady zależności i ścieżki z opcji ``--exclude``.
"""

from __future__ import annotations

import posixpath
import re
from typing import Optional, Pattern, Sequence

PYTHON, JS, HTML, CSS, SHELL, C = "python", "js", "html", "css", "shell", "c"
EXTENSIONS = {
    ".py": PYTHON, ".js": JS, ".mjs": JS, ".html": HTML, ".css": CSS, ".sh": SHELL, ".c": C, ".h": C,
}
SHELLS = {"sh", "bash", "dash", "ksh", "zsh", "ash", "mksh"}
LOCK_FILES = {
    "package-lock.json", "npm-shrinkwrap.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock", "Pipfile.lock",
    "Cargo.lock", "composer.lock", "Gemfile.lock", "uv.lock", "go.sum",
}
VENDOR_RE = re.compile(r"(^|/)contracts/vendor/")
MINIFIED_SUFFIX = ".min.js"
BINARY_PROBE = 8192


def is_under(path: str, prefixes: Sequence[str]) -> bool:
    """Ścieżka równa jednemu z prefiksów albo leżąca pod nim; pusta lista prefiksów = całe repozytorium."""
    return not prefixes or any(path == prefix or path.startswith(prefix.rstrip("/") + "/") for prefix in prefixes)


def is_binary(data: bytes) -> bool:
    return b"\0" in data[:BINARY_PROBE]


def is_shell_shebang(data: bytes) -> bool:
    """Linia ``#!`` powłoki: ``#!/bin/sh``, ``#!/usr/bin/env bash`` itp."""
    if not data.startswith(b"#!"):
        return False
    first_line = data.split(b"\n", 1)[0].decode("utf-8", errors="replace")
    words = first_line[2:].split()
    if not words:
        return False
    interpreter = posixpath.basename(words[0])
    if interpreter == "env":
        rest = [word for word in words[1:] if not word.startswith("-")]
        interpreter = rest[0] if rest else ""
    return interpreter in SHELLS


class Scope:
    """Decyzja „w zakresie normy” dla ścieżki względem korzenia repozytorium."""

    def __init__(self, excludes: Sequence[Pattern[str]] = ()) -> None:
        self.excludes = tuple(excludes)

    def is_excluded(self, path: str) -> bool:
        name = posixpath.basename(path)
        if name in LOCK_FILES or name.endswith(MINIFIED_SUFFIX) or VENDOR_RE.search(path):
            return True
        return any(pattern.search(path) for pattern in self.excludes)

    def needs_content(self, path: str) -> bool:
        """Plik bez rozszerzenia — o zakresie decyduje linia ``#!`` (trzeba przeczytać treść)."""
        return not posixpath.splitext(posixpath.basename(path))[1] and not self.is_excluded(path)

    def language(self, path: str, data: Optional[bytes]) -> Optional[str]:
        """Język pliku w zakresie albo ``None`` (poza zakresem, wykluczony, binarny)."""
        if self.is_excluded(path):
            return None
        extension = posixpath.splitext(posixpath.basename(path))[1].lower()
        if extension:
            language = EXTENSIONS.get(extension)
        else:
            language = SHELL if data is not None and is_shell_shebang(data) else None
        if language is not None and data is not None and is_binary(data):
            return None
        return language
