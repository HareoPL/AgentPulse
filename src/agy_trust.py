"""Zaufanie folderu `agy` dla worktree zadań przez ustawienia sesji `--settings` (AGP-071).

`agy` trzyma zaufanie w `$HOME/.gemini/antigravity-cli/settings.json` (`trustedWorkspaces`). AgentPulse **nigdy**
nie zapisuje tego pliku: dla worktree zadania zapisuje osobny plik sesji
`<przestrzeń robocza>/.apcfg/agent_trust/agy/<repo>-<TICKET>.json` = `{"trustedWorkspaces": ["<worktree>"]}`
i przekazuje go jako `agy --settings <plik>` (ustawienia „tylko dla tej sesji, nigdy niezapisywane”).

Pomiar `agy` 1.5.2 (Docker Appliance, 2026-11-08):
- lista z sesji **zastępuje** zapisaną listę (zapisany `/workspace/AgentPulse` pyta o zaufanie, gdy sesja podaje inną ścieżkę),
  pozostałe klucze `settings.json` działają dalej;
- wpis działa wyłącznie dla dokładnej ścieżki — `/workspace/*` nie obejmuje `/workspace/x`, a zaufany katalog
  nie obejmuje podkatalogów — więc zaufanie korzenia sprawdzamy dokładnym porównaniem ścieżki.

Pomiar `agy` 1.5.2 i 1.5.9 (jednorazowy kontener, kopia `.gemini`, nowy katalog, 2026-11-16, AGP-106): bez
`--settings` okno „Do you trust the contents of this project?”, z `--settings <plik sesji>` sesja bez okna,
`settings.json` po sesji bez zmian. Okno przy starcie zadania dawała wersja 1.5.4 z samoaktualizacji w kontenerze —
obraz przypina `agy` 1.5.9 z `AGY_CLI_DISABLE_AUTO_UPDATE=true` (`docker/appliance.Dockerfile`).
"""
from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from src.claude_trust import is_task_worktree_path, task_worktree_refusal
from src.herdr_ops import get_workspace_root
from src.io_utils import atomic_write_json

logger = logging.getLogger("agentpulse.agy_trust")

TRUSTED_KEY = "trustedWorkspaces"
SESSION_SUBDIR = Path(".apcfg") / "agent_trust" / "agy"
SESSION_SUFFIX = ".json"
QA_SESSION_SUFFIX = "-qa.json"
QA_READONLY_DENY: tuple[str, ...] = ("write_file(*)", "command(*)", "read_url(*)", "execute_url(*)", "mcp(*)")
# Ścieżka idzie do linii poleceń powłoki bez cytowania (AGP-020): tylko znaki bezpieczne dla `sh`.
SAFE_PATH = re.compile(r"^[A-Za-z0-9_./:+-]+$")


def agy_settings_path() -> Path:
    """Trwały plik ustawień `agy` bieżącego użytkownika (tylko odczyt)."""
    return Path.home() / ".gemini" / "antigravity-cli" / "settings.json"


def session_settings_dir() -> Path:
    """Katalog plików sesji `agy` w `.apcfg` przestrzeni roboczej."""
    return get_workspace_root() / SESSION_SUBDIR


def _norm(path: Path | str) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def is_safe_cli_path(path: Path | str) -> bool:
    """True, gdy ścieżkę można wstawić do polecenia powłoki bez cytowania (bez spacji i cudzysłowów)."""
    return bool(SAFE_PATH.match(_norm(path)))


def trusted_workspaces(settings: Path | None = None) -> list[str]:
    """Lista `trustedWorkspaces` z zapisanych ustawień `agy`; [] przy braku pliku lub błędzie (z ostrzeżeniem)."""
    cfg = settings or agy_settings_path()
    if not cfg.is_file():
        return []
    try:
        data: Any = json.loads(cfg.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Plik %s jest nieczytelny lub uszkodzony (%s) — zaufanie agy nieznane.", cfg, e)
        return []
    entries = data.get(TRUSTED_KEY) if isinstance(data, dict) else None
    return [_norm(e) for e in entries if isinstance(e, str)] if isinstance(entries, list) else []


def is_root_trusted(repo: Path | str, settings: Path | None = None) -> bool:
    """True, gdy korzeń `repo` jest na liście `trustedWorkspaces` (dokładna ścieżka, wg pomiaru `agy` 1.5.2)."""
    return _norm(Path(repo).resolve()) in trusted_workspaces(settings)


def session_file_for(worktree: Path | str, session_dir: Path | None = None) -> Path:
    """Plik sesji worktree `<repo>-<TICKET>` → `<katalog sesji>/<repo>-<TICKET>.json`."""
    return (session_dir or session_settings_dir()) / f"{Path(worktree).name}{SESSION_SUFFIX}"


def qa_session_file_for(worktree: Path | str, session_dir: Path | None = None) -> Path:
    """Plik sesji tylko-do-odczytu recenzenta QA → `<katalog sesji>/<repo>-<TICKET>-qa.json` (AGP-225)."""
    return (session_dir or session_settings_dir()) / f"{Path(worktree).name}{QA_SESSION_SUFFIX}"


def _validate_session_target(
    wt: Path, repo: Path | str, ticket: str, target: Path, settings: Path | None,
) -> bool:
    refusal = task_worktree_refusal(wt, repo, ticket)
    if refusal:
        logger.warning("Odmowa zaufania agy dla %s: %s", wt, refusal)
        return False
    if not is_root_trusted(repo, settings):
        logger.warning("Korzeń %s nie jest zaufany w agy — worktree %s bez pliku sesji.", Path(repo).resolve(), wt)
        return False
    if not is_safe_cli_path(target) or not is_safe_cli_path(wt):
        logger.warning("Odmowa zaufania agy dla %s: ścieżka %s ma znaki niedozwolone w poleceniu.", wt, target)
        return False
    return True


def _write_session_payload(target: Path, wt: Path, payload: dict[str, Any]) -> Path | None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(target, payload)
    except OSError as e:
        logger.warning("Nie udało się zapisać pliku sesji agy %s: %s", target, e)
        return None
    logger.info("Plik sesji agy %s zapisany dla worktree %s.", target, wt)
    return target


def write_session_settings(
    worktree: Path | str, repo: Path | str, ticket: str,
    settings: Path | None = None, session_dir: Path | None = None,
) -> Path | None:
    """Zapisuje plik sesji dla worktree zadania; zwraca jego ścieżkę albo None (odmowa, z ostrzeżeniem).

    Warunki jak dla `claude` (AGP-039): `.worktrees/`, worktree z `resolve_task_worktree(repo, ticket)`
    i korzeń `repo` zaufany w zapisanych ustawieniach `agy`.
    """
    wt = Path(worktree).resolve()
    target = session_file_for(wt, session_dir)
    if not _validate_session_target(wt, repo, ticket, target, settings):
        return None
    return _write_session_payload(target, wt, {TRUSTED_KEY: [_norm(wt)]})


def write_qa_session_settings(
    worktree: Path | str, repo: Path | str, ticket: str,
    settings: Path | None = None, session_dir: Path | None = None,
) -> Path | None:
    """Zapisuje osobny plik sesji tylko-do-odczytu (`-qa.json`) dla recenzenta `agy` (AGP-225, P4–P7)."""
    wt = Path(worktree).resolve()
    target = qa_session_file_for(wt, session_dir)
    if not _validate_session_target(wt, repo, ticket, target, settings):
        return None
    payload: dict[str, Any] = {
        TRUSTED_KEY: [_norm(wt)],
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": False,
        "permissions": {"deny": list(QA_READONLY_DENY)},
    }
    return _write_session_payload(target, wt, payload)


def remove_session_settings(worktree: Path | str, session_dir: Path | None = None) -> bool:
    """Usuwa pliki sesji wykonawcy i recenzenta QA worktree zadania; True, gdy usunięto co najmniej jeden."""
    if not is_task_worktree_path(Path(worktree).resolve()):
        return False
    removed = False
    for target in (session_file_for(worktree, session_dir), qa_session_file_for(worktree, session_dir)):
        try:
            target.unlink()
        except FileNotFoundError:
            continue
        logger.info("Usunięto plik sesji agy %s.", target)
        removed = True
    return removed


def _session_worktrees(path: Path) -> list[str]:
    try:
        data: Any = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        logger.warning("Plik sesji agy %s jest nieczytelny (%s) — traktowany jako sierota.", path, e)
        return []
    entries = data.get(TRUSTED_KEY) if isinstance(data, dict) else None
    return [e for e in entries if isinstance(e, str)] if isinstance(entries, list) else []


def sweep_orphan_sessions(session_dir: Path | None = None) -> list[str]:
    """Usuwa pliki sesji, których worktree nie istnieje (D-10); zwraca nazwy usuniętych plików."""
    root = session_dir or session_settings_dir()
    if not root.is_dir():
        return []
    removed: list[str] = []
    for path in sorted(root.glob(f"*{SESSION_SUFFIX}")):
        if any(Path(wt).is_dir() for wt in _session_worktrees(path)):
            continue
        try:
            os.remove(path)
        except OSError as e:
            logger.warning("Nie udało się usunąć osieroconego pliku sesji agy %s: %s", path, e)
            continue
        removed.append(path.name)
        logger.info("Usunięto osierocony plik sesji agy %s (worktree nie istnieje).", path.name)
    return removed
