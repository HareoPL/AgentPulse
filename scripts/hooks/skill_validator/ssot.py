"""Kontrola dryfu SSOT: ``metadata.ssot`` (plik źródłowy w repozytorium) i ``metadata.ssot-sha256`` (jego skrót).

Skrót liczony po normalizacji CRLF→LF, żeby ten sam plik na Windows (``core.autocrlf``) i w kontenerze dawał tę samą
wartość. Ścieżka źródła jest względna wobec korzenia repozytorium i nie może z niego wychodzić.
"""

from __future__ import annotations

import hashlib
import os
from typing import Dict, List

from .model import KIND_STR, Finding, Node, Scalar, block

SKILL_FILE = "SKILL.md"


def normalized_sha256(data: bytes) -> str:
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def _meta_string(metadata: Dict[str, Node], key: str) -> str:
    node = metadata.get(key)
    return node.text.strip() if isinstance(node, Scalar) and node.kind == KIND_STR else ""


def _source_path(repo_root: str, ssot: str) -> str:
    root = os.path.abspath(repo_root)
    full = os.path.abspath(os.path.join(root, ssot))
    return full if full == root or full.startswith(root + os.sep) else ""


def check_ssot(fields: Dict[str, Node], repo_root: str) -> List[Finding]:
    """Ustalenia ``BLOCK`` dla zadeklarowanego ``metadata.ssot`` bez pliku albo z rozjazdem skrótu."""
    metadata = fields.get("metadata")
    if not isinstance(metadata, dict):
        return []
    ssot = _meta_string(metadata, "ssot")
    if not ssot:
        return []
    expected = _meta_string(metadata, "ssot-sha256").lower()
    if not expected:
        return [block(SKILL_FILE, f"metadata.ssot={ssot!r} bez metadata.ssot-sha256")]
    full = _source_path(repo_root, ssot)
    if not full or not os.path.isfile(full):
        return [block(SKILL_FILE, f"metadata.ssot: brak pliku {ssot!r} w {repo_root!r}")]
    with open(full, "rb") as handle:
        actual = normalized_sha256(handle.read())
    if actual != expected:
        return [block(SKILL_FILE, f"metadata.ssot-sha256 {expected} ≠ SHA-256 pliku {ssot} {actual} (dryf SSOT)")]
    return []
