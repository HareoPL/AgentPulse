"""Ocena jednostki zmiany: metryki każdego zmienionego pliku z zakresu, lista startowa, wyjątki, rozmiar zmiany.

Zakres oceny (płot SB-020, pkt 3): wszystkie funkcje i długość każdego zmienionego pliku, nie tylko linie
z diffu. Nowa funkcja = nazwa kwalifikowana nieobecna w wersji bazowej pliku; ``R`` ≥ 50 % dziedziczy stan
pliku źródłowego. Rozmiar zmiany = suma ``--numstat -M`` bez plików binarnych i spoza zakresu.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import List, Optional, Set, Tuple

from .analyze import analyze_bytes
from .baseline import parse_exceptions
from .gitsource import Change
from .model import (
    CHANGE_SIZE, FILE_LINES, NOTE_UNPARSED, PARSE, THRESHOLDS, WARN, FileMetrics, Finding, item_key, split_key,
)
from .policy import Policy, build_list_state
from .py_metrics import analyze_python
from .scope import PYTHON, Scope, is_under
from .units import Unit

NEW_STATUSES = ("A", "C")
MSG_BELOW = "pozycja nie przekracza już progu ostrzeżenia"
MSG_MISSING_FUNCTION = "funkcji nie ma w zmienionym pliku"
MSG_MISSING_FILE = "pliku nie ma w tej wersji"


@dataclass
class Settings:
    scope: Scope
    list_path: Optional[str] = None


def evaluate_unit(unit: Unit, settings: Settings) -> List[Finding]:
    lists = build_list_state(unit, settings.list_path)
    policy = Policy(lists, parse_exceptions(unit.message), unit.commit)
    findings: List[Finding] = []
    for change in unit.changes:
        findings.extend(_evaluate_change(change, unit, settings.scope, policy))
    if unit.whole_tree:
        findings.extend(_missing_entries(unit, settings.scope, policy))
    findings.extend(policy.list_findings())
    findings.extend(policy.exception_findings())
    findings.extend(change_size_findings(unit, settings.scope))
    return findings


def analyze_change(change: Change, unit: Unit, scope: Scope) -> Optional[FileMetrics]:
    """Metryki pliku w wersji ocenianej albo ``None`` (usunięty, poza zakresem, binarny)."""
    if change.status == "D":
        return None
    data = unit.head.read(change.path)
    if data is None:
        return None
    language = scope.language(change.path, data)
    return None if language is None else analyze_bytes(change.path, data, language)


def _evaluate_change(change: Change, unit: Unit, scope: Scope, policy: Policy) -> List[Finding]:
    if change.status == "D":
        return _stale_for_path(change.path, None, policy)
    metrics = analyze_change(change, unit, scope)
    if metrics is None:
        return []
    is_new_file = change.status in NEW_STATUSES
    base_names = None if is_new_file else _base_function_names(change, unit, metrics)
    findings = _metric_findings(metrics, policy, is_new_file, base_names)
    return findings + _stale_for_path(change.path, metrics, policy)


def _base_function_names(change: Change, unit: Unit, metrics: FileMetrics) -> Optional[Set[str]]:
    """Nazwy funkcji Pythona w wersji bazowej (``None`` = nie dotyczy: brak bazy, inny język, błąd składni)."""
    if unit.base is None or metrics.language != PYTHON:
        return None
    data = unit.base.read(change.old_path or change.path)
    if data is None:
        return set()
    functions, error = analyze_python(data.decode("utf-8", errors="replace"))
    return None if error else {func.name for func in functions}


def _metric_findings(
    metrics: FileMetrics, policy: Policy, is_new_file: bool, base_names: Optional[Set[str]]
) -> List[Finding]:
    found = [policy.judge(metrics.path, FILE_LINES, metrics.lines, False, is_new_file)]
    if metrics.unparsed is not None:
        notes = (NOTE_UNPARSED,)
        found.append(policy.finding(WARN, metrics.path, PARSE, "blad", notes=notes, message=metrics.unparsed))
    for func in metrics.functions:
        is_new = is_new_file or (base_names is not None and func.name not in base_names)
        key = item_key(metrics.path, func.name)
        found.extend(
            policy.judge(key, metric, value, func.approximate, is_new) for metric, value in func.values.items()
        )
    return [finding for finding in found if finding is not None]


def _stale_for_path(path: str, metrics: Optional[FileMetrics], policy: Policy) -> List[Finding]:
    """„Usuń z listy”: pozycje pliku, które spadły pod próg ostrzeżenia albo których już nie ma."""
    found = []
    for key in sorted(policy.lists.members):
        entry_path, name = split_key(key)
        if entry_path != path:
            continue
        reason = _stale_reason(metrics, name)
        if reason is not None:
            found.append(policy.stale(key, *reason))
    return [finding for finding in found if finding is not None]


def _stale_reason(metrics: Optional[FileMetrics], name: Optional[str]) -> Optional[Tuple[str, str]]:
    if metrics is None:
        return "brak", MSG_MISSING_FILE
    if name is None:
        return None if metrics.lines > THRESHOLDS[FILE_LINES][0] else ("pod_progiem", MSG_BELOW)
    return None if metrics.unparsed is not None else _stale_function_reason(metrics, name)


def _stale_function_reason(metrics: FileMetrics, name: str) -> Optional[Tuple[str, str]]:
    matching = [func for func in metrics.functions if func.name == name]
    if not matching:
        return "brak", MSG_MISSING_FUNCTION
    over = any(value > THRESHOLDS[metric][0] for func in matching for metric, value in func.values.items())
    return None if over else ("pod_progiem", MSG_BELOW)


def _missing_entries(unit: Unit, scope: Scope, policy: Policy) -> List[Finding]:
    """Tryb ``--all``: pozycje listy wskazujące pliki, których w drzewie nie ma (w zakresie ścieżek)."""
    present = {change.path for change in unit.changes}
    found = []
    for path in sorted({split_key(key)[0] for key in policy.lists.members} - present):
        if not scope.is_excluded(path) and is_under(path, unit.requested):
            found.extend(_stale_for_path(path, None, policy))
    return found


def change_size_findings(unit: Unit, scope: Scope) -> List[Finding]:
    """Rozmiar zmiany: dodane + usunięte linie plików z zakresu (bez binarnych) — tylko ostrzeżenie."""
    total = 0
    for stat in unit.numstat:
        if stat.is_binary or not _in_scope(stat.path, unit, scope):
            continue
        total += stat.added + stat.deleted
    if total <= THRESHOLDS[CHANGE_SIZE][0]:
        return []
    return [Finding(WARN, unit.label, None, CHANGE_SIZE, total, commit=unit.commit)]


def _in_scope(path: str, unit: Unit, scope: Scope) -> bool:
    if not scope.needs_content(path):
        return scope.language(path, None) is not None
    data = unit.head.read(path)
    if data is None and unit.base is not None:
        data = unit.base.read(path)
    return scope.language(path, data) is not None
