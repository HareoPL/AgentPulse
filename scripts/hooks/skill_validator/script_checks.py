"""Statyczny audyt plików ``scripts/`` paczki skilla: sieć, pobieranie, ``eval``, dekodowanie base64, instalacja
pakietów i odczyt sekretów są blokowane — skill dostarcza wiedzę, a obcy kod wykonywalny wchodzi tylko po przeglądzie."""

from __future__ import annotations

import re
from typing import List, Pattern, Tuple

from .content_checks import scan_rules
from .model import Finding, SkillPackage

SCRIPTS_PREFIX = "scripts/"
SCRIPT_RULES: Tuple[Tuple[str, Pattern[str]], ...] = (
    ("skrypt: pobieranie przez curl", re.compile(r"\bcurl\b")),
    ("skrypt: pobieranie przez wget", re.compile(r"\bwget\b")),
    ("skrypt: adres http(s)://", re.compile(r"https?://")),
    ("skrypt: urllib.request", re.compile(r"urllib\.request")),
    ("skrypt: gniazdo sieciowe (socket)", re.compile(r"\bsocket\b")),
    ("skrypt: eval", re.compile(r"\beval\b")),
    ("skrypt: dekodowanie base64", re.compile(r"base64\s+(-d\b|--decode)")),
    ("skrypt: pip install", re.compile(r"\bpip3?\s+install\b")),
    ("skrypt: npm install", re.compile(r"\bnpm\s+(install|i)\b")),
    ("skrypt: npx", re.compile(r"\bnpx\b")),
    ("skrypt: odczyt sekretów (.env, id_rsa, .pem)", re.compile(r"\.env\b|id_rsa|\.pem\b")),
)


def check_scripts(package: SkillPackage) -> List[Finding]:
    """Wzorce zakazane we wszystkich plikach pod ``scripts/`` (binaria dekodowane z zastępowaniem znaków)."""
    findings: List[Finding] = []
    for rel in sorted(package.files):
        if rel.startswith(SCRIPTS_PREFIX):
            text = package.files[rel].decode("utf-8", errors="replace")
            findings += scan_rules(rel, text, SCRIPT_RULES)
    return findings
