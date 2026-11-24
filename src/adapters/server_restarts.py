"""Adapter I/O historii restartów serwera i odczytu drzewa `HEAD:src` przez `git` (AGP-135).

Ścieżki przekazuje wołający; moduł nie importuje płaskich modułów z `src/`.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.server_restarts")

RESTARTS_FILENAME = "server_restarts.jsonl"
DEFAULT_RESTARTS_LIMIT = 20
GIT_TREE_TIMEOUT_S = 5.0
VALID_RESTART_KINDS = frozenset({"reload", "exit", "failed_start", "fallback"})


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _is_valid_restart_row(row: Any) -> bool:
    if not isinstance(row, dict):
        return False
    checks = (
        isinstance(row.get("ts"), str) and bool(row.get("ts")),
        row.get("kind") in VALID_RESTART_KINDS,
        _is_int(row.get("rc")),
        _is_number(row.get("ran_s")),
        _is_int(row.get("attempts")),
        row.get("error") is None or isinstance(row.get("error"), str),
    )
    return all(checks)


def read_recent_restarts(jsonl_path: Path, limit: int = DEFAULT_RESTARTS_LIMIT) -> list[dict[str, Any]]:
    """Zwraca do `limit` najnowszych poprawnych wpisów `server_restarts.jsonl` (od najnowszego)."""
    if limit <= 0 or not jsonl_path.is_file():
        return []
    try:
        raw_lines = jsonl_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as exc:
        logger.warning("Nie odczytano pliku restartów %s: %s", jsonl_path, exc)
        return []

    valid: list[dict[str, Any]] = []
    for line in raw_lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except ValueError:
            continue
        if _is_valid_restart_row(row):
            valid.append(row)
    return list(reversed(valid[-limit:]))


def read_src_tree_hash(repo_dir: Path, timeout_s: float = GIT_TREE_TIMEOUT_S) -> str | None:
    """Odczytuje zatwierdzony skrót drzewa `HEAD:src` poleceniem `git -C <repo> rev-parse HEAD:src`."""
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0"}
    try:
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "rev-parse", "HEAD:src"],
            capture_output=True,
            text=True,
            check=False,
            timeout=timeout_s,
            env=env,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("Nie odczytano drzewa HEAD:src w %s: %s", repo_dir, exc)
        return None
    if res.returncode != 0:
        return None
    value = (res.stdout or "").strip()
    return value or None
