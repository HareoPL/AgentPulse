"""`POST /api/server/reload`: blokady 409, planowanie zamknięcia i D-19 (AGP-135; AGP-098: podział `tests/test_server_control.py`).

Serwer testowy, atrapy i pomocniki zostają w `tests/test_server_control.py`.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.domain.server_reload import REASON_RELOAD_PENDING, REASON_SERVER_BUSY
from src.launcher import LAUNCH_GUARD
from src.signoff_progress import get_signoff_progress_tracker
from tests.conftest import TEST_INSTANCE_TOKEN
from tests.test_server_control import _http_request
from tests.test_server_control import control_server  # noqa: F401,F811  fixture serwera z pliku oryginalnego


def test_d_reload_returns_409_when_signoff_running(control_server: dict[str, Any]) -> None:
    """Odbiór w stanie `running` blokuje przeładowanie kodem 409 `server_busy`."""
    tracker = get_signoff_progress_tracker()
    tracker.start_signoff("AgentPulse", "AGP-135")
    try:
        status, data = _http_request(control_server["port"], "POST", "/api/server/reload")
        assert status == 409
        assert data["status"] == "error"
        assert data["reason"] == REASON_SERVER_BUSY
        assert data["busy"] == [{"kind": "signoff", "repo": "AgentPulse", "ticket": "AGP-135"}]
        assert control_server["shutdown_count"]["n"] == 0
    finally:
        tracker.finish_signoff("AgentPulse", "AGP-135", status="done")


def test_e_reload_returns_409_when_launch_guard_active(control_server: dict[str, Any]) -> None:
    """Klucz w `LAUNCH_GUARD` blokuje przeładowanie kodem 409 z `{"kind": "launch", "repo", "ticket"}`."""
    key = LAUNCH_GUARD.try_acquire(Path("/workspace/AgentPulse"), "AGP-161")
    assert key is not None
    try:
        status, data = _http_request(control_server["port"], "POST", "/api/server/reload")
        assert status == 409
        assert data["reason"] == REASON_SERVER_BUSY
        assert data["busy"] == [{"kind": "launch", "repo": "agentpulse", "ticket": "AGP-161"}]
        assert control_server["shutdown_count"]["n"] == 0
    finally:
        LAUNCH_GUARD.release(key)


def test_f_reload_returns_409_when_qa_or_scan_active(control_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """QA w toku (`wait_idle(0) == False`) albo skan w toku (cykliczny lub wstępny) ⇒ 409."""
    server = control_server["server"]
    monkeypatch.setattr(server.qa_supervisor, "wait_idle", lambda timeout_s=0: False)
    status, data = _http_request(control_server["port"], "POST", "/api/server/reload")
    assert status == 409 and data["busy"] == [{"kind": "qa"}]

    monkeypatch.setattr(server.qa_supervisor, "wait_idle", lambda timeout_s=0: True)

    class _BusyScanner:
        is_scanning = True

    server.scanner_thread = _BusyScanner()
    status2, data2 = _http_request(control_server["port"], "POST", "/api/server/reload")
    assert status2 == 409 and data2["busy"] == [{"kind": "scan"}]

    server.scanner_thread = None
    gate = threading.Event()
    initial = threading.Thread(target=gate.wait, args=(5.0,), daemon=True)
    initial.start()
    server.initial_scan_thread = initial
    try:
        status3, data3 = _http_request(control_server["port"], "POST", "/api/server/reload")
        assert status3 == 409 and data3["busy"] == [{"kind": "scan"}]
    finally:
        gate.set()
        initial.join(timeout=2.0)
        server.initial_scan_thread = None


def test_g_reload_idle_schedules_single_shutdown_and_blocks_other_mutations(control_server: dict[str, Any]) -> None:
    """Bez aktywnych operacji ⇒ 202, pojedynczy `shutdown()`, drugie żądanie ⇒ 202 bez ponownego `shutdown()`, inne POST/DELETE ⇒ 409 `reload_pending`, `POST /api/session` działa."""
    port = control_server["port"]

    st1, d1 = _http_request(port, "POST", "/api/server/reload")
    assert st1 == 202 and d1 == {"status": "ok", "reload": "scheduled"}
    assert control_server["shutdown_called"].wait(timeout=2.0)
    assert control_server["shutdown_count"]["n"] == 1

    st2, d2 = _http_request(port, "POST", "/api/server/reload")
    assert st2 == 202 and d2 == {"status": "ok", "reload": "scheduled"}
    time.sleep(0.05)
    assert control_server["shutdown_count"]["n"] == 1

    st_cfg, d_cfg = _http_request(port, "POST", "/api/config", body={"scan_interval_seconds": 30})
    assert st_cfg == 409 and d_cfg["reason"] == REASON_RELOAD_PENDING

    st_del, d_del = _http_request(port, "DELETE", "/api/session")
    assert st_del == 409 and d_del["reason"] == REASON_RELOAD_PENDING

    st_login, d_login = _http_request(port, "POST", "/api/session", body={"token": TEST_INSTANCE_TOKEN}, auth=False)
    assert st_login == 200 and d_login == {"status": "ok"}


def test_h_reload_and_restarts_require_d19_auth(control_server: dict[str, Any]) -> None:
    """Bez `Bearer` i sesji ⇒ odmowa 401 `unauthenticated` ze straży D-19."""
    port = control_server["port"]
    st_post, d_post = _http_request(port, "POST", "/api/server/reload", auth=False)
    assert st_post == 401 and d_post["reason"] == "unauthenticated"

    st_get, d_get = _http_request(port, "GET", "/api/server/restarts", auth=False)
    assert st_get == 401 and d_get["reason"] == "unauthenticated"
