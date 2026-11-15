"""Składanie jednostek oceny z gita: ``--staged``, ``--range``, ``--all`` i generowanie listy startowej.

``--staged`` — indeks względem ``HEAD`` (jak pre-commit), ``--range`` — każdy commit względem pierwszego
rodzica (commity scalające pomijane), ``--all`` — drzewo robocze (pliki śledzone), wszystko jako istniejące.
"""

from __future__ import annotations

import os
import posixpath
from typing import List, Optional, Sequence

from .evaluate import Settings, analyze_change, evaluate_unit
from .gitsource import Change, Git
from .model import FILE_LINES, THRESHOLDS, FileMetrics, Finding, item_key
from .scope import is_under
from .units import CachedReader, GitReader, MemoryReader, Unit, WorktreeReader

STAGED_LABEL = "@indeks"
SHORT_SHA = 7


def staged_unit(git: Git, message: Optional[str]) -> Unit:
    base = CachedReader(GitReader(git, "HEAD")) if git.has_head() else MemoryReader()
    revs = ["--cached"]
    return Unit(
        STAGED_LABEL, CachedReader(GitReader(git, None)), git.changes(revs),
        base=base, numstat=git.numstat(revs), message=message,
    )


def range_units(git: Git, rev_range: str) -> List[Unit]:
    units = []
    empty_tree: Optional[str] = None
    for commit in git.commits(rev_range):
        parent = commit.parent
        if parent is None:
            empty_tree = empty_tree or git.empty_tree()
            parent = empty_tree
        revs = [parent, commit.sha]
        short = commit.sha[:SHORT_SHA]
        units.append(Unit(
            f"@{short}", CachedReader(GitReader(git, commit.sha)), git.changes(revs),
            base=CachedReader(GitReader(git, parent)), numstat=git.numstat(revs),
            message=git.message(commit.sha), commit=short,
        ))
    return units


def repo_relative(git: Git, paths: Sequence[str]) -> List[str]:
    """Ścieżki z wiersza poleceń (względem katalogu bieżącego) jako ścieżki względem korzenia repozytorium."""
    result = []
    for path in paths:
        relative = os.path.relpath(os.path.abspath(path), git.root).replace(os.sep, "/")
        if relative.startswith(".."):
            raise ValueError(f"ścieżka poza repozytorium: {path}")
        result.append("" if relative == "." else posixpath.normpath(relative))
    return [path for path in result if path] if all(result) else []


def tree_unit(git: Git, paths: Sequence[str]) -> Unit:
    requested = repo_relative(git, paths)
    reader = WorktreeReader(git.root)
    files = [path for path in git.tracked_files() if is_under(path, requested)]
    present = [Change("M", path) for path in files if os.path.isfile(os.path.join(git.root, path))]
    return Unit("", reader, present, requested=requested)


def run_units(units: Sequence[Unit], settings: Settings) -> List[Finding]:
    findings: List[Finding] = []
    for unit in units:
        findings.extend(evaluate_unit(unit, settings))
    return findings


def baseline_entries(unit: Unit, settings: Settings) -> List[str]:
    """Wszystkie pozycje drzewa ponad progiem ostrzeżenia (``--write-baseline``), posortowane."""
    entries = set()
    for change in unit.changes:
        metrics = analyze_change(change, unit, settings.scope)
        if metrics is not None:
            entries.update(_entries_over_warning(metrics))
    return sorted(entries)


def _entries_over_warning(metrics: FileMetrics) -> List[str]:
    entries = [metrics.path] if metrics.lines > THRESHOLDS[FILE_LINES][0] else []
    for func in metrics.functions:
        if any(value > THRESHOLDS[metric][0] for metric, value in func.values.items()):
            entries.append(item_key(metrics.path, func.name))
    return entries
