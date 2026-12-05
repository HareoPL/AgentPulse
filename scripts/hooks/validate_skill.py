#!/usr/bin/env python3
"""validate_skill — walidator paczek Agent Skills (standard 1.9.2, SB-065).

Cienki punkt wejścia pakietu ``skill_validator/`` obok tego pliku; wywołanie np.
``python3 scripts/hooks/validate_skill.py .claude/skills/<nazwa> [--public] [--check-ssot <korzeń_repo>]``
albo ``bash scripts/hooks/import-skill.sh --validate <katalog-lub-zip>``. Wyłącznie biblioteka standardowa;
badany katalog nie musi być repozytorium gita. Kody: 0 — bez BLOCK, 1 — BLOCK, 2 — błąd argumentów.
"""

from __future__ import annotations

import os
import sys

HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
# Katalog skryptu na końcu ścieżki importu: plik o nazwie modułu standardowego obok skryptu nie przesłania
# modułu standardowego (ta sama zasada co w check_quality.py).
sys.path[:] = [entry for entry in sys.path if os.path.abspath(entry or os.curdir) != HOOKS_DIR] + [HOOKS_DIR]

from skill_validator.cli import main  # noqa: E402 — import po ustawieniu ścieżki pakietu obok skryptu


def _utf8_streams() -> None:
    """Komunikaty po polsku: stdout i stderr w UTF-8 niezależnie od strony kodowej konsoli."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
