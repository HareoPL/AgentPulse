"""Odczyt poziomu, narzędzia i modelu Agenta Zarządcy z `<ws>/.apcfg/agentpulse.json` (AGP-048, AGP-226, D-26).

Jedno miejsce odczytu kluczy `supervisor_level`, `supervisor_tool` i `supervisor_model` dla polecenia startowego
Zarządcy, cyklu pytań demona i endpointów `/api/supervisor/*`. Brak pliku, brak klucza, uszkodzony JSON albo
wartość spoza dozwolonych ⇒ wartość domyślna (`Z1`, `claude`, pusty model). Adapter nie importuje warstwy
`domain/` (kb_layer_packages: `adapters` → `ports`), więc stałe są tu zapisane wprost; parzystość z
`src.domain.supervisor_inbox` i `src.domain.supervisor_agy` sprawdzają testy.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.supervisor_config")

CONFIG_FILENAME = "agentpulse.json"
SUPERVISOR_LEVEL_KEY = "supervisor_level"
DEFAULT_SUPERVISOR_LEVEL = "Z1"
SUPERVISOR_LEVELS: tuple[str, ...] = ("Z1", "Z2")
SUPERVISOR_TOOL_KEY = "supervisor_tool"
SUPERVISOR_MODEL_KEY = "supervisor_model"
DEFAULT_SUPERVISOR_TOOL = "claude"
SUPPORTED_SUPERVISOR_TOOLS: tuple[str, ...] = ("claude", "agy")
SUPERVISOR_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{0,128}$")

_MISSING = object()


def _read_config_value(ws: Path | str, key: str) -> Any:
    """Wartość klucza z `agentpulse.json` przestrzeni `ws`; brak pliku, klucza albo błąd odczytu ⇒ `_MISSING`."""
    try:
        cfg_file = resolve_apcfg_path(Path(ws), CONFIG_FILENAME)
        if not cfg_file.is_file():
            return _MISSING
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Zarządca: nie odczytano konfiguracji w %s (%s) — przyjmuję wartość domyślną %s.", ws, exc, key)
        return _MISSING
    return data.get(key, _MISSING) if isinstance(data, dict) else _MISSING


def read_supervisor_level(ws: Path | str) -> str:
    """Zwraca `"Z1"` albo `"Z2"` z konfiguracji przestrzeni `ws`; każdy błąd odczytu ⇒ `"Z1"`."""
    value = _read_config_value(ws, SUPERVISOR_LEVEL_KEY)
    return value if isinstance(value, str) and value in SUPERVISOR_LEVELS else DEFAULT_SUPERVISOR_LEVEL


def read_supervisor_tool(ws: Path | str) -> str:
    """Zwraca `"claude"` albo `"agy"`; brak pliku, klucza, błąd albo wartość spoza listy ⇒ `"claude"`."""
    value = _read_config_value(ws, SUPERVISOR_TOOL_KEY)
    cleaned = value.strip().lower() if isinstance(value, str) else ""
    return cleaned if cleaned in SUPPORTED_SUPERVISOR_TOOLS else DEFAULT_SUPERVISOR_TOOL


def read_supervisor_model(ws: Path | str) -> str:
    """Zwraca model Zarządcy; brak, błąd albo wartość niezgodna z `SUPERVISOR_MODEL_RE` ⇒ `""` (model domyślny)."""
    value = _read_config_value(ws, SUPERVISOR_MODEL_KEY)
    cleaned = value.strip() if isinstance(value, str) else ""
    return cleaned if SUPERVISOR_MODEL_RE.fullmatch(cleaned) else ""
