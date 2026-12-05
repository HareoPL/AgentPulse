"""Zgodność ``SKILL.md`` ze specyfikacją agentskills.io i budżety kontekstu (nazwa, opis, rozmiar, klucze, metadata)."""

from __future__ import annotations

import re
from typing import Dict, List

from .model import KIND_STR, Finding, FrontMatter, Node, Scalar, block, warn

SKILL_FILE = "SKILL.md"
NAME_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?$")
DESCRIPTION_WARN, DESCRIPTION_BLOCK = 500, 1024
LINES_WARN, LINES_BLOCK = 150, 500
CHARS_WARN, CHARS_BLOCK = 4500, 15000
STANDARD_KEYS = ("name", "description", "license", "compatibility", "metadata", "allowed-tools", "homepage")
CLAUDE_KEYS = ("context", "agent", "argument-hint", "model", "user-invocable", "disable-model-invocation")
KIND_LABELS = {
    "date": "niecytowana data (YAML 1.1 daje datetime.date)",
    "number": "niecytowana liczba",
    "bool": "niecytowany boolean",
    "null": "pusta wartość (null)",
    "flow": "kolekcja w zapisie {…}/[…]",
}


def _describe(node: Node) -> str:
    if isinstance(node, dict):
        return "zagnieżdżona mapa"
    if isinstance(node, list):
        return "zagnieżdżona lista"
    return KIND_LABELS.get(node.kind, node.kind)


def _string(fields: Dict[str, Node], key: str) -> str:
    node = fields.get(key)
    return node.text if isinstance(node, Scalar) and node.kind == KIND_STR else ""


def check_name(fields: Dict[str, Node], dirname: str) -> List[Finding]:
    node = fields.get("name")
    if not isinstance(node, Scalar) or node.kind != KIND_STR or not node.text:
        return [block(SKILL_FILE, "pole 'name' wymagane jako napis")]
    name = node.text
    findings: List[Finding] = []
    if not NAME_RE.match(name):
        findings.append(block(SKILL_FILE, f"name {name!r} niezgodne z ^[a-z0-9]([a-z0-9-]{{0,62}}[a-z0-9])?$"))
    if "--" in name:
        findings.append(block(SKILL_FILE, f"name {name!r} zawiera podwójny myślnik '--'"))
    if name != dirname:
        findings.append(block(SKILL_FILE, f"name {name!r} różne od nazwy katalogu skilla {dirname!r}"))
    return findings


def check_description(fields: Dict[str, Node]) -> List[Finding]:
    text = _string(fields, "description").strip()
    if not text:
        return [block(SKILL_FILE, "pole 'description' wymagane jako niepusty napis")]
    if len(text) > DESCRIPTION_BLOCK:
        return [block(SKILL_FILE, f"description ma {len(text)} znaków > {DESCRIPTION_BLOCK} (limit specyfikacji)")]
    if len(text) > DESCRIPTION_WARN:
        return [warn(SKILL_FILE, f"description ma {len(text)} znaków > {DESCRIPTION_WARN} (budżet kontekstu)")]
    return []


def check_size(text: str) -> List[Finding]:
    lines = len(text.splitlines())
    chars = len(text)
    where = f"{SKILL_FILE} ({lines} linii, {chars} znaków)"
    if lines > LINES_BLOCK or chars > CHARS_BLOCK:
        return [block(where, f"rozmiar ponad {LINES_BLOCK} linii lub {CHARS_BLOCK} znaków — przenieś treść do references/")]
    if lines > LINES_WARN or chars > CHARS_WARN:
        return [warn(where, f"rozmiar ponad {LINES_WARN} linii lub {CHARS_WARN} znaków (budżet kontekstu)")]
    return []


def check_keys(fields: Dict[str, Node], public: bool) -> List[Finding]:
    findings: List[Finding] = []
    for key in fields:
        if key in STANDARD_KEYS:
            continue
        if key in CLAUDE_KEYS:
            maker = block if public else warn
            findings.append(maker(SKILL_FILE, f"klucz {key!r} specyficzny dla Claude Code (poza agentskills.io)"))
        else:
            findings.append(block(SKILL_FILE, f"nieznany klucz najwyższego poziomu {key!r}"))
    return findings


def check_metadata(fields: Dict[str, Node]) -> List[Finding]:
    node = fields.get("metadata")
    if not isinstance(node, dict):
        return [block(SKILL_FILE, "brak mapy 'metadata' (wymagane metadata.version)")]
    findings: List[Finding] = []
    for key, value in node.items():
        if not isinstance(value, Scalar) or value.kind != KIND_STR:
            findings.append(block(SKILL_FILE, f"metadata.{key}: {_describe(value)} — wymagany napis (ujmij w cudzysłów)"))
    if not _string(node, "version").strip():
        findings.append(block(SKILL_FILE, "brak niepustego metadata.version"))
    return findings


def check_spec(front: FrontMatter, text: str, dirname: str, public: bool) -> List[Finding]:
    """Wszystkie kontrole specyfikacji dla sparsowanego frontmattera i treści ``SKILL.md``."""
    findings = [block(SKILL_FILE, f"frontmatter: {error}") for error in front.errors]
    if not front.fields:
        return findings + check_size(text)
    findings += check_name(front.fields, dirname)
    findings += check_description(front.fields)
    findings += check_keys(front.fields, public)
    findings += check_metadata(front.fields)
    if public and not _string(front.fields, "license").strip():
        findings.append(block(SKILL_FILE, "tryb --public wymaga pola 'license'"))
    return findings + check_size(text)
