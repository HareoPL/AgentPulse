"""Jedno źródło wyboru narzędzia CLI agenta (agy / claude) i reguł jego flag (AGP-032, AGP-035).

Moduł nie importuje `src.server` ani `src.launcher` — korzystają z niego launcher,
terminal_bridge, planner_consultant i server bez ryzyka cyklu importów. `src.ai_switch`
jest importowany leniwie (czyta `load_raw_ai_config`).
Wyrocznia flag: specyfikacja `claude --help` (2.1.318) i `agy --help` (1.5.1) — `TOOL_CAPABILITIES` (AGP-037).
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
from pathlib import Path
from typing import Any

from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.cli_tool")

SUPPORTED_TOOLS: tuple[str, ...] = ("agy", "claude")
FALLBACK_TOOL = "agy"
SUPERVISOR_ENV = "AGENTPULSE_SUPERVISOR_AGENT"
CONFIG_FILENAME = "agentpulse.json"

# AGP-037: jedno źródło możliwości narzędzia CLI. Wyrocznia: specyfikacja `claude --help` (2.1.318)
# i `agy --help` (1.5.1). Tryb = (wartość GUI, wartość flagi, opis); effort wspólne dla obu CLI.
EFFORT_LEVELS: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")
_EFFORT_SUFFIX_RE = re.compile(r"-(" + "|".join(sorted(EFFORT_LEVELS, key=len, reverse=True)) + r")$")

TOOL_CAPABILITIES: dict[str, dict[str, Any]] = {
    "claude": {
        "mode_flag": "--permission-mode",
        "modes": (
            ("accept-edits", "acceptEdits", "acceptEdits (Pół-automatyczny — akceptuje edycje plików, pyta o resztę)"),
            ("auto", "auto", "auto (Autonomiczny — klasyfikator decyduje o zgodach)"),
            ("plan", "plan", "plan (Tylko planowanie — bez edycji kodu)"),
            ("manual", "manual", "manual (Ręczny — pyta o każde narzędzie)"),
            ("dontAsk", "dontAsk", "dontAsk (Bez monitów — odmawia wszystkiego spoza listy dozwolonych)"),
            ("bypassPermissions", "bypassPermissions", "bypassPermissions (Bez kontroli uprawnień — tylko w izolacji)"),
        ),
        "default_mode": "accept-edits",
        "effort_in_model": False,
        "sandbox": False,
        "skip_permissions": True,
        "interactive_flag": "",
        "interactive_label": "Tryb interaktywny terminala (prompt pozycyjny; wyłączony = -p / --print)",
    },
    "agy": {
        "mode_flag": "--mode",
        "modes": (
            ("accept-edits", "accept-edits", "accept-edits (Pół-automatyczny — oczekuje zatwierdzenia zmian)"),
            ("auto", "auto", "auto (Autonomiczny — agent sam podejmuje decyzje i wykonuje narzędzia)"),
            ("plan", "plan", "plan (Tylko planowanie — bez edycji kodu)"),
        ),
        "default_mode": "accept-edits",
        "effort_in_model": True,
        "sandbox": True,
        "skip_permissions": True,
        "interactive_flag": "-i / --prompt-interactive",
        "interactive_label": "Tryb interaktywny terminala (-i / --prompt-interactive; wyłączony = -p)",
    },
}
DEFAULT_EFFORT = "high"


def load_ai_config(root: Path | None = None) -> dict[str, Any]:
    """Konfiguracja AI widziana przez Zarządcę, Planera i Konsultanta (AGP-035).

    Gdy zmiana AI czeka na zakończenie workerów (`pending`) albo się nie udała (`failed`),
    `default_ai_tool` / `default_model` pochodzą z `active` w `.apcfg/ai_runtime.json`,
    a nie z ustawień — przełączenie następuje dopiero po zamknięciu kart workerów.
    """
    from src.ai_switch import apply_effective_config  # import leniwy: ai_switch czyta load_raw_ai_config

    return apply_effective_config(load_raw_ai_config(root), root)


def load_raw_ai_config(root: Path | None = None) -> dict[str, Any]:
    """Czyta `agentpulse.json` tą samą regułą co serwer (`.apcfg/` lub katalog główny); {} przy braku/błędzie."""
    cfg_file = resolve_apcfg_path(root, CONFIG_FILENAME)
    if not cfg_file.is_file():
        return {}
    try:
        data = json.loads(cfg_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Nie udało się odczytać konfiguracji %s: %s", cfg_file, e)
        return {}
    return data if isinstance(data, dict) else {}


def _normalize(tool: Any) -> str:
    return str(tool or "").strip().lower()


def resolve_cli_tool(requested: str = "", cfg: dict[str, Any] | None = None, *, use_supervisor_env: bool = False) -> str:
    """Wybiera narzędzie CLI: argument > AGENTPULSE_SUPERVISOR_AGENT (Zarządca) > default_ai_tool > PATH > agy.

    Narzędzie wybrane jawnie lub w konfiguracji, którego nie ma w PATH, zostaje zwrócone
    z ostrzeżeniem — bez cichej podmiany na inne.
    """
    sources: list[tuple[str, Any]] = [("argument", requested)]
    if use_supervisor_env:
        sources.append((SUPERVISOR_ENV, os.environ.get(SUPERVISOR_ENV, "")))
    sources.append(("default_ai_tool", (cfg or {}).get("default_ai_tool")))

    for source, value in sources:
        tool = _normalize(value)
        if tool in SUPPORTED_TOOLS:
            if not shutil.which(tool):
                logger.warning("Narzędzie CLI '%s' (źródło: %s) nie jest dostępne w PATH.", tool, source)
            return tool
        if tool:
            logger.warning("Nieobsługiwane narzędzie CLI '%s' (źródło: %s) — pominięte.", tool, source)

    return next((t for t in SUPPORTED_TOOLS if shutil.which(t)), FALLBACK_TOOL)


def _caps(tool: Any) -> dict[str, Any]:
    t = _normalize(tool)
    return TOOL_CAPABILITIES[t if t in TOOL_CAPABILITIES else FALLBACK_TOOL]


def tool_capabilities(tool: str) -> dict[str, Any]:
    """Możliwości narzędzia w postaci JSON (`$defs/tool_capabilities` kontraktu pulse-api, AGP-037)."""
    t = _normalize(tool)
    caps = _caps(t)
    return {
        "tool": t if t in TOOL_CAPABILITIES else FALLBACK_TOOL,
        "mode_flag": caps["mode_flag"],
        "modes": [{"value": v, "flag": f, "label": label} for v, f, label in caps["modes"]],
        "default_mode": caps["default_mode"],
        "effort_flag": "--effort",
        "effort_levels": list(EFFORT_LEVELS),
        "default_effort": DEFAULT_EFFORT,
        "effort_in_model": caps["effort_in_model"],
        "sandbox": caps["sandbox"],
        "skip_permissions": caps["skip_permissions"],
        "interactive_flag": caps["interactive_flag"],
        "interactive_label": caps["interactive_label"],
    }


def mode_flag_value(tool: str, mode: str | None) -> str | None:
    """Wartość flagi trybu dla narzędzia; przyjmuje wartość GUI lub natywną flagi. None dla pustego/nieznanego."""
    value = (mode or "").strip()
    if not value:
        return None
    for gui_value, flag_value, _ in _caps(tool)["modes"]:
        if value in (gui_value, flag_value) or value.lower() == gui_value.lower():
            return flag_value
    return None


def claude_permission_mode(mode: str | None) -> str | None:
    """Mapuje tryb GUI na `claude --permission-mode`; None (z ostrzeżeniem) dla trybu nieznanego."""
    mapped = mode_flag_value("claude", mode)
    if mapped is None and (mode or "").strip():
        logger.warning("claude nie obsługuje trybu '%s' — flaga --permission-mode pominięta.", mode)
    return mapped


def model_effort_level(tool: str, model: str | None) -> str | None:
    """Poziom effort zawarty w nazwie modelu (`agy`: sufiks `-low|-medium|-high|-xhigh|-max`); None w pozostałych."""
    if not _caps(tool)["effort_in_model"] or not model:
        return None
    match = _EFFORT_SUFFIX_RE.search(model.strip().lower())
    return match.group(1) if match else None


def validate_tool_settings(tool: str, mode: str | None = None, effort: str | None = None) -> str | None:
    """Komunikat błędu, gdy tryb lub effort nie jest obsługiwany przez narzędzie; None, gdy wartości są poprawne."""
    t = _normalize(tool)
    if t not in TOOL_CAPABILITIES:
        return f"Nieobsługiwane narzędzie CLI '{tool}' (dozwolone: {', '.join(SUPPORTED_TOOLS)})."
    if (mode or "").strip() and mode_flag_value(t, mode) is None:
        allowed = ", ".join(v for v, _, _ in TOOL_CAPABILITIES[t]["modes"])
        return f"Narzędzie {t} nie obsługuje trybu '{mode}' (dozwolone: {allowed})."
    if (effort or "").strip() and effort.strip().lower() not in EFFORT_LEVELS:
        return f"Narzędzie {t} nie obsługuje poziomu effort '{effort}' (dozwolone: {', '.join(EFFORT_LEVELS)})."
    return None


def build_tool_flags(
    tool: str,
    model: str | None = None,
    effort: str | None = None,
    mode: str | None = None,
    sandbox: bool = False,
    skip_permissions: bool = False,
) -> list[str]:
    """Składa flagi zgodnie z `TOOL_CAPABILITIES` (agy: --mode/--sandbox; claude: --permission-mode, bez --sandbox)."""
    t = _normalize(tool)
    caps = _caps(t)
    name = t or FALLBACK_TOOL
    flags: list[str] = []
    if model:
        flags.extend(["--model", model])

    if mode and mode.strip():
        flag_value = mode_flag_value(t, mode)
        if flag_value:
            flags.extend([caps["mode_flag"], flag_value])
        else:
            logger.warning("%s nie obsługuje trybu '%s' — flaga %s pominięta.", name, mode, caps["mode_flag"])

    if effort and effort.strip():
        level = effort.strip().lower()
        model_level = model_effort_level(t, model)
        if model_level:
            logger.info("%s: poziom effort '%s' zawarty w modelu %s — flaga --effort pominięta.", name, model_level, model)
        elif level in EFFORT_LEVELS:
            flags.extend(["--effort", level])
        else:
            logger.warning("%s nie obsługuje poziomu --effort '%s' — flaga pominięta.", name, effort)

    if sandbox:
        if caps["sandbox"]:
            flags.append("--sandbox")
        else:
            logger.warning("%s nie obsługuje --sandbox — flaga pominięta.", name)

    if skip_permissions and caps["skip_permissions"]:
        flags.append("--dangerously-skip-permissions")
    return flags


def prompt_args(tool: str, interactive: bool, prompt: str) -> list[str]:
    """Argumenty promptu: agy `-i|-p <prompt>`; claude pozycyjny (interaktywnie) lub `-p <prompt>`; [] bez promptu."""
    if not prompt:
        return []
    if _normalize(tool) == "agy":
        return ["-i" if interactive else "-p", prompt]
    return [prompt] if interactive else ["-p", prompt]
