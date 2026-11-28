"""Testy przeładowania serwera i odczytu restartów (AGP-135, Wyrocznia c i d).

Wyrocznia: `docs/tasks/AGP-135.md` (punkty 4–6, Wyrocznia c i d) oraz kontrakt
`contracts/pulse-api.json` 1.31.0.
"""
from __future__ import annotations

import ast
import http.client
import itertools
import json
import os
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest

import src.server as srv
import src.api.server_control as server_control_mod
from src.adapters.server_restarts import read_recent_restarts, read_src_tree_hash
from src.domain.server_reload import build_busy_list, compute_src_changed, is_blocked_during_reload
from src.signoff_progress import reset_signoff_progress_tracker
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


def _imported_modules(path: Path) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.append(node.module)
    return modules


def test_c_layer_import_boundaries() -> None:
    """Czystość warstw: `domain` bez I/O i bez `src.*`, `adapters` bez płaskiego `src.*`."""
    for module in _imported_modules(REPO_ROOT / "src" / "domain" / "server_reload.py"):
        assert not module.startswith("src")
        assert module not in ("os", "subprocess", "socket", "sqlite3")

    for module in _imported_modules(REPO_ROOT / "src" / "adapters" / "server_restarts.py"):
        assert not module.startswith("src")


# --- API POST /api/server/reload ---


# --- API GET /api/server/restarts (Wyrocznia d) ---

def _restart_lines_with_two_corrupt() -> list[str]:
    """23 poprawne wiersze restartów + 1 uszkodzony JSON + 1 nieznany `kind` = 25 linii."""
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
    return lines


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
    jsonl.write_text("\n".join(_restart_lines_with_two_corrupt()) + "\n", encoding="utf-8")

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


# --- AGP-161: Trwałe potwierdzenie banera restartów (Wyrocznia a) ---


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    *,
    raw_body: bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    req_headers: dict[str, str] = {
        "Host": f"127.0.0.1:{port}",
        "Authorization": f"Bearer {TEST_INSTANCE_TOKEN}",
    }
    if headers:
        req_headers.update(headers)
    conn.request(method, path, body=raw_body, headers=req_headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    status = resp.status
    conn.close()
    return status, json.loads(raw)
