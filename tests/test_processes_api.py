"""Testy listy procesów w grupach, reguły D2 i API `/api/processes*` (AGP-132)."""
from __future__ import annotations

import ast
import http.client
import json
import logging
import threading
from pathlib import Path
from typing import Any, Sequence

import pytest

from src.adapters.proc_table import ProcClock
from src.api.processes_api import ProcessesDeps
from src.api.runtime_guard import RuntimeGuardDeps, RuntimeGuardService
from src.db import init_schema, open_db
from src.domain.process_attribution import CleanupContext
from src.domain.process_listing import list_process_rows, select_terminate_targets, summarize_groups
from src.domain.runtime_guard import GIB, MIB, group_processes
from src.ports.processes import ProcessRecord
from src.ports.runtime_metrics import ApcfgBreakdown, CgroupSnapshot
from src.server import create_server

ROOT = Path(__file__).resolve().parent.parent
NOW = 1_800_000_000.0


def _proc(pid: int, comm: str = "python3", rss_bytes: int = 10 * MIB, **extra: Any) -> ProcessRecord:
    defaults: dict[str, Any] = {
        "ppid": 1, "start_time": 1000 + pid, "state": "S", "program": comm,
        "herdr_server": False, "cwd": "/workspace", "herdr_pane_id": None,
    }
    if "pane_id" in extra:
        extra["herdr_pane_id"] = extra.pop("pane_id")
    defaults.update(extra)
    return ProcessRecord(pid=pid, comm=comm, rss_bytes=rss_bytes, **defaults)


class _FakeCgroup:
    def read(self) -> CgroupSnapshot:
        return CgroupSnapshot(True, 1, 300 * MIB, 100 * MIB, 12 * GIB, 40, 4096)


class _FakeDiskReader:
    def read_db(self, db_path: Path) -> int:
        return 2 * MIB

    def read_tmp(self, tmp_dir: Path) -> int:
        return 4 * MIB

    def read_apcfg(self, apcfg_dir: Path) -> tuple[int, ApcfgBreakdown]:
        return 20 * MIB, ApcfgBreakdown(gemini_logs_bytes=1 * MIB)


class _SeqProcTable:
    def __init__(self, snapshots: list[list[ProcessRecord]]) -> None:
        self._snapshots = snapshots
        self.calls = 0

    def list_processes(self) -> list[ProcessRecord]:
        idx = min(self.calls, len(self._snapshots) - 1)
        self.calls += 1
        return list(self._snapshots[idx])

    def identity(self, pid: int) -> tuple[int, str] | None:
        cur = self._snapshots[min(max(self.calls - 1, 0), len(self._snapshots) - 1)]
        for rec in cur:
            if rec.pid == pid:
                return rec.start_time, rec.state
        return None


class _FakeSignaller:
    def __init__(self) -> None:
        self.calls: list[list[ProcessRecord]] = []

    def terminate(self, targets: Sequence[ProcessRecord], grace_s: float = 10.0) -> None:
        self.calls.append(list(targets))


class _FakeClock:
    def __init__(self, fail: bool = False) -> None:
        self._fail = fail

    def age_seconds(self, start_time: int) -> float | None:
        return None if self._fail else 12.5


def _req(
    port: int, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any] | None]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=3.0)
    try:
        hdrs = dict(headers or {})
        if isinstance(body, (bytes, bytearray)):
            payload = bytes(body)
        elif body is not None:
            payload = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        else:
            payload = b""
        conn.request(method, path, body=payload, headers=hdrs)
        resp = conn.getresponse()
        data = resp.read()
        return resp.status, (json.loads(data.decode("utf-8")) if data else None)
    finally:
        conn.close()


def _make_server(
    tmp_path: Path, snapshots: list[list[ProcessRecord]], herdr_snap: dict[str, Any], closed: set[str], server_pid: int = 10,
) -> dict[str, Any]:
    db_file = tmp_path / "pulse.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    web_dir = tmp_path / "web"
    web_dir.mkdir(exist_ok=True)
    (web_dir / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=tmp_path)
    snap_calls = [0]

    def snap_provider() -> dict[str, Any]:
        snap_calls[0] += 1
        return herdr_snap

    deps = RuntimeGuardDeps(
        cgroup_reader=_FakeCgroup(), proc_table=_SeqProcTable(snapshots), disk_reader=_FakeDiskReader(),
        snapshot_provider=snap_provider, repos_provider=lambda: [tmp_path / "Repo"],
        closed_tickets_provider=lambda: set(closed), products_provider=lambda: [],
        daemon_control_provider=lambda: {}, server_pid=server_pid, now_fn=lambda: NOW,
    )
    guard = RuntimeGuardService(server=server, repo_root=tmp_path, db_path=db_file, deps=deps)
    server.runtime_guard = guard
    sig = _FakeSignaller()
    server.processes_deps = ProcessesDeps(guard=guard, signaller=sig, clock=_FakeClock(), now_fn=lambda: NOW)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return {
        "server": server, "thread": thread, "port": server.server_address[1], "guard": guard,
        "signaller": sig, "snap_calls": snap_calls,
        "auth": {"Authorization": f"Bearer {server.instance_token}"},
    }


def _close_server(env: dict[str, Any]) -> None:
    env["server"].shutdown()
    env["server"].server_close()
    env["thread"].join(timeout=2.0)


def _sample_world(tmp_path: Path) -> tuple[list[ProcessRecord], CleanupContext, dict[str, Any]]:
    ws = str(tmp_path)
    (tmp_path / ".worktrees" / "Repo-AGP-132").mkdir(parents=True, exist_ok=True)
    procs = [
        _proc(1, ppid=0, comm="docker-init", rss_bytes=1 * MIB),
        _proc(10, ppid=1, comm="python3", rss_bytes=60 * MIB),
        _proc(20, ppid=10, comm="herdr", herdr_server=True, rss_bytes=15 * MIB),
        _proc(30, ppid=20, comm="claude", pane_id="p-sup", rss_bytes=90 * MIB),
        _proc(31, ppid=20, comm="bash", pane_id="p-git", rss_bytes=8 * MIB),
        _proc(40, ppid=20, comm="bash", pane_id="p-work", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=10 * MIB),
        _proc(41, ppid=40, comm="claude", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=180 * MIB),
        _proc(42, ppid=41, comm="node", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=50 * MIB),
        _proc(43, ppid=41, comm="pytest", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=40 * MIB),
        _proc(44, ppid=1, comm="sleep", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=2 * MIB),
        _proc(45, ppid=1, comm="sleep", pane_id="p-work", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=2 * MIB),
        _proc(48, ppid=20, comm="claude", pane_id="p-qa", cwd=f"{ws}/.worktrees/Repo-AGP-132", rss_bytes=70 * MIB),
        _proc(50, ppid=1, comm="node", cwd=f"{ws}/.worktrees/Repo-AGP-131", rss_bytes=30 * MIB),
        _proc(60, ppid=1, comm="stray", cwd="/tmp", rss_bytes=5 * MIB),
        _proc(70, ppid=1, comm="defunct", state="Z", cwd="/tmp", rss_bytes=0),
    ]
    ctx = CleanupContext(
        worktree_roots=(f"{ws}/.worktrees",),
        live_pane_ids=frozenset({"p-sup", "p-git", "p-work", "p-qa"}),
        known_worker_panes={"p-work": "AGP-132", "p-qa": "AGP-132"},
        existing_worktrees=frozenset({f"{ws}/.worktrees/Repo-AGP-132"}),
        server_pid=10,
    )
    herdr_snap = {
        "tabs": [
            {"tab_id": "t-sup", "label": "supervisor"},
            {"tab_id": "t-git", "label": "Terminal Gita"},
            {"tab_id": "t-work", "label": "AGP-132"},
            {"tab_id": "t-qa", "label": "AGP-132-qa"},
        ],
        "panes": [
            {"pane_id": "p-sup", "tab_id": "t-sup", "cwd": ws},
            {"pane_id": "p-git", "tab_id": "t-git", "cwd": ws},
            {"pane_id": "p-work", "tab_id": "t-work", "cwd": f"{ws}/.worktrees/Repo-AGP-132"},
            {"pane_id": "p-qa", "tab_id": "t-qa", "cwd": f"{ws}/.worktrees/Repo-AGP-132"},
        ],
    }
    return procs, ctx, herdr_snap


def test_parity_with_group_processes_tab_labels_and_refresh_fast(tmp_path: Path) -> None:
    procs, ctx, herdr_snap = _sample_world(tmp_path)
    live_tickets = {"p-work": "AGP-132", "p-qa": "AGP-132"}
    pane_labels = {"p-sup": "supervisor", "p-git": "Terminal Gita", "p-work": "AGP-132", "p-qa": "AGP-132-qa"}
    rows = list_process_rows(procs, ctx, {"AGP-131"}, live_tickets, pane_labels, lambda st: float(st - 1000))
    summary = summarize_groups(rows)
    ref = group_processes(procs, ctx, {"AGP-131"}, live_tickets)

    for grp in ("tasks", "orphaned", "unassigned", "system"):
        assert summary[grp]["count"] == ref["groups"][grp]["count"]
        assert summary[grp]["rss_bytes"] == ref["groups"][grp]["rss_bytes"]
    assert summary["tasks"]["tickets"] == ref["groups"]["tasks"]["tickets"]
    assert summary["orphaned"]["tickets"] == ref["groups"]["orphaned"]["tickets"]
    assert sum(summary[g]["zombies"] for g in summary) == ref["zombies_count"] == 1

    by_pid = {r["pid"]: r for r in rows}
    assert by_pid[30]["tab_label"] == "supervisor" and by_pid[30]["group"] == "system"
    assert by_pid[31]["tab_label"] == "Terminal Gita" and by_pid[31]["group"] == "system"
    assert by_pid[40]["tab_label"] == "AGP-132" and by_pid[42]["tab_label"] == "AGP-132"
    assert by_pid[48]["tab_label"] == "AGP-132-qa" and by_pid[48]["group"] == "tasks"
    assert by_pid[60]["tab_label"] is None and by_pid[60]["terminable"] is True

    env = _make_server(tmp_path, [procs], herdr_snap, {"AGP-131"})
    try:
        health = env["guard"].refresh_fast()
        assert env["snap_calls"][0] == 1
        assert health["groups"]["tasks"]["count"] == ref["groups"]["tasks"]["count"]
        assert health["groups"]["orphaned"]["rss_bytes"] == ref["groups"]["orphaned"]["rss_bytes"]
        assert health["zombies_count"] == 1
    finally:
        _close_server(env)


def test_proc_clock_and_null_age_on_clock_error(tmp_path: Path) -> None:
    (tmp_path / "uptime").write_text("500.50 100.00\n", encoding="utf-8")
    age = ProcClock(root=tmp_path).age_seconds(0)
    assert age is not None and age == pytest.approx(500.5, abs=0.1)
    assert ProcClock(root=tmp_path / "missing").age_seconds(100) is None

    procs, ctx, _ = _sample_world(tmp_path)
    rows = list_process_rows(procs, ctx, {"AGP-131"}, {"p-work": "AGP-132"}, {}, lambda _: None)
    assert all(r["age_s"] is None for r in rows)
    assert all(g["oldest_age_s"] is None for g in summarize_groups(rows).values())


def test_live_card_tree_and_setsid_survive_while_unattached_task_proc_terminates(tmp_path: Path) -> None:
    procs, ctx, herdr_snap = _sample_world(tmp_path)
    pane_labels = {"p-work": "AGP-132", "p-qa": "AGP-132-qa", "p-sup": "supervisor", "p-git": "Terminal Gita"}
    rows = list_process_rows(procs, ctx, {"AGP-131"}, {"p-work": "AGP-132", "p-qa": "AGP-132"}, pane_labels, lambda _: 10.0)
    by_pid = {r["pid"]: r for r in rows}

    for pid in (40, 41, 42, 43, 45, 48):
        assert by_pid[pid]["in_live_card"] is True
        assert by_pid[pid]["terminable"] is False
    assert by_pid[20]["group"] == "system" and by_pid[20]["terminable"] is False
    assert by_pid[44]["in_live_card"] is False and by_pid[44]["terminable"] is True
    assert select_terminate_targets(rows, {"ticket": "agp-132"}) == [44]

    live_only = [p for p in procs if p.pid != 44]
    env = _make_server(tmp_path, [live_only], herdr_snap, {"AGP-131"})
    try:
        code, body = _req(env["port"], "POST", "/api/processes/terminate", {"ticket": "AGP-132"}, env["auth"])
        assert code == 409 and body is not None and body["reason"] == "no_targets"
        assert env["signaller"].calls == []
    finally:
        _close_server(env)


def test_server_supervision_tree_protected_while_herdr_subtree_uses_rule_ii(tmp_path: Path) -> None:
    ws = str(tmp_path)
    procs = [
        _proc(1, ppid=0, comm="docker-init"),
        _proc(2, ppid=1, comm="bash", program="serve.sh"),
        _proc(10, ppid=2, comm="python3", program="python3"),
        _proc(11, ppid=2, comm="tee", program="tee"),
        _proc(12, ppid=2, comm="sleep", program="sleep"),
        _proc(13, ppid=2, comm="python3", program="serve_support"),
        _proc(14, ppid=2, comm="python3", program="serve_support"),
        _proc(20, ppid=10, comm="herdr", herdr_server=True),
        _proc(30, ppid=20, comm="bash", pane_id="p-live", cwd=f"{ws}/.worktrees/Repo-AGP-132"),
        _proc(35, ppid=20, comm="bash", cwd=f"{ws}/.worktrees/Repo-AGP-131"),
    ]
    herdr_snap = {
        "tabs": [{"tab_id": "t-1", "label": "AGP-132"}],
        "panes": [{"pane_id": "p-live", "tab_id": "t-1", "cwd": f"{ws}/.worktrees/Repo-AGP-132"}],
    }
    env = _make_server(tmp_path, [procs], herdr_snap, {"AGP-131"}, server_pid=10)
    try:
        code, data = _req(env["port"], "GET", "/api/processes", headers=env["auth"])
        assert code == 200 and data is not None
        by_pid = {r["pid"]: r for r in data["processes"]}
        for pid in (2, 11, 12, 13, 14):
            assert by_pid[pid]["terminable"] is False
            rc, err = _req(env["port"], "POST", "/api/processes/terminate", {"pid": pid, "start_time": by_pid[pid]["start_time"]}, env["auth"])
            assert rc == 409 and err is not None and err["reason"] == "protected_target"
        assert by_pid[30]["in_live_card"] is True and by_pid[30]["terminable"] is False
        assert by_pid[35]["in_live_card"] is False and by_pid[35]["group"] == "orphaned" and by_pid[35]["terminable"] is True
        assert env["signaller"].calls == []
    finally:
        _close_server(env)


def test_http_d19_and_reload_pending(tmp_path: Path) -> None:
    procs, _, herdr_snap = _sample_world(tmp_path)
    env = _make_server(tmp_path, [procs], herdr_snap, {"AGP-131"})
    try:
        assert _req(env["port"], "GET", "/api/processes")[0] == 401
        assert _req(env["port"], "POST", "/api/processes/terminate", {"ticket": "AGP-131"})[0] == 401
        c415, _ = _req(env["port"], "POST", "/api/processes/terminate", b'{"ticket":"AGP-131"}', {**env["auth"], "Content-Type": "text/plain"})
        assert c415 == 415
        sid = env["server"].session_store.create()
        assert _req(env["port"], "POST", "/api/processes/terminate", {"ticket": "AGP-131"}, {"Cookie": f"ap_session={sid}"})[0] == 403
        env["server"].reload_pending = True
        c_rel, b_rel = _req(env["port"], "POST", "/api/processes/terminate", {"ticket": "AGP-131"}, env["auth"])
        assert c_rel == 409 and b_rel is not None and b_rel["reason"] == "reload_pending"
    finally:
        _close_server(env)


def test_http_terminate_validation_stale_start_time_and_group_guard(tmp_path: Path) -> None:
    procs, _, herdr_snap = _sample_world(tmp_path)
    procs_recycled = [_proc(60, ppid=1, comm="stray", start_time=99999, cwd="/tmp") if p.pid == 60 else p for p in procs]
    env = _make_server(tmp_path, [procs, procs_recycled], herdr_snap, {"AGP-131"})
    try:
        c200, listed = _req(env["port"], "GET", "/api/processes", headers=env["auth"])
        assert c200 == 200 and listed is not None and listed["status"] == "ok"
        by_pid = {r["pid"]: r for r in listed["processes"]}

        c404, b404 = _req(env["port"], "POST", "/api/processes/terminate", {"pid": 60, "start_time": by_pid[60]["start_time"]}, env["auth"])
        assert c404 == 404 and b404 is not None and b404["reason"] == "not_found"
        assert env["signaller"].calls == []

        for bad in ({"pid": True, "start_time": 1060}, {"pid": 60}, {"ticket": "AGP-131", "pid": 60, "start_time": 1060}, {}):
            c400, b400 = _req(env["port"], "POST", "/api/processes/terminate", bad, env["auth"])
            assert c400 == 400 and b400 is not None and b400["reason"] == "invalid_request"

        for pid in (44, 50):
            c409, b409 = _req(env["port"], "POST", "/api/processes/terminate", {"pid": pid, "start_time": by_pid[pid]["start_time"]}, env["auth"])
            assert c409 == 409 and b409 is not None and b409["reason"] == "protected_target"
        assert env["signaller"].calls == []
    finally:
        _close_server(env)


def test_http_terminate_success_and_security_log_without_cwd(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    procs, _, herdr_snap = _sample_world(tmp_path)
    secret_cwd = f"{tmp_path}/.worktrees/Repo-AGP-131"
    env = _make_server(tmp_path, [procs], herdr_snap, {"AGP-131"})
    try:
        with caplog.at_level(logging.INFO, logger="agentpulse.security"):
            c_pid, b_pid = _req(env["port"], "POST", "/api/processes/terminate", {"pid": 60, "start_time": 1060}, env["auth"])
            c_tkt, b_tkt = _req(env["port"], "POST", "/api/processes/terminate", {"ticket": "AGP-131"}, env["auth"])
            c_404, _ = _req(env["port"], "POST", "/api/processes/terminate", {"pid": 9999, "start_time": 1}, env["auth"])
            c_409, _ = _req(env["port"], "POST", "/api/processes/terminate", {"pid": 44, "start_time": 1044}, env["auth"])

        assert c_pid == 200 and b_pid is not None
        assert b_pid["signalled"] == [{"pid": 60, "ticket": None, "program": "stray"}]
        assert b_pid["signalled_count"] == 1 and isinstance(b_pid["runtime_health"], dict)
        assert c_tkt == 200 and b_tkt is not None
        assert b_tkt["signalled"] == [{"pid": 50, "ticket": "AGP-131", "program": "node"}]
        assert (c_404, c_409) == (404, 409)

        sec = [r for r in caplog.records if r.name == "agentpulse.security"]
        assert any(r.levelno == logging.INFO and "result=ok" in r.getMessage() for r in sec)
        assert any(r.levelno == logging.WARNING and "result=not_found" in r.getMessage() for r in sec)
        assert any(r.levelno == logging.WARNING and "result=protected_target" in r.getMessage() for r in sec)
        assert all(secret_cwd not in r.getMessage() and ".worktrees" not in r.getMessage() and "/tmp" not in r.getMessage() for r in sec)
    finally:
        _close_server(env)


def test_layer_import_direction_for_processes_modules() -> None:
    def imported_src(rel: str) -> set[str]:
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"))
        out: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                out.update(a.name for a in node.names if a.name.startswith("src"))
            elif isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("src"):
                out.add(node.module)
        return out

    assert imported_src("src/ports/processes.py") == set()
    for mod in imported_src("src/domain/process_listing.py"):
        assert mod.startswith(("src.domain", "src.ports")), f"niedozwolony import w domain: {mod}"
    assert "src.server" not in imported_src("src/api/processes_api.py")
