"""Fasada zaufania folderu agentów CLI dla zadań (AGP-071): `claude` (AGP-039) i `agy` (`--settings`).

`launcher`, `task_manager` i `daemon` wołają wyłącznie tę fasadę. Zaufanie korzenia repozytorium jest decyzją
Właściciela — fasada go nie nadaje; gdy korzeń nie jest zaufany, start trwa, a wynik niesie `warning`
(pole `trust_warning` odpowiedzi `launch-agent`).
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from src import agy_trust, claude_trust

logger = logging.getLogger("agentpulse.agent_trust")

TOOL_AGY = "agy"
TOOL_CLAUDE = "claude"


@dataclass(frozen=True)
class TrustResult:
    """Wynik przygotowania zaufania: `settings_file` tylko dla `agy`, `warning` gdy agent zapyta o zaufanie."""

    tool: str
    trusted: bool = False
    settings_file: Path | None = None
    warning: str | None = None


class RootTrustCheck(Protocol):
    def __call__(self, repo: Path | str) -> bool: ...


def untrusted_root_warning(tool: str, repo: Path | str) -> str:
    """Komunikat dla Właściciela, gdy korzeń repozytorium nie jest zaufany w narzędziu."""
    root = Path(repo).resolve().as_posix()
    return (
        f"Korzeń {root} nie jest zaufany w {tool} — agent zapyta o zaufanie folderu. "
        f"Zaufaj repozytorium raz, uruchamiając {tool} w jego katalogu."
    )


def refused_worktree_warning(tool: str, worktree: Path | str, reason: str) -> str:
    """Komunikat dla Właściciela, gdy katalog nie jest worktree zadania (zaufanie nienadane)."""
    return f"Katalog {Path(worktree).as_posix()} nie dostał zaufania {tool}: {reason} Agent zapyta o zaufanie folderu."


def _root_check(tool: str) -> RootTrustCheck | None:
    if tool == TOOL_CLAUDE:
        return claude_trust.is_root_trusted
    if tool == TOOL_AGY:
        return agy_trust.is_root_trusted
    return None


def _warn(result: TrustResult) -> TrustResult:
    if result.warning:
        logger.warning("%s", result.warning)
    return result


def trust_task_dir(tool: str, worktree: Path | str | None, repo: Path | str, ticket: str) -> TrustResult:
    """Przygotowuje zaufanie katalogu zadania (worktree albo korzeń w trybie `sequential`, gdy `worktree` = None)."""
    name = (tool or "").strip().lower()
    root_check = _root_check(name)
    if root_check is None:
        return TrustResult(tool=name)
    if not root_check(repo):
        return _warn(TrustResult(tool=name, warning=untrusted_root_warning(name, repo)))
    if worktree is None:
        return TrustResult(tool=name, trusted=True)
    refusal = claude_trust.task_worktree_refusal(worktree, repo, ticket)
    if refusal:
        return _warn(TrustResult(tool=name, warning=refused_worktree_warning(name, worktree, refusal)))
    if name == TOOL_CLAUDE:
        claude_trust.trust_worktree(worktree, repo, ticket)
        return TrustResult(tool=name, trusted=True)
    settings_file = agy_trust.write_session_settings(worktree, repo, ticket)
    if settings_file is None:
        return _warn(TrustResult(
            tool=name, warning=refused_worktree_warning(name, worktree, "nie zapisano pliku ustawień sesji."),
        ))
    return TrustResult(tool=name, trusted=True, settings_file=settings_file)


def trust_qa_dir(tool: str, worktree: Path | str | None, repo: Path | str, ticket: str) -> TrustResult:
    """Przygotowuje zaufanie worktree dla recenzenta QA (`agy` dostaje osobny plik `-qa.json` z `permissions.deny`)."""
    name = (tool or "").strip().lower()
    if name != TOOL_AGY:
        return trust_task_dir(tool, worktree, repo, ticket)
    if not agy_trust.is_root_trusted(repo):
        return _warn(TrustResult(tool=name, warning=untrusted_root_warning(name, repo)))
    if worktree is None:
        return _warn(TrustResult(
            tool=name, warning="Brak katalogu worktree zadania — nie zapisano pliku ustawień tylko-do-odczytu QA.",
        ))
    refusal = claude_trust.task_worktree_refusal(worktree, repo, ticket)
    if refusal:
        return _warn(TrustResult(tool=name, warning=refused_worktree_warning(name, worktree, refusal)))
    settings_file = agy_trust.write_qa_session_settings(worktree, repo, ticket)
    if settings_file is None:
        return _warn(TrustResult(
            tool=name, warning=refused_worktree_warning(name, worktree, "nie zapisano pliku ustawień tylko-do-odczytu QA."),
        ))
    return TrustResult(tool=name, trusted=True, settings_file=settings_file)


def release_task_dir(worktree: Path | str) -> dict[str, bool]:
    """Usuwa ślady zaufania worktree zadania obu narzędzi (odbiór, sprzątanie, wycofanie startu)."""
    return {
        TOOL_CLAUDE: claude_trust.untrust_worktree(worktree),
        TOOL_AGY: agy_trust.remove_session_settings(worktree),
    }


def sweep_orphans() -> dict[str, list[str]]:
    """Zamiata wpisy zaufania `claude` i pliki sesji `agy` worktree, których katalog już nie istnieje."""
    return {TOOL_CLAUDE: claude_trust.sweep_orphan_trust(), TOOL_AGY: agy_trust.sweep_orphan_sessions()}
