"""Jedno źródło wyboru narzędzia CLI agenta (agy / claude) i reguł jego flag (AGP-032, AGP-035).

Moduł nie importuje `src.server` ani `src.launcher` — korzystają z niego launcher,
terminal_bridge, planner_consultant i server bez ryzyka cyklu importów. `src.ai_switch`
jest importowany leniwie (czyta `load_raw_ai_config`).
Wyrocznia flag `claude`: specyfikacja `claude --help` (Claude Code CLI).
"""
from __future__ import annotations

import json
import logging
import os
import shutil
from pathlib import Path
from typing import Any

from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.cli_tool")

SUPPORTED_TOOLS: tuple[str, ...] = ("agy", "claude")
FALLBACK_TOOL = "agy"
SUPERVISOR_ENV = "AGENTPULSE_SUPERVISOR_AGENT"
CONFIG_FILENAME = "agentpulse.json"

# Tryby GUI AgentPulse -> wartości `claude --permission-mode`.
CLAUDE_PERMISSION_MODES: dict[str, str] = {"accept-edits": "acceptEdits", "plan": "plan", "auto": "auto"}
# Wartości natywne `claude --permission-mode` przyjmowane bez mapowania.
CLAUDE_NATIVE_PERMISSION_MODES: frozenset[str] = frozenset({"acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan"})
CLAUDE_EFFORT_LEVELS: frozenset[str] = frozenset({"low", "medium", "high", "xhigh", "max"})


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


def claude_permission_mode(mode: str | None) -> str | None:
    """Mapuje tryb GUI na `claude --permission-mode`; None (z ostrzeżeniem) dla trybu nieznanego."""
    value = (mode or "").strip()
    if not value:
        return None
    if value in CLAUDE_NATIVE_PERMISSION_MODES:
        return value
    mapped = CLAUDE_PERMISSION_MODES.get(value.lower())
    if mapped is None:
        logger.warning("claude nie obsługuje trybu '%s' — flaga --permission-mode pominięta.", value)
    return mapped


def build_tool_flags(
    tool: str,
    model: str | None = None,
    effort: str | None = None,
    mode: str | None = None,
    sandbox: bool = False,
    skip_permissions: bool = False,
) -> list[str]:
    """Składa flagi zgodne ze składnią danego narzędzia (agy: --mode/--sandbox; claude: --permission-mode)."""
    flags: list[str] = []
    if model:
        flags.extend(["--model", model])

    if _normalize(tool) == "claude":
        perm = claude_permission_mode(mode)
        if perm:
            flags.extend(["--permission-mode", perm])
        if effort:
            if effort.strip().lower() in CLAUDE_EFFORT_LEVELS:
                flags.extend(["--effort", effort.strip().lower()])
            else:
                logger.warning("claude nie obsługuje poziomu --effort '%s' — flaga pominięta.", effort)
        if sandbox:
            logger.warning("claude nie obsługuje --sandbox — flaga pominięta.")
    else:
        if mode:
            flags.extend(["--mode", mode])
        if effort:
            flags.extend(["--effort", effort])
        if sandbox:
            flags.append("--sandbox")

    if skip_permissions:
        flags.append("--dangerously-skip-permissions")
    return flags


def prompt_args(tool: str, interactive: bool, prompt: str) -> list[str]:
    """Argumenty promptu: agy `-i|-p <prompt>`; claude pozycyjny (interaktywnie) lub `-p <prompt>`; [] bez promptu."""
    if not prompt:
        return []
    if _normalize(tool) == "agy":
        return ["-i" if interactive else "-p", prompt]
    return [prompt] if interactive else ["-p", prompt]
