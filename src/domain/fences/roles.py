"""Czysta logika domenowa rozpoznawania ról wykonawcy i recenzenta w płotach zadań (AGP-174).

Jedno źródło prawdy dla formatów nagłówka `> **Rola:**` (AGP-028), dedukcji roli ze ścieżek
oraz parsowania listy narzędzi `tools:` z frontmattera YAML profilu agenta.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

_ARROW_RE = re.compile(r"\s*(?:➔|->|→)\s*")
_ROLE_TOKEN_RE = re.compile(r"([A-Za-z0-9_-]+)")
_ROLE_LINE_RE = re.compile(r"^[ \t]*>\s*\*\*Rola:\*\*[ \t]*(.*)$", re.MULTILINE)
_ROLE_IMPL_RE = re.compile(r"^[ \t]*>\s*\*\*Rola implementacji:\*\*[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
_ROLE_VERIFY_RE = re.compile(r"^[ \t]*>\s*\*\*Rola weryfikacji:\*\*[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
_WRITER_TOOLS = frozenset({"Write", "Edit"})

_PATH_ROLE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("web/", "index.html", "app.js", "styles.css", "frontend", "ui/"), "ui-developer"),
    (("bsp/", "driver", "drivers/"), "fw-bsp-developer"),
    (("hw/", "kicad", "pcb", "hardware"), "hw-kicad-engineer"),
    (("hil", "test_hil", "external/"), "qa-hil-engineer"),
    (("contracts/", "contracts", "docs/plans"), "architect-planner"),
)
_CORE_PATH_KEYS: tuple[str, ...] = ("src/", "core/", "lib/", "app/")


@dataclass(frozen=True)
class TaskRoles:
    """Role zadeklarowane w nagłówku płotu: wykonawca i (opcjonalnie) recenzent."""

    primary: str | None
    verifier: str | None


def _role_token(raw: str) -> str | None:
    """Zwraca nazwę roli z fragmentu linii (bez backticków i komentarzy HTML) albo None dla placeholdera."""
    cleaned = re.sub(r"<!--.*?-->", "", raw).strip().strip("`* ")
    m = _ROLE_TOKEN_RE.match(cleaned)
    return m.group(1) if m else None


def parse_task_roles(text: str) -> TaskRoles:
    """Rozpoznaje `> **Rola:** a`, `> **Rola:** a ➔ b` (`->`, `→`) oraz parę `Rola implementacji`/`Rola weryfikacji`."""
    m_impl = _ROLE_IMPL_RE.search(text)
    if m_impl:
        m_verify = _ROLE_VERIFY_RE.search(text)
        return TaskRoles(_role_token(m_impl.group(1)), _role_token(m_verify.group(1)) if m_verify else None)
    m_line = _ROLE_LINE_RE.search(text)
    if not m_line:
        return TaskRoles(None, None)
    parts = _ARROW_RE.split(re.sub(r"<!--.*?-->", "", m_line.group(1)), maxsplit=1)
    return TaskRoles(_role_token(parts[0]), _role_token(parts[1]) if len(parts) > 1 else None)


def _match_path_role(path_lower: str) -> str | None:
    """Dopasowuje pierwszą regułę ścieżki do roli agenta."""
    for keys, role in _PATH_ROLE_RULES:
        if any(k in path_lower for k in keys):
            return role
    return None


def _role_from_paths(paths: Sequence[str]) -> str:
    """Dedukuje rolę wykonawcy ze ścieżek płotu, gdy nagłówek jej nie deklaruje."""
    for p in paths:
        matched = _match_path_role(p.lower())
        if matched is not None:
            return matched
    if any(k in p.lower() for p in paths for k in _CORE_PATH_KEYS):
        return "fw-core-developer"
    return "ui-developer"


def extract_task_role(text: str, allowed_paths: list[str] | None = None) -> str:
    """Zwraca rolę wykonawcy (`primary_role`) z nagłówka płotu albo dedukcję ze ścieżek."""
    return parse_task_roles(text).primary or _role_from_paths(allowed_paths or [])


def _frontmatter_tools(profile_text: str) -> set[str]:
    """Czyta `tools:` z frontmattera YAML profilu agenta (zapis w linii `tools: A, B` lub lista `- A`)."""
    m = re.match(r"\A---\s*\n(.*?)\n---", profile_text, re.DOTALL)
    m_tools = re.search(r"^tools:[ \t]*(.*)\n?((?:[ \t]+-[^\n]*\n?)*)", m.group(1) + "\n", re.MULTILINE) if m else None
    if not m_tools:
        return set()
    inline = [t.strip() for t in m_tools.group(1).strip("[] ").split(",")]
    listed = [ln.strip()[1:].strip() for ln in m_tools.group(2).splitlines()]
    return {t for t in inline + listed if t}
