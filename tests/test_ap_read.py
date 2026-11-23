"""Testy AGP-123 (Wyrocznia c): nakładka odczytu `src/api/ap_read.py` i skrypt `scripts/ap-read`.

Wyrocznia: kontrakt `contracts/pulse-api.json` 1.30.0 (wyłącznie odczyty GET z zamkniętej listy),
`src.server.DEFAULT_PORT` oraz lokalny serwer HTTP w pamięci na wolnym porcie z fikcyjnym sekretem
różnym od `TEST_INSTANCE_TOKEN` (brak użycia globalnego openera `urllib` z `tests/conftest.py`).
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
from src.server import DEFAULT_PORT
from tests.conftest import TEST_INSTANCE_TOKEN

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = REPO_ROOT / "contracts" / "pulse-api.json"
SCRIPT_PATH = REPO_ROOT / "scripts" / "ap-read"
FAKE_BEARER = "fikcyjny-klucz-ap-read-AGP-123"
assert FAKE_BEARER != TEST_INSTANCE_TOKEN


class _CaptureServer:
    """Lokalna atrapa serwera HTTP na wolnym porcie zapisująca otrzymane żądania."""

    def __init__(self, status_code: int = 200, body: bytes = b'{"status":"ok"}\n') -> None:
        self.status_code = status_code
        self.body = body
        self.requests: list[dict[str, Any]] = []
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                parent.requests.append({
                    "method": "GET",
                    "path": self.path,
                    "authorization": self.headers.get("Authorization"),
                })
                self.send_response(parent.status_code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(parent.body)))
                self.end_headers()
                self.wfile.write(parent.body)

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self._httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _CaptureServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5.0)


def _prepare_ws_with_bearer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None = FAKE_BEARER) -> Path:
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True)
    if value is not None:
        (ws / ".apcfg" / "instance_token").write_text(f"{value}\n", encoding="utf-8")
    monkeypatch.setattr(herdr_ops, "get_workspace_root", lambda: ws)
    return ws


@pytest.mark.parametrize(
    ("argv", "expected_path"),
    [
        (["pulse"], "/api/pulse"),
        (["questions"], "/api/herdr/questions"),
        (["daemon"], "/api/daemon/status"),
        (["agents"], "/api/terminal/agents"),
        (["ai-switch"], "/api/ai-switch"),
        (["product", "ekosystem"], "/api/products/ekosystem"),
        (["signoff", "AgentPulse", "AGP-123"], "/api/tasks/AgentPulse/AGP-123/signoff-progress"),
    ],
)
def test_c_all_allowed_reads_send_single_get_with_file_bearer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    argv: list[str],
    expected_path: str,
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    raw_body = f'{{"endpoint":"{expected_path}","ok":true}}\n'.encode("utf-8")
    with _CaptureServer(status_code=200, body=raw_body) as srv:
        with caplog.at_level(logging.DEBUG):
            rc = ap_read.main(argv, base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 0
    assert out.out == raw_body.decode("utf-8")
    assert out.err == ""
    assert len(srv.requests) == 1
    assert srv.requests[0] == {
        "method": "GET",
        "path": expected_path,
        "authorization": f"Bearer {FAKE_BEARER}",
    }
    assert FAKE_BEARER not in out.out
    assert FAKE_BEARER not in out.err
    assert FAKE_BEARER not in caplog.text


def test_c_read_endpoints_parity_with_pulse_contract_and_port() -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    contract_get_paths: set[str] = set()
    if contract.get("method") == "GET":
        contract_get_paths.add(str(contract["endpoint"]))
    for entry in contract.get("additional_endpoints", []):
        if entry.get("method") == "GET":
            contract_get_paths.add(str(entry["path"]))

    expected_paths = {
        "/api/pulse",
        "/api/herdr/questions",
        "/api/daemon/status",
        "/api/terminal/agents",
        "/api/ai-switch",
        "/api/products/{id}",
        "/api/tasks/{repo_id}/{ticket}/signoff-progress",
    }
    actual_paths = {ep.path_template for ep in READ_ENDPOINTS}
    assert actual_paths == expected_paths
    for ep in READ_ENDPOINTS:
        assert ep.path_template in contract_get_paths, f"Ścieżka {ep.path_template} nie istnieje jako GET w kontrakcie."
    assert ap_read.DEFAULT_API_PORT == DEFAULT_PORT


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["product", "../x"],
        ["signoff", "../x", "AGP-123"],
        ["signoff", "AgentPulse", "AGP-1;ls"],
        ["config"],
        ["task", "AgentPulse", "AGP-1"],
        ["pulse", "extra"],
        ["product"],
        ["signoff", "AgentPulse"],
        ["signoff", "AgentPulse", "agp-123"],
        ["product", "a" * 65],
    ],
)
def test_c_invalid_reads_return_code_2_without_http_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    argv: list[str],
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    with _CaptureServer() as srv:
        with caplog.at_level(logging.DEBUG):
            rc = ap_read.main(argv, base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 2
    assert srv.requests == []
    assert out.out == ""
    assert "pulse" in out.err and "signoff <repo> <TICKET>" in out.err
    assert FAKE_BEARER not in out.out
    assert FAKE_BEARER not in out.err
    assert FAKE_BEARER not in caplog.text


def test_c_missing_token_returns_code_1_without_http_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, value=None)
    with _CaptureServer() as srv:
        rc = ap_read.main(["pulse"], base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 1
    assert srv.requests == []
    assert out.out == ""
    assert out.err.strip() != ""


def test_c_http_error_returns_code_1_and_never_leaks_bearer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    body_with_echo = f'{{"error":"denied","echo":"{FAKE_BEARER}"}}'.encode("utf-8")
    with _CaptureServer(status_code=401, body=body_with_echo) as srv:
        with caplog.at_level(logging.DEBUG):
            rc = ap_read.main(["pulse"], base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 1
    assert len(srv.requests) == 1
    assert out.out == ""
    assert "401" in out.err
    assert FAKE_BEARER not in out.out
    assert FAKE_BEARER not in out.err
    assert FAKE_BEARER not in caplog.text


def test_c_script_ap_read_mode_and_subprocess_invalid_arg(tmp_path: Path) -> None:
    assert SCRIPT_PATH.is_file()
    mode = stat.S_IMODE(SCRIPT_PATH.stat().st_mode)
    assert mode == 0o755
    assert os.access(SCRIPT_PATH, os.X_OK)

    if (REPO_ROOT / ".git").exists():
        ls = subprocess.run(
            ["git", "ls-files", "-s", "--", "scripts/ap-read"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=True,
        )
        assert ls.stdout.startswith("100755 "), f"Oczekiwano trybu 100755 w indeksie gita, otrzymano: {ls.stdout!r}"

    env = {**os.environ, "AGENTPULSE_WORKSPACE_ROOT": str(tmp_path)}
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(
        [str(SCRIPT_PATH), "config"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15.0,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "pulse" in proc.stderr and "signoff <repo> <TICKET>" in proc.stderr
