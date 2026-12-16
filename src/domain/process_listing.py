"""Czysta logika domenowa listy procesów w grupach i wyboru celów zakończenia (AGP-132).

Warstwa `domain`: zero I/O, importy wyłącznie z `src.domain`, `src.ports` i biblioteki standardowej.
Klasyfikacja grup (`tasks`, `orphaned`, `unassigned`, `system`) współdzieli logikę z `runtime_guard`
i `process_attribution`, a reguła D2 (w tym linia nadzorująca serwer) wyznacza flagę `terminable`.
"""
from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import AbstractSet, Any

from src.domain.process_attribution import MAX_ANCESTOR_STEPS, CleanupContext, attribute, select_for_termination
from src.domain.runtime_guard import classify_proc, live_pane_of
from src.ports.processes import ProcessRecord

GROUP_ORDER: tuple[str, ...] = ("tasks", "orphaned", "unassigned", "system")
_GROUP_RANK: dict[str, int] = {name: idx for idx, name in enumerate(GROUP_ORDER)}
_TICKET_GROUPS: frozenset[str] = frozenset({"tasks", "orphaned"})
_TICKET_TOKEN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

REASON_INVALID_REQUEST = "invalid_request"
REASON_NOT_FOUND = "not_found"
REASON_PROTECTED_TARGET = "protected_target"
REASON_NO_TARGETS = "no_targets"
TERMINATE_ERROR_REASONS: frozenset[str] = frozenset(
    {REASON_INVALID_REQUEST, REASON_NOT_FOUND, REASON_PROTECTED_TARGET, REASON_NO_TARGETS}
)


@dataclass(frozen=True)
class _RowContext:
    by_pid: Mapping[int, ProcessRecord]
    ctx: CleanupContext
    orphans: Mapping[int, Any]
    live_worker_panes: Mapping[str, str]
    pane_labels: Mapping[str, str]
    supervisors: frozenset[int]
    age_fn: Callable[[int], float | None]


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_pid_pair(pid: Any, start_time: Any) -> bool:
    return _is_strict_int(pid) and _is_strict_int(start_time) and pid >= 1 and start_time >= 0


def _server_ancestors(by_pid: Mapping[int, ProcessRecord], server_pid: int) -> frozenset[int]:
    """Przodkowie procesu serwera aż do PID 1 (bez PID 1 i bez samego serwera), odporne na pętle."""
    cur = by_pid.get(server_pid)
    if cur is None:
        return frozenset()
    ancestors: set[int] = set()
    seen: set[int] = {server_pid}
    for _ in range(MAX_ANCESTOR_STEPS):
        if cur.pid == 1 or cur.ppid <= 1 or cur.ppid in seen:
            break
        parent = by_pid.get(cur.ppid)
        if parent is None:
            break
        seen.add(parent.pid)
        ancestors.add(parent.pid)
        cur = parent
    return frozenset(ancestors)


def _is_supervision_stop(proc: ProcessRecord, server_pid: int) -> bool:
    return proc.comm == "herdr" or proc.herdr_server or proc.pid == server_pid


def _in_server_supervision(
    proc: ProcessRecord,
    by_pid: Mapping[int, ProcessRecord],
    server_pid: int,
    supervisors: AbstractSet[int],
) -> bool:
    """Reguła D2 (iii): przodkowie serwera (bez PID 1) i ich potomkowie spoza poddrzewa serwera, z zatrzymaniem na `herdr`."""
    if not supervisors:
        return False
    seen: set[int] = {proc.pid}
    cur: ProcessRecord | None = proc
    for _ in range(MAX_ANCESTOR_STEPS + 1):
        if cur is None or _is_supervision_stop(cur, server_pid):
            return False
        if cur.pid in supervisors:
            return True
        if cur.pid == 1 or cur.ppid == 0:
            return False
        parent = by_pid.get(cur.ppid)
        if parent is None or parent.pid in seen:
            return False
        seen.add(parent.pid)
        cur = parent
    return False


def _safe_age(age_fn: Callable[[int], float | None], start_time: int) -> float | None:
    raw = age_fn(start_time)
    if raw is None or isinstance(raw, bool) or not isinstance(raw, (int, float)) or not math.isfinite(raw):
        return None
    return max(0.0, float(raw))


def _resolve_via(
    proc: ProcessRecord,
    rc: _RowContext,
    ticket: str | None,
    orphan_via: str | None,
    live_pane: str | None,
) -> str | None:
    if orphan_via is not None:
        return orphan_via
    if ticket is None:
        return None
    attr = attribute(proc, rc.by_pid, rc.ctx)
    if attr.via is not None:
        return attr.via
    if live_pane is not None:
        return "pane" if proc.herdr_pane_id == live_pane else "parent"
    return None


def _build_row(proc: ProcessRecord, rc: _RowContext) -> dict[str, Any]:
    orphan = rc.orphans.get(proc.pid)
    if orphan is not None:
        group, ticket, orphan_via = "orphaned", orphan.ticket, orphan.via
    else:
        group, ticket = classify_proc(proc, rc.by_pid, rc.ctx, rc.live_worker_panes)
        orphan_via = None
    live_pane = live_pane_of(proc, rc.by_pid, rc.ctx.live_pane_ids)
    in_live_card = live_pane is not None
    in_supervision = _in_server_supervision(proc, rc.by_pid, rc.ctx.server_pid, rc.supervisors)
    return {
        "pid": proc.pid,
        "ppid": proc.ppid,
        "start_time": proc.start_time,
        "program": proc.program,
        "state": proc.state,
        "rss_bytes": proc.rss_bytes,
        "age_s": _safe_age(rc.age_fn, proc.start_time),
        "group": group,
        "ticket": ticket,
        "via": _resolve_via(proc, rc, ticket, orphan_via, live_pane),
        "tab_label": rc.pane_labels.get(live_pane) if live_pane is not None else None,
        "in_live_card": in_live_card,
        "terminable": group != "system" and not in_live_card and not in_supervision,
    }


def list_process_rows(
    procs: Sequence[ProcessRecord],
    ctx: CleanupContext,
    closed_tickets: AbstractSet[str],
    live_worker_pane_tickets: Mapping[str, str],
    pane_labels: Mapping[str, str],
    age_fn: Callable[[int], float | None],
) -> list[dict[str, Any]]:
    """Buduje posortowaną listę wierszy procesów w grupach (`tasks`, `orphaned`, `unassigned`, `system`)."""
    by_pid = {p.pid: p for p in procs}
    rc = _RowContext(
        by_pid=by_pid,
        ctx=ctx,
        orphans={sel.proc.pid: sel for sel in select_for_termination(procs, ctx, closed_tickets)},
        live_worker_panes=live_worker_pane_tickets,
        pane_labels=pane_labels,
        supervisors=_server_ancestors(by_pid, ctx.server_pid),
        age_fn=age_fn,
    )
    rows = [_build_row(proc, rc) for proc in procs]
    rows.sort(key=lambda r: (_GROUP_RANK.get(r["group"], 99), r["ticket"] is None, r["ticket"] or "", r["pid"]))
    return rows


def _summarize_one_group(group: str, items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    oldest: float | None = None
    rss_total = zombies = terminable_count = 0
    tickets: set[str] = set()
    for row in items:
        rss_total += int(row.get("rss_bytes", 0))
        zombies += int(row.get("state") == "Z")
        terminable_count += int(row.get("terminable") is True)
        age = row.get("age_s")
        if age is not None and (oldest is None or float(age) > oldest):
            oldest = float(age)
        if row.get("ticket"):
            tickets.add(str(row["ticket"]))
    summary: dict[str, Any] = {
        "count": len(items),
        "rss_bytes": rss_total,
        "oldest_age_s": oldest,
        "zombies": zombies,
        "terminable_count": terminable_count,
    }
    if group in _TICKET_GROUPS:
        summary["tickets"] = sorted(tickets)
    return summary


def summarize_groups(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Podsumowuje wiersze procesów wg czterech grup (parzyste `count` i `rss_bytes` z `group_processes`)."""
    grouped: dict[str, list[Mapping[str, Any]]] = {g: [] for g in GROUP_ORDER}
    for row in rows:
        group = str(row.get("group", ""))
        if group in grouped:
            grouped[group].append(row)
    return {group: _summarize_one_group(group, grouped[group]) for group in GROUP_ORDER}


def parse_terminate_target(body: Any) -> dict[str, Any] | None:
    """Waliduje ciało `POST /api/processes/terminate`: `{"ticket": T}` albo `{"pid": P, "start_time": S}`."""
    if not isinstance(body, Mapping):
        return None
    keys = set(body.keys())
    if keys == {"ticket"}:
        raw = body["ticket"]
        return {"ticket": raw.strip()} if isinstance(raw, str) and _TICKET_TOKEN_RE.match(raw.strip()) else None
    if keys == {"pid", "start_time"} and _is_valid_pid_pair(body["pid"], body["start_time"]):
        return {"pid": body["pid"], "start_time": body["start_time"]}
    return None


def _select_by_ticket(rows: Sequence[Mapping[str, Any]], raw_ticket: Any) -> list[int] | str:
    wanted = str(raw_ticket or "").strip().upper()
    if not wanted:
        return REASON_INVALID_REQUEST
    pids = [
        int(row["pid"])
        for row in rows
        if row.get("terminable") is True
        and row.get("group") in _TICKET_GROUPS
        and str(row.get("ticket") or "").upper() == wanted
    ]
    return pids if pids else REASON_NO_TARGETS


def _select_by_pid(rows: Sequence[Mapping[str, Any]], pid: Any, start_time: Any) -> list[int] | str:
    if not _is_valid_pid_pair(pid, start_time):
        return REASON_INVALID_REQUEST
    row = next((r for r in rows if r.get("pid") == pid), None)
    if row is None or row.get("start_time") != start_time:
        return REASON_NOT_FOUND
    if row.get("terminable") is not True or row.get("group") != "unassigned":
        return REASON_PROTECTED_TARGET
    return [int(pid)]


def select_terminate_targets(rows: Sequence[Mapping[str, Any]], target: Mapping[str, Any]) -> list[int] | str:
    """Wybiera PID-y do zakończenia wg reguły D2 albo zwraca kod powodu odmowy."""
    if not isinstance(target, Mapping):
        return REASON_INVALID_REQUEST
    if "ticket" in target and "pid" not in target and "start_time" not in target:
        return _select_by_ticket(rows, target["ticket"])
    if "pid" in target and "start_time" in target and "ticket" not in target:
        return _select_by_pid(rows, target["pid"], target["start_time"])
    return REASON_INVALID_REQUEST
