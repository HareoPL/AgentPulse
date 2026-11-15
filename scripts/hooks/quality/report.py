"""Raport ustaleń: linia tekstu na ustalenie z podsumowaniem albo dokument JSON (płot SB-020, pkt 7).

Linia: ``WARN|BLOCK <ścieżka>[::<nazwa>] <metryka>=<wartość> (ostrzeżenie > X, blokada > Y) [dopiski] — komunikat``;
progi tylko dla metryk z tabeli normy, ``(commit <sha>)`` tylko w trybie ``--range``.
"""

from __future__ import annotations

import json
from typing import Dict, List, Sequence

from .model import BLOCK, WARN, Finding

LEVEL_ORDER = {BLOCK: 0, WARN: 1}


def sort_findings(findings: Sequence[Finding]) -> List[Finding]:
    """Kolejność stabilna: commit (jak w zakresie), ścieżka, nazwa, metryka."""
    commits: Dict[str, int] = {}
    for finding in findings:
        commits.setdefault(finding.commit or "", len(commits))
    return sorted(
        findings,
        key=lambda f: (commits[f.commit or ""], f.path, f.name or "", f.metric, LEVEL_ORDER[f.level]),
    )


def summary(findings: Sequence[Finding]) -> Dict[str, int]:
    return {
        "warn": sum(1 for finding in findings if finding.level == WARN),
        "block": sum(1 for finding in findings if finding.level == BLOCK),
    }


def _thresholds_text(finding: Finding) -> str:
    warn, block = finding.thresholds()
    if warn is None:
        return ""
    block_text = f"> {block}" if block is not None else "brak"
    return f" (ostrzeżenie > {warn}, blokada {block_text})"


def format_finding(finding: Finding) -> str:
    line = f"{finding.level} {finding.key} {finding.metric}={finding.value}{_thresholds_text(finding)}"
    if finding.notes:
        line += f" [{', '.join(finding.notes)}]"
    if finding.message:
        line += f" — {finding.message}"
    if finding.commit:
        line += f" (commit {finding.commit})"
    return line


def render_text(findings: Sequence[Finding], mode: str) -> str:
    counts = summary(findings)
    lines = [format_finding(finding) for finding in findings]
    lines.append(f"Podsumowanie: WARN {counts['warn']}, BLOCK {counts['block']} (tryb {mode})")
    return "\n".join(lines) + "\n"


def finding_document(finding: Finding) -> Dict[str, object]:
    warn, block = finding.thresholds()
    return {
        "poziom": finding.level,
        "sciezka": finding.path,
        "nazwa": finding.name,
        "metryka": finding.metric,
        "wartosc": finding.value,
        "prog_ostrzezenia": warn,
        "prog_blokady": block,
        "dopiski": list(finding.notes),
        "komunikat": finding.message,
        "commit": finding.commit,
    }


def render_json(findings: Sequence[Finding]) -> str:
    document = {"ustalenia": [finding_document(f) for f in findings], "podsumowanie": summary(findings)}
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"
