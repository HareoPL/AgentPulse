"""Testy domenowe przypisywania procesów i wyboru celów sprzątania (AGP-131)."""
from __future__ import annotations

from src.domain.process_attribution import (
    CleanupContext,
    attribute,
    select_for_termination,
    worktree_of,
)
from src.ports.processes import ProcessRecord

ROOT = "/tmp/wt/.worktrees"
WT_131 = f"{ROOT}/TST-TST-131"
WT_132 = f"{ROOT}/TST-TST-132"
WT_OTHER = "/other/ws/.worktrees/APP-APP-99"


def _proc(
    pid: int,
    ppid: int = 1,
    *,
    comm: str = "sleep",
    cwd: str = "/",
    pane: str | None = None,
) -> ProcessRecord:
    return ProcessRecord(
        pid=pid,
        ppid=ppid,
        start_time=1000 + pid,
        state="S",
        comm=comm,
        program=comm,
        herdr_server=(comm == "herdr"),
        cwd=cwd,
        herdr_pane_id=pane,
    )


def _ctx(
    *,
    roots: tuple[str, ...] = (ROOT,),
    live: frozenset[str] = frozenset(),
    known: dict[str, str] | None = None,
    existing: frozenset[str] = frozenset(),
    server_pid: int = 10,
) -> CleanupContext:
    return CleanupContext(
        worktree_roots=roots,
        live_pane_ids=live,
        known_worker_panes=known or {},
        existing_worktrees=existing,
        server_pid=server_pid,
    )


def test_worktree_of_parses_dir_subdir_deleted_and_rejects_invalid() -> None:
    assert worktree_of(WT_131) == (WT_131, "TST-131")
    assert worktree_of(f"{WT_131}/sub/dir") == (WT_131, "TST-131")
    assert worktree_of(f"{WT_131} (deleted)") == (WT_131, "TST-131")
    assert worktree_of(f"{ROOT}/repo-agp-42/src (deleted)") == (f"{ROOT}/repo-agp-42", "AGP-42")
    assert worktree_of("/workspace/AgentPulse") is None
    assert worktree_of(f"{ROOT}/plain-folder") is None
    assert worktree_of("") is None


def test_attribution_measurement_table_rows_and_deleted_cwd() -> None:
    p_pane = _proc(603, cwd=WT_131, pane="w1:p2")
    p_cwd = _proc(607, cwd=WT_131, pane=None)
    p_unassigned = _proc(608, cwd="/", pane=None)
    p_parent = _proc(609, cwd=WT_131, pane="w1:p2", comm="sh")
    p_child = _proc(610, ppid=609, cwd="/", pane=None)
    p_deleted = _proc(611, cwd=f"{WT_131} (deleted)", pane=None)

    procs = [p_pane, p_cwd, p_unassigned, p_parent, p_child, p_deleted]
    by_pid = {p.pid: p for p in procs}
    ctx = _ctx(known={"w1:p2": "TST-131"})

    assert attribute(p_pane, by_pid, ctx).via == "pane"
    assert attribute(p_cwd, by_pid, ctx).via == "cwd"
    assert attribute(p_unassigned, by_pid, ctx).reason == "unassigned"
    assert attribute(p_parent, by_pid, ctx).via == "pane"
    assert attribute(p_child, by_pid, ctx).via == "parent"
    assert attribute(p_deleted, by_pid, ctx).via == "cwd"

    selected = select_for_termination(procs, ctx, {"TST-131"})
    assert [(s.proc.pid, s.via) for s in selected] == [
        (603, "pane"),
        (607, "cwd"),
        (609, "pane"),
        (610, "parent"),
        (611, "cwd"),
    ]


def test_live_pane_and_moved_pane_never_selected_for_closed_ticket() -> None:
    # Kafel przeniesiony przez pane.move zachowuje HERDR_PANE_ID (w1:p3) w live_pane_ids.
    moved = _proc(701, cwd=WT_131, pane="w1:p3")
    qa_parent = _proc(702, cwd=WT_131, pane="w1:p4", comm="claude")
    qa_chromium = _proc(703, ppid=702, cwd=WT_131, pane=None, comm="chrome")

    procs = [moved, qa_parent, qa_chromium]
    ctx = _ctx(
        live=frozenset({"w1:p3", "w1:p4"}),
        known={"w1:p3": "TST-131", "w1:p4": "TST-131"},
    )
    by_pid = {p.pid: p for p in procs}

    assert attribute(moved, by_pid, ctx).reason == "live"
    assert attribute(qa_chromium, by_pid, ctx).reason == "live"
    assert select_for_termination(procs, ctx, {"TST-131"}) == []


def test_unknown_pane_and_its_child_never_selected() -> None:
    git_shell = _proc(801, cwd=WT_131, pane="w1:p99", comm="bash")
    git_child = _proc(802, ppid=801, cwd=WT_131, pane=None, comm="chrome")

    procs = [git_shell, git_child]
    ctx = _ctx(known={"w1:p2": "TST-131"})
    by_pid = {p.pid: p for p in procs}

    assert attribute(git_shell, by_pid, ctx).reason == "unknown_pane"
    assert attribute(git_child, by_pid, ctx).reason == "unknown_pane"
    assert select_for_termination(procs, ctx, {"TST-131"}) == []


def test_open_ticket_never_selected_and_veto_on_existing_open_worktree() -> None:
    open_by_pane = _proc(901, cwd=WT_131, pane="w1:p20")
    open_by_cwd = _proc(902, cwd=WT_132, pane=None)
    # Panel zapamiętany jako zamknięty TST-131, ale cwd wskazuje istniejące drzewo otwartego TST-132.
    closed_pane_in_open_wt = _proc(903, cwd=WT_132, pane="w1:p10")
    outside_root = _proc(904, cwd=WT_OTHER, pane=None)

    procs = [open_by_pane, open_by_cwd, closed_pane_in_open_wt, outside_root]
    ctx = _ctx(
        known={"w1:p20": "TST-132", "w1:p10": "TST-131"},
        existing=frozenset({WT_132}),
    )

    assert select_for_termination(procs, ctx, {"TST-131"}) == []


def test_protected_system_server_children_docker_exec_and_herdr_boundary() -> None:
    init_p = _proc(1, ppid=0, comm="docker-init", cwd=WT_131)
    server = _proc(10, ppid=1, comm="python3", cwd=WT_131)
    srv_git = _proc(11, ppid=10, comm="git", cwd=WT_131)
    srv_hook = _proc(12, ppid=11, comm="sh", cwd=WT_131)
    herdr = _proc(20, ppid=10, comm="herdr", cwd=WT_131)
    worker_under_herdr = _proc(21, ppid=20, comm="sleep", cwd=WT_131, pane="w1:p2")
    docker_exec = _proc(30, ppid=0, comm="bash", cwd=WT_131)
    docker_exec_child = _proc(31, ppid=30, comm="python3", cwd=WT_131)

    procs = [init_p, server, srv_git, srv_hook, herdr, worker_under_herdr, docker_exec, docker_exec_child]
    by_pid = {p.pid: p for p in procs}
    ctx = _ctx(known={"w1:p2": "TST-131"}, server_pid=10)

    for p in (init_p, server, srv_git, srv_hook, herdr, docker_exec, docker_exec_child):
        assert attribute(p, by_pid, ctx).reason == "protected"
    assert attribute(worker_under_herdr, by_pid, ctx).via == "pane"

    selected = select_for_termination(procs, ctx, {"TST-131"})
    assert [s.proc.pid for s in selected] == [21]


def test_ppid_cycle_does_not_hang() -> None:
    p_a = _proc(50, ppid=51, cwd="/")
    p_b = _proc(51, ppid=50, cwd="/")
    by_pid = {50: p_a, 51: p_b}
    ctx = _ctx()

    attr = attribute(p_a, by_pid, ctx)
    assert attr.reason == "unassigned"
    assert select_for_termination([p_a, p_b], ctx, {"TST-131"}) == []
