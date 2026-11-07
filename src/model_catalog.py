"""Katalog modeli AI: listy wbudowane, aliasy Claude Code, Anthropic Models API i `agy models` (AGP-031, AGP-040)."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from typing import Any

logger = logging.getLogger("agentpulse.launcher")  # nazwa sprzed AGP-040: te same logi

DEFAULT_AGY_MODELS: list[dict[str, str]] = [
    {"id": "gemini-4-argon-medium", "name": "Gemini 4 Argon (Medium)"}, {"id": "gemini-4-argon-high", "name": "Gemini 4 Argon (High)"},
    {"id": "gemini-4-argon-low", "name": "Gemini 4 Argon (Low)"}, {"id": "gemini-3.8-flash-high", "name": "Gemini 3.8 Flash (High)"},
    {"id": "gemini-3.8-flash-medium", "name": "Gemini 3.8 Flash (Medium)"}, {"id": "gemini-3.8-flash-low", "name": "Gemini 3.8 Flash (Low)"},
    {"id": "claude-sonnet-5-5-high", "name": "Claude Sonnet 5.5 (High)"}, {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)"},
]

# AGP-031: aliasy Claude Code rozwiązywane przez CLI do najnowszego modelu w subskrypcji (nie starzeją się).
CLAUDE_MODEL_ALIASES: list[dict[str, str]] = [
    {"id": "default", "name": "Domyślny — model zalecany dla konta (alias)"},
    {"id": "opus", "name": "Opus — najnowszy dostępny w subskrypcji (alias)"},
    {"id": "sonnet", "name": "Sonnet — najnowszy dostępny w subskrypcji (alias)"},
    {"id": "haiku", "name": "Haiku — najnowszy, najszybszy (alias)"},
    {"id": "opusplan", "name": "Opus w planowaniu, Sonnet w wykonaniu (alias)"},
    {"id": "sonnet[1m]", "name": "Sonnet z kontekstem 1M tokenów (alias)"},
    {"id": "opus[1m]", "name": "Opus z kontekstem 1M tokenów (alias)"},
]

DEFAULT_CLAUDE_MODELS: list[dict[str, str]] = [
    {"id": "claude-fable-5-1", "name": "Claude Fable 5.1"}, {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"},
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"}, {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5"},
]

ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models?limit=1000"
ANTHROPIC_API_VERSION = "2023-06-01"
MODELS_API_TIMEOUT_S = 5.0


def merge_models(base: list[dict[str, str]], extra: list[Any] | None) -> list[dict[str, str]]:
    """Scala listy modeli bez duplikatów (klucz: id), zachowując kolejność pierwszego wystąpienia."""
    merged = list(base)
    seen = {m["id"] for m in merged}
    for item in extra or []:
        if not isinstance(item, dict): continue
        m_id = str(item.get("id") or "").strip()
        if not m_id or m_id in seen: continue
        seen.add(m_id)
        merged.append({"id": m_id, "name": str(item.get("name") or m_id).strip() or m_id})
    return merged


def fetch_anthropic_api_models(timeout: float = MODELS_API_TIMEOUT_S) -> list[dict[str, str]] | None:
    """Odpytuje GET /v1/models Anthropic API, gdy jest ANTHROPIC_API_KEY; None przy braku klucza lub błędzie."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return None
    req = urllib.request.Request(ANTHROPIC_MODELS_URL, headers={"x-api-key": api_key, "anthropic-version": ANTHROPIC_API_VERSION})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                logger.warning("Anthropic Models API zwróciło HTTP %s — użycie listy wbudowanej.", resp.status)
                return None
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        # Celowo bez treści żądania/nagłówków — klucz API nie trafia do logów.
        logger.warning("Anthropic Models API niedostępne (%s) — użycie listy wbudowanej.", type(e).__name__)
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    models = [{"id": str(d["id"]), "name": str(d.get("display_name") or d["id"])} for d in data or [] if isinstance(d, dict) and d.get("id")]
    return models or None


def discover_available_models(cli_tool: str = "agy", extra_models: dict[str, Any] | None = None) -> tuple[list[dict[str, str]], str]:
    """Wykrywa modele dla narzędzia CLI i zwraca (lista, źródło ∈ cli|api|static, z sufiksem +config)."""
    tool = (cli_tool or "agy").strip().lower()
    if tool == "claude":
        api_models = fetch_anthropic_api_models()
        models = merge_models(CLAUDE_MODEL_ALIASES + DEFAULT_CLAUDE_MODELS, api_models)
        source = "api" if api_models else "static"
    else:
        agy_models = _fetch_agy_cli_models()
        models, source = (agy_models, "cli") if agy_models else (list(DEFAULT_AGY_MODELS), "static")
    extra = (extra_models or {}).get(tool) if isinstance(extra_models, dict) else None
    with_extra = merge_models(models, extra if isinstance(extra, list) else None)
    if len(with_extra) > len(models):
        source += "+config"
    return with_extra, source


def fetch_available_models(cli_tool: str = "agy", extra_models: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Zwraca listę dostępnych modeli AI dla wskazanego narzędzia CLI (agy / claude)."""
    return discover_available_models(cli_tool, extra_models)[0]


def _fetch_agy_cli_models() -> list[dict[str, str]] | None:
    """Odczytuje listę modeli z `agy models`; None, gdy narzędzia brak lub wynik pusty."""
    agy_path = shutil.which("agy")
    if not agy_path:
        return None
    try:
        res = subprocess.run([agy_path, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
        if res.returncode == 0 and res.stdout:
            models = []
            for line in res.stdout.splitlines():
                l = line.strip()
                if not l or l.startswith(("Fetching", "Loading")): continue
                parts = l.split("\t", 1) if "\t" in l else l.split(None, 1)
                if parts:
                    m_id = parts[0].strip()
                    models.append({"id": m_id, "name": parts[1].strip() if len(parts) > 1 else m_id})
            if models: return models
    except Exception as e:
        logger.warning("Błąd podczas pobierania modeli agy: %s", e)
    return None
