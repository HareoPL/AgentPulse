"""Higiena treści plików tekstowych paczki: niewidzialny Unicode, sekrety, ścieżki osobowe, placeholdery, tryb publiczny."""

from __future__ import annotations

import re
from typing import Dict, Iterable, List, Pattern, Tuple

from .model import Finding, block

MAX_PER_RULE = 3
INVISIBLE_RANGES: Tuple[Tuple[int, int], ...] = (
    (0x200B, 0x200F),
    (0x202A, 0x202E),
    (0x2060, 0x2060),
    (0x2066, 0x2069),
    (0xFEFF, 0xFEFF),
    (0xE0000, 0xE007F),
)
BOM = 0xFEFF
SECRET_RULES: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("klucz API Anthropic (sk-ant-)", re.compile(r"sk-ant-")),
    ("klucz API (sk-…)", re.compile(r"sk-[A-Za-z0-9]{20,}")),
    ("token GitHub (ghp_)", re.compile(r"ghp_")),
    ("token GitHub (github_pat_)", re.compile(r"github_pat_")),
    ("klucz AWS (AKIA…)", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("klucz prywatny PEM", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("token Slack (xox?-)", re.compile(r"xox[baprs]-")),
)
PATH_RULES: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("ścieżka lokalna C:\\Users\\", re.compile(r"[Cc]:\\+Users\\")),
    ("ścieżka lokalna C:/Users/", re.compile(r"[Cc]:/Users/")),
    ("ścieżka lokalna C:/.Code/", re.compile(r"[Cc]:/\.Code/")),
    ("ścieżka osobowa /Users/<nazwa>/", re.compile(r"/Users/[^/\s]+/")),
    ("ścieżka osobowa /home/<nazwa>/", re.compile(r"/home/[^/\s]+/")),
    ("ścieżka do repozytorium Second Brain obok projektu", re.compile(r"\.\./secound-brain")),
)
PLACEHOLDER_RULES: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("niewypełniony placeholder {{…}}", re.compile(r"(^|[^$])\{\{")),
    ("niewypełniony placeholder WYPEŁNIJ", re.compile(r"WYPEŁNIJ")),
    ("niewypełniony placeholder <SHA>", re.compile(r"<SHA>")),
)
PUBLIC_RULES: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("odwołanie wewnętrzne (Second Brain / AgentPulse)", re.compile(r"secound-brain|AgentPulse", re.IGNORECASE)),
    ("odwołanie do katalogu wewnętrznego", re.compile(r"0[0-4]_(System|Projects|Areas|Resources|Archive)/")),
    ("identyfikator ticketu wewnętrznego", re.compile(r"(?<![A-Za-z0-9])(AGP|SB|MR)-")),
    ("prywatny adres IPv4 (RFC1918)", re.compile(
        r"(?<![\d.])(10\.\d{1,3}|192\.168|172\.(1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\d])")),
)


def is_invisible(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in INVISIBLE_RANGES)


def check_unicode(rel: str, text: str) -> List[Finding]:
    findings: List[Finding] = []
    for number, line in enumerate(text.split("\n"), start=1):
        for column, char in enumerate(line):
            if not is_invisible(char) or (number == 1 and column == 0 and ord(char) == BOM):
                continue
            findings.append(block(f"{rel}:{number}", f"niewidzialny / dwukierunkowy znak Unicode U+{ord(char):04X}"))
            if len(findings) >= MAX_PER_RULE:
                return findings
    return findings


def scan_rules(rel: str, text: str, rules: Iterable[Tuple[str, Pattern[str]]]) -> List[Finding]:
    """Trafienia wzorców w liniach pliku: najwyżej ``MAX_PER_RULE`` ustaleń na regułę."""
    findings: List[Finding] = []
    lines = text.split("\n")
    for label, pattern in rules:
        hits = [number for number, line in enumerate(lines, start=1) if pattern.search(line)]
        findings += [block(f"{rel}:{number}", label) for number in hits[:MAX_PER_RULE]]
    return findings


def check_contents(texts: Dict[str, str], public: bool) -> List[Finding]:
    """Kontrole treści dla wszystkich plików tekstowych paczki (ścieżka względna → treść)."""
    rules = SECRET_RULES + PATH_RULES + PLACEHOLDER_RULES + (PUBLIC_RULES if public else ())
    findings: List[Finding] = []
    for rel, text in texts.items():
        findings += check_unicode(rel, text)
        findings += scan_rules(rel, text, rules)
    return findings
