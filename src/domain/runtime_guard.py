"""Czysta logika domenowa strażnika długiej pracy i kalkulatora współbieżności (AGP-134).

Warstwa `domain`: zero I/O, importy wyłącznie z `src.ports`, `src.domain` i biblioteki standardowej.
Stałe zużycia pamięci i PID-ów skalibrowane pomiarami `DZ-12` i `DZ-40`.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import AbstractSet, Any, Mapping, Sequence

from src.domain.process_attribution import MAX_ANCESTOR_STEPS, CleanupContext, attribute, select_for_termination
from src.domain.server_reload import SERVER_RELOAD_PATH, format_busy_message
from src.ports.processes import ProcessRecord
from src.ports.runtime_metrics import CgroupSnapshot, DiskSnapshot, RetentionReport

MIB, GIB = 1024 * 1024, 1024 * 1024 * 1024
BASELINE_RAM_GIB, BASELINE_PIDS = 0.35, 40
TASK_TYPICAL_RAM_GIB, TASK_PEAK_RAM_GIB, TASK_PEAK_PIDS = 0.70, 1.40, 160
SERVER_RSS_WARN_BYTES = 256 * MIB
CLEANUP_ORPHANS_ENDPOINT = "/api/guard/cleanup-orphans"
RELOAD_SERVER_ENDPOINT = SERVER_RELOAD_PATH
RESTART_CONTAINER_CMD = "docker compose -f docker/docker-compose.yml restart agentpulse"

_LEVEL_RANK = {"ok": 0, "warning": 1, "critical": 2}
_INT_BOUNDS: dict[str, tuple[int, int]] = {
    "guard_warn_pct": (50, 95), "guard_crit_pct": (60, 99),
    "guard_interval_sec": (30, 3600), "guard_disk_interval_sec": (60, 86400),
    "guard_tmp_warn_mb": (1, 1048576), "guard_tmp_crit_mb": (2, 1048576),
    "guard_apcfg_warn_mb": (1, 1048576), "guard_apcfg_crit_mb": (2, 1048576),
    "guard_db_warn_mb": (1, 1048576), "guard_db_crit_mb": (2, 1048576),
    "tmp_cleanup_days": (1, 365), "tool_logs_retention_days": (1, 365),
    "herdr_snapshots_max_keep": (1, 500), "questions_retention_days": (1, 3650),
}
_WARN_CRIT_PAIRS: tuple[tuple[str, str], ...] = (
    ("guard_warn_pct", "guard_crit_pct"), ("guard_tmp_warn_mb", "guard_tmp_crit_mb"),
    ("guard_apcfg_warn_mb", "guard_apcfg_crit_mb"), ("guard_db_warn_mb", "guard_db_crit_mb"),
)


@dataclass(frozen=True)
class RuntimeGuardConfig:
    """Znormalizowana konfiguracja progów, interwałów i retencji strażnika."""

    guard_warn_pct: int = 80
    guard_crit_pct: int = 95
    guard_interval_sec: int = 180
    guard_disk_interval_sec: int = 1800
    guard_tmp_warn_mb: int = 512
    guard_tmp_crit_mb: int = 1536
    guard_apcfg_warn_mb: int = 2048
    guard_apcfg_crit_mb: int = 4096
    guard_db_warn_mb: int = 50
    guard_db_crit_mb: int = 200
    logs_auto_cleanup: bool = True
    tmp_cleanup_days: int = 3
    tool_logs_retention_days: int = 14
    herdr_snapshots_max_keep: int = 20
    questions_retention_days: int = 60


GUARD_CONFIG_DEFAULTS: dict[str, Any] = asdict(RuntimeGuardConfig())
GUARD_CONFIG_KEYS: frozenset[str] = frozenset(GUARD_CONFIG_DEFAULTS)


@dataclass(frozen=True)
class RuntimeHealthInput:
    """Wejście czystej funkcji oceny stanu długiej pracy kontenera."""

    measured_at: str
    cgroup: CgroupSnapshot
    disk: DiskSnapshot
    process_groups: Mapping[str, Any]
    concurrency_estimate: Mapping[str, Any]
    config: RuntimeGuardConfig
    busy_items: Sequence[Mapping[str, str]] = ()
    reload_pending: bool = False
    active_workers_count: int = 0
    last_retention: RetentionReport | None = None


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def normalize_guard_config(raw: Mapping[str, Any] | None) -> RuntimeGuardConfig:
    """Normalizuje surowy słownik konfiguracji do poprawnego `RuntimeGuardConfig`."""
    src = raw if isinstance(raw, Mapping) else {}
    values: dict[str, Any] = {
        k: (v if _is_strict_int(v := src.get(k)) and lo <= v <= hi else GUARD_CONFIG_DEFAULTS[k])
        for k, (lo, hi) in _INT_BOUNDS.items()
    }
    values["logs_auto_cleanup"] = src["logs_auto_cleanup"] if isinstance(src.get("logs_auto_cleanup"), bool) else True
    for warn_k, crit_k in _WARN_CRIT_PAIRS:
        if values[crit_k] <= values[warn_k]:
            values[warn_k], values[crit_k] = GUARD_CONFIG_DEFAULTS[warn_k], GUARD_CONFIG_DEFAULTS[crit_k]
    return RuntimeGuardConfig(**values)


def _validate_guard_types(body: Mapping[str, Any]) -> str | None:
    if "logs_auto_cleanup" in body and not isinstance(body["logs_auto_cleanup"], bool):
        return "Pole 'logs_auto_cleanup' musi mieć wartość logiczną (true/false)."
    for key, (lo, hi) in _INT_BOUNDS.items():
        if key in body and not (_is_strict_int(body[key]) and lo <= body[key] <= hi):
            return f"Pole '{key}' musi być liczbą całkowitą z zakresu {lo}..{hi}."
    return None


def validate_guard_config(body: Mapping[str, Any], base: Mapping[str, Any] | None = None) -> str | None:
    """Waliduje pola strażnika w `POST /api/config`; zwraca komunikat błędu dla HTTP 400 albo `None`."""
    if not isinstance(body, Mapping):
        return None
    err = _validate_guard_types(body)
    if err is not None:
        return err
    merged: dict[str, Any] = {**GUARD_CONFIG_DEFAULTS, **(dict(base) if isinstance(base, Mapping) else {}), **body}
    for warn_k, crit_k in _WARN_CRIT_PAIRS:
        if (warn_k in body or crit_k in body) and merged[crit_k] <= merged[warn_k]:
            return f"Próg krytyczny '{crit_k}' ({merged[crit_k]}) musi być większy niż '{warn_k}' ({merged[warn_k]})."
    return None


def _live_pane_of(proc: ProcessRecord, by_pid: Mapping[int, ProcessRecord], live_panes: AbstractSet[str]) -> str | None:
    seen: set[int] = set()
    cur: ProcessRecord | None = proc
    for _ in range(MAX_ANCESTOR_STEPS + 1):
        if cur is None or cur.pid in seen:
            return None
        seen.add(cur.pid)
        if cur.herdr_pane_id and cur.herdr_pane_id in live_panes:
            return cur.herdr_pane_id
        if cur.pid == 1 or cur.ppid == 0:
            return None
        cur = by_pid.get(cur.ppid)
    return None


def _classify_proc(proc: ProcessRecord, by_pid: Mapping[int, ProcessRecord], ctx: CleanupContext, live_worker_panes: Mapping[str, str]) -> tuple[str, str | None]:
    attr = attribute(proc, by_pid, ctx)
    if attr.reason == "protected":
        return "system", None
    if attr.reason == "live":
        ticket = live_worker_panes.get(_live_pane_of(proc, by_pid, ctx.live_pane_ids) or "")
        return ("tasks", ticket.upper()) if ticket else ("system", None)
    return ("tasks", attr.ticket.upper()) if attr.ticket is not None else ("unassigned", None)


live_pane_of = _live_pane_of
classify_proc = _classify_proc


def group_processes(procs: Sequence[ProcessRecord], ctx: CleanupContext, closed_tickets: AbstractSet[str], live_worker_pane_tickets: Mapping[str, str]) -> dict[str, Any]:
    """Rozbija procesy na grupy (`tasks`, `system`, `orphaned`, `unassigned`) i zlicza zombie."""
    by_pid = {p.pid: p for p in procs}
    orphans = {sel.proc.pid: sel.ticket for sel in select_for_termination(procs, ctx, closed_tickets)}
    counts = {"tasks": 0, "system": 0, "orphaned": 0, "unassigned": 0}
    rss = {"tasks": 0, "system": 0, "orphaned": 0, "unassigned": 0}
    tickets: dict[str, set[str]] = {"tasks": set(), "orphaned": set()}
    for proc in procs:
        group, ticket = ("orphaned", orphans[proc.pid]) if proc.pid in orphans else _classify_proc(proc, by_pid, ctx, live_worker_pane_tickets)
        counts[group] += 1
        rss[group] += proc.rss_bytes
        if ticket and group in tickets:
            tickets[group].add(ticket)
    server_proc = by_pid.get(ctx.server_pid)
    return {
        "groups": {
            "tasks": {"count": counts["tasks"], "rss_bytes": rss["tasks"], "tickets": sorted(tickets["tasks"])},
            "system": {"count": counts["system"], "rss_bytes": rss["system"], "server_rss_bytes": server_proc.rss_bytes if server_proc else 0},
            "orphaned": {"count": counts["orphaned"], "rss_bytes": rss["orphaned"], "tickets": sorted(tickets["orphaned"])},
            "unassigned": {"count": counts["unassigned"], "rss_bytes": rss["unassigned"]},
        },
        "zombies_count": sum(1 for p in procs if p.state == "Z"),
    }


def _safe_pos_int(raw: Any, fallback: int) -> int:
    if isinstance(raw, bool) or raw is None or raw == "":
        return fallback
    try:
        return val if (val := int(raw)) >= 1 else fallback
    except (TypeError, ValueError):
        return fallback


def _repo_contribution(repo_cfg: Mapping[str, Any], default_worktree_limit: int) -> int:
    if repo_cfg.get("enabled", True) is False:
        return 0
    return 1 if str(repo_cfg.get("execution_mode") or "sequential").lower() == "sequential" else _safe_pos_int(repo_cfg.get("max_concurrent_agents"), default_worktree_limit)


def _product_contribution(prod: Any, ctrl_prods: Mapping[str, Any], ctrl_repos: Mapping[str, Any], default_repo: Mapping[str, Any]) -> tuple[set[str], int]:
    prod_id = str(prod.get("id", "") if isinstance(prod, Mapping) else getattr(prod, "id", ""))
    raw = prod.get("repos", []) if isinstance(prod, Mapping) else getattr(prod, "repos", [])
    p_repos = [str(r.get("name", "")) if isinstance(r, Mapping) else str(r) for r in raw if r]
    p_cfg = ctrl_prods.get(prod_id) if isinstance(ctrl_prods.get(prod_id), Mapping) else {}
    if p_cfg.get("enabled", True) is False:
        return set(p_repos), 0
    wip = _safe_pos_int(p_cfg.get("max_concurrent_agents"), 2)
    return set(p_repos), min(wip, sum(_repo_contribution(ctrl_repos.get(name) or default_repo, wip) for name in p_repos))


def _configured_max_tasks(daemon_control: Mapping[str, Any], products: Sequence[Any], repo_names: Sequence[str]) -> int:
    ctrl_prods = daemon_control.get("products") if isinstance(daemon_control.get("products"), Mapping) else {}
    ctrl_repos = daemon_control.get("repositories") if isinstance(daemon_control.get("repositories"), Mapping) else {}
    default_repo = ctrl_repos.get("default") if isinstance(ctrl_repos.get("default"), Mapping) else {}
    assigned, total = set(), 0
    for prod in products:
        p_names, contrib = _product_contribution(prod, ctrl_prods, ctrl_repos, default_repo)
        assigned.update(p_names)
        total += contrib
    return total + sum(_repo_contribution(ctrl_repos.get(n) or default_repo, 1) for n in repo_names if n not in assigned)


def _fmt_pl(val: float) -> str:
    return f"{val:.2f}".replace(".", ",")


def _concurrency_message(est: Mapping[str, Any], cfg: RuntimeGuardConfig) -> str:
    n, peak, typical, limit = est["configured_max_tasks"], _fmt_pl(est["estimated_peak_gib"]), _fmt_pl(est["estimated_typical_gib"]), est["container_limit_gib"]
    if limit is None:
        return f"Przy limicie {n} zadań szczytowe zużycie ok. {peak} GiB (typowo ok. {typical} GiB; brak limitu cgroup)."
    base = f"Przy limicie {n} zadań szczytowe zużycie ok. {peak} GiB z {_fmt_pl(limit)} GiB (typowo ok. {typical} GiB; bezpiecznie do {est['safe_max_tasks']} zadań)."
    if est["status"] == "critical":
        return f"{base} Przekracza próg krytyczny ({cfg.guard_crit_pct} %) limitu kontenera."
    return f"{base} Przekracza próg ostrzeżenia ({cfg.guard_warn_pct} %) limitu kontenera." if est["status"] == "warning" else base


def _safe_task_cap(limit_gib: float | None, pids_lim: int | None, warn_pct: int) -> int | None:
    if limit_gib is None:
        return None
    cap = max(0, math.floor((limit_gib * warn_pct / 100.0 - BASELINE_RAM_GIB - 1e-9) / TASK_PEAK_RAM_GIB))
    return min(cap, max(0, math.floor((pids_lim * warn_pct / 100.0 - BASELINE_PIDS - 1e-9) / TASK_PEAK_PIDS))) if pids_lim else cap


def estimate_concurrency_usage(daemon_control: Mapping[str, Any], products: Sequence[Any], repo_names: Sequence[str], cgroup: CgroupSnapshot, config: RuntimeGuardConfig | None = None) -> dict[str, Any]:
    """Szacuje typowe i szczytowe zużycie RAM/PID dla bieżących limitów Demona (`DZ-12`/`DZ-40`)."""
    cfg = config or RuntimeGuardConfig()
    n = _configured_max_tasks(daemon_control or {}, products or (), repo_names or ())
    peak_gib, peak_pids = round(BASELINE_RAM_GIB + n * TASK_PEAK_RAM_GIB, 2), BASELINE_PIDS + n * TASK_PEAK_PIDS
    limit_gib = round(cgroup.memory_limit_bytes / GIB, 2) if cgroup.memory_limit_bytes else None
    mem_lv = _level_pct((peak_gib / limit_gib * 100.0) if limit_gib else None, cfg.guard_warn_pct, cfg.guard_crit_pct)
    pids_lv = _level_pct((peak_pids / cgroup.pids_limit * 100.0) if cgroup.pids_limit else None, cfg.guard_warn_pct, cfg.guard_crit_pct)
    est: dict[str, Any] = {
        "configured_max_tasks": n, "estimated_typical_gib": round(BASELINE_RAM_GIB + n * TASK_TYPICAL_RAM_GIB, 2),
        "estimated_peak_gib": peak_gib, "estimated_peak_pids": peak_pids, "container_limit_gib": limit_gib,
        "container_pids_limit": cgroup.pids_limit, "safe_max_tasks": _safe_task_cap(limit_gib, cgroup.pids_limit, cfg.guard_warn_pct),
        "status": _max_level(mem_lv, pids_lv),
    }
    est["message"] = _concurrency_message(est, cfg)
    return est


def _max_level(*levels: str) -> str:
    return max(levels, key=lambda lv: _LEVEL_RANK.get(lv, 0))


def _level_pct(pct: float | None, warn_pct: int, crit_pct: int) -> str:
    return "ok" if pct is None else ("critical" if pct >= crit_pct else ("warning" if pct >= warn_pct else "ok"))


def _level_bytes(size_bytes: int | None, warn_mb: int, crit_mb: int) -> str:
    return "ok" if size_bytes is None else _level_pct(size_bytes / MIB, warn_mb, crit_mb)


def _reload_availability(busy_items: Sequence[Mapping[str, str]], reload_pending: bool) -> tuple[bool, str | None]:
    if reload_pending:
        return False, "Trwa przeładowanie serwera"
    if busy_items:
        return False, format_busy_message([dict(item) for item in busy_items])
    return True, None


def _rec_cleanup_orphans(orphans: Mapping[str, Any], reload_pending: bool) -> dict[str, Any] | None:
    if orphans["count"] <= 0:
        return None
    return {
        "id": "cleanup_orphans", "title": "Zakończ porzucone procesy",
        "reason": f"Wykryto {orphans['count']} porzuconych procesów ({orphans['rss_bytes'] / MIB:.1f} MiB) po zakończonych zadaniach.",
        "executable_in_gui": True, "available": not reload_pending,
        "blocked_reason": "Trwa przeładowanie serwera" if reload_pending else None,
        "command": None, "endpoint": CLEANUP_ORPHANS_ENDPOINT,
    }


def _rec_reload_server(data: RuntimeHealthInput, mem_level: str, mem_pct: float | None) -> dict[str, Any] | None:
    server_rss = int(data.process_groups["groups"]["system"]["server_rss_bytes"])
    if server_rss < SERVER_RSS_WARN_BYTES and mem_level not in ("warning", "critical"):
        return None
    avail, blocked = _reload_availability(data.busy_items, data.reload_pending)
    reason = f"Serwer AgentPulse zajmuje {server_rss / MIB:.1f} MiB RSS (próg 256 MiB)." if server_rss >= SERVER_RSS_WARN_BYTES else f"Pamięć robocza kontenera osiągnęła {mem_pct or 0.0:.1f} % limitu."
    return {
        "id": "reload_server", "title": "Przeładuj serwer", "reason": reason,
        "executable_in_gui": True, "available": avail, "blocked_reason": blocked, "command": None, "endpoint": RELOAD_SERVER_ENDPOINT,
    }


def _restart_reason(zombies: int, mem_needs_restart: bool, pids_critical: bool, pids_pct: float | None) -> str:
    if zombies > 0:
        return f"Wykryto {zombies} procesów zombie."
    if pids_critical and not mem_needs_restart:
        pct_txt = f"{pids_pct:.1f} %" if pids_pct is not None else "próg krytyczny"
        return f"Liczba procesów (PID) osiągnęła {pct_txt} limitu kontenera — wymaga restartu na hoście w oknie bez aktywnych zadań."
    return "Stan kontenera wymaga restartu na hoście w oknie bez aktywnych zadań."


def _rec_restart_container(data: RuntimeHealthInput, mem_level: str, pids_level: str, pids_pct: float | None = None) -> dict[str, Any] | None:
    orphans, zombies = data.process_groups["groups"]["orphaned"], int(data.process_groups["zombies_count"])
    warn_bytes = (data.cgroup.memory_limit_bytes * data.config.guard_warn_pct / 100.0) if data.cgroup.memory_limit_bytes else None
    orphans_suffice = warn_bytes is not None and orphans["count"] > 0 and (data.cgroup.memory_working_bytes - orphans["rss_bytes"]) < warn_bytes
    mem_needs_restart = mem_level in ("warning", "critical") and not orphans_suffice
    pids_critical = pids_level == "critical"
    if zombies <= 0 and not mem_needs_restart and not pids_critical:
        return None
    active = data.active_workers_count > 0
    return {
        "id": "restart_container", "title": "Restart kontenera na hoście",
        "reason": _restart_reason(zombies, mem_needs_restart, pids_critical, pids_pct),
        "executable_in_gui": False, "available": not active,
        "blocked_reason": "Pracują aktywni agenci — wykonaj restart po zakończeniu zadań" if active else None,
        "command": RESTART_CONTAINER_CMD, "endpoint": None,
    }


def _rec_adjust_concurrency(est: Mapping[str, Any]) -> dict[str, Any] | None:
    if str(est.get("status", "ok")) not in ("warning", "critical"):
        return None
    n, safe = est.get("configured_max_tasks", 0), est.get("safe_max_tasks")
    cap_txt = f" (bezpiecznie do {safe} zadań)" if safe is not None else ""
    reason = f"Skonfigurowany limit {n} równoległych zadań{cap_txt} przekracza pojemność kontenera — zmniejsz limity w Ustawieniach Demona, sprawdź listę monitorowanych repozytoriów albo zwiększ AGENTPULSE_MEM_LIMIT w docker/.env."
    return {"id": "adjust_concurrency", "title": "Dostosuj limity współbieżności lub pamięć kontenera", "reason": reason, "executable_in_gui": False, "available": True, "blocked_reason": None, "command": None, "endpoint": None}


def _fmt_size_pl(size_bytes: int | None) -> str:
    if size_bytes is None:
        return "—"
    return f"{_fmt_pl(size_bytes / GIB)} GiB" if size_bytes >= GIB else f"{size_bytes / MIB:.1f}".replace(".", ",") + " MiB"


def _rec_cleanup_disk(disk: DiskSnapshot, tmp_lv: str, apcfg_lv: str, db_lv: str) -> dict[str, Any] | None:
    entries = (("/tmp", tmp_lv, disk.tmp_bytes), (".apcfg", apcfg_lv, disk.apcfg_total_bytes), ("DB", db_lv, disk.db_bytes))
    exceeded = [f"{name} ({_fmt_size_pl(size)})" for name, lv, size in entries if lv in ("warning", "critical")]
    if not exceeded:
        return None
    hints: list[str] = []
    if tmp_lv in ("warning", "critical"):
        hints.append("usuń stare pliki w /tmp albo odtwórz kontener z --force-recreate (sam restart nie czyści /tmp)")
    if apcfg_lv in ("warning", "critical") or db_lv in ("warning", "critical"):
        hints.append("sprawdź logi, migawki i ustawienia retencji w .apcfg")
    return {"id": "cleanup_disk", "title": "Zwolnij miejsce na dysku", "reason": f"Przekroczony próg rozmiaru: {', '.join(exceeded)} — {'; '.join(hints)}.", "executable_in_gui": False, "available": True, "blocked_reason": None, "command": None, "endpoint": None}


def evaluate_runtime_health(data: RuntimeHealthInput) -> dict[str, Any]:
    """Wyznacza kompletny obiekt `runtime_health` zgodny ze schematem `pulse-api`."""
    cg, cfg, disk = data.cgroup, data.config, data.disk
    mem_pct = round(cg.memory_working_bytes / cg.memory_limit_bytes * 100.0, 1) if (cg.available and cg.memory_limit_bytes) else None
    pids_pct = round(cg.pids_current / cg.pids_limit * 100.0, 1) if (cg.available and cg.pids_limit) else None
    mem_lv, pids_lv = _level_pct(mem_pct, cfg.guard_warn_pct, cfg.guard_crit_pct), _level_pct(pids_pct, cfg.guard_warn_pct, cfg.guard_crit_pct)
    tmp_lv, apcfg_lv, db_lv = _level_bytes(disk.tmp_bytes, cfg.guard_tmp_warn_mb, cfg.guard_tmp_crit_mb), _level_bytes(disk.apcfg_total_bytes, cfg.guard_apcfg_warn_mb, cfg.guard_apcfg_crit_mb), _level_bytes(disk.db_bytes, cfg.guard_db_warn_mb, cfg.guard_db_crit_mb)
    zombies = int(data.process_groups["zombies_count"])
    overall = _max_level(mem_lv, pids_lv, "warning" if zombies > 0 else "ok", tmp_lv, apcfg_lv, db_lv, str(data.concurrency_estimate["status"]))
    recs = [
        _rec_cleanup_orphans(data.process_groups["groups"]["orphaned"], data.reload_pending), _rec_reload_server(data, mem_lv, mem_pct),
        _rec_restart_container(data, mem_lv, pids_lv, pids_pct), _rec_adjust_concurrency(data.concurrency_estimate), _rec_cleanup_disk(disk, tmp_lv, apcfg_lv, db_lv),
    ]
    return {
        "measured_at": data.measured_at, "level": overall, "zombies_count": zombies,
        "memory": {"available": cg.available, "cgroup_version": cg.version, "working_bytes": cg.memory_working_bytes, "cache_bytes": cg.memory_cache_bytes, "limit_bytes": cg.memory_limit_bytes, "pct": mem_pct, "level": mem_lv},
        "pids": {"available": cg.available, "current": cg.pids_current, "limit": cg.pids_limit, "pct": pids_pct, "level": pids_lv},
        "groups": data.process_groups["groups"],
        "disk": {
            "tmp": {"bytes": disk.tmp_bytes, "measured_at": disk.tmp_measured_at, "warn_mb": cfg.guard_tmp_warn_mb, "crit_mb": cfg.guard_tmp_crit_mb, "level": tmp_lv},
            "db": {"bytes": disk.db_bytes, "warn_mb": cfg.guard_db_warn_mb, "crit_mb": cfg.guard_db_crit_mb, "level": db_lv},
            "apcfg": {"total_bytes": disk.apcfg_total_bytes, "measured_at": disk.apcfg_measured_at, "warn_mb": cfg.guard_apcfg_warn_mb, "crit_mb": cfg.guard_apcfg_crit_mb, "level": apcfg_lv, "breakdown": None if disk.apcfg_breakdown is None else asdict(disk.apcfg_breakdown)},
        },
        "concurrency_estimate": dict(data.concurrency_estimate),
        "recommendations": [r for r in recs if r is not None],
        "last_retention": None if data.last_retention is None else asdict(data.last_retention),
    }


def refresh_reload_recommendation(health: Mapping[str, Any], busy_items: Sequence[Mapping[str, str]], reload_pending: bool) -> dict[str, Any]:
    """Zwraca kopię migawki z odświeżoną na żywo dostępnością `reload_server` i `cleanup_orphans`."""
    avail, blocked = _reload_availability(busy_items, reload_pending)
    recs: list[dict[str, Any]] = []
    for rec in health.get("recommendations", []):
        item = dict(rec)
        if item.get("id") == "reload_server":
            item["available"], item["blocked_reason"] = avail, blocked
        elif item.get("id") == "cleanup_orphans":
            item["available"], item["blocked_reason"] = not reload_pending, ("Trwa przeładowanie serwera" if reload_pending else None)
        recs.append(item)
    return {**health, "recommendations": recs}
