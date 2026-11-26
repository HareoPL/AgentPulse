"""Testy strażnika długiej pracy: cgroup v1/v2, /proc RSS, domena, retencja, API i D-19 (AGP-134)."""
from __future__ import annotations

import ast
import http.client
import json
import logging
import os
import threading
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.adapters.cgroup_reader import CgroupReader
from src.adapters.proc_table import ProcTable
from src.adapters.runtime_retention import (
    cleanup_tmp_artifacts,
    cleanup_tool_logs,
    read_apcfg_disk,
    read_fast_disk,
    rotate_herdr_server_log,
)
from src.api.runtime_guard import GUARD_CLEANUP_ORPHANS_PATH, RuntimeGuardDeps, RuntimeGuardService
from src.api.session_api import SESSION_COOKIE
from src.db import init_schema, open_db
from src.domain.process_attribution import CleanupContext
from src.domain.runtime_guard import (
    GIB,
    MIB,
    RESTART_CONTAINER_CMD,
    RuntimeGuardConfig,
    RuntimeHealthInput,
    estimate_concurrency_usage,
    evaluate_runtime_health,
    group_processes,
    normalize_guard_config,
    validate_guard_config,
)
from src.ports.processes import ProcessRecord
from src.ports.runtime_metrics import ApcfgBreakdown, CgroupSnapshot, DiskSnapshot
from src.server import create_server

ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
DAY = 86400.0
NOW = 1_800_000_000.0


def _schema_validator(def_name: str | None = None) -> dict[str, Any]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    if def_name is None:
        return schema
    return {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{def_name}"}


def _touch_age(path: Path, age_s: float, size: int = 16) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)
    ts = NOW - age_s
    os.utime(path, (ts, ts))
    return path


def _set_dir_age(directory: Path, age_s: float) -> None:
    ts = NOW - age_s
    for root_dir, dirs, files in os.walk(directory, topdown=False):
        for name in files:
            os.utime(Path(root_dir) / name, (ts, ts), follow_symlinks=False)
        for name in dirs:
            os.utime(Path(root_dir) / name, (ts, ts), follow_symlinks=False)
    os.utime(directory, (ts, ts))


def _proc(pid: int, comm: str = "python3", rss_bytes: int = 10 * MIB, **extra: Any) -> ProcessRecord:
    defaults: dict[str, Any] = {
        "ppid": 1, "start_time": 100 + pid, "state": "S", "program": comm,
        "herdr_server": False, "cwd": "/workspace", "herdr_pane_id": None,
    }
    if "pane_id" in extra:
        extra["herdr_pane_id"] = extra.pop("pane_id")
    defaults.update(extra)
    return ProcessRecord(pid=pid, comm=comm, rss_bytes=rss_bytes, **defaults)


def _cg(working_mb: float, limit_gib: float | None = 12.0, cache_mb: float = 700.0, pids_limit: int | None = 4096) -> CgroupSnapshot:
    return CgroupSnapshot(
        available=True, version=1, memory_working_bytes=int(working_mb * MIB), memory_cache_bytes=int(cache_mb * MIB),
        memory_limit_bytes=int(limit_gib * GIB) if limit_gib is not None else None, pids_current=80, pids_limit=pids_limit,
    )


# --- (b) Cgroup v1/v2 i odczyt RSS z /proc/<pid>/stat ---------------------------------------------------------


def test_b_cgroup_v1_uses_total_rss_excluding_page_cache(tmp_path: Path) -> None:
    """Wyrocznia (b): cgroup v1 liczy pamięć roboczą z `total_rss` (350 MiB), nie z `usage` (1050 MiB z cache)."""
    mem = tmp_path / "memory"
    pids = tmp_path / "pids"
    mem.mkdir()
    pids.mkdir()
    (mem / "memory.usage_in_bytes").write_text(str(1050 * MIB), encoding="utf-8")
    (mem / "memory.limit_in_bytes").write_text(str(12 * GIB), encoding="utf-8")
    (mem / "memory.stat").write_text(f"total_rss {350 * MIB}\ntotal_cache {700 * MIB}\n", encoding="utf-8")
    (pids / "pids.current").write_text("125\n", encoding="utf-8")
    (pids / "pids.max").write_text("4096\n", encoding="utf-8")

    snap = CgroupReader(tmp_path).read()
    assert snap.available is True and snap.version == 1
    assert snap.memory_working_bytes == 350 * MIB
    assert snap.memory_cache_bytes == 700 * MIB
    assert snap.memory_limit_bytes == 12 * GIB
    assert snap.pids_current == 125 and snap.pids_limit == 4096


def test_b_cgroup_v1_fallback_and_unlimited_limit(tmp_path: Path) -> None:
    """Brak `total_rss` ⇒ `usage - total_cache`; limit >= 1 << 60 ⇒ `None`."""
    mem = tmp_path / "memory"
    mem.mkdir()
    (mem / "memory.usage_in_bytes").write_text(str(1050 * MIB), encoding="utf-8")
    (mem / "memory.limit_in_bytes").write_text(str(1 << 62), encoding="utf-8")
    (mem / "memory.stat").write_text(f"total_cache {700 * MIB}\n", encoding="utf-8")

    snap = CgroupReader(tmp_path).read()
    assert snap.available is True and snap.version == 1
    assert snap.memory_working_bytes == 350 * MIB
    assert snap.memory_limit_bytes is None and snap.pids_limit is None


def test_b_cgroup_v2_subtracts_file_cache_and_handles_max(tmp_path: Path) -> None:
    """Wyrocznia (b): cgroup v2 liczy `current - file` (350 MiB), `memory.max` i `pids.max=max` ⇒ `None`."""
    (tmp_path / "memory.current").write_text(str(1050 * MIB), encoding="utf-8")
    (tmp_path / "memory.max").write_text(str(12 * GIB), encoding="utf-8")
    (tmp_path / "memory.stat").write_text(f"anon {340 * MIB}\nfile {700 * MIB}\n", encoding="utf-8")
    (tmp_path / "pids.current").write_text("64\n", encoding="utf-8")
    (tmp_path / "pids.max").write_text("max\n", encoding="utf-8")

    snap = CgroupReader(tmp_path).read()
    assert snap.available is True and snap.version == 2
    assert snap.memory_working_bytes == 350 * MIB
    assert snap.memory_cache_bytes == 700 * MIB
    assert snap.memory_limit_bytes == 12 * GIB
    assert snap.pids_current == 64 and snap.pids_limit is None


def test_b_cgroup_missing_returns_unavailable_without_exception(tmp_path: Path) -> None:
    snap = CgroupReader(tmp_path / "missing").read()
    assert snap.available is False and snap.version is None
    assert snap.memory_working_bytes == 0 and snap.memory_limit_bytes is None


def test_b_proc_table_parses_rss_from_stat_field_24(tmp_path: Path) -> None:
    """Wyrocznia (b): `ProcTable` mnoży `fields[21]` (pole 24 `/proc/<pid>/stat`) przez `SC_PAGE_SIZE`."""
    pdir = tmp_path / "501"
    pdir.mkdir()
    tail = ["S", "1"] + ["0"] * 17 + ["12345", "999999", "2560"]
    (pdir / "stat").write_text(f"501 (my proc) {' '.join(tail)}\n", encoding="utf-8")
    (pdir / "comm").write_text("my proc\n", encoding="utf-8")
    (pdir / "cmdline").write_bytes(b"/usr/bin/python3\x00app.py\x00")

    short_dir = tmp_path / "502"
    short_dir.mkdir()
    short_tail = ["S", "1"] + ["0"] * 17 + ["12345"]
    (short_dir / "stat").write_text(f"502 (short) {' '.join(short_tail)}\n", encoding="utf-8")

    uid = pdir.stat().st_uid
    records = {r.pid: r for r in ProcTable(root=tmp_path, uid=uid).list_processes()}
    page_size = os.sysconf("SC_PAGE_SIZE")
    assert records[501].rss_bytes == 2560 * page_size > 0
    assert records[502].rss_bytes == 0


# --- (c) Domena: konfiguracja, grupy procesów, zalecenia i kalkulator współbieżności -------------------------


def test_c_config_validation_and_normalization() -> None:
    assert validate_guard_config({"guard_warn_pct": 75, "guard_crit_pct": 90, "logs_auto_cleanup": False}) is None
    assert validate_guard_config({"guard_warn_pct": 99, "guard_crit_pct": 80}) is not None
    assert validate_guard_config({"guard_warn_pct": 95}) is not None  # >= domyślnego crit=95
    assert validate_guard_config({"guard_tmp_warn_mb": 200, "guard_tmp_crit_mb": 200}) is not None
    assert validate_guard_config({"guard_warn_pct": True}) is not None
    assert validate_guard_config({"logs_auto_cleanup": "yes"}) is not None

    cfg = normalize_guard_config({"guard_warn_pct": 90, "guard_crit_pct": 80, "tmp_cleanup_days": -5, "logs_auto_cleanup": False})
    assert cfg.guard_warn_pct == 80 and cfg.guard_crit_pct == 95
    assert cfg.tmp_cleanup_days == 3 and cfg.logs_auto_cleanup is False


def test_c_group_processes_partitions_and_counts_zombies() -> None:
    procs = [
        _proc(1, ppid=0, comm="docker-init", rss_bytes=1 * MIB),
        _proc(10, ppid=1, comm="python3", rss_bytes=60 * MIB),  # serwer
        _proc(20, ppid=1, comm="herdr", herdr_server=True, rss_bytes=15 * MIB),
        _proc(30, ppid=20, comm="claude", pane_id="p-sup", rss_bytes=120 * MIB),  # nie-worker (supervisor)
        _proc(40, ppid=20, comm="claude", pane_id="p-work", cwd="/ws/.worktrees/AgentPulse-AGP-134", rss_bytes=200 * MIB),
        _proc(41, ppid=40, comm="pytest", cwd="/ws/.worktrees/AgentPulse-AGP-134", rss_bytes=50 * MIB),
        _proc(50, ppid=1, comm="node", pane_id="p-old", cwd="/ws/.worktrees/AgentPulse-AGP-131", rss_bytes=80 * MIB),
        _proc(60, ppid=1, comm="stray", cwd="/tmp", rss_bytes=5 * MIB),
        _proc(70, ppid=1, comm="defunct", state="Z", cwd="/tmp", rss_bytes=0),
    ]
    ctx = CleanupContext(
        worktree_roots=("/ws/.worktrees",),
        live_pane_ids=frozenset({"p-sup", "p-work"}),
        known_worker_panes={"p-work": "AGP-134", "p-old": "AGP-131"},
        existing_worktrees=frozenset({"/ws/.worktrees/AgentPulse-AGP-134"}),
        server_pid=10,
    )
    res = group_processes(procs, ctx, closed_tickets={"AGP-131"}, live_worker_pane_tickets={"p-work": "AGP-134"})
    groups = res["groups"]
    assert groups["tasks"] == {"count": 2, "rss_bytes": 250 * MIB, "tickets": ["AGP-134"]}
    assert groups["system"] == {"count": 4, "rss_bytes": 196 * MIB, "server_rss_bytes": 60 * MIB}
    assert groups["orphaned"] == {"count": 1, "rss_bytes": 80 * MIB, "tickets": ["AGP-131"]}
    assert groups["unassigned"] == {"count": 2, "rss_bytes": 5 * MIB}
    assert res["zombies_count"] == 1


@pytest.mark.parametrize(
    ("n_tasks", "expected_peak", "expected_status"),
    [(2, 3.15, "ok"), (6, 8.75, "ok"), (7, 10.15, "warning"), (8, 11.55, "critical")],
)
def test_c_concurrency_estimate_thresholds_12gib(n_tasks: int, expected_peak: float, expected_status: str) -> None:
    """Wyrocznia (c): dla 12 GiB (80 % / 95 %) N=2→3,15 ok, N=6→8,75 ok (safe=6), N=7→10,15 warn, N=8→11,55 crit."""
    control = {
        "products": {"ekosystem": {"enabled": True, "max_concurrent_agents": n_tasks}},
        "repositories": {"AgentPulse": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": None}},
    }
    products = [{"id": "ekosystem", "repos": [{"name": "AgentPulse"}]}]
    est = estimate_concurrency_usage(control, products, ["AgentPulse"], _cg(350.0, 12.0), RuntimeGuardConfig())
    assert est["configured_max_tasks"] == n_tasks
    assert est["estimated_peak_gib"] == expected_peak
    assert est["status"] == expected_status
    assert est["safe_max_tasks"] == 6


def test_c_concurrency_estimate_product_sequential_and_standalone_rules() -> None:
    """Produkt `sequential` wnosi 1 (nie `product_wip`), wyłączony produkt 0, samodzielne repo `worktree` swój limit."""
    control = {
        "products": {
            "p1": {"enabled": True, "max_concurrent_agents": 5},
            "p2": {"enabled": False, "max_concurrent_agents": 4},
        },
        "repositories": {
            "r-seq": {"enabled": True, "execution_mode": "sequential", "max_concurrent_agents": None},
            "r-wt-own": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 2},
            "r-p2": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 4},
            "r-solo": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 3},
        },
    }
    products = [
        {"id": "p1", "repos": [{"name": "r-seq"}, {"name": "r-wt-own"}]},
        {"id": "p2", "repos": [{"name": "r-p2"}]},
    ]
    est = estimate_concurrency_usage(control, products, ["r-seq", "r-wt-own", "r-p2", "r-solo"], _cg(350.0, 12.0))
    # p1: min(5, 1 + 2) = 3; p2 wyłączony = 0 (r-p2 nie przechodzi do samodzielnych); r-solo = 3 ⇒ 6
    assert est["configured_max_tasks"] == 6


def _sample_health(mem_pct_of_12g: float = 70.0, **opts: Any) -> dict[str, Any]:
    server_rss_mib = int(opts.get("server_rss_mib", 60))
    orphan_count = int(opts.get("orphan_count", 0))
    zombies = int(opts.get("zombies", 0))
    active_workers = int(opts.get("active_workers", 0))
    cg = _cg(12 * 1024 * mem_pct_of_12g / 100.0, 12.0)
    groups = {
        "groups": {
            "tasks": {"count": active_workers, "rss_bytes": active_workers * 100 * MIB, "tickets": ["AGP-1"] if active_workers else []},
            "system": {"count": 10, "rss_bytes": server_rss_mib * MIB, "server_rss_bytes": server_rss_mib * MIB},
            "orphaned": {"count": orphan_count, "rss_bytes": orphan_count * 50 * MIB, "tickets": ["AGP-9"] if orphan_count else []},
            "unassigned": {"count": 0, "rss_bytes": 0},
        },
        "zombies_count": zombies,
    }
    est = estimate_concurrency_usage({}, [], [], cg, RuntimeGuardConfig())
    return evaluate_runtime_health(RuntimeHealthInput(
        measured_at="2026-11-26T08:00:00Z", cgroup=cg, disk=DiskSnapshot(tmp_bytes=10 * MIB, db_bytes=1 * MIB),
        process_groups=groups, concurrency_estimate=est, config=RuntimeGuardConfig(),
        busy_items=opts.get("busy_items") or (), reload_pending=bool(opts.get("reload_pending", False)),
        active_workers_count=active_workers,
    ))


def test_c_evaluate_memory_levels_and_restart_worker_blocking() -> None:
    """Wyrocznia (c): progi 70 %/82 %/96 %, zombie, porzucone i blokada restartu przy pracujących workerach."""
    ok_h = _sample_health(70.0)
    assert ok_h["level"] == "ok" and ok_h["recommendations"] == []
    jsonschema.validate(instance=ok_h, schema=_schema_validator("runtime_health"))

    warn_h = _sample_health(82.0, orphan_count=2, active_workers=1)
    assert warn_h["level"] == "warning"
    by_id = {r["id"]: r for r in warn_h["recommendations"]}
    assert by_id["cleanup_orphans"]["executable_in_gui"] is True
    assert by_id["cleanup_orphans"]["available"] is True
    assert by_id["restart_container"]["executable_in_gui"] is False
    assert by_id["restart_container"]["available"] is False
    assert by_id["restart_container"]["command"] == RESTART_CONTAINER_CMD
    assert "Pracują aktywni agenci" in (by_id["restart_container"]["blocked_reason"] or "")

    crit_h = _sample_health(96.0, active_workers=0)
    assert crit_h["level"] == "critical"
    crit_restart = next(r for r in crit_h["recommendations"] if r["id"] == "restart_container")
    assert crit_restart["available"] is True and crit_restart["blocked_reason"] is None


def _rec_by_id(health: dict[str, Any], rec_id: str) -> dict[str, Any]:
    return next(r for r in health["recommendations"] if r["id"] == rec_id)


def test_c_evaluate_zombies_and_server_reload_busy_vs_free() -> None:
    """Wyrocznia (c): zombie daje `warning`; serwer >= 256 MiB z zajętym signoff blokuje `reload_server`, wolny dopuszcza."""
    zombie_h = _sample_health(20.0, zombies=2)
    assert zombie_h["level"] == "warning"
    assert _rec_by_id(zombie_h, "restart_container")["id"] == "restart_container"

    busy_srv = _sample_health(20.0, server_rss_mib=300, busy_items=[{"kind": "signoff", "repo": "AgentPulse", "ticket": "AGP-134"}])
    srv_rec = _rec_by_id(busy_srv, "reload_server")
    assert srv_rec["available"] is False
    assert "odbiór AgentPulse/AGP-134" in (srv_rec["blocked_reason"] or "")

    free_rec = _rec_by_id(_sample_health(20.0, server_rss_mib=300), "reload_server")
    assert free_rec["available"] is True and free_rec["blocked_reason"] is None

    rel_rec = _rec_by_id(_sample_health(20.0, server_rss_mib=300, reload_pending=True), "reload_server")
    assert rel_rec["available"] is False and "przeładowanie" in (rel_rec["blocked_reason"] or "").lower()


# --- (d) Bezpieczna retencja `/tmp`, `.apcfg` i rotacja `herdr-server.log` -----------------------------------


def test_d_cleanup_tmp_whitelist_24h_margin_and_active_workers(tmp_path: Path) -> None:
    """Wyrocznia (d): tylko stara biała lista znika; `< 24 h`, obce katalogi i aktywni workerzy chronieni."""
    old_pytest = tmp_path / "pytest-of-agent" / "pytest-0"
    fresh_pytest = tmp_path / "pytest-of-agent" / "pytest-1"
    old_pw = tmp_path / "playwright-1"
    foreign = tmp_path / "important"
    _touch_age(old_pytest / "a.txt", 5 * DAY, 100)
    _set_dir_age(old_pytest, 5 * DAY)
    _touch_age(fresh_pytest / "b.txt", 12 * 3600, 100)
    _set_dir_age(fresh_pytest, 12 * 3600)
    _touch_age(old_pw / "c.txt", 5 * DAY, 200)
    _set_dir_age(old_pw, 5 * DAY)
    _touch_age(foreign / "keep.txt", 30 * DAY, 300)
    _set_dir_age(foreign, 30 * DAY)

    rem_busy, freed_busy, skipped = cleanup_tmp_artifacts(tmp_path, older_than_days=3, active_workers_count=1, now=NOW)
    assert (rem_busy, freed_busy, skipped) == (0, 0, True)
    assert old_pytest.exists() and old_pw.exists()

    rem, freed, skipped2 = cleanup_tmp_artifacts(tmp_path, older_than_days=3, active_workers_count=0, now=NOW)
    assert skipped2 is False and rem == 2 and freed == 300
    assert not old_pytest.exists() and not old_pw.exists()
    assert fresh_pytest.exists() and foreign.exists()

    # Nawet older_than_days=0 musi zachować 24 h marginesu ochronnego.
    rem_zero, _, _ = cleanup_tmp_artifacts(tmp_path, older_than_days=0, active_workers_count=0, now=NOW)
    assert rem_zero == 0 and fresh_pytest.exists()


def _populate_apcfg_fixture(tmp_path: Path) -> dict[str, Path]:
    apcfg = tmp_path / ".apcfg"
    gem = apcfg / "home" / ".gemini" / "antigravity-cli"
    herdr = apcfg / "home" / ".config" / "herdr"
    snaps = herdr / "session-snapshots"
    paths = {
        "apcfg": apcfg, "snaps": snaps,
        "old_log": _touch_age(gem / "log" / "cli-20261101_100000.log", 20 * DAY, 500),
        "fresh_log": _touch_age(gem / "log" / "cli-20261126_010000.log", 12 * 3600, 400),
        "conv": _touch_age(gem / "conversations" / "c1.pb", 90 * DAY, 1000),
        "brain": _touch_age(gem / "brain" / "b1.md", 90 * DAY, 800),
        "summary_db": _touch_age(gem / "conversation_summaries.db", 90 * DAY, 600),
        "claude_proj": _touch_age(apcfg / "home" / ".claude" / "projects" / "p1.jsonl", 90 * DAY, 700),
        "herdr_log": _touch_age(herdr / "herdr-server.log", 30 * DAY, 2048),
        "session_json": _touch_age(herdr / "session.json", 30 * DAY, 256),
    }
    for i in range(25):
        _touch_age(snaps / f"session-100-{i:02d}-1.json", (2 + i * 0.1) * DAY, 50)
    for j in range(2):
        _touch_age(snaps / f"session-200-{j:02d}-1.json", (2 + j) * 3600, 50)
    return paths


def test_d_read_apcfg_disk_breakdown(tmp_path: Path) -> None:
    """Wyrocznia (d): `read_apcfg_disk` wylicza rozbicie `ApcfgBreakdown` dla `agy`, `claude` i `herdr`."""
    p = _populate_apcfg_fixture(tmp_path)
    total, bd = read_apcfg_disk(p["apcfg"])
    assert total >= 1000 + 800 + 500 + 400 + 700 + 2048 + 256 + 27 * 50
    assert bd.gemini_conversations_bytes == 1000
    assert bd.gemini_brain_bytes == 800
    assert bd.gemini_logs_bytes == 900
    assert bd.claude_projects_bytes == 700
    assert bd.herdr_server_log_bytes == 2048
    assert bd.herdr_snapshots_count == 27


def test_d_cleanup_tool_logs_protects_conversations_fresh_and_herdr_log(tmp_path: Path) -> None:
    """Wyrocznia (d): usuwa stare `cli-*.log` i nadmiarowe migawki > 24 h; nie rusza `conversations/`, `brain/`, `herdr-server.log`."""
    p = _populate_apcfg_fixture(tmp_path)
    agy_rem, agy_freed, snap_rem, snap_freed = cleanup_tool_logs(p["apcfg"], retention_days=14, max_snapshots=20, now=NOW)
    assert (agy_rem, agy_freed, snap_rem, snap_freed) == (1, 500, 7, 350)
    assert not p["old_log"].exists()
    for protected_key in ("fresh_log", "conv", "brain", "summary_db", "claude_proj", "herdr_log", "session_json"):
        assert p[protected_key].exists(), f"chroniony plik {protected_key} zniknął!"
    assert len(list(p["snaps"].glob("session-*.json"))) == 20


def test_d_rotate_herdr_server_log_and_spawn_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wyrocznia (d): rotacja przesuwa plik >= 10 MiB do `.1` (i `.1→.2`, `.2→.3`), poniżej progu nie rusza."""
    import src.herdr_ops as herdr_ops_mod
    import src.herdr_supervisor as sup

    herdr_dir = tmp_path / ".apcfg" / "home" / ".config" / "herdr"
    herdr_dir.mkdir(parents=True)
    small = herdr_dir / "herdr-server.log"
    small.write_bytes(b"a" * 1024)
    assert rotate_herdr_server_log(herdr_dir, max_bytes=10 * MIB) is False
    assert small.is_file() and not (herdr_dir / "herdr-server.log.1").exists()

    (herdr_dir / "herdr-server.log.1").write_bytes(b"old1")
    (herdr_dir / "herdr-server.log.2").write_bytes(b"old2")
    small.write_bytes(b"b" * (10 * MIB))
    assert rotate_herdr_server_log(herdr_dir, max_bytes=10 * MIB, keep=3) is True
    assert not small.exists()
    assert (herdr_dir / "herdr-server.log.1").stat().st_size == 10 * MIB
    assert (herdr_dir / "herdr-server.log.2").read_bytes() == b"old1"
    assert (herdr_dir / "herdr-server.log.3").read_bytes() == b"old2"

    # Integracja ze `_spawn_herdr_server(client, ws)`: rotacja następuje ZANIM wystartuje Popen.
    small.write_bytes(b"c" * (10 * MIB + 1))
    seen_before_popen: list[bool] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> object:
        seen_before_popen.append(not small.exists() and (herdr_dir / "herdr-server.log.1").is_file())
        return object()

    class _FakeClient:
        def is_socket_available(self) -> bool:
            return True

    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(sup.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sup.time, "sleep", lambda _: None)
    assert sup._spawn_herdr_server(_FakeClient(), tmp_path) is True
    assert seen_before_popen == [True]


def test_d_read_fast_disk_measures_tmp_and_sqlite_wal(tmp_path: Path) -> None:
    tmp_dir = tmp_path / "tmp"
    (tmp_dir / "sub").mkdir(parents=True)
    (tmp_dir / "sub" / "f.bin").write_bytes(b"0" * 512)
    db = tmp_path / "agentpulse.db"
    db.write_bytes(b"1" * 1000)
    Path(f"{db}-wal").write_bytes(b"2" * 400)
    Path(f"{db}-shm").write_bytes(b"3" * 100)
    tmp_b, db_b = read_fast_disk(tmp_dir, db)
    assert tmp_b == 512 and db_b == 1500


# --- (e) Serwer HTTP, ETag, D-19, POST /api/config i wątek RuntimeGuardService -------------------------------


def _raw_request(port: int, method: str, path: str, body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, str], dict[str, Any] | None]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        hdrs = dict(headers or {})
        raw_body = json.dumps(body).encode("utf-8") if body is not None else b""
        if body is not None:
            hdrs.setdefault("Content-Type", "application/json")
        conn.request(method, path, body=raw_body, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        parsed = json.loads(data.decode("utf-8")) if data else None
        return resp.status, resp_hdrs, parsed
    finally:
        conn.close()


class _FakeCgroup:
    def __init__(self, snap: CgroupSnapshot) -> None:
        self.snap = snap

    def read(self) -> CgroupSnapshot:
        return self.snap


class _FakeProcTable:
    def __init__(self, procs: list[ProcessRecord]) -> None:
        self.procs = procs

    def list_processes(self) -> list[ProcessRecord]:
        return list(self.procs)

    def identity(self, pid: int) -> tuple[int, str] | None:
        return None


class _FakeDiskReader:
    def read_fast(self, tmp_dir: Path, db_path: Path) -> tuple[int, int]:
        return 12 * MIB, 2 * MIB

    def read_apcfg(self, apcfg_dir: Path) -> tuple[int, ApcfgBreakdown]:
        return 100 * MIB, ApcfgBreakdown(gemini_logs_bytes=5 * MIB)


@pytest.fixture
def guard_http_server(tmp_path: Path) -> dict[str, Any]:
    db_file = tmp_path / "pulse.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")

    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=tmp_path)
    procs_box = [
        _proc(10, ppid=1, comm="python3", rss_bytes=60 * MIB),
        _proc(99, ppid=1, comm="node", pane_id="p-dead", cwd=f"{tmp_path}/.worktrees/Repo-AGP-9", rss_bytes=50 * MIB),
    ]
    cleaned: list[dict[str, Any]] = []

    def fake_cleanup(repos: Any, closed: Any) -> list[dict[str, Any]]:
        procs_box[:] = [p for p in procs_box if p.pid != 99]
        item = {"pid": 99, "ticket": "AGP-9", "via": "cwd", "program": "node"}
        cleaned.append(item)
        return [item]

    deps = RuntimeGuardDeps(
        cgroup_reader=_FakeCgroup(_cg(400.0, 12.0)),
        proc_table=_FakeProcTable(procs_box),
        disk_reader=_FakeDiskReader(),
        snapshot_provider=lambda: {"panes": [], "tabs": []},
        cleanup_runner=fake_cleanup,
        repos_provider=lambda: [tmp_path / "Repo"],
        closed_tickets_provider=lambda: {"AGP-9"},
        products_provider=lambda: [],
        daemon_control_provider=lambda: {},
        server_pid=10,
        now_fn=lambda: NOW,
    )
    server.runtime_guard = RuntimeGuardService(server=server, repo_root=tmp_path, db_path=db_file, deps=deps)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"server": server, "port": server.server_address[1], "tmp_path": tmp_path, "cleaned": cleaned}
    finally:
        server.shutdown()
        server.server_close()


def test_e_pulse_exposes_runtime_health_with_stable_etag_304(guard_http_server: dict[str, Any]) -> None:
    """Wyrocznia (e1): `GET /api/pulse` zwraca `runtime_health` zgodne ze schematem i stabilny `ETag` (`304`)."""
    port = guard_http_server["port"]
    auth = {"Authorization": f"Bearer {guard_http_server['server'].instance_token}"}
    st1, h1, data1 = _raw_request(port, "GET", "/api/pulse", headers=auth)
    assert st1 == 200 and data1 is not None and data1["runtime_health"] is not None
    jsonschema.validate(instance=data1, schema=_schema_validator())
    etag = h1["etag"]

    st2, h2, data2 = _raw_request(port, "GET", "/api/pulse", headers={**auth, "If-None-Match": etag})
    assert st2 == 304 and data2 is None and h2["etag"] == etag


def test_e_cleanup_orphans_d19_reload_pending_and_success(guard_http_server: dict[str, Any]) -> None:
    """Wyrocznia (e2): `POST /api/guard/cleanup-orphans` ⇒ 401 bez sesji, 403 obcy Origin, 409 reload_pending, 200 sukces."""
    port = guard_http_server["port"]
    srv = guard_http_server["server"]

    st_401, _, body_401 = _raw_request(port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={})
    assert st_401 == 401 and body_401 and body_401["reason"] == "unauthenticated"

    sid = srv.session_store.create()
    st_403, _, body_403 = _raw_request(
        port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={},
        headers={"Cookie": f"{SESSION_COOKIE}={sid}", "Origin": "https://evil.example"},
    )
    assert st_403 == 403 and body_403 and body_403["reason"] == "forbidden_origin"

    auth = {"Authorization": f"Bearer {srv.instance_token}"}
    srv.reload_pending = True
    st_409, _, body_409 = _raw_request(port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={}, headers=auth)
    assert st_409 == 409 and body_409 and body_409["reason"] == "reload_pending"
    srv.reload_pending = False

    st_200, _, body_200 = _raw_request(
        port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={},
        headers={"Cookie": f"{SESSION_COOKIE}={sid}", "Origin": f"http://127.0.0.1:{port}"},
    )
    assert st_200 == 200 and body_200 is not None
    assert body_200["terminated_count"] == 1
    assert body_200["runtime_health"]["groups"]["orphaned"]["count"] == 0
    jsonschema.validate(instance=body_200, schema=_schema_validator("guard_cleanup_orphans_response"))


def test_e_post_config_accepts_guard_keys_and_rejects_invalid(guard_http_server: dict[str, Any]) -> None:
    """Wyrocznia (e3): `POST /api/config` przyjmuje poprawne klucze strażnika, odrzuca `crit <= warn` i nieznane klucze."""
    port = guard_http_server["port"]
    auth = {"Authorization": f"Bearer {guard_http_server['server'].instance_token}"}

    st_ok, _, data_ok = _raw_request(port, "POST", "/api/config", body={"guard_warn_pct": 75, "logs_auto_cleanup": False}, headers=auth)
    assert st_ok == 200 and data_ok is not None
    assert data_ok["config"]["guard_warn_pct"] == 75 and data_ok["config"]["logs_auto_cleanup"] is False
    stored = json.loads((guard_http_server["tmp_path"] / "agentpulse.json").read_text(encoding="utf-8"))
    assert stored == {"guard_warn_pct": 75, "logs_auto_cleanup": False}

    st_bad, _, data_bad = _raw_request(port, "POST", "/api/config", body={"guard_warn_pct": 99, "guard_crit_pct": 80}, headers=auth)
    assert st_bad == 400 and data_bad is not None and data_bad["status"] == "error"

    st_unk, _, data_unk = _raw_request(port, "POST", "/api/config", body={"unknown_guard_flag": 1}, headers=auth)
    assert st_unk == 400 and data_unk is not None and data_unk["reason"] == "invalid_config_key"


def test_e_service_live_reload_refresh_and_retention_logging(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """`snapshot()` odświeża na żywo `reload_server.available`; retencja loguje `INFO` wyłącznie przy >= 1 usunięciu."""
    busy_state: list[dict[str, str]] = [{"kind": "scan"}]

    class _Cleaner:
        def __init__(self, count: int) -> None:
            self.count = count

        def cleanup_tmp(self, *a: Any, **k: Any) -> tuple[int, int, bool]:
            return self.count, self.count * 100, False

        def cleanup_tool_logs(self, *a: Any, **k: Any) -> tuple[int, int, int, int]:
            return 0, 0, 0, 0

    cleaner = _Cleaner(0)
    deps = RuntimeGuardDeps(
        cgroup_reader=_FakeCgroup(_cg(300.0, 12.0)),
        proc_table=_FakeProcTable([_proc(10, ppid=1, rss_bytes=300 * MIB)]),
        disk_reader=_FakeDiskReader(),
        retention_cleaner=cleaner,
        snapshot_provider=lambda: {"panes": [], "tabs": []},
        question_purger=lambda days, now: 0,
        repos_provider=lambda: [],
        closed_tickets_provider=lambda: set(),
        products_provider=lambda: [],
        daemon_control_provider=lambda: {},
        busy_provider=lambda: list(busy_state),
        reload_pending_provider=lambda: False,
        server_pid=10,
        now_fn=lambda: NOW,
    )
    svc = RuntimeGuardService(repo_root=tmp_path, db_path=tmp_path / "x.db", deps=deps)
    snap1 = svc.snapshot()
    rec1 = next(r for r in snap1["recommendations"] if r["id"] == "reload_server")
    assert rec1["available"] is False

    busy_state.clear()
    snap2 = svc.snapshot()
    rec2 = next(r for r in snap2["recommendations"] if r["id"] == "reload_server")
    assert rec2["available"] is True and snap2["measured_at"] == snap1["measured_at"]

    with caplog.at_level(logging.INFO, logger="agentpulse.runtime_guard"):
        svc.run_retention()
        assert "Retencja strażnika" not in caplog.text
        cleaner.count = 2
        svc.run_retention()
        assert "Retencja strażnika" in caplog.text


# --- Architektura warstw (`kb_layer_packages.md`) ------------------------------------------------------------


def _imported_src_modules(rel_path: str) -> set[str]:
    tree = ast.parse((ROOT / rel_path).read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.startswith("src"))
        elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("src"):
            found.add(node.module)
    return found


def test_layer_import_direction_purity() -> None:
    """Importy nowych modułów wyłącznie w jedną stronę (`kb_layer_packages.md`)."""
    assert _imported_src_modules("src/ports/runtime_metrics.py") == set()
    for mod in _imported_src_modules("src/domain/runtime_guard.py"):
        assert mod.startswith(("src.ports", "src.domain")), f"niedozwolony import w domain: {mod}"
    for path in ("src/adapters/cgroup_reader.py", "src/adapters/runtime_retention.py"):
        for mod in _imported_src_modules(path):
            assert mod.startswith("src.ports"), f"niedozwolony import w {path}: {mod}"
    assert "src.server" not in _imported_src_modules("src/api/runtime_guard.py")
