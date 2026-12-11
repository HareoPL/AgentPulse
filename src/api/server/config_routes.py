"""Konfiguracja serwera AgentPulse, rozwiązywanie ścieżek repozytoriów oraz endpointy `/api/config` i `/api/models/*`.

Moduł warstwy `api/` nie importuje fasady `src.server`; dla symboli podmienianych w testach na `src.server`
udostępnia lekki pomocnik `server_symbol()` czytający z już załadowanego `sys.modules.get("src.server")`.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import sys
import urllib.parse
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from src.api.session_api import log_refusal
from src.cli_tool import SUPPORTED_TOOLS, tool_capabilities, validate_tool_settings
from src.db import open_db
from src.domain.qa_reviewer import (
    DEFAULT_QA_REVIEWER_TOOL,
    QA_REVIEWER_CONFIG_KEYS,
    QA_REVIEWER_MODEL_KEY,
    QA_REVIEWER_TOOL_KEY,
    normalize_qa_reviewer_model,
    normalize_qa_reviewer_tool,
    validate_qa_reviewer_config,
)
from src.domain import supervisor_agy
from src.domain.request_guard import is_valid_repo_id
from src.domain.runtime_guard import GUARD_CONFIG_DEFAULTS, GUARD_CONFIG_KEYS, validate_guard_config
from src.domain.supervisor_inbox import SUPERVISOR_LEVEL_KEY, normalize_level, validate_level_update
from src.git_runner import GIT_IDENTITY_KEYS, apply_global_git_identity, read_global_git_identity, validate_git_identity
from src.io_utils import atomic_write_json, resolve_apcfg_path
from src.launcher import discover_available_models
from src.scan_cache import invalidate as invalidate_scan_cache
from src.scanner import scan_and_save
from src.second_brain_sync import resolve_second_brain_dir
from src.workspace_repos import monitored_repos

logger = logging.getLogger("agentpulse.server")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_INTERVAL_SECONDS = 60

# AGP-104 (D-19) / AGP-134 / AGP-048 / AGP-226: klucze `POST /api/config` (GUI, strażnik, poziom i narzędzie Zarządcy).
# `supervisor_level` celowo bez wpisu w `DEFAULT_CONFIG`: brak klucza czytany jest jako `Z1`.
CONFIG_WRITABLE_KEYS: frozenset[str] = frozenset({
    "default_ai_tool", "default_model", "agent_mode", "effort", "interactive", "sandbox", "skip_permissions",
    "scan_interval_seconds", "git_user_name", "git_user_email", SUPERVISOR_LEVEL_KEY,
}) | GUARD_CONFIG_KEYS | QA_REVIEWER_CONFIG_KEYS | supervisor_agy.SUPERVISOR_TOOL_CONFIG_KEYS

REASON_INVALID_CONFIG_KEY = "invalid_config_key"
INSTANCE_TOKEN_FILE = "instance_token"

DEFAULT_CONFIG: dict[str, Any] = {
    "repositories": ["."],
    "discover_directories": [],
    "scan_interval_seconds": DEFAULT_INTERVAL_SECONDS,
    "default_ai_tool": "agy",
    "default_model": "gemini-3.8-flash-high",
    "agent_mode": "accept-edits",
    "effort": "high",
    "interactive": True,
    "sandbox": False,
    "skip_permissions": False,
    "host": DEFAULT_HOST,
    "port": DEFAULT_PORT,
    QA_REVIEWER_TOOL_KEY: DEFAULT_QA_REVIEWER_TOOL,
    QA_REVIEWER_MODEL_KEY: "",
    supervisor_agy.SUPERVISOR_TOOL_KEY: supervisor_agy.DEFAULT_SUPERVISOR_TOOL,
    supervisor_agy.SUPERVISOR_MODEL_KEY: "",
    **GUARD_CONFIG_DEFAULTS,
}

_SECOND_BRAIN_ALIASES: frozenset[str] = frozenset({"secound-brain", "second-brain", "second_brain", "sb"})


def server_symbol(name: str, default: Any) -> Any:
    """Zwraca bieżący atrybut z już załadowanego `src.server` (pod `monkeypatch`/`patch`) bez importu fasady."""
    facade = sys.modules.get("src.server")
    return getattr(facade, name, default) if facade is not None else default


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Wczytuje plik konfiguracyjny agentpulse.json (z .apcfg lub katalogu bieżącego) lub zwraca pusty słownik."""
    target_file: Path | None = None
    if config_path:
        target_file = Path(config_path)
    else:
        default_file = resolve_apcfg_path(Path.cwd(), "agentpulse.json")
        if default_file.is_file():
            target_file = default_file
    if target_file and target_file.is_file():
        try:
            return json.loads(target_file.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Nie udało się odczytać pliku konfiguracyjnego %s: %s", target_file, e)
    return {}


def default_discover_directories(environ: Mapping[str, str] | None = None) -> list[str]:
    """Domyślne `discover_directories`: katalog z `AGENTPULSE_WORKSPACE_ROOT`, gdy istnieje; inaczej `[]` (AGP-192)."""
    root = (environ if environ is not None else os.environ).get("AGENTPULSE_WORKSPACE_ROOT", "")
    try:
        return [root] if root and Path(root).is_dir() else []
    except OSError:
        return []


def _config_defaults() -> dict[str, Any]:
    return {**DEFAULT_CONFIG, "discover_directories": default_discover_directories()}


def get_merged_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Wczytuje konfigurację z pliku złączoną z wartościami domyślnymi."""
    merged = _config_defaults()
    merged.update(load_config(config_path))
    return merged


def save_config(config_data: dict[str, Any], config_path: str | Path | None = None) -> dict[str, Any]:
    """Zapisuje do agentpulse.json wyłącznie klucze jawne (AGP-036) i zwraca konfigurację scaloną z domyślnymi."""
    target_file = Path(config_path) if config_path else resolve_apcfg_path(Path.cwd(), "agentpulse.json")
    stored = dict(load_config(target_file))
    stored.update(config_data)
    atomic_write_json(target_file, stored)
    merged = _config_defaults()
    merged.update(stored)
    return merged


def rescan_repo_into_db(repo_path: Path, db_path: str | Path) -> bool:
    """Synchronicznie odświeża stan repozytorium w SQLite na własnym połączeniu (AGP-064, AGP-052)."""
    invalidate_scan_cache(repo_path)
    conn: sqlite3.Connection | None = None
    try:
        conn = open_db(db_path)
        scan_fn = server_symbol("scan_and_save", scan_and_save)
        scan_fn(repo_path, conn)
        return True
    except Exception as e_db:
        logger.warning("Błąd synchronicznego odświeżenia bazy SQLite dla %s: %s", repo_path.name, e_db)
        return False
    finally:
        if conn is not None:
            conn.close()


def resolve_target_repositories(
    repos: list[str] | None = None,
    discover: list[str] | None = None,
    config: dict[str, Any] | None = None,
    default_root: Path | None = None,
) -> list[Path]:
    """Scala i deduplikuje listę repozytoriów z CLI, auto-discovery oraz konfiguracji (AGP-066)."""
    return monitored_repos(repos=repos, discover=discover, config=config, default_root=default_root, max_age_s=0)


def resolve_listen_address(host: str | None, port: int | None, config: dict[str, Any]) -> tuple[str, int, str]:
    """Adres nasłuchu: jawne `--host`/`--port` (CLI) > `agentpulse.json` > domyślne; zwraca (host, port, źródło) — AGP-036."""
    if host:
        actual_host, src_host = host, "cli"
    elif config.get("host"):
        actual_host, src_host = str(config["host"]), "config"
    else:
        actual_host, src_host = DEFAULT_HOST, "default"
    if port is not None:
        actual_port, src_port = int(port), "cli"
    elif config.get("port") is not None:
        actual_port, src_port = int(config["port"]), "config"
    else:
        actual_port, src_port = DEFAULT_PORT, "default"
    sources = [src_host] if src_host == src_port else [f"host={src_host}", f"port={src_port}"]
    return actual_host, actual_port, ", ".join(sources)


def _lookup_repo_in_db(handler: Any, repo_id: str) -> Path | None:
    """Wyszukuje ścieżkę zarejestrowanego repozytorium w bazie SQLite handlera."""
    conn: sqlite3.Connection | None = None
    should_close = False
    try:
        if handler.db_path:
            conn, should_close = open_db(handler.db_path), True
        elif handler.db_conn:
            conn = handler.db_conn
        if conn is None:
            return None
        row = conn.execute("SELECT path FROM repositories WHERE name = ?;", (repo_id,)).fetchone()
        return Path(row["path"]) if row and Path(row["path"]).is_dir() else None
    except Exception:
        return None
    finally:
        if should_close and conn is not None:
            conn.close()


def _resolve_second_brain_alias(repo_id: str) -> Path | None:
    """Rozwiązuje aliasy skrzynki Second Brain dla szkiców pomysłów (AGP-065)."""
    if repo_id.lower() not in _SECOND_BRAIN_ALIASES:
        return None
    try:
        sb_dir = resolve_second_brain_dir()
        return sb_dir if sb_dir and sb_dir.is_dir() else None
    except Exception:
        return None


def resolve_repo_path(handler: Any, repo_id: str) -> Path | None:
    """Rozwiązuje identyfikator repozytorium do ścieżki; nazwa spoza `is_valid_repo_id` ⇒ `None` (R16, D-19)."""
    if not is_valid_repo_id(repo_id):
        return None
    from_db = _lookup_repo_in_db(handler, repo_id)
    if from_db is not None:
        return from_db
    if repo_id in ("default", "self", handler.repo_root.name, "AgentPulse"):
        return handler.repo_root
    sb_dir = _resolve_second_brain_alias(repo_id)
    if sb_dir is not None:
        return sb_dir
    sub = handler.repo_root / repo_id
    return sub if sub.is_dir() else None


def handle_get_config(handler: Any) -> None:
    """Obsługuje GET /api/config."""
    cfg = get_merged_config(resolve_apcfg_path(handler.repo_root, "agentpulse.json"))
    handler._send_json(200, {"status": "ok", "config": cfg, "git_identity": read_global_git_identity(handler.repo_root)})


def reject_unknown_config_keys(handler: Any, body: Any) -> bool:
    """D-19: klucz spoza `CONFIG_WRITABLE_KEYS` ⇒ 400 `invalid_config_key` z nazwami kluczy, plik bez zmian."""
    unknown = sorted(str(key) for key in body if key not in CONFIG_WRITABLE_KEYS) if isinstance(body, dict) else []
    if not unknown:
        return False
    log_refusal(handler, 400, REASON_INVALID_CONFIG_KEY)
    handler._send_json(400, {
        "status": "error", "reason": REASON_INVALID_CONFIG_KEY,
        "message": f"Klucze spoza listy zapisywalnych ustawień: {', '.join(unknown)}.",
    })
    return True


def _validate_config_update(body: dict[str, Any], previous: dict[str, Any]) -> str | None:
    effective = {**previous, **body}
    tool_err = validate_tool_settings(
        str(effective.get("default_ai_tool") or ""), effective.get("agent_mode"), effective.get("effort"),
    )
    return (
        tool_err
        or validate_git_identity(body)
        or validate_guard_config(body, previous)
        or validate_level_update(body)
        or validate_qa_reviewer_config(body)
        or supervisor_agy.validate_supervisor_tool_config(body)
    )


def _clean_config_value(key: str, value: Any) -> Any:
    if key == QA_REVIEWER_TOOL_KEY:
        return normalize_qa_reviewer_tool(value)
    if key == QA_REVIEWER_MODEL_KEY:
        return normalize_qa_reviewer_model(value)
    if key in GIT_IDENTITY_KEYS and isinstance(value, str):
        return value.strip()
    return supervisor_agy.normalize_supervisor_config_value(key, value)


def _switch_restarted_supervisor(before: dict[str, Any], after: dict[str, Any]) -> bool:
    """Czy `try_switch` w tym żądaniu zrestartował sesję Zarządcy (nowe `active` albo świeże `failed`)."""
    if after.get("active") != before.get("active"):
        return True
    return after.get("state") == "failed" and before.get("state") != "failed"


def _restart_on_level_change(
    handler: Any, previous: dict[str, Any], saved: dict[str, Any], switch_before: dict[str, Any], switch: dict[str, Any],
) -> dict[str, Any] | None:
    """AGP-048 / AGP-226: zmiana `supervisor_level`, `supervisor_tool` albo `supervisor_model` ⇒ jeden restart sesji
    Zarządcy; brak zmiany ⇒ `None` (bez pola w odpowiedzi). Sama zmiana poziomu ma dotychczasowe komunikaty."""
    restart, tool_label = supervisor_agy.supervisor_restart_change(previous, saved)
    if not restart:
        return None
    subject = f"Zarządca {tool_label}" if tool_label else f"Poziom Zarządcy {normalize_level(saved.get(SUPERVISOR_LEVEL_KEY))}"
    if _switch_restarted_supervisor(switch_before, switch):
        ok = switch.get("state") != "failed"
        return {"ok": ok, "message": f"{subject}: sesję Zarządcy uruchomiła ponownie zmiana AI."}
    ok, error = handler._ai_switch_service().reset_supervisor()
    if ok:
        return {"ok": True, "message": f"{subject}: sesja Zarządcy uruchomiona ponownie."}
    return {"ok": False, "message": f"{subject} zapisany, ale restart sesji Zarządcy nie powiódł się: {error}"}


def _format_save_config_message(switch: dict[str, Any], identity: dict[str, Any]) -> str:
    message = "Konfiguracja została pomyślnie zapisana."
    if switch.get("message"):
        message += f" {switch['message']}"
    if identity["warning"]:
        message += f" Ostrzeżenie: nie udało się ustawić tożsamości gita ({identity['warning']})."
    return message


def handle_save_config(handler: Any) -> None:
    """Obsługuje POST /api/config."""
    body = handler._read_json_body()
    if reject_unknown_config_keys(handler, body):
        return
    config_file = resolve_apcfg_path(handler.repo_root, "agentpulse.json")
    try:
        previous = get_merged_config(config_file)
        invalid = _validate_config_update(body, previous)
        if invalid:
            handler._send_json(400, {"status": "error", "message": invalid})
            return
        cleaned = {k: _clean_config_value(k, v) for k, v in body.items()}
        switch_before = handler._ai_switch_service().status()
        saved = save_config(cleaned, config_path=config_file)
        switch = handler._ai_switch_service().on_config_saved(previous, saved)
        supervisor_restart = _restart_on_level_change(handler, previous, saved, switch_before, switch)
        identity = apply_global_git_identity(handler.repo_root, cleaned)
        response = {
            "status": "ok", "config": saved, "ai_switch": switch,
            "message": _format_save_config_message(switch, identity),
            "git_identity": identity["git_identity"], "git_identity_applied": identity["applied"],
            "git_identity_warning": identity["warning"],
        }
        if supervisor_restart is not None:
            response["supervisor_restart"] = supervisor_restart
        handler._send_json(200, response)
    except Exception as e:
        logger.exception("Błąd zapisu konfiguracji: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_config(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla konfiguracji (/api/config)."""
    if parsed_path not in ("/api/config", "/api/config/"):
        return False
    if method == "GET":
        handle_get_config(handler)
        return True
    if method == "POST":
        handle_save_config(handler)
        return True
    return False


def _extract_requested_tool(handler: Any) -> str:
    if "?" in handler.path:
        params = urllib.parse.parse_qs(handler.path.split("?", 1)[1], keep_blank_values=True)
        if params.get("tool"):
            return params["tool"][-1]
    if handler.command == "POST":
        body = handler._read_json_body()
        return str(body.get("tool") or body.get("ai_tool") or "")
    return ""


def _normalize_models_tool(raw_tool: str, cfg: dict[str, Any]) -> str:
    tool = str(raw_tool or cfg.get("default_ai_tool", "agy")).strip().lower()
    if tool not in SUPPORTED_TOOLS:
        tool = str(cfg.get("default_ai_tool") or "agy").strip().lower()
    return tool


def handle_get_available_models(handler: Any) -> None:
    """Obsługuje GET /api/models/available oraz POST /api/models/available."""
    cfg = get_merged_config(resolve_apcfg_path(handler.repo_root, "agentpulse.json"))
    tool = _normalize_models_tool(_extract_requested_tool(handler), cfg)
    try:
        models, source = discover_available_models(tool, cfg.get("extra_models"))
        handler._send_json(200, {
            "status": "ok", "cli_tool": tool, "models": models, "source": source,
            "capabilities": tool_capabilities(tool),
        })
    except Exception as e:
        logger.exception("Błąd pobierania modeli dla %s: %s", tool, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_models(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla modeli AI (/api/models/...)."""
    if parsed_path in ("/api/models/available", "/api/models/available/", "/api/models/fetch", "/api/models/fetch/"):
        handle_get_available_models(handler)
        return True
    return False
