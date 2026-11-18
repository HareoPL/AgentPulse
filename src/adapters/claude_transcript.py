"""Adapter odczytu transkryptu sesji `claude` (AGP-137, D-16) — tylko odczyt, bez zapisu.

Plik sesji to `<katalog główny>/<katalog projektu>/<agent_session>.jsonl` (pomiar Planisty 2026-11-18: Herdr
`agent.get` ⇒ `agent_session.value` = nazwa pliku). Adapter czyta co najwyżej ostatnie `TAIL_BYTES` bajtów,
pomija dowiązania symboliczne i uszkodzone linie JSON. Moduł nie importuje `src/domain/` (pkt 3 `kb_layer_packages.md`).
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.claude_transcript")

TAIL_BYTES = 256 * 1024
TRANSCRIPT_SUFFIX = ".jsonl"
_SESSION_ID_RE = re.compile(r"^[0-9A-Za-z-]{1,64}$")


def default_projects_dir() -> Path:
    """Domyślny katalog główny transkryptów Claude Code (`~/.claude/projects`)."""
    return Path.home() / ".claude" / "projects"


def _is_regular_file(path: Path) -> bool:
    return not path.is_symlink() and path.is_file()


def find_transcript(session_id: str | None, root: Path | None = None) -> Path | None:
    """Plik `<root>/*/<id>.jsonl` (zwykły plik, najnowszy wg `mtime`); niepoprawny identyfikator ⇒ `None`."""
    if not session_id or not _SESSION_ID_RE.fullmatch(session_id):
        return None
    base = root if root is not None else default_projects_dir()
    try:
        if base.is_symlink() or not base.is_dir():
            return None
        candidates = [
            sub / f"{session_id}{TRANSCRIPT_SUFFIX}" for sub in base.iterdir() if not sub.is_symlink() and sub.is_dir()
        ]
        files = [(path.stat().st_mtime, path) for path in candidates if _is_regular_file(path)]
    except OSError as exc:
        logger.debug("Błąd przeglądu transkryptów w %s: %s", base, exc)
        return None
    return max(files, key=lambda item: item[0])[1] if files else None


def _read_tail(path: Path) -> tuple[bytes, bool]:
    """Ostatnie `TAIL_BYTES` bajtów pliku i znacznik, czy fragment zaczyna się w środku pliku."""
    with path.open("rb") as handle:
        size = os.fstat(handle.fileno()).st_size
        start = max(size - TAIL_BYTES, 0)
        handle.seek(start)
        return handle.read(TAIL_BYTES), start > 0


def _parse_lines(chunk: bytes, truncated: bool) -> list[dict[str, Any]]:
    lines = chunk.decode("utf-8", errors="replace").splitlines()
    if truncated and lines:
        lines = lines[1:]
    records: list[dict[str, Any]] = []
    for line in lines:
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict):
            records.append(value)
    return records


def read_session_records(session_id: str | None, root: Path | None = None) -> list[dict[str, Any]] | None:
    """Rekordy JSONL sesji w kolejności pliku; brak pliku albo błąd odczytu ⇒ `None`."""
    path = find_transcript(session_id, root)
    if path is None:
        return None
    try:
        chunk, truncated = _read_tail(path)
    except OSError as exc:
        logger.debug("Błąd odczytu transkryptu %s: %s", path, exc)
        return None
    return _parse_lines(chunk, truncated)
