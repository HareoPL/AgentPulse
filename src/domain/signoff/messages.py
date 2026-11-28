"""Czyste funkcje komunikatów odbioru, podpowiedzi uprawnień i składania wyniku (AGP-173)."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

PRIVILEGED_CHOWN_CMD = "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent"


@dataclass(frozen=True)
class SignoffOutcome:
    """Czysty wynik potoku odbioru służący do złożenia odpowiedzi słownikowej."""

    ticket: str
    repo_name: str
    commit_sha: str
    branch: str
    merged_branch: str | None
    terminal_closed: bool
    backlog_updated: bool
    second_brain_updated: bool
    second_brain_committed: bool
    steps: list[dict[str, Any]]
    worktree_path: Path | None = None
    cleanup_message: str = ""


def _permission_hint(label: str, hint_path: str) -> str:
    return (
        f"Brak uprawnień do {label} '{hint_path}'. "
        f"Napraw uprawnienia poleceniem:\n{PRIVILEGED_CHOWN_CMD} {hint_path}"
    )


def permission_hint_task_file(hint_path: str) -> str:
    return _permission_hint("zapisu w pliku zadania", hint_path)


def permission_hint_backlog(hint_path: str) -> str:
    return _permission_hint("zapisu w backlogu", hint_path)


def permission_hint_commit(hint_path: str) -> str:
    return _permission_hint("wykonania commita w worktree", hint_path)


def dirty_main_tree_precheck_message(repo_name: str) -> str:
    return (
        f"Główne drzewo robocze repozytorium '{repo_name}' posiada niezatwierdzone zmiany (uncommitted changes). "
        "Uporządkuj lub zabezpiecz zmiany w głównym repozytorium (git stash / commit) przed scaleniem zadania."
    )


DIRTY_WORKTREE_LISTED_PATHS = 10


def dirty_task_worktree_message(worktree_name: str, status_lines: list[str]) -> str:
    """AGP-182: odbiór odmawia przy zmienionych albo nieśledzonych plikach w worktree zadania."""
    listed = [line.strip() for line in status_lines[:DIRTY_WORKTREE_LISTED_PATHS]]
    rest = len(status_lines) - len(listed)
    tail = f"\n… i {rest} innych" if rest > 0 else ""
    return (
        f"Worktree zadania '{worktree_name}' ma niezatwierdzone zmiany — odbiór wstrzymany przed rebase i scaleniem:\n"
        + "\n".join(listed) + tail
        + "\nZacommituj albo wycofaj te zmiany w karcie zadania i ponów odbiór."
    )


def dirty_main_tree_merge_message(repo_name: str) -> str:
    return f"Główne drzewo robocze repozytorium '{repo_name}' posiada niezatwierdzone zmiany (uncommitted changes)."


def dirty_branch_checkout_message(current_branch: str, ticket: str, task_branch: str) -> str:
    return (
        f"Bieżąca aktywna gałąź to '{current_branch}' i zawiera niezacommitowane zmiany. "
        f"Wyczyść drzewo robocze przed odbiorem zadania {ticket} na gałęzi '{task_branch}'."
    )


def already_closed_message(ticket: str) -> str:
    return f"Zadanie {ticket} jest już zamknięte (status: CLOSED)."


def base_checkout_failed_message(base_branch: str, repo_name: str, err: str) -> str:
    return f"Błąd przełączania na gałąź bazową '{base_branch}' w {repo_name}: {err}"


def task_checkout_failed_message(task_branch: str, err: str) -> str:
    return f"Błąd przełączania na gałąź zadania '{task_branch}': {err}"


def merge_failed_message(task_branch: str, err: str) -> str:
    return f"Błąd 'git merge --ff-only {task_branch}': {err}"


def worktree_mismatch_message(repo: Path) -> str:
    return f"Worktree '{repo}' ma metadane gita z innego środowiska i nie dało się ich naprawić."


def branch_elsewhere_message(repo: Path, ticket: str, task_branch: str, elsewhere: str) -> str:
    return (
        f"Gałąź '{task_branch}' jest wybrana w worktree '{elsewhere}', którego nie ma w tym środowisku "
        f"(np. worktree założony na hoście, odbiór w kontenerze). Przenieś worktree do "
        f"'{repo.parent.as_posix()}/.worktrees/{repo.name}-{ticket}' albo uruchom: git -C {repo.as_posix()} worktree repair <katalog worktree>."
    )


def worktree_locked_message(base_branch: str, worktree_name: str) -> str:
    return (
        f"Zadanie zostało pomyślnie scalone do '{base_branch}', lecz katalog worktree "
        f"'{worktree_name}' jest zablokowany przez otwarty terminal lub proces. "
        "Zamknij okno terminala agenta i dokończ sprzątanie w AgentPulse."
    )


def worktree_success_message(ticket: str, cleanup_msg: str = "") -> str:
    return cleanup_msg or f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte (worktree posprzątane, gałąź scalona)."


def main_tree_success_message(ticket: str) -> str:
    return f"Zadanie {ticket} zostało pomyślnie odebrane i zamknięte."


def _common_result(outcome: SignoffOutcome, message: str) -> dict[str, Any]:
    terminal_closed = outcome.terminal_closed
    durations = {s["id"]: s["duration_ms"] for s in outcome.steps}
    return {
        "status": "ok",
        "ticket": outcome.ticket,
        "repo": outcome.repo_name,
        "commit_sha": outcome.commit_sha,
        "branch": outcome.branch,
        "merged_branch": outcome.merged_branch,
        "terminal_closed": terminal_closed,
        "backlog_updated": outcome.backlog_updated,
        "second_brain_updated": outcome.second_brain_updated,
        "second_brain_committed": outcome.second_brain_committed,
        "step_durations_ms": durations,
        "steps": outcome.steps,
        "message": message,
    }


def build_worktree_result(outcome: SignoffOutcome) -> dict[str, Any]:
    """Składa słownik odpowiedzi dla ścieżki worktree (także po doprzątaniu zadania już scalonego)."""
    cleanup_pending = bool(outcome.cleanup_message)
    base = _common_result(outcome, worktree_success_message(outcome.ticket, outcome.cleanup_message))
    return {
        **base,
        "worktree_removed": str(outcome.worktree_path) if not cleanup_pending and outcome.worktree_path is not None else None,
        "worktree_cleanup_pending": cleanup_pending,
        "cleanup_message": outcome.cleanup_message,
    }


def build_main_tree_result(outcome: SignoffOutcome) -> dict[str, Any]:
    """Składa słownik odpowiedzi dla ścieżki głównego drzewa roboczego."""
    return _common_result(outcome, main_tree_success_message(outcome.ticket))
