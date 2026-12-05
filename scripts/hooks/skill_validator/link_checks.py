"""Linki względne w plikach Markdown paczki: cel musi istnieć wewnątrz skilla, bez ``..`` poza korzeń i bez symlinków.

Linki ``[tekst](cel)`` sprawdzane są poza ogrodzonymi blokami kodu; gołe odwołania ``references/…``, ``scripts/…``,
``assets/…`` (względem korzenia skilla) — dodatkowo poza kodem inline. Adresy ze schematem i kotwice pomijamy.
"""

from __future__ import annotations

import posixpath
import re
from typing import Iterator, List, Set, Tuple

from .model import Finding, SkillPackage, block

FENCE_RE = re.compile(r"^\s*(```|~~~)")
LINK_RE = re.compile(r"\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)")
INLINE_CODE_RE = re.compile(r"`+[^`]*`+")
BARE_RE = re.compile(r"(?<![\w./\\-])(?:references|scripts|assets)/[\w./-]*[\w-]")
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")


def prose_lines(text: str) -> Iterator[Tuple[int, str]]:
    """Linie poza ogrodzonymi blokami kodu (numer linii od 1)."""
    fence = ""
    for number, line in enumerate(text.split("\n"), start=1):
        match = FENCE_RE.match(line)
        if match and (not fence or match.group(1) == fence):
            fence = "" if fence else match.group(1)
            continue
        if not fence:
            yield number, line


def resolve(base_dir: str, target: str) -> str:
    """Ścieżka celu względem korzenia skilla; wynik zaczynający się od ``..`` oznacza ucieczkę poza korzeń."""
    joined = posixpath.join(base_dir, target) if base_dir else target
    return posixpath.normpath(joined)


def target_problem(package: SkillPackage, base_dir: str, target: str) -> str:
    path = target.split("#", 1)[0].split("?", 1)[0]
    if not path:
        return ""
    if path.startswith(("/", "\\")):
        return f"link bezwzględny {target!r} (dozwolone tylko ścieżki wewnątrz skilla)"
    resolved = resolve(base_dir, path)
    if resolved == ".." or resolved.startswith("../"):
        return f"link {target!r} wychodzi poza katalog skilla"
    return _existence_problem(package, resolved, target)


def _existence_problem(package: SkillPackage, resolved: str, target: str) -> str:
    symlinks: Set[str] = set(package.symlinks)
    if any(resolved == link or resolved.startswith(link + "/") for link in symlinks):
        return f"link {target!r} wskazuje dowiązanie symboliczne"
    if resolved in package.files or any(rel.startswith(resolved.rstrip("/") + "/") for rel in package.files):
        return ""
    return f"zerwany link {target!r} (brak pliku {resolved} w skillu)"


def _link_findings(package: SkillPackage, rel: str, text: str) -> List[Finding]:
    base_dir = posixpath.dirname(rel)
    findings: List[Finding] = []
    for number, line in prose_lines(text):
        for target in LINK_RE.findall(line):
            if SCHEME_RE.match(target) or target.startswith("#"):
                continue
            problem = target_problem(package, base_dir, target)
            if problem:
                findings.append(block(f"{rel}:{number}", problem))
    return findings


def _bare_findings(package: SkillPackage, rel: str, text: str) -> List[Finding]:
    findings: List[Finding] = []
    for number, line in prose_lines(text):
        prose = INLINE_CODE_RE.sub(" ", LINK_RE.sub(" ", line))
        for target in BARE_RE.findall(prose):
            problem = target_problem(package, "", target)
            if problem:
                findings.append(block(f"{rel}:{number}", f"gołe odwołanie: {problem}"))
    return findings


def check_links(package: SkillPackage) -> List[Finding]:
    """Linki i gołe odwołania ścieżkowe we wszystkich plikach ``.md`` paczki."""
    findings: List[Finding] = []
    for rel, text in package.text_files().items():
        if rel.lower().endswith(".md"):
            findings += _link_findings(package, rel, text)
            findings += _bare_findings(package, rel, text)
    return findings
