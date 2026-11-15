"""Interfejs wiersza poleceń ``check_quality`` (opcje, wyjście i kody wyjścia wg płotu SB-020).

Kody: 0 — brak blokad albo ``--mode warn``; 1 — co najmniej jedna blokada w ``--mode block`` (domyślnie);
2 — błąd użycia albo błąd wewnętrzny. Raport na stdout, diagnostyka przez ``logging`` na stderr.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from typing import List, Optional, Sequence, TextIO

from .baseline import write_list_atomic
from .evaluate import Settings
from .gitsource import Git, GitError, split_range
from .report import render_json, render_text, sort_findings, summary
from .runner import baseline_entries, range_units, repo_relative, run_units, staged_unit, tree_unit
from .scope import Scope
from .units import Unit

LOG = logging.getLogger("check_quality")
EXIT_OK, EXIT_BLOCK, EXIT_ERROR = 0, 1, 2
DESCRIPTION = (
    "Metryki jakości kodu wg normy 02_Areas/Code_Quality/ (Second Brain): ostrzeżenia i blokady dla zmiany "
    "w repozytorium z katalogu bieżącego."
)


class UsageError(Exception):
    """Błąd użycia narzędzia (kod wyjścia 2)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="check_quality.py", description=DESCRIPTION)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--staged", action="store_true", help="indeks względem HEAD (jak pre-commit)")
    source.add_argument("--range", metavar="BASE..HEAD", help="każdy commit zakresu względem pierwszego rodzica")
    source.add_argument("--all", action="store_true", help="całe drzewo albo podane ścieżki, wszystko jako istniejące")
    source.add_argument("--write-baseline", metavar="PLIK", help="zapisz listę startową: pozycje ponad ostrzeżeniem")
    parser.add_argument("paths", nargs="*", metavar="ŚCIEŻKA", help="ścieżki dla --all / --write-baseline")
    parser.add_argument("--baseline", metavar="PLIK", help="plik listy startowej (ścieżka w repozytorium)")
    parser.add_argument("--message-file", metavar="PLIK", help="komunikat commita ze stopkami (przy --staged)")
    parser.add_argument("--exclude", metavar="WYRAŻENIE", action="append", default=[], help="wykluczenie (re)")
    parser.add_argument("--mode", choices=("warn", "block"), default="block", help="warn = kod 0 zawsze")
    parser.add_argument("--json", action="store_true", help="dokument JSON zamiast linii tekstu")
    parser.add_argument("-v", "--verbose", action="store_true", help="diagnostyka (logging DEBUG) na stderr")
    return parser


def _validate(args: argparse.Namespace) -> None:
    if args.paths and not (args.all or args.write_baseline):
        raise UsageError("ścieżki można podać tylko z --all albo --write-baseline")
    if args.message_file and not args.staged:
        raise UsageError("--message-file działa tylko z --staged (przy --range stopki są w commitach)")
    if args.range:
        split_range(args.range)


def _read_message(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    with open(path, encoding="utf-8", errors="replace") as handle:
        return handle.read()


def _units(git: Git, args: argparse.Namespace) -> List[Unit]:
    if args.staged:
        return [staged_unit(git, _read_message(args.message_file))]
    if args.range:
        return range_units(git, args.range)
    return [tree_unit(git, args.paths)]


def _settings(git: Git, args: argparse.Namespace) -> Settings:
    excludes = [re.compile(expression) for expression in args.exclude]
    list_path = repo_relative(git, [args.baseline])[0] if args.baseline else None
    return Settings(Scope(excludes), list_path)


def _write_baseline(git: Git, args: argparse.Namespace, settings: Settings, out: TextIO) -> int:
    entries = baseline_entries(tree_unit(git, args.paths), settings)
    count = write_list_atomic(args.write_baseline, entries)
    out.write(f"Zapisano listę startową: {args.write_baseline} — pozycji: {count}\n")
    return EXIT_OK


def execute(args: argparse.Namespace, out: TextIO) -> int:
    _validate(args)
    git = Git.from_cwd()
    settings = _settings(git, args)
    if args.write_baseline:
        return _write_baseline(git, args, settings, out)
    findings = sort_findings(run_units(_units(git, args), settings))
    out.write(render_json(findings) if args.json else render_text(findings, args.mode))
    has_block = summary(findings)["block"] > 0
    return EXIT_BLOCK if args.mode == "block" and has_block else EXIT_OK


def main(argv: Optional[Sequence[str]] = None, out: Optional[TextIO] = None) -> int:
    out = out or sys.stdout
    try:
        args = build_parser().parse_args(argv)
        logging.basicConfig(
            level=logging.DEBUG if args.verbose else logging.WARNING,
            format="check_quality: %(levelname)s: %(message)s",
        )
        return execute(args, out)
    except UsageError as exc:
        LOG.error("błąd użycia: %s", exc)
    except (GitError, OSError, ValueError, re.error) as exc:
        LOG.error("%s", exc)
    except Exception:  # noqa: BLE001 — błąd wewnętrzny = kod 2 z pełnym śladem w logu (płot SB-020, pkt 7)
        LOG.exception("błąd wewnętrzny narzędzia")
    return EXIT_ERROR
