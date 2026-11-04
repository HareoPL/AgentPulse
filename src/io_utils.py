"""Bezpieczne operacje wejścia/wyjścia (Atomic File I/O).

Wzorzec zapisu atomowego przez plik tymczasowy (.tmp) oraz os.replace zapobiega
uszkodzeniu stanu (ang. bricking / file corruption) w razie awarii, braku prądu
lub nagłego przerwania procesu w środowiskach Windows i POSIX.
Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.io_utils")


def atomic_write_text(
    path: Path | str,
    content: str,
    encoding: str = "utf-8",
) -> None:
    """Atomowo zapisuje tekst do pliku przy użyciu pliku tymczasowego (.tmp) i os.replace.

    Wymusza fizyczny zrzut bufora na dysk (os.fsync) przed atomową zamianą.
    """
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(f"{target.name}.tmp")

    try:
        with open(temp_path, "w", encoding=encoding) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, target)
    except Exception as e:
        logger.error("Błąd atomowego zapisu pliku %s: %s", target, e)
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        raise


def atomic_write_json(
    path: Path | str,
    data: Any,
    indent: int = 2,
    ensure_ascii: bool = False,
    encoding: str = "utf-8",
) -> None:
    """Atomowo serializuje i zapisuje strukturę danych do pliku JSON."""
    content = json.dumps(data, indent=indent, ensure_ascii=ensure_ascii) + "\n"
    atomic_write_text(path, content, encoding=encoding)
