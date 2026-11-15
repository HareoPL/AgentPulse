"""Zasady „nowy kontra istniejący”, lista startowa i wyjątki wg ``quality-new-vs-existing.md`` i płotu SB-020.

Blokada: nowy plik / nowa funkcja ponad próg blokady oraz istniejąca pozycja spoza listy startowej, która
w tej zmianie przekracza próg blokady (także długość istniejącego pliku — decyzja Właściciela 2026-11-14).
Pozycja z listy i metryka przybliżona dają tylko ostrzeżenie. O przynależności do listy decyduje lista
z wersji bazowej; brak listy w bazie = lista ze zmiany przyjęta jako startowa.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from .baseline import Exceptions, parse_list
from .gitsource import Change
from .model import (
    BASELINE, BLOCK, EXCEPTION, NOTE_APPROX, NOTE_BASELINE, NOTE_EXCEPTION, NOTE_RENAMED, NOTE_REMOVE, THRESHOLDS,
    WARN, Finding, split_key,
)
from .units import Unit

MSG_NEEDS_LIST = "wyjątek wymaga dopisania pozycji do listy startowej w tej samej zmianie"
MSG_ADDED = "pozycja dopisana do listy startowej bez stopki Wyjątek-jakości:"
MSG_NEW_LIST = "nowa lista startowa: brak pliku listy w wersji bazowej, lista ze zmiany przyjęta jako startowa"
MSG_MOVED = "pozycja {old} przeszła z plikiem na nową ścieżkę"
NOTES_RENAMED = (NOTE_RENAMED,)


@dataclass
class ListState:
    """Lista startowa: z wersji bazowej (``base``), po zmianie (``head``) i obowiązująca (``members``)."""

    base: Set[str] = field(default_factory=set)
    head: Set[str] = field(default_factory=set)
    members: Set[str] = field(default_factory=set)
    moved: Dict[str, str] = field(default_factory=dict)
    path: Optional[str] = None
    is_new_list: bool = False

    def in_head(self, key: str) -> bool:
        """Pozycja nadal na liście po zmianie (także pod starą ścieżką sprzed ``git mv``)."""
        return key in self.head or self.moved.get(key) in self.head


def build_list_state(unit: Unit, list_path: Optional[str]) -> ListState:
    if not list_path:
        return ListState()
    head_data = unit.head.read(list_path)
    head = set(parse_list(_decode(head_data)))
    if unit.whole_tree:
        return ListState(head, head, set(head), path=list_path)
    base_data = unit.base.read(list_path) if unit.base else None
    if base_data is None:
        return ListState(set(), head, set(head), path=list_path, is_new_list=head_data is not None)
    base = set(parse_list(_decode(base_data)))
    moved = _moved_entries(base, unit.changes)
    return ListState(base, head, base | set(moved), moved, list_path)


def _decode(data: Optional[bytes]) -> Optional[str]:
    return None if data is None else data.decode("utf-8", errors="replace")


def _moved_entries(base: Set[str], changes: List[Change]) -> Dict[str, str]:
    """Pozycje przeniesione z plikiem (``R`` ≥ 50 %): nowa pozycja → pozycja z listy bazowej."""
    renamed = {change.old_path: change.path for change in changes if change.status == "R"}
    moved: Dict[str, str] = {}
    for key in base:
        path, _ = split_key(key)
        if path in renamed:
            moved[key.replace(path, renamed[path], 1)] = key
    return moved


class Policy:
    """Poziom ustalenia dla pozycji ponad progiem ostrzeżenia."""

    def __init__(self, lists: ListState, exceptions: Exceptions, commit: Optional[str] = None) -> None:
        self.lists = lists
        self.exceptions = exceptions
        self.commit = commit

    def finding(self, level: str, key: str, metric: str, value: object, **extra: object) -> Finding:
        path, name = split_key(key)
        return Finding(level, path, name, metric, value, commit=self.commit, **extra)

    def judge(self, key: str, metric: str, value: int, approximate: bool, is_new: bool) -> Optional[Finding]:
        warn, block = THRESHOLDS[metric]
        if value <= warn:
            return None
        listed = key in self.lists.members and not is_new
        notes = tuple(note for note, on in ((NOTE_APPROX, approximate), (NOTE_BASELINE, listed)) if on)
        if block is None or value <= block or approximate or listed:
            return self.finding(WARN, key, metric, value, notes=notes)
        return self._blocking(key, metric, value, notes)

    def _blocking(self, key: str, metric: str, value: int, notes: Tuple[str, ...]) -> Finding:
        if key not in self.exceptions.valid:
            return self.finding(BLOCK, key, metric, value, notes=notes)
        if key in self.lists.head:
            return self.finding(WARN, key, metric, value, notes=notes + (NOTE_EXCEPTION,))
        return self.finding(BLOCK, key, metric, value, notes=notes, message=MSG_NEEDS_LIST)

    def stale(self, key: str, value: str, message: str) -> Optional[Finding]:
        """„Usuń z listy” dla pozycji, która nadal jest na liście po zmianie."""
        if not self.lists.in_head(key):
            return None
        return self.finding(WARN, key, BASELINE, value, notes=(NOTE_REMOVE,), message=message)

    def list_findings(self) -> List[Finding]:
        """Nowa lista, dopisane pozycje bez stopki, pozycje przeniesione bez aktualizacji ścieżki."""
        lists = self.lists
        if not lists.path:
            return []
        if lists.is_new_list:
            return [self.finding(WARN, lists.path, BASELINE, len(lists.head), message=MSG_NEW_LIST)]
        return self._added_findings() + self._moved_findings()

    def _added_findings(self) -> List[Finding]:
        added = self.lists.head - self.lists.base - set(self.lists.moved)
        return [
            self.finding(BLOCK, key, BASELINE, "dopisana", message=MSG_ADDED)
            for key in sorted(added) if key not in self.exceptions.valid
        ]

    def _moved_findings(self) -> List[Finding]:
        head = self.lists.head
        return [
            self.finding(WARN, new_key, BASELINE, "przeniesiona", notes=NOTES_RENAMED, message=MSG_MOVED.format(old=old))
            for new_key, old in sorted(self.lists.moved.items()) if new_key not in head and old in head
        ]

    def exception_findings(self) -> List[Finding]:
        return [
            self.finding(BLOCK, key, EXCEPTION, "odrzucony", message=problem)
            for key, problem in sorted(self.exceptions.invalid.items())
        ]
