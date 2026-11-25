#!/usr/bin/env python3
"""check_quality — metryki jakości kodu wg normy ``02_Areas/Code_Quality/`` (Second Brain, SB-020, D-07).

Cienki punkt wejścia pakietu ``quality/`` obok tego pliku; wywołanie z korzenia repozytorium, np.
``python3 scripts/hooks/check_quality.py --staged --baseline <plik listy> --message-file .git/COMMIT_EDITMSG``.
Opcje: ``python3 scripts/hooks/check_quality.py --help``.
"""

from __future__ import annotations

import os
import sys

HOOKS_DIR = os.path.dirname(os.path.abspath(__file__))
# Katalog skryptu na końcu ścieżki importu: biblioteka standardowa nie jest szukana w katalogu hooków (na wolnym
# montowaniu /workspace kontenera każda próba to wywołanie stat), a plik o nazwie modułu standardowego obok
# skryptu nie przesłania modułu standardowego.
sys.path[:] = [entry for entry in sys.path if os.path.abspath(entry or os.curdir) != HOOKS_DIR] + [HOOKS_DIR]

from quality.cli import main  # noqa: E402 — import po ustawieniu ścieżki pakietu obok skryptu


def _utf8_streams() -> None:
    """Komunikaty po polsku: stdout i stderr w UTF-8 niezależnie od strony kodowej konsoli."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


if __name__ == "__main__":
    _utf8_streams()
    sys.exit(main())
