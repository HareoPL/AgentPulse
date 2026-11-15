"""Progi normy jakości kodu i model danych ustaleń narzędzia ``check_quality``.

Progi wg tabeli „Reguła” w ``02_Areas/Code_Quality/quality-limits.md`` (Second Brain, SB-018, D-07): wartość
metryki większa od progu przekracza próg; ``None`` w progu blokady = metryka tylko ostrzega.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Union

COMPLEXITY = "zlozonosc"
NESTING = "zagniezdzenie"
PARAMS = "parametry"
FUNC_LINES = "linie_funkcji"
FILE_LINES = "linie_pliku"
CHANGE_SIZE = "zmiana_commita"

# Metryki pomocnicze ustaleń, które nie są pomiarem z tabeli progów.
PARSE = "parsowanie"
BASELINE = "lista_startowa"
EXCEPTION = "wyjatek"

THRESHOLDS: Dict[str, Tuple[int, Optional[int]]] = {
    COMPLEXITY: (10, 15),
    NESTING: (3, 4),
    PARAMS: (5, 7),
    FUNC_LINES: (50, 100),
    FILE_LINES: (400, 1000),
    CHANGE_SIZE: (400, None),
}
FUNCTION_METRICS = (COMPLEXITY, NESTING, PARAMS, FUNC_LINES)

WARN = "WARN"
BLOCK = "BLOCK"

NOTE_APPROX = "przybliżenie"
NOTE_BASELINE = "lista startowa"
NOTE_EXCEPTION = "wyjątek"
NOTE_REMOVE = "usuń z listy"
NOTE_UNPARSED = "nie sparsowano"
NOTE_RENAMED = "zaktualizuj ścieżkę na liście"

ITEM_SEPARATOR = "::"


def item_key(path: str, name: Optional[str]) -> str:
    """Pozycja w notacji listy startowej: ``ścieżka`` albo ``ścieżka::nazwa_kwalifikowana``."""
    return f"{path}{ITEM_SEPARATOR}{name}" if name else path


def split_key(key: str) -> Tuple[str, Optional[str]]:
    """Odwrotność ``item_key``: ścieżka i nazwa kwalifikowana (``None`` dla pozycji pliku)."""
    path, sep, name = key.partition(ITEM_SEPARATOR)
    return (path, name) if sep else (path, None)


@dataclass
class FunctionMetrics:
    """Metryki jednej funkcji; ``approximate`` = liczone bez pełnego parsera (JS, C, powłoka)."""

    name: str
    line: int
    values: Dict[str, int]
    approximate: bool


@dataclass
class FileMetrics:
    """Metryki pliku: liczba linii fizycznych, funkcje i opis błędu parsowania (``None`` = sparsowano)."""

    path: str
    lines: int
    language: Optional[str] = None
    functions: List[FunctionMetrics] = field(default_factory=list)
    unparsed: Optional[str] = None


@dataclass(frozen=True)
class Finding:
    """Jedno ustalenie raportu (``WARN`` albo ``BLOCK``)."""

    level: str
    path: str
    name: Optional[str]
    metric: str
    value: Union[int, str]
    notes: Tuple[str, ...] = ()
    message: Optional[str] = None
    commit: Optional[str] = None

    @property
    def key(self) -> str:
        return item_key(self.path, self.name)

    def thresholds(self) -> Tuple[Optional[int], Optional[int]]:
        return THRESHOLDS.get(self.metric, (None, None))
