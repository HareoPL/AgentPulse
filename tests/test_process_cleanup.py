"""Testy warstwy składania sprzątania procesów i pamięci paneli (AGP-131)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Sequence

import pytest

from src.api.process_cleanup import (
    CleanupDeps,
    ProcessCleaningTerminalPort,
    cleanup_task_processes,
    get_known_worker_panes,
    remember_worker_panes,
    reset_pane_memory,
    sweep_task_processes,
)
from src.ports.processes import ProcessRecord


class _StubTable:
    def __init__(self, procs: list[ProcessRecord]) -> None:
        self.procs = procs

    def list_processes(self) -> list[ProcessRecord]:
        return list(self.procs)

    def identity(self, pid: int) -> tuple[int, str] | None:
        for p in self.procs:
            if p.pid == pid:
                return p.start_time, p.state
        return None


class _SpySignaller:
    def __init__(self) -> None:
        self.calls: list[tuple[list[int], float]] = []

    def terminate(self, targets: Sequence[ProcessRecord], grace_s: float = 10.0) -> None:
        self.calls.append(([t.pid for t in targets], grace_s))


def _herdr_proc(pid: int = 50, start_time: int = 1000) -> ProcessRecord:
    return ProcessRecord(
        pid=pid,
        ppid=1,
        start_time=start_time,
        state="S",
        comm="herdr",
        program="herdr",
        herdr_server=True,
        cwd="/",
        herdr_pane_id=None,
    )


def _worker_proc(pid: int, *, cwd: str = "/", pane: str | None = None, prog: str = "sleep") -> ProcessRecord:
    return ProcessRecord(
        pid=pid,
        ppid=1,
        start_time=2000 + pid,
        state="S",
        comm=prog,
        program=prog,
        herdr_server=False,
        cwd=cwd,
        herdr_pane_id=pane,
    )


@pytest.fixture(autouse=True)
def _clean_memory() -> None:
    reset_pane_memory()


def test_pane_memory_rules_first_ticket_wins_non_worker_removes_and_multi_pane_tab(tmp_path: Path) -> None:
    wt_a = str(tmp_path / ".worktrees" / "Repo-AGP-10")
    wt_b = str(tmp_path / ".worktrees" / "Repo-AGP-20")
    wt_ext = "/other/root/.worktrees/Ext-EXT-5"

    snap1 = {
        "tabs": [
            {"tab_id": "t1", "label": "AGP-10"},
            {"tab_id": "t2", "label": "AGP-20"},
        ],
        "panes": [
            # Dwa panele dwóch zadań w jednej karcie (foreground_cwd wygrywa, bez niego cwd).
            {"pane_id": "p1", "tab_id": "t1", "foreground_cwd": wt_b, "cwd": "/"},
            {"pane_id": "p2", "tab_id": "t1", "foreground_cwd": "/", "cwd": wt_ext},
            {"pane_id": "p3", "tab_id": "t2", "foreground_cwd": wt_a, "cwd": wt_a},
        ],
    }
    table = _StubTable([_herdr_proc()])
    remember_worker_panes(CleanupDeps(table=table, snapshot_provider=lambda: snap1))
    assert get_known_worker_panes() == {"p1": "AGP-20", "p2": "EXT-5", "p3": "AGP-10"}

    # Panel p1 zagląda do AGP-10 -> pierwszy ticket (AGP-20) zostaje;
    # panel p2 bez ticketu -> wpis bez zmian;
    # panel p3 ląduje w karcie Terminala Gita -> wpis usunięty.
    snap2 = {
        "tabs": [
            {"tab_id": "t1", "label": "AGP-20"},
            {"tab_id": "t3", "label": "git-0001"},
        ],
        "panes": [
            {"pane_id": "p1", "tab_id": "t1", "foreground_cwd": wt_a, "cwd": wt_a},
            {"pane_id": "p2", "tab_id": "t1", "foreground_cwd": "/", "cwd": "/"},
            {"pane_id": "p3", "tab_id": "t3", "foreground_cwd": wt_a, "cwd": wt_a},
        ],
    }
    remember_worker_panes(CleanupDeps(table=table, snapshot_provider=lambda: snap2))
    assert get_known_worker_panes() == {"p1": "AGP-20", "p2": "EXT-5"}


def test_pane_memory_cleared_on_herdr_restart_and_extra_server() -> None:
    snap = {
        "tabs": [{"tab_id": "t1", "label": "AGP-1"}],
        "panes": [{"pane_id": "p1", "tab_id": "t1", "cwd": "/w/.worktrees/R-AGP-1"}],
    }
    live_snap = {"tabs": [{"tab_id": "ts", "label": "supervisor"}], "panes": [{"pane_id": "ps", "tab_id": "ts", "cwd": "/"}]}
    orphan = _worker_proc(501, cwd="/", pane="p1")
    spy = _SpySignaller()

    remember_worker_panes(CleanupDeps(table=_StubTable([_herdr_proc(50, 1000)]), snapshot_provider=lambda: snap))
    assert get_known_worker_panes() == {"p1": "AGP-1"}

    # Restart pojedynczego herdr server (inny pid/start_time) -> pamięć wyczyszczona przed użyciem.
    deps_restart = CleanupDeps(
        table=_StubTable([_herdr_proc(55, 1500), orphan]),
        signaller=spy,
        snapshot_provider=lambda: live_snap,
    )
    assert sweep_task_processes([Path("/w/R")], {"AGP-1"}, deps_restart) == []
    assert spy.calls == []
    assert get_known_worker_panes() == {}

    # Ponowne zapamiętanie i drugi proces herdr server -> inny zbiór tożsamości -> pamięć wyczyszczona.
    remember_worker_panes(CleanupDeps(table=_StubTable([_herdr_proc(55, 1500)]), snapshot_provider=lambda: snap))
    assert get_known_worker_panes() == {"p1": "AGP-1"}
    deps_extra = CleanupDeps(
        table=_StubTable([_herdr_proc(55, 1500), _herdr_proc(56, 1501), orphan]),
        signaller=spy,
        snapshot_provider=lambda: live_snap,
    )
    assert sweep_task_processes([Path("/w/R")], {"AGP-1"}, deps_extra) == []
    assert spy.calls == []
    assert get_known_worker_panes() == {}


def test_pane_memory_cleared_when_herdr_server_missing() -> None:
    snap = {
        "tabs": [{"tab_id": "t1", "label": "AGP-1"}],
        "panes": [{"pane_id": "p1", "tab_id": "t1", "cwd": "/w/.worktrees/R-AGP-1"}],
    }
    live_snap = {"tabs": [{"tab_id": "ts", "label": "supervisor"}], "panes": [{"pane_id": "ps", "tab_id": "ts", "cwd": "/"}]}
    orphan = _worker_proc(501, cwd="/", pane="p1")
    spy = _SpySignaller()

    remember_worker_panes(CleanupDeps(table=_StubTable([_herdr_proc(60, 2000)]), snapshot_provider=lambda: snap))
    assert get_known_worker_panes() == {"p1": "AGP-1"}
    res_no_herdr = sweep_task_processes(
        [Path("/w/R")],
        {"AGP-1"},
        CleanupDeps(table=_StubTable([orphan]), signaller=spy, snapshot_provider=lambda: live_snap),
    )
    assert res_no_herdr == []
    assert spy.calls == []
    assert get_known_worker_panes() == {}


def test_no_socket_or_empty_snapshot_does_nothing(caplog) -> None:
    spy = _SpySignaller()
    orphan = _worker_proc(601, cwd="/w/.worktrees/R-AGP-1")
    table = _StubTable([_herdr_proc(), orphan])

    with caplog.at_level(logging.INFO):
        assert cleanup_task_processes("AGP-1", ["/w/.worktrees"], CleanupDeps(table=table, signaller=spy, snapshot_provider=lambda: None)) == []
        assert sweep_task_processes([Path("/w/R")], {"AGP-1"}, CleanupDeps(table=table, signaller=spy, snapshot_provider=lambda: {"tabs": [], "panes": []})) == []

    assert spy.calls == []
    assert "brak żywego gniazda" in caplog.text
    assert "pusta migawka" in caplog.text


def test_recreated_worktree_not_treated_as_missing_and_stale_panes_pruned(tmp_path: Path, caplog) -> None:
    repo = tmp_path / "Repo"
    repo.mkdir()
    recreated_wt = tmp_path / ".worktrees" / "Repo-AGP-50"
    recreated_wt.mkdir(parents=True)
    missing_wt = tmp_path / ".worktrees" / "Repo-AGP-51"  # nie istnieje na dysku

    # Zapamiętujemy martwy panel p_stale (bez procesów) oraz panel p_missing.
    init_snap = {
        "tabs": [{"tab_id": "t1", "label": "AGP-99"}],
        "panes": [{"pane_id": "p_stale", "tab_id": "t1", "cwd": str(tmp_path / ".worktrees" / "Repo-AGP-99")}],
    }
    remember_worker_panes(CleanupDeps(table=_StubTable([_herdr_proc()]), snapshot_provider=lambda: init_snap))
    assert "p_stale" in get_known_worker_panes()

    # Odtworzone drzewo AGP-50 (stary proces z (deleted) i nowy osierocony) + brakujące drzewo AGP-51.
    old_deleted = _worker_proc(701, cwd=f"{recreated_wt} (deleted)")
    new_open = _worker_proc(702, cwd=str(recreated_wt))
    truly_missing = _worker_proc(703, cwd=f"{missing_wt} (deleted)", prog="node")
    live_snap = {"tabs": [{"tab_id": "ts", "label": "supervisor"}], "panes": [{"pane_id": "ps", "tab_id": "ts", "cwd": "/"}]}
    spy = _SpySignaller()

    with caplog.at_level(logging.INFO):
        terminated = sweep_task_processes(
            [repo],
            set(),
            CleanupDeps(
                table=_StubTable([_herdr_proc(), old_deleted, new_open, truly_missing]),
                signaller=spy,
                snapshot_provider=lambda: live_snap,
            ),
        )

    assert terminated == [{"pid": 703, "ticket": "AGP-51", "via": "cwd", "program": "node"}]
    assert spy.calls == [([703], 10.0)]
    assert "Sprzątanie procesów [AGP-51]: SIGTERM pid=703 przez cwd: node" in caplog.text
    assert "p_stale" not in get_known_worker_panes()


def test_process_cleaning_terminal_port_order_none_worktree_and_error_isolation(tmp_path: Path, caplog) -> None:
    events: list[str] = []

    class _Inner:
        def close_task_terminal(self, ticket: str, worktree_path: Path | str | None) -> bool:
            events.append(f"inner:{ticket}:{worktree_path}")
            return True

    wt = tmp_path / ".worktrees" / "Repo-AGP-131"
    port = ProcessCleaningTerminalPort(
        _Inner(),
        remember=lambda: events.append("remember"),
        cleanup=lambda t, roots: events.append(f"cleanup:{t}:{roots}") or [],
    )
    assert port.close_task_terminal("AGP-131", wt) is True
    assert events == ["remember", f"inner:AGP-131:{wt}", f"cleanup:AGP-131:('{wt.parent}',)"]

    # worktree_path=None -> cleanup pominięty z logger.info.
    events.clear()
    with caplog.at_level(logging.INFO):
        assert port.close_task_terminal("AGP-131", None) is True
    assert events == ["remember", "inner:AGP-131:None"]
    assert "odbiór bez drzewa roboczego" in caplog.text

    # Wyjątek w cleanup nie zmienia wyniku inner.
    def _boom(_t: str, _roots: tuple[str, ...]) -> list[dict[str, Any]]:
        raise RuntimeError("cleanup boom")

    port_err = ProcessCleaningTerminalPort(_Inner(), remember=lambda: None, cleanup=_boom)
    with caplog.at_level(logging.WARNING):
        assert port_err.close_task_terminal("AGP-131", wt) is True
    assert "cleanup boom" in caplog.text
