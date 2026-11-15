"""Źródło zmian z gita: pliki zmienione (``--name-status -M``), ``--numstat``, treść plików i commity.

Repozytorium = katalog bieżący (``git rev-parse --show-toplevel``). Każde wywołanie gita ma listę argumentów
(bez powłoki); niepowodzenie polecenia = ``GitError`` (kod wyjścia 2 narzędzia).
"""

from __future__ import annotations

import logging
import os
import subprocess
from dataclasses import dataclass
from typing import List, Optional, Sequence, Tuple

LOG = logging.getLogger(__name__)
DIFF_OPTIONS = ("--no-ext-diff", "--no-color", "--no-textconv", "-M", "-z")


class GitError(RuntimeError):
    """Polecenie gita zakończone błędem."""


@dataclass(frozen=True)
class Change:
    """Plik w diffie: status (``A``, ``M``, ``D``, ``R``, ``C``, ``T``), ścieżka i ścieżka źródłowa przy ``R``."""

    status: str
    path: str
    old_path: Optional[str] = None


@dataclass(frozen=True)
class NumStat:
    path: str
    added: Optional[int]
    deleted: Optional[int]

    @property
    def is_binary(self) -> bool:
        return self.added is None or self.deleted is None


@dataclass(frozen=True)
class Commit:
    sha: str
    parent: Optional[str]


class Git:
    def __init__(self, root: str) -> None:
        self.root = root

    @classmethod
    def from_cwd(cls) -> "Git":
        out = _run(["git", "rev-parse", "--show-toplevel"], os.getcwd())
        return cls(out.decode("utf-8", errors="replace").strip())

    def run(self, args: Sequence[str]) -> bytes:
        return _run(["git", *args], self.root)

    def blob(self, rev: Optional[str], path: str) -> Optional[bytes]:
        """Treść pliku w wersji ``rev`` (``None`` = indeks) albo ``None``, gdy pliku tam nie ma."""
        spec = f"{rev}:{path}" if rev else f":{path}"
        done = subprocess.run(["git", "cat-file", "blob", spec], cwd=self.root, capture_output=True, check=False)
        return done.stdout if done.returncode == 0 else None

    def has_head(self) -> bool:
        done = subprocess.run(
            ["git", "rev-parse", "--verify", "-q", "HEAD"], cwd=self.root, capture_output=True, check=False
        )
        return done.returncode == 0

    def empty_tree(self) -> str:
        out = subprocess.run(
            ["git", "hash-object", "-t", "tree", "--stdin"], cwd=self.root, input=b"", capture_output=True, check=True
        )
        return out.stdout.decode().strip()

    def changes(self, revs: Sequence[str]) -> List[Change]:
        return parse_name_status(self.run(["diff", *DIFF_OPTIONS, "--name-status", *revs]))

    def numstat(self, revs: Sequence[str]) -> List[NumStat]:
        return parse_numstat(self.run(["diff", *DIFF_OPTIONS, "--numstat", *revs]))

    def commits(self, rev_range: str) -> List[Commit]:
        """Commity zakresu od najstarszego, bez commitów scalających; ``parent`` = pierwszy rodzic."""
        out = self.run(["rev-list", "--reverse", "--no-merges", "--parents", rev_range])
        result = []
        for line in out.decode().splitlines():
            shas = line.split()
            result.append(Commit(shas[0], shas[1] if len(shas) > 1 else None))
        return result

    def message(self, sha: str) -> str:
        return self.run(["log", "-1", "--format=%B", sha]).decode("utf-8", errors="replace")

    def tracked_files(self) -> List[str]:
        out = self.run(["ls-files", "-z"])
        return [path for path in out.decode("utf-8", errors="replace").split("\0") if path]


def _run(args: List[str], cwd: str) -> bytes:
    LOG.debug("git: %s", " ".join(args[1:]))
    done = subprocess.run(args, cwd=cwd, capture_output=True, check=False)
    if done.returncode != 0:
        detail = done.stderr.decode("utf-8", errors="replace").strip()
        raise GitError(f"polecenie '{' '.join(args)}' zakończone kodem {done.returncode}: {detail}")
    return done.stdout


def _fields(out: bytes) -> List[str]:
    return out.decode("utf-8", errors="replace").split("\0")


def parse_name_status(out: bytes) -> List[Change]:
    """Wyjście ``--name-status -z``: status, ścieżka (dwie ścieżki przy ``R`` / ``C``)."""
    fields = _fields(out)
    changes: List[Change] = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index][0]
        if status in "RC":
            changes.append(Change(status, fields[index + 2], fields[index + 1]))
            index += 3
        else:
            changes.append(Change(status, fields[index + 1]))
            index += 2
    return changes


def parse_numstat(out: bytes) -> List[NumStat]:
    """Wyjście ``--numstat -z``: ``dodane<TAB>usunięte<TAB>ścieżka``; przy zmianie nazwy ścieżki w dwóch polach."""
    fields = _fields(out)
    stats: List[NumStat] = []
    index = 0
    while index < len(fields) and fields[index]:
        added, deleted, path = fields[index].split("\t", 2)
        index += 1
        if not path:
            path = fields[index + 1]
            index += 2
        stats.append(NumStat(path, _number(added), _number(deleted)))
    return stats


def _number(field: str) -> Optional[int]:
    return None if field == "-" else int(field)


def split_range(rev_range: str) -> Tuple[str, str]:
    base, sep, head = rev_range.partition("..")
    if not sep or not base or not head or head.startswith("."):
        raise ValueError(f"zakres musi mieć postać <base>..<head>: {rev_range!r}")
    return base, head
