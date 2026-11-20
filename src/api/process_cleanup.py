"""Warstwa składania sprzątania procesów zakończonych zadań (AGP-131).

Warstwa `api`: łączy `domain.process_attribution`, `ports.processes`, `adapters.proc_table`,
`adapters.process_signals` oraz płaskie moduły Herdr (`herdr_ops`, `herdr_client`, `herdr_layout`).
"""
from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from src import herdr_client, herdr_layout, herdr_ops
from src.adapters.proc_table import ProcTable
from src.adapters.process_signals import DEFAULT_GRACE_S, ProcessSignals
from src.domain.process_attribution import CleanupContext, select_for_termination, worktree_of
from src.ports.processes import ProcessRecord, ProcessSignaller, ProcessTable

logger = logging.getLogger("agentpulse.process_cleanup")

SnapshotProvider = Callable[[], dict[str, Any] | None]


@dataclass(frozen=True)
class CleanupDeps:
    """Opcjonalne zależności wstrzykiwane w testach (DIP); `None` ⇒ produkcyjne adaptery."""

    table: ProcessTable | None = None
    signaller: ProcessSignaller | None = None
    snapshot_provider: SnapshotProvider | None = None
    server_pid: int | None = None
    grace_s: float = DEFAULT_GRACE_S


class _PaneMemory:
    """Pamięć mapowania `pane_id -> TICKET` sprzężona z tożsamością procesów `herdr server`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._panes: dict[str, str] = {}
        self._herdr_identity: frozenset[tuple[int, int]] = frozenset()

    def sync_herdr_identity(self, procs: Sequence[ProcessRecord]) -> frozenset[tuple[int, int]]:
        current = frozenset((p.pid, p.start_time) for p in procs if p.herdr_server)
        with self._lock:
            if not current:
                self._panes.clear()
                self._herdr_identity = frozenset()
                return frozenset()
            if current != self._herdr_identity:
                self._panes.clear()
                self._herdr_identity = current
            return current

    def apply_snapshot(self, worker_tickets: Mapping[str, str], non_worker_panes: Iterable[str]) -> dict[str, str]:
        with self._lock:
            for pane_id, ticket in worker_tickets.items():
                self._panes.setdefault(pane_id, ticket)
            for pane_id in non_worker_panes:
                self._panes.pop(pane_id, None)
            return dict(self._panes)

    def prune_stale(self, keep_pane_ids: set[str]) -> None:
        with self._lock:
            for pane_id in [pid for pid in self._panes if pid not in keep_pane_ids]:
                del self._panes[pane_id]

    def snapshot(self) -> dict[str, str]:
        with self._lock:
            return dict(self._panes)

    def reset(self) -> None:
        with self._lock:
            self._panes.clear()
            self._herdr_identity = frozenset()


_MEMORY = _PaneMemory()


def reset_pane_memory() -> None:
    """Czyści pamięć paneli (pomocnik do izolacji testów)."""
    _MEMORY.reset()


def get_known_worker_panes() -> dict[str, str]:
    """Zwraca kopię bieżącej mapy `pane_id -> TICKET`."""
    return _MEMORY.snapshot()


def _live_herdr_snapshot() -> dict[str, Any] | None:
    if not herdr_ops.is_herdr_available() or herdr_ops.get_herdr_bin() != "herdr":
        return None
    client = herdr_client.HerdrClient()
    if not client.is_socket_available():
        return None
    return client.get_snapshot()


def _resolve_snapshot(deps: CleanupDeps | None) -> dict[str, Any] | None:
    provider = deps.snapshot_provider if deps and deps.snapshot_provider is not None else _live_herdr_snapshot
    return provider()


def _resolve_table(deps: CleanupDeps | None) -> ProcessTable:
    return deps.table if deps and deps.table is not None else ProcTable()


def _resolve_signaller(deps: CleanupDeps | None, table: ProcessTable) -> ProcessSignaller:
    return deps.signaller if deps and deps.signaller is not None else ProcessSignals(table)


def _pane_dicts(snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(snap, dict):
        return []
    panes = snap.get("panes")
    if not isinstance(panes, list):
        return []
    return [p for p in panes if isinstance(p, dict)]


def _tab_dicts(snap: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(snap, dict):
        return []
    tabs = snap.get("tabs")
    if not isinstance(tabs, list):
        return []
    return [t for t in tabs if isinstance(t, dict)]


def _pane_ticket(pane: Mapping[str, Any]) -> str | None:
    for key in ("foreground_cwd", "cwd"):
        wt = worktree_of(str(pane.get(key) or ""))
        if wt is not None:
            return wt[1]
    return None


def _collect_worker_panes(t_panes: Sequence[dict[str, Any]], out: dict[str, str]) -> None:
    for pane in t_panes:
        pane_id = str(pane.get("pane_id") or "").strip()
        if not pane_id:
            continue
        ticket = _pane_ticket(pane)
        if ticket:
            out[pane_id] = ticket


def _collect_non_worker_panes(t_panes: Sequence[dict[str, Any]], out: set[str]) -> None:
    for pane in t_panes:
        pane_id = str(pane.get("pane_id") or "").strip()
        if pane_id:
            out.add(pane_id)


def _extract_panel_updates(snap: dict[str, Any]) -> tuple[dict[str, str], set[str]]:
    panes = _pane_dicts(snap)
    worker_tickets: dict[str, str] = {}
    non_worker_panes: set[str] = set()
    for tab in _tab_dicts(snap):
        tab_id = str(tab.get("tab_id") or "")
        if not tab_id:
            continue
        label = str(tab.get("label") or "").strip()
        t_panes = [p for p in panes if str(p.get("tab_id") or "") == tab_id]
        if herdr_layout.is_worker_tab(label, t_panes):
            _collect_worker_panes(t_panes, worker_tickets)
        else:
            _collect_non_worker_panes(t_panes, non_worker_panes)
    return worker_tickets, non_worker_panes


def remember_worker_panes(deps: CleanupDeps | None = None) -> dict[str, str]:
    """Zapamiętuje panele kart workerów z migawki Herdr (pierwszy ticket wygrywa; nie-worker usuwa wpis)."""
    table = _resolve_table(deps)
    procs = table.list_processes()
    if not _MEMORY.sync_herdr_identity(procs):
        return {}
    snap = _resolve_snapshot(deps)
    if not _pane_dicts(snap):
        return _MEMORY.snapshot()
    worker_tickets, non_worker_panes = _extract_panel_updates(snap)  # type: ignore[arg-type]
    return _MEMORY.apply_snapshot(worker_tickets, non_worker_panes)


def _live_pane_ids(snap: dict[str, Any]) -> frozenset[str]:
    return frozenset(
        str(p.get("pane_id") or "").strip()
        for p in _pane_dicts(snap)
        if str(p.get("pane_id") or "").strip()
    )


def _existing_worktrees(procs: Sequence[ProcessRecord]) -> frozenset[str]:
    dirs: set[str] = set()
    for proc in procs:
        wt = worktree_of(proc.cwd)
        if wt is not None and Path(wt[0]).is_dir():
            dirs.add(wt[0])
    return frozenset(dirs)


def _missing_worktree_tickets(
    procs: Sequence[ProcessRecord],
    worktree_roots: Sequence[str],
) -> set[str]:
    norm_roots = {r.replace("\\", "/").rstrip("/") for r in worktree_roots}
    tickets: set[str] = set()
    for proc in procs:
        wt = worktree_of(proc.cwd)
        if wt is None:
            continue
        wt_dir, ticket = wt
        parent = wt_dir.rsplit("/", 1)[0] if "/" in wt_dir else ""
        if parent in norm_roots and not Path(wt_dir).is_dir():
            tickets.add(ticket)
    return tickets


def _load_cleanup_inputs(
    deps: CleanupDeps | None,
) -> tuple[frozenset[str], ProcessTable, list[ProcessRecord]] | None:
    snap = _resolve_snapshot(deps)
    if snap is None:
        logger.info("Sprzątanie procesów pominięte: brak żywego gniazda Herdr.")
        return None
    live_panes = _live_pane_ids(snap)
    if not live_panes:
        logger.info("Sprzątanie procesów pominięte: pusta migawka Herdr.")
        return None
    table = _resolve_table(deps)
    procs = table.list_processes()
    if not _MEMORY.sync_herdr_identity(procs):
        logger.info("Sprzątanie procesów pominięte: brak procesu herdr server.")
        return None
    return live_panes, table, procs


def _dispatch_selections(
    selections: Sequence[Any],
    table: ProcessTable,
    deps: CleanupDeps | None,
) -> list[dict[str, Any]]:
    for sel in selections:
        logger.info(
            "Sprzątanie procesów [%s]: SIGTERM pid=%d przez %s: %s",
            sel.ticket,
            sel.proc.pid,
            sel.via,
            sel.proc.program,
        )
    grace_s = deps.grace_s if deps is not None else DEFAULT_GRACE_S
    _resolve_signaller(deps, table).terminate([s.proc for s in selections], grace_s=grace_s)
    return [
        {"pid": s.proc.pid, "ticket": s.ticket, "via": s.via, "program": s.proc.program}
        for s in selections
    ]


def _run_cleanup(
    worktree_roots: tuple[str, ...],
    closed_tickets: set[str],
    deps: CleanupDeps | None,
    *,
    sweep_mode: bool,
) -> list[dict[str, Any]]:
    loaded = _load_cleanup_inputs(deps)
    if loaded is None:
        return []
    live_panes, table, procs = loaded
    closed = {t.upper() for t in closed_tickets if t}
    if sweep_mode:
        referenced = {p.herdr_pane_id for p in procs if p.herdr_pane_id}
        _MEMORY.prune_stale(set(live_panes) | referenced)
        closed |= _missing_worktree_tickets(procs, worktree_roots)
    server_pid = deps.server_pid if deps and deps.server_pid is not None else os.getpid()
    ctx = CleanupContext(
        worktree_roots=worktree_roots,
        live_pane_ids=live_panes,
        known_worker_panes=_MEMORY.snapshot(),
        existing_worktrees=_existing_worktrees(procs),
        server_pid=server_pid,
    )
    selections = select_for_termination(procs, ctx, closed)
    if not selections:
        return []
    return _dispatch_selections(selections, table, deps)


def cleanup_task_processes(
    ticket: str,
    worktree_roots: Iterable[Path | str],
    deps: CleanupDeps | None = None,
) -> list[dict[str, Any]]:
    """Sprząta ocalałe procesy pojedynczego zadania po udanym odbiorze i zamknięciu karty."""
    roots = tuple(sorted({str(r) for r in worktree_roots}))
    return _run_cleanup(roots, {str(ticket).upper()}, deps, sweep_mode=False)


def sweep_task_processes(
    target_repos: Iterable[Path | str],
    closed_tickets: Iterable[str],
    deps: CleanupDeps | None = None,
) -> list[dict[str, Any]]:
    """Zamiata ocalałe procesy zadań zamkniętych lub bez katalogu drzewa w monitorowanych repozytoriach."""
    roots = tuple(sorted({str(Path(r).parent / ".worktrees") for r in target_repos}))
    closed = {str(t).upper() for t in closed_tickets if t}
    return _run_cleanup(roots, closed, deps, sweep_mode=True)


class ProcessCleaningTerminalPort:
    """Dekorator `TerminalPort`: zapamiętuje panele przed zamknięciem karty i sprząta procesy po niej."""

    def __init__(
        self,
        inner: Any,
        cleanup: Callable[[str, tuple[str, ...]], list[dict[str, Any]]] | None = None,
        remember: Callable[[], Any] | None = None,
    ) -> None:
        self._inner = inner
        self._cleanup = cleanup if cleanup is not None else cleanup_task_processes
        self._remember = remember if remember is not None else remember_worker_panes

    def close_task_terminal(self, ticket: str, worktree_path: Path | str | None) -> bool:
        try:
            self._remember()
        except Exception as exc:
            logger.warning("Błąd zapamiętywania paneli przed zamknięciem karty %s: %s", ticket, exc)
        closed = bool(self._inner.close_task_terminal(ticket, worktree_path))
        if worktree_path is None:
            logger.info("Sprzątanie procesów [%s]: pominięte (odbiór bez drzewa roboczego).", ticket)
            return closed
        wt_parent = str(Path(worktree_path).parent)
        try:
            self._cleanup(ticket, (wt_parent,))
        except Exception as exc:
            logger.warning("Błąd sprzątania procesów zadania %s po zamknięciu karty: %s", ticket, exc)
        return closed
