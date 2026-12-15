"""Blokada odbioru technicznego w trybie `block` bramki scalenia (AGP-111, D-20, pkt 6).

Sprawdza wynik bramki przed rebase (bez modyfikowania worktree, `main` ani płotu)
oraz zgodność drzewa po rebase przed zapisem sekcji `## Odbiór`, przepisując wynik
i potwierdzenie na nowe SHA gałęzi.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.adapters.merge_gate_store import MergeGateStoreError, read_repo_mode
from src.api.merge_gate.git_state import (
    read_fence_text,
    read_filtered_tree_hash,
    resolve_effective_head,
)
from src.api.merge_gate.service import get_merge_gate_service
from src.domain.merge_gate import (
    MODE_BLOCK,
    REASON_FAILED,
    REASON_FENCE_CHANGED,
    REASON_MISSING,
    REASON_RUNNING,
    REASON_UNAVAILABLE,
    SUMMARY_REBASE_CONFLICT,
    VERDICT_CONFIRMED,
    VERDICT_FAIL,
    VERDICT_NEEDS_CONFIRMATION,
    VERDICT_PASS,
    VERDICT_QUEUED,
    VERDICT_RUNNING,
    hash_text,
    resolve_verdict,
    run_snapshot_from_row,
)
from src.git_runner import SignoffError

logger = logging.getLogger("agentpulse.merge_gate.guard")


@dataclass(frozen=True)
class GateGuardTicket:
    """Kontekst sprawdzonej bramki przekazywany między kontrolą przed i po rebase."""

    repo_name: str
    ticket: str
    checked_sha: str
    expected_tree_hash: str


def _red_gate_names(run: dict[str, Any] | None) -> str:
    if not run:
        return ""
    names = [str(g.get("gate_id")) for g in run.get("gates", []) if g.get("status") != "pass"]
    return ", ".join(names)


def _raise_for_verdict(ticket: str, verdict: str, run: dict[str, Any] | None) -> None:
    if verdict in (VERDICT_QUEUED, VERDICT_RUNNING):
        raise SignoffError(
            f"Bramka scalenia dla zadania {ticket} jest w toku — poczekaj na zakończenie przebiegu przed odbiorem.",
            reason=REASON_RUNNING,
        )
    if verdict == VERDICT_FAIL:
        red = _red_gate_names(run)
        detail = f" ({red})" if red else ""
        raise SignoffError(
            f"Bramka scalenia dla zadania {ticket} jest czerwona{detail}. "
            "Popraw błędy i uruchom bramkę ponownie albo potwierdź obejście z powodem w sesji przeglądarki.",
            reason=REASON_FAILED,
        )
    if verdict == VERDICT_NEEDS_CONFIRMATION:
        raise SignoffError(
            f"Płot zadania {ticket} zmienił się na gałęzi bazowej od startu gałęzi. "
            "Przejrzyj diff płotu i potwierdź zmianę w sesji przeglądarki przed odbiorem.",
            reason=REASON_FENCE_CHANGED,
        )
    raise SignoffError(
        f"Brak aktualnego zielonego wyniku bramki scalenia dla zadania {ticket} (werdykt: {verdict}). "
        "Uruchom bramkę scalenia i poczekaj na wynik przed odbiorem.",
        reason=REASON_MISSING,
    )


def _load_guard_inputs(
    service: Any, main_repo: Path, ticket: str, task_branch: str, base_branch: str,
) -> tuple[str, str, str, dict[str, Any] | None]:
    try:
        branch_sha = resolve_effective_head(main_repo, task_branch, ticket)
        main_filtered_hash = read_filtered_tree_hash(main_repo, base_branch)
        fence_hash = hash_text(read_fence_text(main_repo, base_branch, ticket))
        run = service.store.get_run(main_repo.name, ticket, branch_sha) if branch_sha else None
        if run is None:
            run = service.store.get_latest_run(main_repo.name, ticket)
        return branch_sha, main_filtered_hash, fence_hash, run
    except MergeGateStoreError as exc:
        logger.warning("Bramka scalenia: błąd bazy podczas odbioru %s/%s: %s", main_repo.name, ticket, exc)
        raise SignoffError(
            f"Błąd odczytu bazy bramki scalenia dla {ticket} — odbiór w trybie block został zatrzymany.",
            reason=REASON_UNAVAILABLE,
        ) from exc


def _is_rebase_conflict_verdict(verdict: str, snap: Any) -> bool:
    return verdict == VERDICT_FAIL and snap is not None and snap.status == "error" and snap.summary == SUMMARY_REBASE_CONFLICT


def check_gate_before_rebase(
    main_repo: Path,
    ticket: str,
    task_branch: str | None,
    base_branch: str,
) -> GateGuardTicket | None:
    """Kontrola bramki scalenia przed rebase; zwraca `GateGuardTicket` w trybie `block` albo `None`."""
    if not task_branch or task_branch == base_branch:
        return None
    service = get_merge_gate_service()
    mode_root = service.repo_root if service is not None else Path.cwd()
    mode = read_repo_mode(main_repo.name, mode_root)
    if mode != MODE_BLOCK:
        return None
    if service is None:
        raise SignoffError(
            f"Serwis bramki scalenia nie jest dostępny dla {main_repo.name}/{ticket} — odbiór w trybie block jest zatrzymany.",
            reason=REASON_UNAVAILABLE,
        )
    branch_sha, main_filtered_hash, fence_hash, run = _load_guard_inputs(service, main_repo, ticket, task_branch, base_branch)
    snap = run_snapshot_from_row(run) if run is not None else None
    verdict = resolve_verdict(
        mode=mode, applicable=bool(branch_sha), run=snap,
        current_branch_sha=branch_sha, current_main_filtered_hash=main_filtered_hash, current_fence_hash=fence_hash,
    )
    if _is_rebase_conflict_verdict(verdict, snap):
        return None
    if verdict in (VERDICT_PASS, VERDICT_CONFIRMED):
        tree_hash = str(run.get("tree_hash") or "") if run else ""
        if not tree_hash:
            raise SignoffError(
                f"Wynik bramki scalenia dla {ticket} nie ma zapisanego skrótu drzewa — uruchom bramkę ponownie.",
                reason=REASON_MISSING,
            )
        return GateGuardTicket(
            repo_name=main_repo.name, ticket=ticket, checked_sha=branch_sha, expected_tree_hash=tree_hash,
        )
    _raise_for_verdict(ticket, verdict, run)
    return None


def verify_gate_after_rebase(
    tree_path: Path,
    ticket: str,
    guard_ticket: GateGuardTicket | None,
) -> None:
    """Po rebase, przed zapisem sekcji odbioru: sprawdza skrót drzewa i przepisuje wynik na nowe SHA."""
    if guard_ticket is None:
        return
    service = get_merge_gate_service()
    if service is None:
        raise SignoffError(
            f"Serwis bramki scalenia nie jest dostępny po rebase zadania {ticket}.",
            reason=REASON_UNAVAILABLE,
        )
    new_sha = resolve_effective_head(tree_path, "HEAD", ticket)
    actual_tree_hash = read_filtered_tree_hash(tree_path, new_sha)
    if not guard_ticket.expected_tree_hash or actual_tree_hash != guard_ticket.expected_tree_hash:
        raise SignoffError(
            f"Drzewo zadania {ticket} po rebase różni się od drzewa sprawdzonego przez bramkę scalenia. "
            "Uruchom bramkę ponownie przed odbiorem.",
            reason=REASON_MISSING,
        )
    try:
        service.store.alias_run_to_sha(
            guard_ticket.repo_name, ticket, guard_ticket.checked_sha, new_sha, service.clock(),
        )
    except MergeGateStoreError as exc:
        logger.warning("Bramka scalenia: błąd przepisania wyniku po rebase %s/%s: %s", guard_ticket.repo_name, ticket, exc)
        raise SignoffError(
            f"Błąd zapisu bazy bramki scalenia dla {ticket} po rebase — odbiór zatrzymany.",
            reason=REASON_UNAVAILABLE,
        ) from exc
