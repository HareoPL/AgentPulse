"""Warstwa API listy procesów kontenera i bezpiecznego kończenia celów (AGP-132).

Warstwa `api`: łączy `domain.process_listing`, `api.runtime_guard`, `ports.processes`
i adaptery `ProcClock` / `ProcessSignals`. Nie importuje `src.server`.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from src.adapters.proc_table import ProcClock
from src.adapters.process_signals import ProcessSignals
from src.api.runtime_guard import RuntimeGuardService
from src.domain.process_listing import (
    REASON_INVALID_REQUEST,
    REASON_NO_TARGETS,
    REASON_NOT_FOUND,
    REASON_PROTECTED_TARGET,
    list_process_rows,
    parse_terminate_target,
    select_terminate_targets,
    summarize_groups,
)
from src.ports.processes import ProcessClock, ProcessSignaller

PROCESSES_PATH = "/api/processes"
PROCESSES_TERMINATE_PATH = "/api/processes/terminate"

security_logger = logging.getLogger("agentpulse.security")


def _utc_iso(now_ts: float) -> str:
    return datetime.fromtimestamp(now_ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class ProcessesDeps:
    """Opcjonalne zależności wstrzykiwane w testach (DIP); `None` ⇒ adaptery produkcyjne."""

    guard: RuntimeGuardService | None = None
    signaller: ProcessSignaller | None = None
    clock: ProcessClock | None = None
    now_fn: Callable[[], float] | None = None


def _format_target(target: Mapping[str, Any]) -> str:
    if "ticket" in target:
        return f"ticket={str(target['ticket']).upper()}"
    return f"pid={target['pid']} start_time={target['start_time']}"


def _error_message(reason: str, target: Mapping[str, Any]) -> str:
    if reason == REASON_NOT_FOUND:
        return f"Nie znaleziono procesu PID {target.get('pid')} o zgodnym start_time."
    if reason == REASON_PROTECTED_TARGET:
        return f"Proces PID {target.get('pid')} jest chroniony albo należy do grupy innej niż unassigned."
    if reason == REASON_NO_TARGETS:
        return f"Zadanie {str(target.get('ticket', '')).upper()} nie ma procesów kwalifikujących się do zakończenia."
    return "Wymagane ciało {\"ticket\": \"<T>\"} albo {\"pid\": <int>, \"start_time\": <int>}."


def _rejected_target_items(rows: list[dict[str, Any]], target: Mapping[str, Any]) -> list[str]:
    if "pid" not in target:
        return []
    row = next((r for r in rows if r.get("pid") == target["pid"]), None)
    return [f"{row['pid']}:{row['program']}"] if row is not None else []


def build_processes_payload(
    guard: RuntimeGuardService,
    clock: ProcessClock,
    now_fn: Callable[[], float] = time.time,
) -> dict[str, Any]:
    """Składa odpowiedź 200 dla `GET /api/processes` z jednego świeżego odczytu `attribution_inputs()`."""
    inputs = guard.attribution_inputs()
    rows = list_process_rows(
        inputs.procs,
        inputs.ctx,
        inputs.closed_tickets,
        inputs.live_worker_panes,
        inputs.pane_labels,
        clock.age_seconds,
    )
    return {
        "status": "ok",
        "measured_at": _utc_iso(now_fn()),
        "processes": rows,
        "groups": summarize_groups(rows),
    }


def _signal_and_refresh(
    selected: list[int],
    inputs: Any,
    rows: list[dict[str, Any]],
    guard: RuntimeGuardService,
    signaller: ProcessSignaller,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    by_pid = {p.pid: p for p in inputs.procs}
    rows_by_pid = {r["pid"]: r for r in rows}
    records = [by_pid[pid] for pid in selected if pid in by_pid]
    signaller.terminate(records)
    signalled = [
        {"pid": rec.pid, "ticket": rows_by_pid[rec.pid]["ticket"], "program": rec.program}
        for rec in records
    ]
    guard.refresh_fast()
    return signalled, guard.snapshot()


def execute_terminate(
    body: Any,
    guard: RuntimeGuardService,
    signaller: ProcessSignaller,
    clock: ProcessClock,
) -> tuple[int, dict[str, Any]]:
    """Wykonuje `POST /api/processes/terminate` na świeżym `attribution_inputs()` i loguje zdarzenie."""
    target = parse_terminate_target(body)
    if target is None:
        security_logger.warning("POST %s: target=invalid result=%s targets=[]", PROCESSES_TERMINATE_PATH, REASON_INVALID_REQUEST)
        return 400, {"status": "error", "reason": REASON_INVALID_REQUEST, "message": _error_message(REASON_INVALID_REQUEST, {})}

    inputs = guard.attribution_inputs()
    rows = list_process_rows(
        inputs.procs, inputs.ctx, inputs.closed_tickets, inputs.live_worker_panes, inputs.pane_labels, clock.age_seconds,
    )
    selected = select_terminate_targets(rows, target)
    if isinstance(selected, str):
        status = 404 if selected == REASON_NOT_FOUND else 409
        security_logger.warning(
            "POST %s: target=%s result=%s targets=%s",
            PROCESSES_TERMINATE_PATH, _format_target(target), selected, _rejected_target_items(rows, target),
        )
        return status, {"status": "error", "reason": selected, "message": _error_message(selected, target)}

    signalled, health = _signal_and_refresh(selected, inputs, rows, guard, signaller)
    security_logger.info(
        "POST %s: target=%s result=ok targets=%s",
        PROCESSES_TERMINATE_PATH, _format_target(target), [f"{i['pid']}:{i['program']}" for i in signalled],
    )
    return 200, {"status": "ok", "signalled": signalled, "signalled_count": len(signalled), "runtime_health": health}


def _resolve_deps(handler: Any) -> tuple[RuntimeGuardService, ProcessSignaller, ProcessClock, Callable[[], float]]:
    server = getattr(handler, "server", None)
    deps: ProcessesDeps = getattr(server, "processes_deps", None) or ProcessesDeps()
    guard = deps.guard if deps.guard is not None else getattr(server, "runtime_guard", None)
    if guard is None:
        guard = RuntimeGuardService(
            server=server,
            repo_root=getattr(handler, "repo_root", None),
            db_path=getattr(handler, "db_path", None),
        )
    clock: ProcessClock = deps.clock if deps.clock is not None else ProcClock()
    signaller: ProcessSignaller = deps.signaller if deps.signaller is not None else ProcessSignals(guard.proc_table)
    now_fn = deps.now_fn if deps.now_fn is not None else time.time
    return guard, signaller, clock, now_fn


def handle_processes(handler: Any, method: str, parsed_path: str) -> bool:
    """Dyspozytor tras `GET /api/processes` i `POST /api/processes/terminate` dla `src/server.py`."""
    norm = parsed_path.rstrip("/")
    if method == "GET" and norm == PROCESSES_PATH:
        guard, _, clock, now_fn = _resolve_deps(handler)
        handler._send_json(200, build_processes_payload(guard, clock, now_fn))
        return True
    if method == "POST" and norm == PROCESSES_TERMINATE_PATH:
        guard, signaller, clock, _ = _resolve_deps(handler)
        code, payload = execute_terminate(handler._read_json_body(), guard, signaller, clock)
        handler._send_json(code, payload)
        return True
    return False
