"""Jednostka oceny (indeks, jeden commit albo całe drzewo) i czytniki treści plików.

Moduły oceny zależą od protokołu ``Reader``, a nie od gita ani systemu plików (DIP): test podstawia czytnik
w pamięci, a ``runner`` składa jednostki z gita.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Protocol

from .gitsource import Change, Git, NumStat


class Reader(Protocol):
    def read(self, path: str) -> Optional[bytes]:
        """Treść pliku albo ``None``, gdy pliku nie ma w tej wersji."""


class GitReader:
    """Plik w wersji ``rev`` (``None`` = indeks)."""

    def __init__(self, git: Git, rev: Optional[str]) -> None:
        self.git = git
        self.rev = rev

    def read(self, path: str) -> Optional[bytes]:
        return self.git.blob(self.rev, path)


class WorktreeReader:
    """Plik w drzewie roboczym (tryb ``--all``)."""

    def __init__(self, root: str) -> None:
        self.root = root

    def read(self, path: str) -> Optional[bytes]:
        full_path = os.path.join(self.root, path)
        if not os.path.isfile(full_path):
            return None
        with open(full_path, "rb") as handle:
            return handle.read()


class MemoryReader:
    """Pliki w pamięci (ścieżka → treść); pusty = wersja bez plików."""

    def __init__(self, files: Optional[Mapping[str, bytes]] = None) -> None:
        self.files = dict(files or {})

    def read(self, path: str) -> Optional[bytes]:
        return self.files.get(path)


class CachedReader:
    """Czytnik z pamięcią podręczną — ten sam plik czytany raz w jednej jednostce."""

    def __init__(self, inner: Reader) -> None:
        self.inner = inner
        self.cache: Dict[str, Optional[bytes]] = {}

    def read(self, path: str) -> Optional[bytes]:
        if path not in self.cache:
            self.cache[path] = self.inner.read(path)
        return self.cache[path]


@dataclass
class Unit:
    """Zmiana do oceny: ``base`` = wersja bazowa (``None`` w ``--all``), ``head`` = wersja oceniana."""

    label: str
    head: Reader
    changes: List[Change]
    base: Optional[Reader] = None
    numstat: List[NumStat] = field(default_factory=list)
    message: Optional[str] = None
    commit: Optional[str] = None
    requested: List[str] = field(default_factory=list)

    @property
    def whole_tree(self) -> bool:
        return self.base is None
