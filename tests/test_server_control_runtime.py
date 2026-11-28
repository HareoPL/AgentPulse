"""Pętla `run_server` (kod 3, drenaż odbioru) i źródła aktywności Herdr (AGP-135, AGP-166; AGP-098: podział `tests/test_server_control.py`).

Serwer testowy, atrapy i pomocniki zostają w `tests/test_server_control.py`.
"""
from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

import pytest

import src.domain.server_reload as server_reload_mod
import src.api.server_control as server_control_mod
from src.domain.server_reload import RELOAD_EXIT_CODE
from tests.test_server_control import _idle_fake_server, _run_server_with_fake


def test_k_run_server_returns_3_on_reload_and_0_without_reload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`run_server` zwraca 3 po przeładowaniu, a 0 bez przeładowania."""
    assert _run_server_with_fake(tmp_path / "r1", monkeypatch, set_reload=True) == RELOAD_EXIT_CODE
    assert _run_server_with_fake(tmp_path / "r2", monkeypatch, set_reload=False) == 0


def test_l_run_server_drains_running_signoff_and_warns_on_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Drenaż czeka na koniec trwającego odbioru, a po upływie skróconego `RELOAD_DRAIN_S` loguje WARNING i zwraca 3."""
    finished = threading.Event()

    class _FinishingTracker:
        def __init__(self) -> None:
            self.calls = 0

        def running(self) -> list[tuple[str, str]]:
            self.calls += 1
            if self.calls >= 3:
                finished.set()
                return []
            return [("AgentPulse", "AGP-135")]

    finishing = _FinishingTracker()
    monkeypatch.setattr(server_reload_mod, "RELOAD_DRAIN_S", 5)
    with caplog.at_level(logging.WARNING, logger="agentpulse.server_control"):
        rc_ok = _run_server_with_fake(tmp_path / "drain_ok", monkeypatch, set_reload=True, tracker=finishing)
    assert rc_ok == RELOAD_EXIT_CODE
    assert finished.is_set()
    assert finishing.calls >= 3
    assert "Upłynął limit" not in caplog.text

    class _StuckTracker:
        def running(self) -> list[tuple[str, str]]:
            return [("AgentPulse", "AGP-999")]

    caplog.clear()
    monkeypatch.setattr(server_reload_mod, "RELOAD_DRAIN_S", 0.15)
    with caplog.at_level(logging.WARNING, logger="agentpulse.server_control"):
        rc_timeout = _run_server_with_fake(tmp_path / "drain_timeout", monkeypatch, set_reload=True, tracker=_StuckTracker())
    assert rc_timeout == RELOAD_EXIT_CODE
    assert any(
        rec.levelno == logging.WARNING and "AGP-999" in rec.getMessage() and "signoff" in rec.getMessage()
        for rec in caplog.records
    )


def test_agp166_b_herdr_snapshot_activity_sources() -> None:
    """Wyrocznia (b): aktywność wyłącznie dla `agents[].agent_status` w `{working, blocked}`, bez `list_terminals`."""

    class _FakeHerdr:
        def __init__(self, snapshot: dict[str, Any] | None = None, *, error: Exception | None = None) -> None:
            self._snapshot = snapshot
            self._error = error

        def get_snapshot(self) -> dict[str, Any] | None:
            if self._error is not None:
                raise self._error
            return self._snapshot

        def list_terminals(self) -> list[dict[str, Any]]:
            raise AssertionError("is_server_active nie może wywoływać list_terminals")

    srv_obj = _idle_fake_server()
    assert server_control_mod.is_server_active(
        srv_obj, herdr_client=_FakeHerdr({"agents": [{"pane_id": "w1:p1", "agent_status": "working"}]})
    ) is True
    assert server_control_mod.is_server_active(
        srv_obj, herdr_client=_FakeHerdr({"agents": [{"pane_id": "w1:p1", "agent_status": "blocked"}]})
    ) is True
    assert server_control_mod.is_server_active(
        srv_obj, herdr_client=_FakeHerdr({"agents": [{"pane_id": "w1:p1", "agent_status": "idle"}]})
    ) is False
    assert server_control_mod.is_server_active(
        srv_obj, herdr_client=_FakeHerdr({"agents": [{"pane_id": "w1:p1", "agent_status": "done"}]})
    ) is False
    assert server_control_mod.is_server_active(
        srv_obj, herdr_client=_FakeHerdr({"tabs": [{"tab_id": "w1:t1", "label": "shell"}], "agents": []})
    ) is False
    assert server_control_mod.is_server_active(srv_obj, herdr_client=_FakeHerdr(None)) is False
    assert server_control_mod.is_server_active(
        srv_obj, herdr_client=_FakeHerdr(error=RuntimeError("socket down"))
    ) is False


def test_agp166_b_busy_items_reload_pending_and_ai_switch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Wyrocznia (b): sam `scan` nie jest aktywnością; `signoff`/`launch`/`qa`/`reload_pending` i AI switch != `idle` są (bez `try_switch`)."""

    class _EmptyHerdr:
        def get_snapshot(self) -> dict[str, Any] | None:
            return {"agents": []}

    srv_obj = _idle_fake_server()
    herdr = _EmptyHerdr()

    monkeypatch.setattr(server_control_mod, "collect_busy_items", lambda _s: [{"kind": "scan"}])
    assert server_control_mod.is_server_active(srv_obj, herdr_client=herdr) is False

    for kind in ("signoff", "launch", "qa"):
        monkeypatch.setattr(server_control_mod, "collect_busy_items", lambda _s, k=kind: [{"kind": k}])
        assert server_control_mod.is_server_active(srv_obj, herdr_client=herdr) is True

    monkeypatch.setattr(server_control_mod, "collect_busy_items", lambda _s: [])
    srv_obj.reload_pending = True
    assert server_control_mod.is_server_active(srv_obj, herdr_client=herdr) is True
    srv_obj.reload_pending = False

    class _FakeAiSwitch:
        def __init__(self, state: str) -> None:
            self.state = state
            self.status_calls = 0
            self.try_switch_calls = 0

        def status(self) -> dict[str, Any]:
            self.status_calls += 1
            return {"status": "ok", "state": self.state}

        def try_switch(self) -> dict[str, Any]:
            self.try_switch_calls += 1
            raise AssertionError("is_server_active nie może wywoływać try_switch()")

    idle_sw = _FakeAiSwitch("idle")
    srv_obj.ai_switch = idle_sw
    assert server_control_mod.is_server_active(srv_obj, herdr_client=herdr) is False
    assert idle_sw.status_calls == 1 and idle_sw.try_switch_calls == 0

    pending_sw = _FakeAiSwitch("pending")
    srv_obj.ai_switch = pending_sw
    assert server_control_mod.is_server_active(srv_obj, herdr_client=herdr) is True
    assert pending_sw.status_calls == 1 and pending_sw.try_switch_calls == 0
