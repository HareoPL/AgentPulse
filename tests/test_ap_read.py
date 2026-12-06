"""Testy AGP-123 i AGP-158 (Wyrocznia a, c, d): nakładka odczytu `src/api/ap_read.py` i `scripts/ap-read`.

Wyrocznia: kontrakt `contracts/pulse-api.json` (ścieżki GET), `src.product_api.STATUS_TO_COLUMN`,
`src.server.DEFAULT_PORT` oraz lokalna atrapa serwera HTTP z sekretem różnym od `TEST_INSTANCE_TOKEN`.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from src import herdr_ops
from src.api import ap_read
from src.domain.supervisor_session import READ_ENDPOINTS
from src.domain.supervisor_views import MAX_OUTPUT_CHARS, TASK_STATUSES
from src.product_api import STATUS_TO_COLUMN
from src.server import DEFAULT_PORT
from tests.conftest import TEST_INSTANCE_TOKEN

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "contracts" / "pulse-api.json"
SCRIPT_PATH = REPO_ROOT / "scripts" / "ap-read"
FAKE_BEARER = "fikcyjny-klucz-ap-read-AGP-158"
assert FAKE_BEARER != TEST_INSTANCE_TOKEN


class _RouteServer:
    """Lokalna atrapa serwera HTTP z trasami per ścieżka i zapisem kolejności żądań."""

    def __init__(self, routes: dict[str, tuple[int, bytes]]) -> None:
        self.routes = routes
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parent.requests.append({
                    "method": "GET",
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                })
                status, body = parent.routes.get(self.path, (404, b'{"status":"error"}\n'))
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _RouteServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5.0)


def _json_bytes(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _default_routes() -> dict[str, tuple[int, bytes]]:
    pulse = {
        "status": "ok",
        "timestamp": "2026-11-24T11:08:59Z",
        "repositories": [{
            "name": "AgentPulse",
            "branch": "main",
            "clean": True,
            "tasks": [
                {"ticket": "AGP-1", "title": "Zadanie jeden", "status": "READY_FOR_REVIEW", "allowed_paths": ["src/x.py"]},
                {"ticket": "AGP-2", "title": "Zamknięte", "status": "CLOSED"},
            ],
        }],
    }
    agents = {"status": "ok", "agents": [
        {"name": "supervisor", "role": "supervisor", "status": "working", "has_pending_question": False, "pending_questions_count": 0},
    ]}
    daemon = {"status": "ok", "mode": "manual", "global_pause": False, "active_agents_count": 0, "max_concurrent_agents": 2, "repositories": {}}
    questions = {"status": "ok", "pending_human": {}, "total_pending_human_count": 0, "total_resolved_count": 1, "herdr_available": True}
    product = {"status": "ok", "product": {
        "sprints": [{"id": "S-07", "state": "active", "done": 1, "total": 2, "goal": "Cel", "items": [{"ticket": "AGP-1", "status": "READY_FOR_REVIEW", "blocked_by": [], "title": "Zadanie jeden"}]}],
        "outside_sprint": [],
    }}
    return {
        "/api/pulse": (200, _json_bytes(pulse)),
        "/api/terminal/agents": (200, _json_bytes(agents)),
        "/api/daemon/status": (200, _json_bytes(daemon)),
        "/api/herdr/questions": (200, _json_bytes(questions)),
        "/api/products/ekosystem": (200, _json_bytes(product)),
        "/api/ai-switch": (200, b'{"status":"ok","state":"idle"}\n'),
        "/api/tasks/AgentPulse/AGP-123/signoff-progress": (200, b'{"status":"running","ticket":"AGP-123"}\n'),
    }


def _prepare_ws_with_bearer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None = FAKE_BEARER) -> Path:
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True, exist_ok=True)
    if value is not None:
        (ws / ".apcfg" / "instance_token").write_text(f"{value}\n", encoding="utf-8")
    monkeypatch.setattr(herdr_ops, "get_workspace_root", lambda: ws)
    return ws


@pytest.mark.parametrize(
    "case",
    [
        (["overview"], ["/api/pulse", "/api/terminal/agents", "/api/daemon/status"], "DO ODBIORU (1)\n  AGP-1 — Zadanie jeden\n"),
        (["tasks", "AgentPulse"], ["/api/pulse", "/api/daemon/status"], "AgentPulse · 1 zadań\nAGP-1 READY_FOR_REVIEW — Zadanie jeden\n"),
        (["tasks", "AgentPulse", "CLOSED"], ["/api/pulse", "/api/daemon/status"], "AgentPulse · 1 zadań (CLOSED)\nAGP-2 CLOSED — Zamknięte\n"),
        (["task", "AgentPulse", "AGP-1"], ["/api/pulse"], "ticket: AGP-1\ntitle: Zadanie jeden\nstatus: READY_FOR_REVIEW\nallowed_paths: src/x.py\n"),
        (["questions"], ["/api/herdr/questions"], "PYTANIA (0)\nrozwiązane przez Planistę: 1 · czeka na Zarządcę: 0 · herdr: dostępny\n"),
        (["sprint", "ekosystem"], ["/api/products/ekosystem"], "S-07 active 1/2 — Cel\n\nS-07 (active)\nAGP-1 READY_FOR_REVIEW — Zadanie jeden\npoza Sprintem: 0\n"),
        (["sprint", "ekosystem", "S-07"], ["/api/products/ekosystem"], "S-07 (active)\n"),
        (["daemon"], ["/api/daemon/status"], '"mode": "manual"'),
        (["agents"], ["/api/terminal/agents"], '"name": "supervisor"'),
        (["ai-switch"], ["/api/ai-switch"], '{"status":"ok","state":"idle"}\n'),
        (["signoff", "AgentPulse", "AGP-123"], ["/api/tasks/AgentPulse/AGP-123/signoff-progress"], '{"status":"running","ticket":"AGP-123"}\n'),
    ],
)
def test_d_all_allowed_reads_send_expected_gets_in_order_with_bearer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    case: tuple[list[str], list[str], str],
) -> None:
    argv, expected_paths, expected_snippet = case
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    with _RouteServer(_default_routes()) as srv:
        with caplog.at_level(logging.DEBUG):
            rc = ap_read.main(argv, base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 0 and out.err == ""
    assert expected_snippet in out.out
    assert len(out.out) <= MAX_OUTPUT_CHARS
    assert [req["path"] for req in srv.requests] == expected_paths
    assert all(req["method"] == "GET" and req["authorization"] == f"Bearer {FAKE_BEARER}" for req in srv.requests)
    if argv[0] == "overview":
        assert "/api/herdr/questions" not in [req["path"] for req in srv.requests]
    assert FAKE_BEARER not in out.out and FAKE_BEARER not in out.err and FAKE_BEARER not in caplog.text


def test_d_read_endpoints_parity_with_contract_status_set_and_port() -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    contract_get_paths: set[str] = set()
    if contract.get("method") == "GET":
        contract_get_paths.add(str(contract["endpoint"]))
    for entry in contract.get("additional_endpoints", []):
        if entry.get("method") == "GET":
            contract_get_paths.add(str(entry["path"]))

    actual_paths = {tpl for ep in READ_ENDPOINTS for tpl in ep.path_templates}
    assert actual_paths == {
        "/api/pulse",
        "/api/herdr/questions",
        "/api/daemon/status",
        "/api/terminal/agents",
        "/api/ai-switch",
        "/api/products/{id}",
        "/api/tasks/{repo_id}/{ticket}/signoff-progress",
    }
    for path in actual_paths:
        assert path in contract_get_paths, f"Ścieżka {path} nie istnieje jako GET w kontrakcie."
    assert set(TASK_STATUSES) == set(STATUS_TO_COLUMN.keys())
    assert ap_read.DEFAULT_API_PORT == DEFAULT_PORT


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["pulse"],
        ["product", "ekosystem"],
        ["tasks", "AgentPulse", "DONE"],
        ["tasks", "../x"],
        ["sprint", "ekosystem", "S-1;ls"],
        ["task", "AgentPulse"],
        ["overview", "extra"],
        ["signoff", "../x", "AGP-123"],
        ["signoff", "AgentPulse", "AGP-1;ls"],
        ["config"],
        ["signoff", "AgentPulse"],
        ["signoff", "AgentPulse", "agp-123"],
        ["sprint", "a" * 65],
    ],
)
def test_d_invalid_reads_return_code_2_without_http_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    argv: list[str],
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    with _RouteServer(_default_routes()) as srv:
        with caplog.at_level(logging.DEBUG):
            rc = ap_read.main(argv, base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 2 and srv.requests == [] and out.out == ""
    assert "overview" in out.err and "signoff <repo> <TICKET>" in out.err
    assert FAKE_BEARER not in out.out and FAKE_BEARER not in out.err and FAKE_BEARER not in caplog.text


@pytest.mark.parametrize(
    ("argv", "expected_err"),
    [
        (["tasks", "Nieznane"], "nieznane repozytorium 'Nieznane'; dostępne: AgentPulse"),
        (["task", "AgentPulse", "AGP-99999"], "nieznane zadanie 'AGP-99999'; dostępne: AGP-1, AGP-2"),
        (["sprint", "ekosystem", "S-99"], "nieznane Sprint 'S-99'; dostępne: S-07"),
    ],
)
def test_d_lookup_miss_returns_code_1_with_available_and_empty_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
    expected_err: str,
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    with _RouteServer(_default_routes()) as srv:
        rc = ap_read.main(argv, base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 1 and out.out == "" and expected_err in out.err


def test_d_second_request_http_error_in_overview_returns_code_1_without_stdout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    routes = _default_routes()
    routes["/api/terminal/agents"] = (503, f'{{"echo":"{FAKE_BEARER}"}}'.encode("utf-8"))
    with _RouteServer(routes) as srv:
        with caplog.at_level(logging.DEBUG):
            rc = ap_read.main(["overview"], base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 1 and out.out == "" and "503" in out.err
    assert [req["path"] for req in srv.requests] == ["/api/pulse", "/api/terminal/agents"]
    assert FAKE_BEARER not in out.out and FAKE_BEARER not in out.err and FAKE_BEARER not in caplog.text


def test_c_raw_reads_enforce_8000_char_limit_for_multiline_and_singleline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    multiline = "".join(f"wiersz-{i:03d}-" + ("z" * 88) + "\n" for i in range(200))
    singleline = "{" + ("a" * 19_998) + "}"
    routes = {
        "/api/daemon/status": (200, multiline.encode("utf-8")),
        "/api/ai-switch": (200, singleline.encode("utf-8")),
    }
    with _RouteServer(routes) as srv:
        assert ap_read.main(["daemon"], base_url=srv.base_url) == 0
        out_m = capsys.readouterr().out
        assert ap_read.main(["ai-switch"], base_url=srv.base_url) == 0
        out_s = capsys.readouterr().out

    assert len(out_m) <= MAX_OUTPUT_CHARS and "… obcięto " in out_m
    m_lines = out_m.splitlines()
    assert len(m_lines[-2]) == 99 and m_lines[-1].startswith("… obcięto ")
    assert len(out_s) <= MAX_OUTPUT_CHARS
    s_lines = out_s.splitlines()
    assert len(s_lines) == 2 and singleline.startswith(s_lines[0])
    assert s_lines[1] == f"… obcięto {len(singleline) - len(s_lines[0])} znaków — zawęź odczyt: overview, tasks, task, questions, sprint"


def test_d_missing_token_and_http_error_never_leak_bearer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, value=None)
    with _RouteServer(_default_routes()) as srv:
        rc_missing = ap_read.main(["overview"], base_url=srv.base_url)
    out_missing = capsys.readouterr()
    assert rc_missing == 1 and srv.requests == [] and out_missing.out == "" and out_missing.err.strip()

    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    routes = {"/api/daemon/status": (401, f'{{"error":"denied","echo":"{FAKE_BEARER}"}}'.encode("utf-8"))}
    with _RouteServer(routes) as srv:
        with caplog.at_level(logging.DEBUG):
            rc_401 = ap_read.main(["daemon"], base_url=srv.base_url)
    out_401 = capsys.readouterr()
    assert rc_401 == 1 and len(srv.requests) == 1 and out_401.out == "" and "401" in out_401.err
    assert FAKE_BEARER not in out_401.out and FAKE_BEARER not in out_401.err and FAKE_BEARER not in caplog.text


def test_d_script_ap_read_mode_and_subprocess_invalid_arg(tmp_path: Path) -> None:
    assert SCRIPT_PATH.is_file()
    assert stat.S_IMODE(SCRIPT_PATH.stat().st_mode) == 0o755 and os.access(SCRIPT_PATH, os.X_OK)
    if (REPO_ROOT / ".git").exists():
        ls = subprocess.run(["git", "ls-files", "-s", "--", "scripts/ap-read"], cwd=str(REPO_ROOT), capture_output=True, text=True, check=True)
        assert ls.stdout.startswith("100755 "), f"Oczekiwano trybu 100755 w indeksie gita, otrzymano: {ls.stdout!r}"

    env = {**os.environ, "AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}
    env.pop("PYTHONPATH", None)
    proc = subprocess.run([str(SCRIPT_PATH), "pulse"], cwd=str(tmp_path), env=env, capture_output=True, text=True, check=False, timeout=15.0)
    assert proc.returncode == 2 and proc.stdout == ""
    assert "overview" in proc.stderr and "signoff <repo> <TICKET>" in proc.stderr
