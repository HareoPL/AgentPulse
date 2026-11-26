"""Testy przeładowania serwera i odczytu restartów (AGP-135, Wyrocznia c i d).

Wyrocznia: `docs/tasks/AGP-135.md` (punkty 4–6, Wyrocznia c i d) oraz kontrakt
`contracts/pulse-api.json` 1.31.0.
"""
from __future__ import annotations

import ast
import http.client
import itertools
import json
import logging
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest

import src.api.server_control as server_control_mod
import src.domain.server_reload as server_reload_mod
import src.server as srv
from src.adapters.server_restarts import (
    RESTARTS_ACK_FILENAME,
    read_recent_restarts,
    read_restarts_ack,
    read_src_tree_hash,
    write_restarts_ack,
)
from src.domain.server_reload import (
    REASON_INVALID_ACK_TS,
    REASON_RELOAD_PENDING,
    REASON_SERVER_BUSY,
    RELOAD_EXIT_CODE,
    SERVER_RESTARTS_ACK_PATH,
    build_busy_list,
    compute_src_changed,
    is_blocked_during_reload,
    normalize_ack_ts,
)
from src.launcher import LAUNCH_GUARD
from src.signoff_progress import get_signoff_progress_tracker, reset_signoff_progress_tracker
from tests.conftest import TEST_INSTANCE_TOKEN

REPO_ROOT = Path(__file__).resolve().parent.parent


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    auth: bool = True,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    headers: dict[str, str] = {"Host": f"127.0.0.1:{port}"}
    if auth:
        headers["Authorization"] = f"Bearer {TEST_INSTANCE_TOKEN}"
    payload = None
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=payload, headers=headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    status = resp.status
    conn.close()
    return status, json.loads(raw)


@pytest.fixture
def control_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Serwer HTTP z izolowaną przestrzenią roboczą i zliczaniem wywołań `shutdown()`."""
    reset_signoff_progress_tracker()
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))
    monkeypatch.setattr(server_control_mod, "read_src_tree_hash", lambda repo_dir: "tree-start-111")

    web_dir = tmp_path / "web"
    web_dir.mkdir(parents=True, exist_ok=True)
    (web_dir / "index.html").write_text("<h1>Test</h1>\n", encoding="utf-8")

    server = srv.create_server(
        host="127.0.0.1",
        port=0,
        db_path=tmp_path / "control.db",
        web_dir=web_dir,
        repo_root=tmp_path,
    )
    server.workspace_root = tmp_path
    shutdown_called = threading.Event()
    shutdown_count = {"n": 0}
    real_shutdown = server.shutdown

    def counted_shutdown() -> None:
        shutdown_count["n"] += 1
        shutdown_called.set()

    server.shutdown = counted_shutdown  # type: ignore[method-assign]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "server": server,
            "port": server.server_address[1],
            "workspace": tmp_path,
            "shutdown_called": shutdown_called,
            "shutdown_count": shutdown_count,
        }
    finally:
        real_shutdown()
        thread.join(timeout=3.0)
        server.server_close()
        reset_signoff_progress_tracker()


# --- Domena i czystość warstw ---

def test_a_domain_build_busy_list_all_16_combinations_and_order() -> None:
    """Wszystkie kombinacje wejść budują listę `busy` w kolejności: signoff, launch, qa, scan."""
    for has_signoff, has_launch, qa_busy, scan_busy in itertools.product((False, True), repeat=4):
        signoffs = [("AgentPulse", "AGP-135")] if has_signoff else []
        launches = [("/workspace/agentpulse", "AGP-161")] if has_launch else []
        busy = build_busy_list(signoffs, launches, qa_busy=qa_busy, scan_busy=scan_busy)

        expected: list[dict[str, str]] = []
        if has_signoff:
            expected.append({"kind": "signoff", "repo": "AgentPulse", "ticket": "AGP-135"})
        if has_launch:
            expected.append({"kind": "launch", "repo": "agentpulse", "ticket": "AGP-161"})
        if qa_busy:
            expected.append({"kind": "qa"})
        if scan_busy:
            expected.append({"kind": "scan"})
        assert busy == expected


def test_b_domain_reload_blocking_and_src_changed_rules() -> None:
    """Blokada `reload_pending` oraz reguła `compute_src_changed`."""
    assert not is_blocked_during_reload("POST", "/api/server/reload")
    assert not is_blocked_during_reload("POST", "/api/server/reload/")
    assert not is_blocked_during_reload("POST", "/api/session")
    assert is_blocked_during_reload("POST", "/api/config")
    assert is_blocked_during_reload("DELETE", "/api/session")
    assert is_blocked_during_reload("DELETE", "/api/ideas/AgentPulse/1")
    assert not is_blocked_during_reload("GET", "/api/pulse")
    assert not is_blocked_during_reload("GET", "/api/server/restarts")

    assert compute_src_changed("aaa", "bbb") is True
    assert compute_src_changed("aaa", "aaa") is False
    assert compute_src_changed(None, "bbb") is None
    assert compute_src_changed("aaa", None) is None
    assert compute_src_changed("", "bbb") is None


def test_c_layer_import_boundaries() -> None:
    """Czystość warstw: `domain` bez I/O i bez `src.*`, `adapters` bez płaskiego `src.*`."""
    domain_tree = ast.parse((REPO_ROOT / "src" / "domain" / "server_reload.py").read_text(encoding="utf-8"))
    for node in ast.walk(domain_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("src")
                assert alias.name not in ("os", "subprocess", "socket", "sqlite3")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("src")
            assert node.module not in ("os", "subprocess", "socket", "sqlite3")

    adapter_tree = ast.parse((REPO_ROOT / "src" / "adapters" / "server_restarts.py").read_text(encoding="utf-8"))
    for node in ast.walk(adapter_tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("src")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("src")


# --- API POST /api/server/reload ---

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


# --- API GET /api/server/restarts (Wyrocznia d) ---

def test_i_restarts_reads_20_newest_valid_skips_corrupt_and_handles_missing(
    control_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Plik 25 wierszy (w tym 2 niepoprawne) ⇒ 20 najnowszych poprawnych; brak pliku ⇒ `[]`; git inny ⇒ `true`, błąd ⇒ `null`."""
    port = control_server["port"]
    ws: Path = control_server["workspace"]

    monkeypatch.setattr(server_control_mod, "read_src_tree_hash", lambda repo_dir: "tree-start-111")
    st0, d0 = _http_request(port, "GET", "/api/server/restarts")
    assert st0 == 200
    assert d0["status"] == "ok"
    assert d0["pid"] == os.getpid()
    assert d0["started_at"].endswith("Z")
    assert d0["restarts"] == []
    assert d0["src_tree_at_start"] == "tree-start-111"
    assert d0["src_tree_now"] == "tree-start-111"
    assert d0["src_changed"] is False

    jsonl = ws / ".apcfg" / "server_restarts.jsonl"
    jsonl.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    for i in range(1, 24):
        lines.append(
            json.dumps({
                "ts": f"2026-11-24T12:00:{i:02d}Z",
                "kind": "reload" if i % 2 == 0 else "exit",
                "rc": 3 if i % 2 == 0 else 1,
                "ran_s": float(i),
                "attempts": i,
                "error": None if i % 2 == 0 else f"kod wyjścia {i}",
            })
        )
        if i == 5:
            lines.append("{uszkodzony json")
        if i == 15:
            lines.append(json.dumps({"ts": "2026-11-24T12:00:15Z", "kind": "unknown_kind", "rc": 1}))
    assert len(lines) == 25
    jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")

    monkeypatch.setattr(server_control_mod, "read_src_tree_hash", lambda repo_dir: "tree-now-222")
    st1, d1 = _http_request(port, "GET", "/api/server/restarts")
    assert st1 == 200
    assert len(d1["restarts"]) == 20
    assert d1["restarts"][0]["attempts"] == 23
    assert d1["restarts"][-1]["attempts"] == 4
    assert d1["src_changed"] is True
    assert d1["src_tree_at_start"] == "tree-start-111"
    assert d1["src_tree_now"] == "tree-now-222"

    monkeypatch.setattr(server_control_mod, "read_src_tree_hash", lambda repo_dir: None)
    st2, d2 = _http_request(port, "GET", "/api/server/restarts")
    assert st2 == 200
    assert d2["src_tree_now"] is None
    assert d2["src_changed"] is None


def test_j_adapter_read_src_tree_hash_git_error_and_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Adapter `read_src_tree_hash`: wynik gita albo `None` przy błędzie / timeout."""
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 0, stdout="abc123def\n", stderr=""),
    )
    assert read_src_tree_hash(tmp_path) == "abc123def"

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(a[0], 128, stdout="", stderr="fatal"),
    )
    assert read_src_tree_hash(tmp_path) is None

    def raise_timeout(*a: Any, **k: Any) -> Any:
        raise subprocess.TimeoutExpired(cmd=["git"], timeout=5.0)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    assert read_src_tree_hash(tmp_path) is None
    assert read_recent_restarts(tmp_path / "missing.jsonl") == []


# --- run_server: kod wyjścia 3/0 oraz drenaż RELOAD_DRAIN_S ---

def _run_server_with_fake(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    set_reload: bool,
    tracker: Any = None,
) -> int:
    repo = tmp_path / "AgentPulse"
    (repo / ".git").mkdir(parents=True)
    cfg = tmp_path / "agentpulse.json"
    cfg.write_text(json.dumps({"repositories": [str(repo)], "discover_directories": []}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(srv.herdr_supervisor, "start_herdr_runtime_in_background", lambda: None)
    monkeypatch.setattr(srv, "scan_multiple_repositories", lambda *a, **k: [])
    monkeypatch.setattr(srv.TaskDaemon, "start", lambda self: None)

    class _FakeServer:
        server_address = ("127.0.0.1", 8765)

        def __init__(self) -> None:
            self.reload_pending = False
            self.qa_supervisor = None
            if tracker is not None:
                self.signoff_tracker = tracker

        def serve_forever(self) -> None:
            if set_reload:
                self.reload_pending = True

        def server_close(self) -> None:
            return None

    monkeypatch.setattr(srv, "create_server", lambda *a, **k: _FakeServer())
    return srv.run_server(host="127.0.0.1", port=8765, db_path=tmp_path / "r.db", config_path=cfg, scan_interval=0)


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


# --- AGP-166: Źródła aktywności (Wyrocznia b) ---


def _idle_fake_server() -> Any:
    from types import SimpleNamespace

    class _IdleTracker:
        def running(self) -> list[tuple[str, str]]:
            return []

    class _IdleGuard:
        def active(self) -> list[tuple[str, str]]:
            return []

    return SimpleNamespace(
        reload_pending=False,
        signoff_tracker=_IdleTracker(),
        launch_guard=_IdleGuard(),
        qa_supervisor=None,
        scanner_thread=None,
        initial_scan_thread=None,
        ai_switch=None,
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


# --- AGP-161: Trwałe potwierdzenie banera restartów (Wyrocznia a) ---


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    *,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
    auth: bool = True,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    req_headers: dict[str, str] = {"Host": f"127.0.0.1:{port}"}
    if auth:
        req_headers["Authorization"] = f"Bearer {TEST_INSTANCE_TOKEN}"
    if headers:
        req_headers.update(headers)
    conn.request(method, path, body=raw_body, headers=req_headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    status = resp.status
    conn.close()
    return status, json.loads(raw)


def test_agp161_domain_normalize_ack_ts_and_reload_block() -> None:
    """`normalize_ack_ts` czyści niepuste napisy, odrzuca złe typy; `POST /api/server/restarts/ack` blokowane przy reload."""
    assert normalize_ack_ts("  2026-11-24T12:00:23Z  ") == "2026-11-24T12:00:23Z"
    assert normalize_ack_ts("") is None
    assert normalize_ack_ts("   ") is None
    assert normalize_ack_ts(123) is None
    assert normalize_ack_ts(None) is None
    assert is_blocked_during_reload("POST", SERVER_RESTARTS_ACK_PATH) is True


def test_agp161_adapter_read_write_restarts_ack(tmp_path: Path) -> None:
    """Adapter atomowo zapisuje i odczytuje `.apcfg/server_restarts_ack.json`, a uszkodzony plik zwraca `None`."""
    ack_path = tmp_path / ".apcfg" / RESTARTS_ACK_FILENAME
    assert read_restarts_ack(ack_path) is None

    saved = write_restarts_ack(ack_path, " 2026-11-24T12:00:23Z ")
    assert saved == "2026-11-24T12:00:23Z"
    assert ack_path.is_file()
    raw = ack_path.read_text(encoding="utf-8")
    assert raw.endswith("\n")
    assert json.loads(raw) == {"acknowledged_ts": "2026-11-24T12:00:23Z"}
    assert list(ack_path.parent.glob("*.tmp")) == []
    assert read_restarts_ack(ack_path) == "2026-11-24T12:00:23Z"

    ack_path.write_text("{uszkodzony", encoding="utf-8")
    assert read_restarts_ack(ack_path) is None
    ack_path.write_text("[]", encoding="utf-8")
    assert read_restarts_ack(ack_path) is None
    ack_path.write_text(json.dumps({"acknowledged_ts": 123}), encoding="utf-8")
    assert read_restarts_ack(ack_path) is None


def test_agp161_restarts_ack_explicit_default_and_corrupt_file(control_server: dict[str, Any]) -> None:
    """Wyrocznia (a) 1–3 i 6: brak pliku ⇒ null, jawne ack, domyślne z `{}` i `Content-Length: 0`, uszkodzony plik ⇒ null."""
    port = control_server["port"]
    ws: Path = control_server["workspace"]

    st0, d0 = _http_request(port, "GET", "/api/server/restarts")
    assert st0 == 200 and d0["acknowledged_ts"] is None

    st1, d1 = _http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, body={"acknowledged_ts": "2026-11-24T12:00:23Z"})
    assert st1 == 200 and d1 == {"status": "ok", "acknowledged_ts": "2026-11-24T12:00:23Z"}
    ack_file = ws / ".apcfg" / RESTARTS_ACK_FILENAME
    assert json.loads(ack_file.read_text(encoding="utf-8")) == {"acknowledged_ts": "2026-11-24T12:00:23Z"}

    st2, d2 = _http_request(port, "GET", "/api/server/restarts")
    assert st2 == 200 and d2["acknowledged_ts"] == "2026-11-24T12:00:23Z"

    jsonl = ws / ".apcfg" / "server_restarts.jsonl"
    jsonl.write_text(
        json.dumps({"ts": "2026-11-25T08:00:00Z", "kind": "reload", "rc": 3, "ran_s": 10.0, "attempts": 0, "error": None})
        + "\n"
        + json.dumps({"ts": "2026-11-25T09:15:30Z", "kind": "exit", "rc": 1, "ran_s": 5.0, "attempts": 1, "error": "boom"})
        + "\n{corrupt\n",
        encoding="utf-8",
    )

    st3, d3 = _http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, body={})
    assert st3 == 200 and d3 == {"status": "ok", "acknowledged_ts": "2026-11-25T09:15:30Z"}

    ack_file.unlink()
    st4, d4 = _raw_http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, raw_body=b"", headers={"Content-Length": "0"})
    assert st4 == 200 and d4 == {"status": "ok", "acknowledged_ts": "2026-11-25T09:15:30Z"}

    jsonl.unlink()
    st4b, d4b = _http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, body={"acknowledged_ts": None})
    assert st4b == 200 and d4b == {"status": "ok", "acknowledged_ts": control_server["server"].started_at}

    ack_file.write_text("{zepsuty-json", encoding="utf-8")
    st5, d5 = _http_request(port, "GET", "/api/server/restarts")
    assert st5 == 200 and d5["acknowledged_ts"] is None


def test_agp161_restarts_ack_validation_d19_and_reload_pending(control_server: dict[str, Any]) -> None:
    """Wyrocznia (a) 4–5: błędne wejście ⇒ 400 `invalid_ack_ts`, brak D-19 ⇒ 401, `reload_pending` ⇒ 409."""
    port = control_server["port"]
    json_headers = {"Content-Type": "application/json"}

    for bad_body in ({"acknowledged_ts": ""}, {"acknowledged_ts": "   "}, {"acknowledged_ts": 123}):
        st, data = _http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, body=bad_body)
        assert st == 400 and data["reason"] == REASON_INVALID_ACK_TS

    for raw_payload in (b"{bad", b"[]", b'"str"', b"x" * (server_control_mod.MAX_ACK_BODY_BYTES + 1)):
        st, data = _raw_http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, raw_body=raw_payload, headers=json_headers)
        assert st == 400 and data["reason"] == REASON_INVALID_ACK_TS

    # Bezpośredni test nagłówków z ujemnym i niecałkowitym Content-Length (walidacja w `_read_ack_json_body`).
    class _StubHandler:
        def __init__(self, cl: str) -> None:
            self.headers = {"Content-Length": cl}
            self.rfile = None
            self.sent: list[tuple[int, dict[str, Any]]] = []

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            self.sent.append((code, payload))

    for bad_cl in ("-5", "abc"):
        stub = _StubHandler(bad_cl)
        server_control_mod.handle_server_restarts_ack(stub, control_server["server"])
        assert stub.sent and stub.sent[0][0] == 400 and stub.sent[0][1]["reason"] == REASON_INVALID_ACK_TS

    st_unauth, d_unauth = _http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, body={}, auth=False)
    assert st_unauth == 401 and d_unauth["reason"] == "unauthenticated"

    control_server["server"].reload_pending = True
    try:
        st_pend, d_pend = _http_request(port, "POST", SERVER_RESTARTS_ACK_PATH, body={})
        assert st_pend == 409 and d_pend["reason"] == REASON_RELOAD_PENDING
    finally:
        control_server["server"].reload_pending = False
