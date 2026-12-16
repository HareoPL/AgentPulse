"""Warstwa składania i API strażnika długiej pracy kontenera (AGP-134).

Warstwa `api`: łączy `domain.runtime_guard`, `ports`, `adapters` oraz istniejące moduły
(`api.process_cleanup`, `api.server_control`, `question_store`). Nie importuje `src.server`.
"""
from __future__ import annotations

import logging
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src import herdr_layout
from src.adapters.cgroup_reader import CgroupReader as SysCgroupReader
from src.adapters.proc_table import ProcTable
from src.adapters.runtime_retention import FilesystemDiskUsageReader, FilesystemRetentionCleaner, default_tmp_dir
from src.api import process_cleanup
from src.api.server_control import JsonResponder, collect_busy_items
from src.db import open_db
from src.domain.process_attribution import CleanupContext, worktree_of
from src.domain.runtime_guard import (
    CLEANUP_ORPHANS_ENDPOINT, RuntimeGuardConfig, RuntimeHealthInput,
    estimate_concurrency_usage, evaluate_runtime_health, group_processes,
    normalize_guard_config, refresh_reload_recommendation,
)
from src.io_utils import atomic_read_json, resolve_apcfg_path
from src.ports.processes import ProcessRecord, ProcessTable
from src.ports.runtime_metrics import ApcfgBreakdown, CgroupReader, DiskSnapshot, DiskUsageReader, RetentionCleaner, RetentionReport
from src.product_registry import load_all_products
from src.question_store import QuestionStore

logger = logging.getLogger("agentpulse.runtime_guard")
security_logger = logging.getLogger("agentpulse.security")
GUARD_RETENTION_INTERVAL_SEC = 21600
GUARD_CLEANUP_ORPHANS_PATH = CLEANUP_ORPHANS_ENDPOINT
_TICKET_LABEL_RE = re.compile(r"^([A-Z][A-Z0-9]+-\d+)(?:-QA)?$", re.IGNORECASE)


def _utc_iso(now_ts: float | None = None) -> str:
    return datetime.fromtimestamp(time.time() if now_ts is None else now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class RuntimeGuardDeps:
    """Opcjonalne zależności wstrzykiwane w testach (DIP); `None` ⇒ adaptery produkcyjne."""

    cgroup_reader: CgroupReader | None = None
    proc_table: ProcessTable | None = None
    disk_reader: DiskUsageReader | None = None
    retention_cleaner: RetentionCleaner | None = None
    snapshot_provider: Callable[[], dict[str, Any] | None] | None = None
    cleanup_runner: Callable[[Iterable[Path | str], Iterable[str]], list[dict[str, Any]]] | None = None
    question_purger: Callable[[int, float | None], int] | None = None
    config_provider: Callable[[], Mapping[str, Any]] | None = None
    daemon_control_provider: Callable[[], Mapping[str, Any]] | None = None
    products_provider: Callable[[], Sequence[Any]] | None = None
    repos_provider: Callable[[], Sequence[Path]] | None = None
    closed_tickets_provider: Callable[[], set[str]] | None = None
    busy_provider: Callable[[], list[dict[str, str]]] | None = None
    reload_pending_provider: Callable[[], bool] | None = None
    tmp_dir: Path | None = None
    apcfg_dir: Path | None = None
    server_pid: int | None = None
    clock: Callable[[], float] | None = None
    now_fn: Callable[[], float] | None = None


@dataclass(frozen=True)
class ProcessAttributionInputs:
    """Wejścia klasyfikacji procesów złożone z jednej migawki `/proc` i Herdr (AGP-132)."""

    procs: list[ProcessRecord]
    ctx: CleanupContext
    closed_tickets: frozenset[str]
    live_worker_panes: dict[str, str]
    worker_tabs: int
    pane_labels: dict[str, str]
    repos: tuple[Path, ...] = ()


def _pane_ticket(pane: Mapping[str, Any], label: str) -> str | None:
    for key in ("foreground_cwd", "cwd"):
        wt = worktree_of(str(pane.get(key) or ""))
        if wt is not None:
            return wt[1]
    match = _TICKET_LABEL_RE.match(label.strip())
    return match.group(1).upper() if match else None


def _index_panes(raw_panes: Any) -> tuple[frozenset[str], dict[str, list[dict[str, Any]]]]:
    by_tab: dict[str, list[dict[str, Any]]] = {}
    live_ids: set[str] = set()
    for p in raw_panes if isinstance(raw_panes, list) else ():
        if isinstance(p, Mapping):
            if pid := str(p.get("pane_id") or "").strip():
                live_ids.add(pid)
            by_tab.setdefault(str(p.get("tab_id") or ""), []).append(dict(p))
    return frozenset(live_ids), by_tab


def _collect_tab_tickets(t_panes: list[dict[str, Any]], label: str, out: dict[str, str]) -> None:
    for pane in t_panes:
        if (pid := str(pane.get("pane_id") or "").strip()) and (ticket := _pane_ticket(pane, label)):
            out[pid] = ticket


def _extract_herdr_panes(snap: Mapping[str, Any] | None) -> tuple[frozenset[str], dict[str, str], int]:
    if not isinstance(snap, Mapping):
        return frozenset(), {}, 0
    live_ids, by_tab = _index_panes(snap.get("panes"))
    worker_tickets, worker_tabs = {}, 0
    for tab in snap.get("tabs") if isinstance(snap.get("tabs"), list) else ():
        if not isinstance(tab, Mapping):
            continue
        tab_id, label = str(tab.get("tab_id") or ""), str(tab.get("label") or "").strip()
        if tab_id and herdr_layout.is_worker_tab(label, t_panes := by_tab.get(tab_id, [])):
            worker_tabs += 1
            _collect_tab_tickets(t_panes, label, worker_tickets)
    return live_ids, worker_tickets, worker_tabs


def _index_tab_labels(raw_tabs: Any) -> dict[str, str]:
    tab_labels: dict[str, str] = {}
    if not isinstance(raw_tabs, list):
        return tab_labels
    for tab in raw_tabs:
        if isinstance(tab, Mapping):
            tab_id, label = str(tab.get("tab_id") or "").strip(), str(tab.get("label") or "").strip()
            if tab_id and label:
                tab_labels[tab_id] = label
    return tab_labels


def _extract_pane_labels(snap: Mapping[str, Any] | None) -> dict[str, str]:
    """Mapuje `pane_id` → niepusta etykieta karty (`tabs[].label`) z tej samej migawki Herdr (AGP-132)."""
    if not isinstance(snap, Mapping) or not isinstance(snap.get("panes"), list):
        return {}
    tab_labels = _index_tab_labels(snap.get("tabs"))
    labels: dict[str, str] = {}
    for pane in snap["panes"]:
        if isinstance(pane, Mapping):
            pane_id, tab_id = str(pane.get("pane_id") or "").strip(), str(pane.get("tab_id") or "").strip()
            if pane_id and tab_id in tab_labels:
                labels[pane_id] = tab_labels[tab_id]
    return labels


def _read_db_column(db_path: Path, query: str) -> list[Any]:
    if not db_path.is_file():
        return []
    conn = None
    try:
        conn = open_db(db_path)
        return [row[0] for row in conn.execute(query).fetchall()]
    except (OSError, sqlite3.Error):
        return []
    finally:
        if conn is not None:
            conn.close()


def _resolve_adapters(deps: RuntimeGuardDeps) -> tuple[CgroupReader, ProcessTable, DiskUsageReader, RetentionCleaner]:
    return (deps.cgroup_reader or SysCgroupReader(), deps.proc_table or ProcTable(), deps.disk_reader or FilesystemDiskUsageReader(), deps.retention_cleaner or FilesystemRetentionCleaner())


class RuntimeGuardService:
    """Wątkowa usługa strażnika długiej pracy z osobnymi rytmami pomiaru i retencji."""

    def __init__(self, server: Any = None, repo_root: Path | None = None, db_path: str | Path | None = None, config_path: Path | None = None, deps: RuntimeGuardDeps | None = None) -> None:
        self._server, self._deps = server, deps or RuntimeGuardDeps()
        self._ws = Path(repo_root or Path.cwd()).resolve()
        self._config_path = Path(config_path) if config_path else resolve_apcfg_path(repo_root, "agentpulse.json")
        self._control_path = resolve_apcfg_path(repo_root, "daemon_control.json")
        self._db_path = Path(db_path) if db_path else resolve_apcfg_path(repo_root, "agentpulse.db")
        self._tmp_dir = Path(self._deps.tmp_dir) if self._deps.tmp_dir else default_tmp_dir()
        self._apcfg_dir = Path(self._deps.apcfg_dir or (self._ws / ".apcfg"))
        self._cgroup, self._procs, self._disk, self._cleaner = _resolve_adapters(self._deps)
        self._clock, self._now = self._deps.clock or time.monotonic, self._deps.now_fn or time.time
        self._lock, self._stop_event = threading.Lock(), threading.Event()
        self._thread: threading.Thread | None = None
        self._snapshot: dict[str, Any] | None = None
        self._apcfg_state: tuple[int | None, ApcfgBreakdown | None, str | None] = (None, None, None)
        self._tmp_state: tuple[int | None, str | None] = (None, None)
        self._last_retention: RetentionReport | None = None
        self._last_active_workers = 0

    def _load_config(self) -> RuntimeGuardConfig:
        raw = self._deps.config_provider() if self._deps.config_provider else atomic_read_json(self._config_path, default={})
        return normalize_guard_config(raw if isinstance(raw, Mapping) else {})

    def _load_daemon_control(self) -> dict[str, Any]:
        raw = self._deps.daemon_control_provider() if self._deps.daemon_control_provider else atomic_read_json(self._control_path, default={})
        data = dict(raw) if isinstance(raw, Mapping) else {}
        if isinstance(data.get("repositories"), list):
            data["repositories"] = {r["name"]: r for r in data["repositories"] if isinstance(r, dict) and "name" in r}
        return data

    def _load_repos(self) -> list[Path]:
        if self._deps.repos_provider is not None:
            return [Path(p) for p in self._deps.repos_provider()]
        daemon = getattr(self._server, "daemon", None)
        if callable(provider := getattr(daemon, "repos_provider", None)):
            return [Path(p) for p in provider()]
        if daemon is not None and getattr(daemon, "target_repos", None):
            return [Path(p) for p in daemon.target_repos]
        return [Path(p) for p in _read_db_column(self._db_path, "SELECT path FROM repositories") if p]

    def _load_closed_tickets(self) -> set[str]:
        src = self._deps.closed_tickets_provider() if self._deps.closed_tickets_provider else _read_db_column(self._db_path, "SELECT DISTINCT ticket FROM tasks WHERE status = 'CLOSED'")
        return {str(t).upper() for t in src if t}

    def _load_products(self) -> Sequence[Any]:
        try:
            return self._deps.products_provider() if self._deps.products_provider is not None else load_all_products(workspace=self._ws)
        except Exception:
            return ()

    def _busy_and_reload(self) -> tuple[list[dict[str, str]], bool]:
        busy = self._deps.busy_provider() if self._deps.busy_provider else (collect_busy_items(self._server) if self._server is not None else [])
        pending = self._deps.reload_pending_provider() if self._deps.reload_pending_provider else bool(getattr(self._server, "reload_pending", False))
        return busy, pending

    def _herdr_snapshot(self) -> dict[str, Any] | None:
        try:
            return (self._deps.snapshot_provider or process_cleanup._live_herdr_snapshot)()
        except Exception:
            return None

    @property
    def proc_table(self) -> ProcessTable:
        """Publiczny akcesor tabeli procesów usługi — jedyne źródło dla `ProcessSignaller` (AGP-132)."""
        return self._procs

    def attribution_inputs(self) -> ProcessAttributionInputs:
        """Składa wejścia klasyfikacji procesów z jednej migawki `/proc` i Herdr (AGP-132)."""
        repos, procs = self._load_repos(), self._procs.list_processes()
        snap = self._herdr_snapshot()
        live_panes, live_worker_panes, worker_tabs = _extract_herdr_panes(snap)
        pane_labels = _extract_pane_labels(snap)
        wt_roots = tuple(sorted({str(r.parent / ".worktrees") for r in repos}))
        ctx = CleanupContext(
            wt_roots, live_panes, {**process_cleanup.get_known_worker_panes(), **live_worker_panes},
            process_cleanup._existing_worktrees(procs), self._deps.server_pid if self._deps.server_pid is not None else os.getpid(),
        )
        missing = process_cleanup._missing_worktree_tickets(procs, wt_roots)
        return ProcessAttributionInputs(
            procs=procs, ctx=ctx, closed_tickets=frozenset(self._load_closed_tickets() | missing),
            live_worker_panes=live_worker_panes, worker_tabs=worker_tabs, pane_labels=pane_labels, repos=tuple(repos),
        )

    def refresh_fast(self) -> dict[str, Any]:
        """Wykonuje szybki pomiar: cgroup, `/proc`, DB i szacunek współbieżności (bez przejścia `/tmp`)."""
        cfg, cg = self._load_config(), self._cgroup.read()
        db_bytes = self._disk.read_db(self._db_path)
        inputs = self.attribution_inputs()
        proc_groups = group_processes(inputs.procs, inputs.ctx, inputs.closed_tickets, inputs.live_worker_panes)
        active_workers = max(inputs.worker_tabs, len(proc_groups["groups"]["tasks"]["tickets"]))
        concurrency = estimate_concurrency_usage(self._load_daemon_control(), self._load_products(), [r.name for r in inputs.repos], cg, cfg)
        busy, pending = self._busy_and_reload()
        with self._lock:
            disk, retention = DiskSnapshot(self._tmp_state[0], db_bytes, *self._apcfg_state, self._tmp_state[1]), self._last_retention
        health = evaluate_runtime_health(RuntimeHealthInput(_utc_iso(self._now()), cg, disk, proc_groups, concurrency, cfg, busy, pending, active_workers, retention))
        with self._lock:
            self._snapshot, self._last_active_workers = health, active_workers
        return health

    def refresh_apcfg_disk(self) -> None:
        """Wykonuje wolny skan `/tmp` i `.apcfg` w tle i aktualizuje ostatnią migawkę."""
        tmp_bytes = self._disk.read_tmp(self._tmp_dir)
        total, breakdown = self._disk.read_apcfg(self._apcfg_dir)
        measured_at = _utc_iso(self._now())
        with self._lock:
            self._tmp_state = (tmp_bytes, measured_at)
            self._apcfg_state = (total, breakdown, measured_at)
        self.refresh_fast()

    def run_retention(self) -> RetentionReport | None:
        """Wykonuje bezpieczną retencję `/tmp`, logów narzędzi i pytań; loguje `INFO` przy >= 1 usunięciu."""
        cfg = self._load_config()
        if not cfg.logs_auto_cleanup:
            return None
        now_ts = self._now()
        with self._lock:
            active_workers = self._last_active_workers
        tmp_rem, tmp_freed, skipped = self._cleaner.cleanup_tmp(self._tmp_dir, cfg.tmp_cleanup_days, active_workers, now=now_ts)
        agy_rem, agy_freed, snap_rem, snap_freed = self._cleaner.cleanup_tool_logs(self._apcfg_dir, cfg.tool_logs_retention_days, cfg.herdr_snapshots_max_keep, now=now_ts)
        q_purged = self._purge_questions(cfg.questions_retention_days, now_ts)
        report = RetentionReport(_utc_iso(now_ts), tmp_rem, tmp_freed, agy_rem, agy_freed, snap_rem, snap_freed, q_purged, skipped)
        with self._lock:
            self._last_retention = report
        if report.total_removed >= 1:
            logger.info("Retencja strażnika: tmp=%d (%d B), agy=%d (%d B), snapshots=%d (%d B), pytania=%d.", tmp_rem, tmp_freed, agy_rem, agy_freed, snap_rem, snap_freed, q_purged)
        self.refresh_fast()
        return report

    def _purge_questions(self, retention_days: int, now_ts: float) -> int:
        if self._deps.question_purger is not None:
            return self._deps.question_purger(retention_days, now_ts)
        if not self._db_path.is_file():
            return 0
        try:
            return QuestionStore(self._db_path).purge_resolved_questions(retention_days=retention_days, now=now_ts)
        except Exception as exc:
            logger.warning("Błąd retencji tabeli questions: %s", exc)
            return 0

    def snapshot(self) -> dict[str, Any]:
        """Zwraca kopię ostatniej migawki w O(1) z odświeżoną na żywo dostępnością `reload_server`."""
        with self._lock:
            current = self._snapshot
        if current is None:
            current = self.refresh_fast()
        return refresh_reload_recommendation(current, *self._busy_and_reload())

    def cleanup_orphans(self) -> list[dict[str, Any]]:
        """Kończy porzucone procesy zadań zamkniętych lub bez drzewa i odświeża szybki pomiar."""
        terminated = list((self._deps.cleanup_runner or process_cleanup.sweep_task_processes)(self._load_repos(), self._load_closed_tickets()))
        tickets = sorted({str(t.get("ticket", "")) for t in terminated if t.get("ticket")})
        security_logger.info("POST %s: zakończono %d porzuconych procesów (tickety=%s).", GUARD_CLEANUP_ORPHANS_PATH, len(terminated), tickets)
        self.refresh_fast()
        return terminated

    def start(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run_loop, daemon=True, name="RuntimeGuard")
            self._thread.start()

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _run_loop(self) -> None:
        self._safe_call("pomiar początkowy", self.refresh_fast)
        gates = [self._clock(), self._clock(), self._clock()]
        for idx, (label, fn) in enumerate((("skan /tmp i .apcfg", self.refresh_apcfg_disk), ("retencja początkowa", self.run_retention)), start=1):
            if not self._stop_event.is_set():
                self._safe_call(label, fn)
                gates[idx] = self._clock()
        while not self._stop_event.is_set():
            cfg, now_m = self._load_config(), self._clock()
            intervals = (cfg.guard_interval_sec, cfg.guard_disk_interval_sec, GUARD_RETENTION_INTERVAL_SEC)
            wait_s = min(*(iv - (now_m - last) for iv, last in zip(intervals, gates)), 30.0)
            if self._stop_event.wait(timeout=max(0.1, wait_s)):
                break
            self._tick_gates(gates)

    def _tick_gates(self, gates: list[float]) -> None:
        cfg, now_m = self._load_config(), self._clock()
        for idx, iv, label, fn in ((0, cfg.guard_interval_sec, "szybki pomiar", self.refresh_fast), (1, cfg.guard_disk_interval_sec, "skan /tmp i .apcfg", self.refresh_apcfg_disk), (2, GUARD_RETENTION_INTERVAL_SEC, "okresowa retencja", self.run_retention)):
            if not self._stop_event.is_set() and now_m - gates[idx] >= iv:
                self._safe_call(label, fn)
                gates[idx] = self._clock()

    def _safe_call(self, label: str, fn: Callable[[], Any]) -> None:
        try:
            fn()
        except Exception as exc:
            logger.warning("Strażnik długiej pracy (%s): %s", label, exc)


def handle_cleanup_orphans(handler: JsonResponder, server: Any) -> None:
    """Obsługuje `POST /api/guard/cleanup-orphans` (wołane po D-19 i `reject_if_reload_pending`)."""
    guard = getattr(server, "runtime_guard", None)
    terminated = guard.cleanup_orphans() if guard is not None else []
    health = guard.snapshot() if guard is not None else None
    handler._send_json(200, {"status": "ok", "terminated": terminated, "terminated_count": len(terminated), "runtime_health": health})
