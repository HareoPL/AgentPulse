"""Wiersz poleceń ``validate_skill.py <ścieżka...> [--public] [--check-ssot <korzeń_repo>]``.

Kody wyjścia: 0 — brak ustaleń ``BLOCK`` (``WARN`` wypisywane bez błędu); 1 — co najmniej jedno ``BLOCK``;
2 — błędne argumenty albo nieistniejąca ścieżka wejściowa. Raport na stdout, po jednym ustaleniu w linii.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional, Sequence, TextIO

from .content_checks import check_contents
from .frontmatter import parse_frontmatter
from .link_checks import check_links
from .model import BLOCK, WARN, Finding, SkillPackage, block
from .package import load_package
from .script_checks import check_scripts
from .spec_checks import SKILL_FILE, check_spec
from .ssot import check_ssot

EXIT_OK, EXIT_BLOCK, EXIT_USAGE = 0, 1, 2
DESCRIPTION = (
    "Walidator paczek Agent Skills (katalog albo .zip): specyfikacja agentskills.io, budżety kontekstu, "
    "higiena ścieżek, sekretów i Unicode, linki względne, audyt scripts/, ochrona przed Zip Slip i dryfem SSOT."
)


class UsageError(Exception):
    """Błąd użycia narzędzia (kod wyjścia 2)."""


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> None:  # type: ignore[override]
        raise UsageError(message)


def build_parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="validate_skill.py", description=DESCRIPTION)
    parser.add_argument("paths", nargs="+", metavar="ŚCIEŻKA", help="katalog skilla albo archiwum .zip")
    parser.add_argument("--public", action="store_true", help="tryb publikacji: license, bez odwołań wewnętrznych")
    parser.add_argument("--check-ssot", metavar="KORZEŃ", help="sprawdź metadata.ssot-sha256 względem korzenia repo")
    return parser


def _check_inputs(args: argparse.Namespace) -> None:
    for path in args.paths:
        if os.path.isdir(path):
            continue
        if not os.path.isfile(path):
            raise UsageError(f"ścieżka nie istnieje: {path}")
        if not path.lower().endswith(".zip"):
            raise UsageError(f"ścieżka nie jest katalogiem skilla ani archiwum .zip: {path}")
    if args.check_ssot and not os.path.isdir(args.check_ssot):
        raise UsageError(f"--check-ssot: katalog nie istnieje: {args.check_ssot}")


def validate_package(package: SkillPackage, public: bool, ssot_root: Optional[str]) -> List[Finding]:
    """Wszystkie kontrole jednej paczki wczytanej do pamięci."""
    findings = list(package.findings)
    if package.from_zip and findings:
        return findings
    skill_text = package.text(SKILL_FILE)
    if skill_text is None:
        return findings + [block(SKILL_FILE, "brak pliku SKILL.md (UTF-8) w korzeniu paczki skilla")]
    front = parse_frontmatter(skill_text)
    findings += check_spec(front, skill_text, package.name, public)
    findings += check_contents(package.text_files(), public)
    findings += check_links(package)
    findings += check_scripts(package)
    if ssot_root:
        findings += check_ssot(front.fields, ssot_root)
    return findings


def report(label: str, findings: Sequence[Finding], out: TextIO) -> None:
    for finding in sorted(findings, key=lambda item: (item.level != BLOCK, item.where)):
        out.write(finding.render(label) + "\n")
    blocks = sum(1 for item in findings if item.level == BLOCK)
    warns = sum(1 for item in findings if item.level == WARN)
    mark = "✗" if blocks else "✓"
    out.write(f"{mark} validate_skill {label}: {blocks} BLOCK, {warns} WARN\n")


def main(argv: Optional[Sequence[str]] = None, out: TextIO = sys.stdout) -> int:
    try:
        args = build_parser().parse_args(argv)
        _check_inputs(args)
    except UsageError as exc:
        sys.stderr.write(f"✗ validate_skill.py: {exc}\n")
        return EXIT_USAGE
    exit_code = EXIT_OK
    for path in args.paths:
        package = load_package(path)
        findings = validate_package(package, args.public, args.check_ssot)
        report(package.label, findings, out)
        if any(item.level == BLOCK for item in findings):
            exit_code = EXIT_BLOCK
    return exit_code
