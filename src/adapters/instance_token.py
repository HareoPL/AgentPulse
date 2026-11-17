"""Sekret instancji AgentPulse w pliku `.apcfg/instance_token` (D-19, AGP-104).

Ścieżkę wylicza wołający (`resolve_apcfg_path(repo_root, "instance_token")`); adapter nie importuje płaskich
modułów `src/`. Wartość sekretu nigdy nie trafia do logów — logowana jest wyłącznie ścieżka pliku.
"""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path

logger = logging.getLogger("agentpulse.security")

TOKEN_BYTES = 32
TOKEN_FILE_MODE = 0o600


def read_token(path: Path) -> str | None:
    """Sekret z pliku bez tworzenia go; brak pliku, plik pusty albo błąd odczytu ⇒ `None`."""
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("Nie odczytano pliku sekretu instancji %s: %s", path, exc.strerror or type(exc).__name__)
        return None
    return value or None


def load_or_create_token(path: Path) -> str:
    """Sekret z pliku; brak pliku ⇒ nowy `secrets.token_urlsafe(32)` zapisany atomowo z prawami `0600`.

    Plik pusty jest traktowany jak brak pliku: pusty sekret pasowałby do pustego tokenu z żądania.
    """
    target = Path(path)
    existing = read_token(target)
    if existing:
        return existing
    token = secrets.token_urlsafe(TOKEN_BYTES)
    _write_private_atomic(target, token)
    logger.info("Utworzono sekret instancji AgentPulse: %s", target)
    return token


def _write_private_atomic(target: Path, content: str) -> None:
    """Zapis `.tmp` (tworzony od razu z `0600`) + `flush` + `fsync` + `os.replace`."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp_path = target.with_name(f"{target.name}.tmp")
    fd = os.open(temp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, TOKEN_FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temp_path, TOKEN_FILE_MODE)
        os.replace(temp_path, target)
    except OSError:
        temp_path.unlink(missing_ok=True)
        raise
