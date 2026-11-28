"""Odczyt poziomu Agenta Zarządcy z `<ws>/.apcfg/agentpulse.json` (AGP-048, D-26).

Jedno miejsce odczytu klucza `supervisor_level` dla polecenia startowego Zarządcy, cyklu pytań demona
i endpointów `/api/supervisor/*`. Brak pliku, brak klucza, uszkodzony JSON albo wartość spoza {Z1, Z2} ⇒ `Z1`.
Adapter nie importuje warstwy `domain/` (kb_layer_packages: `adapters` → `ports`), więc zbiór poziomów
jest tu zapisany wprost; parzystość z `src.domain.supervisor_inbox.SUPERVISOR_LEVELS` sprawdza test.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path

from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.supervisor_config")

CONFIG_FILENAME = "agentpulse.json"
SUPERVISOR_LEVEL_KEY = "supervisor_level"
DEFAULT_SUPERVISOR_LEVEL = "Z1"
SUPERVISOR_LEVELS: tuple[str, ...] = ("Z1", "Z2")


def read_supervisor_level(ws: Path | str) -> str:
    """Zwraca `"Z1"` albo `"Z2"` z konfiguracji przestrzeni `ws`; każdy błąd odczytu ⇒ `"Z1"`."""
    try:
        cfg_file = resolve_apcfg_path(Path(ws), CONFIG_FILENAME)
        if not cfg_file.is_file():
            return DEFAULT_SUPERVISOR_LEVEL
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Poziom Zarządcy: nie odczytano konfiguracji w %s (%s) — przyjmuję Z1.", ws, exc)
        return DEFAULT_SUPERVISOR_LEVEL
    value = data.get(SUPERVISOR_LEVEL_KEY) if isinstance(data, dict) else None
    return value if isinstance(value, str) and value in SUPERVISOR_LEVELS else DEFAULT_SUPERVISOR_LEVEL
