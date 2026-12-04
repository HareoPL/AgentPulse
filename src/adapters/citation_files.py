"""Sprawdzenie cytatu `<plik>#<Nagłówek H2>` odpowiedzi Agenta Zarządcy w plikach repozytoriów (AGP-185, D-26).

Adapter I/O (system plików): ścieżka cytatu jest względna wobec przestrzeni roboczej `ws`, po `resolve()` (także
przez dowiązanie symboliczne) musi leżeć w jednym z katalogów `roots` — tych samych monitorowanych repozytoriów,
które Zarządca czyta narzędziem Read (`additionalDirectories`), a plik `.md` musi mieć linię `## <heading>`.
Adapter nie importuje płaskich modułów `src/` ani domeny; wynik to `None` albo kod powodu odmowy.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

logger = logging.getLogger("agentpulse.citation_files")

REASON_CITATION_PATH_INVALID = "citation_path_invalid"
REASON_CITATION_FILE_NOT_FOUND = "citation_file_not_found"
REASON_CITATION_HEADING_NOT_FOUND = "citation_heading_not_found"
CITATION_REASONS: tuple[str, ...] = (
    REASON_CITATION_PATH_INVALID, REASON_CITATION_FILE_NOT_FOUND, REASON_CITATION_HEADING_NOT_FOUND,
)

CITATION_SUFFIX = ".md"
MAX_CITATION_FILE_BYTES = 2 * 1024 * 1024
H2_PREFIX = "## "


def _is_relative_md(rel_path: str) -> bool:
    if not rel_path or rel_path.startswith("/") or "\\" in rel_path or "~" in rel_path:
        return False
    parts = PurePosixPath(rel_path).parts
    return ".." not in parts and PurePosixPath(rel_path).suffix == CITATION_SUFFIX


def _resolve_inside(ws: Path, rel_path: str, roots: Sequence[Path | str]) -> Path | None:
    try:
        candidate = (Path(ws) / rel_path).resolve()
        resolved_roots = [Path(root).resolve() for root in roots]
    except (OSError, RuntimeError) as exc:
        logger.info("Cytat %s: nie rozwiązano ścieżki (%s).", rel_path, type(exc).__name__)
        return None
    return candidate if any(candidate.is_relative_to(root) for root in resolved_roots) else None


def _read_small_text(path: Path) -> str | None:
    try:
        if not path.is_file() or path.stat().st_size > MAX_CITATION_FILE_BYTES:
            return None
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.info("Cytat %s: nie odczytano pliku (%s).", path, type(exc).__name__)
        return None


def check_citation(ws: Path | str, rel_path: str, heading: str, roots: Sequence[Path | str]) -> str | None:
    """`None`, gdy plik `.md` w monitorowanym repozytorium ma linię `## <heading>`; inaczej kod powodu odmowy."""
    if not _is_relative_md(rel_path):
        return REASON_CITATION_PATH_INVALID
    target = _resolve_inside(Path(ws), rel_path, roots)
    if target is None:
        return REASON_CITATION_PATH_INVALID
    text = _read_small_text(target)
    if text is None:
        return REASON_CITATION_FILE_NOT_FOUND
    wanted = H2_PREFIX + heading.strip()
    if any(line.rstrip() == wanted for line in text.splitlines()):
        return None
    return REASON_CITATION_HEADING_NOT_FOUND
