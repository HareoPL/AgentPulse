"""Adapter I/O przygotowania katalogu karty Agenta Zarządcy `<ws>/.apcfg/supervisor/` (AGP-123, D-26).

Zapisuje atomowo `.claude/settings.json` i `.claude/agents/supervisor.md` (kopia bajt w bajt),
zapewnia wpis zaufania folderu w konfiguracji `claude` (`src/claude_trust.py`) i ostrzega w logu,
gdy ustawienia użytkownika (`$HOME/.claude/settings.json`) zawierają `permissions.allow`.
Moduł nie importuje `src/domain/` — dostaje gotowy słownik ustawień i ścieżki.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from src import claude_trust

logger = logging.getLogger("agentpulse.supervisor_workspace")


def _write_bytes_atomic(target: Path, data: bytes) -> None:
    """Atomowy zapis bajtów: `.tmp` + `flush` + `fsync` + `os.replace`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.tmp")
    try:
        with open(tmp_path, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except OSError:
        tmp_path.unlink(missing_ok=True)
        raise


def _warn_if_user_allow(user_settings_path: Path) -> None:
    """Loguje ostrzeżenie, gdy `$HOME/.claude/settings.json` definiuje niepuste `permissions.allow`."""
    if not user_settings_path.is_file():
        return
    try:
        data = json.loads(user_settings_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Nie odczytano ustawień użytkownika %s: %s", user_settings_path, exc)
        return
    permissions = data.get("permissions") if isinstance(data, dict) else None
    allow = permissions.get("allow") if isinstance(permissions, dict) else None
    if isinstance(allow, list) and allow:
        logger.warning(
            "Ustawienia użytkownika %s zawierają permissions.allow (%d reguł) — "
            "reguły allow łączą się między zakresami z uprawnieniami karty Zarządcy.",
            user_settings_path,
            len(allow),
        )


def prepare_supervisor_workspace(
    supervisor_dir: Path,
    profile_source: Path,
    settings: dict[str, Any],
    *,
    user_settings_path: Path | None = None,
    claude_config_path: Path | None = None,
) -> bool:
    """Przygotowuje katalog `<ws>/.apcfg/supervisor/` dla sesji `claude --agent supervisor`.

    Brak źródła profilu, błąd zapisu lub brak zaufania w `.claude.json` ⇒ ostrzeżenie i `False`.
    """
    sup_dir = Path(supervisor_dir)
    src_profile = Path(profile_source)
    if not src_profile.is_file():
        logger.warning("Brak pliku źródłowego profilu Zarządcy: %s", src_profile)
        return False
    try:
        profile_bytes = src_profile.read_bytes()
        settings_bytes = (json.dumps(settings, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        _write_bytes_atomic(sup_dir / ".claude" / "settings.json", settings_bytes)
        _write_bytes_atomic(sup_dir / ".claude" / "agents" / "supervisor.md", profile_bytes)
    except (OSError, TypeError, ValueError) as exc:
        logger.warning("Nie udało się zapisać plików katalogu Zarządcy %s: %s", sup_dir, exc)
        return False

    cfg_path = claude_config_path or claude_trust.claude_config_path()
    if not claude_trust.trust_supervisor_dir(sup_dir, config=cfg_path):
        logger.warning(
            "Wpis zaufania dla katalogu Zarządcy %s nie jest obecny i nie został zapisany w %s.",
            sup_dir,
            cfg_path,
        )
        return False

    u_settings = user_settings_path if user_settings_path is not None else cfg_path.parent / ".claude" / "settings.json"
    _warn_if_user_allow(u_settings)
    return True
