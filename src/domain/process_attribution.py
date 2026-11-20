"""Czysta logika przypisywania procesów do zadań i doboru celów sprzątania (AGP-131).

Warstwa `domain`: zero I/O, importy wyłącznie z `src.ports` i biblioteki standardowej.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import AbstractSet, Mapping, Sequence

from src.ports.processes import ProcessRecord

MAX_ANCESTOR_STEPS = 64
_DELETED_SUFFIX = " (deleted)"
_WORKTREES_MARKER = "/.worktrees/"
_TICKET_SUFFIX_RE = re.compile(r"([A-Z0-9]+-\d+)$", re.IGNORECASE)


@dataclass(frozen=True)
class CleanupContext:
    """Kontekst decyzyjny sprzątania procesów przekazany przez warstwę `api`."""

    worktree_roots: tuple[str, ...]
    live_pane_ids: frozenset[str]
    known_worker_panes: Mapping[str, str]
    existing_worktrees: frozenset[str]
    server_pid: int


@dataclass(frozen=True)
class Attribution:
    """Wynik przypisania pojedynczego procesu: ticket, kanał (`via`) i powód (`reason`)."""

    ticket: str | None
    via: str | None
    reason: str


@dataclass(frozen=True)
class Selection:
    """Proces zakwalifikowany do zakończenia przez `select_for_termination`."""

    proc: ProcessRecord
    ticket: str
    via: str


def _norm_path(path: str) -> str:
    cleaned = str(path or "").replace("\\", "/")
    if cleaned.endswith(_DELETED_SUFFIX):
        cleaned = cleaned[: -len(_DELETED_SUFFIX)]
    return cleaned.rstrip("/")


def worktree_of(path: str) -> tuple[str, str] | None:
    """Wyznacza `(katalog_drzewa, TICKET)` dla ścieżki w `<przed>/.worktrees/<nazwa>` albo `None`."""
    raw = _norm_path(path)
    if _WORKTREES_MARKER not in raw:
        return None
    head, tail = raw.split(_WORKTREES_MARKER, 1)
    wt_name = tail.split("/", 1)[0]
    if not wt_name:
        return None
    match = _TICKET_SUFFIX_RE.search(wt_name)
    if not match:
        return None
    wt_dir = f"{head}{_WORKTREES_MARKER}{wt_name}"
    return wt_dir, match.group(1).upper()


def _worktree_in_roots(path: str, roots: AbstractSet[str]) -> tuple[str, str] | None:
    wt = worktree_of(path)
    if wt is None:
        return None
    wt_dir, ticket = wt
    parent = wt_dir.rsplit("/", 1)[0] if "/" in wt_dir else ""
    if parent in roots:
        return wt_dir, ticket
    return None


def _ancestors(
    proc: ProcessRecord,
    by_pid: Mapping[int, ProcessRecord],
) -> tuple[list[ProcessRecord], ProcessRecord]:
    """Zwraca `(przodkowie_od_rodzica, wierzchołek_łańcucha)` — max 64 kroki, odporne na pętle."""
    seen: set[int] = {proc.pid}
    chain: list[ProcessRecord] = []
    cur = proc
    for _ in range(MAX_ANCESTOR_STEPS):
        if cur.pid == 1 or cur.ppid == 0:
            break
        parent = by_pid.get(cur.ppid)
        if parent is None or parent.pid in seen:
            break
        seen.add(parent.pid)
        chain.append(parent)
        cur = parent
        if parent.pid == 1:
            break
    return chain, cur


def _is_protected(
    proc: ProcessRecord,
    ancestors: Sequence[ProcessRecord],
    top: ProcessRecord,
    server_pid: int,
) -> bool:
    """Reguła (i): PID 1, serwer, `herdr`, potomkowie serwera spoza Herdr oraz `docker exec` (`ppid == 0`)."""
    if proc.pid == 1 or proc.pid == server_pid or proc.comm == "herdr":
        return True
    if top.ppid == 0 and top.pid != 1:
        return True
    for anc in ancestors:
        if anc.comm == "herdr":
            return False
        if anc.pid == server_pid:
            return True
    return False


def _is_system_boundary(proc: ProcessRecord, server_pid: int) -> bool:
    return proc.pid == 1 or proc.pid == server_pid or proc.comm == "herdr"


def _has_live_pane(
    proc: ProcessRecord,
    ancestors: Sequence[ProcessRecord],
    live_pane_ids: AbstractSet[str],
) -> bool:
    if proc.herdr_pane_id and proc.herdr_pane_id in live_pane_ids:
        return True
    return any(anc.herdr_pane_id in live_pane_ids for anc in ancestors if anc.herdr_pane_id)


def _has_unknown_pane_ancestor(
    ancestors: Sequence[ProcessRecord],
    ctx: CleanupContext,
) -> bool:
    for anc in ancestors:
        if _is_system_boundary(anc, ctx.server_pid):
            break
        if anc.herdr_pane_id and anc.herdr_pane_id not in ctx.known_worker_panes:
            return True
    return False


def _parent_attribution(
    ancestors: Sequence[ProcessRecord],
    ctx: CleanupContext,
    roots: AbstractSet[str],
) -> str | None:
    """Najbliższy przodek (≠ PID 1, przed granicą Herdr/serwera) przypisany przez `pane` albo `cwd`."""
    for anc in ancestors:
        if _is_system_boundary(anc, ctx.server_pid):
            break
        if anc.herdr_pane_id:
            ticket = ctx.known_worker_panes.get(anc.herdr_pane_id)
            if ticket:
                return ticket.upper()
            continue
        wt = _worktree_in_roots(anc.cwd, roots)
        if wt is not None:
            return wt[1]
    return None


def attribute(
    proc: ProcessRecord,
    by_pid: Mapping[int, ProcessRecord],
    ctx: CleanupContext,
) -> Attribution:
    """Przypisuje proces do zadania wg reguł (i)–(vi) płotu AGP-131."""
    ancestors, top = _ancestors(proc, by_pid)
    if _is_protected(proc, ancestors, top, ctx.server_pid):
        return Attribution(None, None, "protected")
    if _has_live_pane(proc, ancestors, ctx.live_pane_ids):
        return Attribution(None, None, "live")
    if _has_unknown_pane_ancestor(ancestors, ctx):
        return Attribution(None, None, "unknown_pane")
    if proc.herdr_pane_id:
        ticket = ctx.known_worker_panes.get(proc.herdr_pane_id)
        if ticket:
            return Attribution(ticket.upper(), "pane", "pane")
        return Attribution(None, None, "unknown_pane")
    roots = {_norm_path(r) for r in ctx.worktree_roots}
    wt = _worktree_in_roots(proc.cwd, roots)
    if wt is not None:
        return Attribution(wt[1], "cwd", "cwd")
    parent_ticket = _parent_attribution(ancestors, ctx, roots)
    if parent_ticket is not None:
        return Attribution(parent_ticket, "parent", "parent")
    return Attribution(None, None, "unassigned")


def _vetoed_by_open_worktree(
    proc: ProcessRecord,
    existing_worktrees: AbstractSet[str],
    closed_upper: AbstractSet[str],
) -> bool:
    wt = worktree_of(proc.cwd)
    if wt is None:
        return False
    wt_dir, wt_ticket = wt
    return wt_dir in existing_worktrees and wt_ticket not in closed_upper


def _select_one(
    proc: ProcessRecord,
    by_pid: Mapping[int, ProcessRecord],
    ctx: CleanupContext,
    existing_norm: AbstractSet[str],
    closed_upper: AbstractSet[str],
) -> Selection | None:
    attr = attribute(proc, by_pid, ctx)
    if attr.ticket is None or attr.via is None or attr.ticket not in closed_upper:
        return None
    if _vetoed_by_open_worktree(proc, existing_norm, closed_upper):
        return None
    return Selection(proc=proc, ticket=attr.ticket, via=attr.via)


def select_for_termination(
    procs: Sequence[ProcessRecord],
    ctx: CleanupContext,
    closed_tickets: AbstractSet[str],
) -> list[Selection]:
    """Wybiera wyłącznie procesy przypisane do `closed_tickets`, z wetem dla istniejących drzew zadań otwartych."""
    closed_upper = {t.upper() for t in closed_tickets if t}
    if not closed_upper:
        return []
    existing_norm = {_norm_path(p) for p in ctx.existing_worktrees}
    by_pid = {p.pid: p for p in procs}
    selected: list[Selection] = []
    for proc in procs:
        item = _select_one(proc, by_pid, ctx, existing_norm, closed_upper)
        if item is not None:
            selected.append(item)
    return selected
