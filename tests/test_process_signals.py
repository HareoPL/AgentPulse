"""Testy adaptera wysyłania sygnałów SIGTERM / SIGKILL (AGP-131)."""
from __future__ import annotations

import logging
import os
import signal
from typing import Callable

import pytest

from src.adapters.process_signals import ProcessSignals
from src.ports.processes import ProcessRecord


class _FakeTable:
    def __init__(self, identities: dict[int, tuple[int, str] | None]) -> None:
        self.identities = dict(identities)

    def list_processes(self) -> list[ProcessRecord]:
        return []

    def identity(self, pid: int) -> tuple[int, str] | None:
        return self.identities.get(pid)


def _rec(pid: int, start_time: int = 1000, program: str = "sleep") -> ProcessRecord:
    return ProcessRecord(
        pid=pid,
        ppid=1,
        start_time=start_time,
        state="S",
        comm=program,
        program=program,
        herdr_server=False,
        cwd="/",
        herdr_pane_id=None,
    )


def test_sigterm_then_sigkill_after_grace_with_identity_and_zombie_checks(caplog) -> None:
    p_alive = _rec(101, start_time=500, program="stubborn")
    p_reused = _rec(102, start_time=600, program="reused")
    p_zombie = _rec(103, start_time=700, program="zombie_proc")
    p_gone = _rec(104, start_time=800, program="gone")
    p_wrong_start = _rec(105, start_time=900, program="wrong_start")

    table = _FakeTable({
        101: (500, "S"),
        102: (600, "S"),
        103: (700, "S"),
        104: (800, "S"),
        105: (999, "S"),  # inny start_time już przed SIGTERM
    })
    sent: list[tuple[int, int]] = []
    scheduled: list[tuple[float, Callable[[], None]]] = []

    sig = ProcessSignals(
        table,
        kill=lambda pid, sig_no: sent.append((pid, sig_no)),
        schedule=lambda delay, fn: scheduled.append((delay, fn)),
    )
    sig.terminate([p_alive, p_reused, p_zombie, p_gone, p_wrong_start], grace_s=10.0)

    assert sent == [
        (101, signal.SIGTERM),
        (102, signal.SIGTERM),
        (103, signal.SIGTERM),
        (104, signal.SIGTERM),
    ]
    assert len(scheduled) == 1
    assert scheduled[0][0] == 10.0

    # Po okresie łaski: 101 nadal żyje, 102 ma nowy start_time (ponowne użycie PID), 103 zombie, 104 zniknął.
    table.identities[102] = (601, "S")
    table.identities[103] = (700, "Z")
    table.identities[104] = None

    with caplog.at_level(logging.WARNING):
        scheduled[0][1]()

    assert sent[4:] == [(101, signal.SIGKILL)]
    assert "SIGKILL" in caplog.text
    assert "101" in caplog.text
    assert "stubborn" in caplog.text


def test_process_lookup_and_permission_errors_do_not_raise() -> None:
    p1 = _rec(201, start_time=100)
    p2 = _rec(202, start_time=200)
    table = _FakeTable({201: (100, "S"), 202: (200, "S")})
    scheduled: list[Callable[[], None]] = []

    def flaky_kill(pid: int, sig_no: int) -> None:
        if pid == 201 and sig_no == signal.SIGTERM:
            raise ProcessLookupError("already dead")
        if pid == 202 and sig_no == signal.SIGKILL:
            raise PermissionError("denied")

    sig = ProcessSignals(table, kill=flaky_kill, schedule=lambda _d, fn: scheduled.append(fn))
    sig.terminate([p1, p2], grace_s=5.0)
    assert len(scheduled) == 1
    scheduled[0]()


def test_pytest_guard_blocks_real_os_kill_without_injected_kill(monkeypatch: pytest.MonkeyPatch, caplog) -> None:
    calls: list[tuple[int, int]] = []
    monkeypatch.setattr(os, "kill", lambda pid, sig_no: calls.append((pid, sig_no)))
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_process_signals.py::guard")

    table = _FakeTable({301: (100, "S")})
    sig = ProcessSignals(table)  # bez wstrzykniętego kill

    with caplog.at_level(logging.WARNING):
        sig.terminate([_rec(301, start_time=100)], grace_s=1.0)

    assert calls == []
    assert "pytest" in caplog.text.lower()
