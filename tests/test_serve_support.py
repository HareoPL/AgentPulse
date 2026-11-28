"""Testy narzędzia `docker/serve_support.py` w podprocesie `python3` (AGP-135, Wyrocznia b).

Wyrocznia: specyfikacja `docs/tasks/AGP-135.md` (punkt 3 i Wyrocznia b).
"""
from __future__ import annotations

import ast
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SUPPORT_PY = REPO_ROOT / "docker" / "serve_support.py"


RECORD_FIELDS = ("kind", "rc", "ran", "attempts")


def _run_record(workspace: Path, *, stderr_file: Path, **fields: Any) -> subprocess.CompletedProcess[str]:
    """Uruchamia `serve_support.py record`; `fields` = `kind`, `rc`, `ran`, `attempts`."""
    env = {**os.environ, "AGENTPULSE_WORKSPACE_ROOT": str(workspace)}
    argv = [sys.executable, str(SUPPORT_PY), "record"]
    for name in RECORD_FIELDS:
        argv += [f"--{name}", str(fields[name])]
    return subprocess.run(
        [*argv, "--stderr", str(stderr_file)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


def _read_jsonl(workspace: Path) -> list[dict[str, Any]]:
    target = workspace / ".apcfg" / "server_restarts.jsonl"
    return [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines() if line.strip()]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_a_record_extracts_syntax_error_type_and_relative_location_without_message(tmp_path: Path) -> None:
    """`SyntaxError` z `/app/src/server.py:123` ⇒ `SyntaxError w src/server.py:123` bez treści komunikatu."""
    stderr_file = tmp_path / "err.log"
    stderr_file.write_text(
        'Traceback (most recent call last):\n'
        '  File "/app/src/server.py", line 123\n'
        '    def broken(:\n'
        '               ^\n'
        'SyntaxError: invalid syntax tajny-komunikat-123\n',
        encoding="utf-8",
    )
    res = _run_record(tmp_path, kind="failed_start", rc=1, ran=0.123, attempts=1, stderr_file=stderr_file)
    assert res.returncode == 0, res.stderr

    rows = _read_jsonl(tmp_path)
    assert len(rows) == 1
    row = rows[0]
    assert row["kind"] == "failed_start"
    assert row["rc"] == 1
    assert row["ran_s"] == 0.123
    assert row["attempts"] == 1
    assert row["ts"].endswith("Z")
    assert row["error"] == "SyntaxError w src/server.py:123"
    assert "invalid syntax" not in row["error"]
    assert "tajny-komunikat-123" not in row["error"]
    assert res.stdout.strip() == "SyntaxError w src/server.py:123"


def test_b_record_extracts_import_error_last_frame_no_exception_and_reload_null(tmp_path: Path) -> None:
    """`ImportError` w module ⇒ ścieżka modułu; brak wyjątku ⇒ `kod wyjścia 1`; `reload` ⇒ `null`."""
    err_import = tmp_path / "import.log"
    err_import.write_text(
        'Traceback (most recent call last):\n'
        '  File "/app/src/server.py", line 47, in <module>\n'
        '    from src.api.server_control import handle_server_reload\n'
        '  File "/app/src/api/server_control.py", line 19, in <module>\n'
        '    from src.domain.missing import nope\n'
        'ImportError: cannot import name "nope" (sekret)\n',
        encoding="utf-8",
    )
    err_plain = tmp_path / "plain.log"
    err_plain.write_text("zwykły log błędu bez śladu wyjątku\n", encoding="utf-8")

    assert _run_record(tmp_path, kind="failed_start", rc=1, ran=0.2, attempts=1, stderr_file=err_import).returncode == 0
    assert _run_record(tmp_path, kind="failed_start", rc=1, ran=0.2, attempts=2, stderr_file=err_plain).returncode == 0
    assert _run_record(tmp_path, kind="reload", rc=3, ran=15.0, attempts=0, stderr_file=err_import).returncode == 0

    rows = _read_jsonl(tmp_path)
    assert len(rows) == 3
    assert rows[0]["error"] == "ImportError w src/api/server_control.py:19"
    assert "sekret" not in rows[0]["error"]
    assert rows[1]["error"] == "kod wyjścia 1"
    assert rows[2]["error"] is None


def test_c_record_trims_jsonl_to_last_200_rows(tmp_path: Path) -> None:
    """205 zapisów ⇒ dokładnie 200 najnowszych wierszy w `server_restarts.jsonl`."""
    target = tmp_path / ".apcfg" / "server_restarts.jsonl"
    target.parent.mkdir(parents=True)
    seed_lines = [
        json.dumps({"ts": f"2026-11-24T10:00:{i % 60:02d}Z", "kind": "exit", "rc": 1, "ran_s": float(i), "attempts": i, "error": f"kod wyjścia {i}"})
        for i in range(1, 204)
    ]
    target.write_text("\n".join(seed_lines) + "\n", encoding="utf-8")

    stderr_file = tmp_path / "empty.log"
    stderr_file.write_text("", encoding="utf-8")
    for idx in (204, 205):
        res = _run_record(tmp_path, kind="exit", rc=idx, ran=float(idx), attempts=idx, stderr_file=stderr_file)
        assert res.returncode == 0, res.stderr

    rows = _read_jsonl(tmp_path)
    assert len(rows) == 200
    assert rows[0]["attempts"] == 6
    assert rows[-1]["attempts"] == 205
    assert rows[-1]["error"] == "kod wyjścia 205"


def test_d_record_write_failure_logs_stderr_and_exits_0(tmp_path: Path) -> None:
    """Błąd zapisu pliku (np. katalog pod ścieżką docelową) ⇒ komunikat na stderr i kod 0."""
    blocking_dir = tmp_path / ".apcfg" / "server_restarts.jsonl"
    blocking_dir.mkdir(parents=True)
    stderr_file = tmp_path / "err.log"
    stderr_file.write_text("SyntaxError: oops\n", encoding="utf-8")

    res = _run_record(tmp_path, kind="failed_start", rc=1, ran=0.1, attempts=1, stderr_file=stderr_file)
    assert res.returncode == 0
    assert res.stderr.strip() != ""


def _start_fallback(port: int, since: str, error: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable, str(SUPPORT_PY), "fallback",
            "--since", since,
            "--attempts", "5",
            "--error", error,
            "--port", str(port),
            "--host", "127.0.0.1",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _get_html_when_ready(port: int) -> tuple[int, dict[str, str], str]:
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        try:
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
            conn.request("GET", "/", headers={"Host": "obcy.host.example"})
            resp = conn.getresponse()
            result = (resp.status, dict(resp.getheaders()), resp.read().decode("utf-8"))
            conn.close()
            return result
        except OSError:
            time.sleep(0.05)
    raise AssertionError("Serwer strony awaryjnej nie otworzył portu w 5 s")


def _assert_html_page(status: int, headers: dict[str, str], body: str, since: str) -> None:
    assert status == 503
    assert headers.get("Retry-After") == "60"
    assert headers.get("Cache-Control") == "no-store"
    assert "text/html" in (headers.get("Content-Type") or "")
    assert "AgentPulse — serwer nie wstaje" in body
    assert since in body
    assert "5" in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in body
    assert "<script>" not in body
    assert "<form" not in body.lower()
    assert "Herdr i workerzy działają dalej, start serwera ponawiany co minutę" in body
    assert "docker logs agentpulse-appliance" in body


def _assert_json_503(port: int, method: str, path: str, expected: dict[str, Any]) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
    conn.request(method, path, headers={"Host": "obcy.host.example"})
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    assert resp.status == 503
    assert resp.getheader("Retry-After") == "60"
    assert resp.getheader("Cache-Control") == "no-store"
    assert "application/json" in (resp.getheader("Content-Type") or "")
    assert json.loads(raw) == expected
    conn.close()


def _assert_head_503(port: int) -> None:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2.0)
    conn.request("HEAD", "/api/pulse")
    head_resp = conn.getresponse()
    head_body = head_resp.read()
    assert head_resp.status == 503
    assert head_resp.getheader("Retry-After") == "60"
    assert head_resp.getheader("Cache-Control") == "no-store"
    assert head_body == b""
    conn.close()


def test_e_fallback_serves_503_html_and_json_with_headers_and_escaped_error() -> None:
    """Strona awaryjna: 503 HTML (escapowane `<script>`, bez D-19) i 503 JSON dla `/api/*`, nagłówki `Retry-After` i `Cache-Control`."""
    port = _free_port()
    since = "2026-11-24T15:00:00Z"
    injected_error = "SyntaxError w src/server.py:123 <script>alert(1)</script>"
    proc = _start_fallback(port, since, injected_error)
    try:
        html_status, html_headers, html_body = _get_html_when_ready(port)
        _assert_html_page(html_status, html_headers, html_body, since)
        expected = {"status": "server_down", "since": since, "attempts": 5, "error": injected_error}
        for method, path in (("GET", "/api/pulse"), ("POST", "/api/x")):
            _assert_json_503(port, method, path, expected)
        _assert_head_503(port)
    finally:
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=5.0)
        assert rc == 0


def test_f_serve_support_does_not_import_src() -> None:
    """`docker/serve_support.py` nie może importować `src` ani `src.*` (sprawdzenie AST)."""
    tree = ast.parse(SUPPORT_PY.read_text(encoding="utf-8"), filename=str(SUPPORT_PY))
    imported: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.append(node.module)
    forbidden = [name for name in imported if name == "src" or name.startswith("src.")]
    assert forbidden == [], f"docker/serve_support.py nie może importować src: {forbidden}"
