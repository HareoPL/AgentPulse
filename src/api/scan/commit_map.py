"""Orkiestracja mapowania historii commitów Git na flagi ticketów i zdarzenia weryfikacji QA (AGP-174).

Łączy surowe odczyty historii z `src.adapters.scan.git_reads` z czystymi funkcjami domenowymi
(`is_fence_or_backlog_path`, `extract_verification_events`).
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from src.adapters.scan.git_reads import (
    DEFAULT_HISTORY_MAX_COMMITS,
    read_commit_log_entries,
    read_ticket_commit_log_entries,
)
from src.domain.fences.status import EVENT_IMPL, EVENT_READY, extract_verification_events, keep_impl_after_pass
from src.domain.scan.paths import is_fence_or_backlog_path

logger = logging.getLogger("agentpulse.scanner")

_REFS_LINE_RE = re.compile(r"Refs:\s*([^\r\n]+)", re.IGNORECASE)
_FIRST_TICKET_RE = re.compile(r"([A-Za-z0-9_-]+)")
_EXTRA_TICKET_RE = re.compile(r",\s*([A-Za-z][A-Za-z0-9]*-\d+)")


def _extract_commit_tickets(body: str) -> list[str]:
    """Ekstrahuje listę ticketów ze stopek `Refs:` jednego commita (pierwszy i kolejne po przecinku)."""
    commit_tickets: list[str] = []
    for ref_match in _REFS_LINE_RE.finditer(body):
        tail = ref_match.group(1)
        if first := _FIRST_TICKET_RE.match(tail):
            commit_tickets.append(first.group(1).strip().upper())
        commit_tickets.extend(
            m.group(1).strip().upper() for m in _EXTRA_TICKET_RE.finditer(tail)
        )
    return commit_tickets


def _record_commit_for_tickets(
    ticket_map: dict[str, dict[str, Any]],
    tickets: list[str],
    is_impl: bool,
    events: list[str],
) -> None:
    """Dopisuje flagi i zdarzenia weryfikacji pojedynczego commita do mapy ticketów."""
    for t_id in tickets:
        slot = ticket_map.setdefault(
            t_id, {"has_refs": False, "has_impl": False, "verification_events": []}
        )
        slot["has_refs"] = True
        slot["has_impl"] = slot["has_impl"] or is_impl
        # `git log` idzie od najnowszego commita — starsze zdarzenia trafiają na początek listy
        slot["verification_events"][0:0] = events


def scan_commit_ticket_map(
    repo_path: Path, max_commits: int = DEFAULT_HISTORY_MAX_COMMITS
) -> dict[str, dict[str, Any]]:
    """Buduje w jednym przejściu `git log --all --name-only` mapę ticket -> flagi i zdarzenia weryfikacji.

    Wpis: `has_refs`, `has_impl` oraz `verification_events` — chronologiczna lista zdarzeń ze stopek
    `Etap:` / `Weryfikacja:` / `Recenzent:` (AGP-028); commit werdyktu może być pusty (`--allow-empty`).
    AGP-182: commit z kodem bez `Etap:` daje `impl`, zostawiane tylko po wcześniejszym `pass`.
    """
    ticket_map: dict[str, dict[str, Any]] = {}
    try:
        for body, files in read_commit_log_entries(repo_path, max_commits=max_commits):
            commit_tickets = _extract_commit_tickets(body)
            if not commit_tickets:
                continue
            is_impl = any(not is_fence_or_backlog_path(f) for f in files)
            events = extract_verification_events(body)
            if is_impl and EVENT_READY not in events:
                events.append(EVENT_IMPL)
            _record_commit_for_tickets(ticket_map, commit_tickets, is_impl, events)
    except Exception:
        logger.debug("Przerwano budowę mapy ticketów dla %s — zwracam wynik częściowy", repo_path, exc_info=True)
    for slot in ticket_map.values():
        slot["verification_events"] = keep_impl_after_pass(slot["verification_events"])
    return ticket_map


def scan_implementation_tickets(repo_path: Path, max_commits: int = 200) -> set[str]:
    """Ekstrahuje identyfikatory ticketów ze stopek Refs:, które posiadają commity ze zmianami poza płotami/backlogiem."""
    return {t for t, flags in scan_commit_ticket_map(repo_path, max_commits=max_commits).items() if flags["has_impl"]}


def has_implementation_commits(repo_path: Path, ticket: str, max_commits: int = 200) -> bool:
    """Sprawdza, czy w historii Git istnieją commity dla ticketu modyfikujące pliki poza płotem i backlogiem."""
    ticket_re = re.compile(rf"Refs:\s*{re.escape(ticket)}\b", re.IGNORECASE)
    try:
        for body, files in read_ticket_commit_log_entries(repo_path, ticket, max_commits=max_commits):
            if ticket_re.search(body) and any(not is_fence_or_backlog_path(f) for f in files):
                return True
    except Exception:
        logger.debug("Nie sprawdzono commitów implementacji %s w %s", ticket, repo_path, exc_info=True)
    return False
