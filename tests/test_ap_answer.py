"""Testy AGP-185 (Wyrocznia a): nakładka `src/api/ap_answer.py` i `scripts/ap-answer`.

Wyrocznia: płot `docs/tasks/AGP-185.md` („Zachowanie po zmianie” pkt 6), kontrakt `POST /api/supervisor/answers`
(`contracts/pulse-api.json` `1.43.0`) oraz lokalna atrapa serwera HTTP z sekretem różnym od `TEST_INSTANCE_TOKEN`.
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from src.api import ap_answer
from tests.test_ap_read import _prepare_ws_with_bearer

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "ap-answer"
FAKE_BEARER = "fikcyjny-klucz-ap-answer-AGP-185"
QID = "q-AGP-900-a1b2c3"
CIT = "repo/docs/plan.md#Zakres"


class _PostServer:
    """Atrapa serwera: każde `POST` zapisane z nagłówkami i ciałem, odpowiedź stała."""

    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        self.requests: list[dict[str, Any]] = []
        parent = self
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
                parent.requests.append({
                    "path": self.path, "authorization": self.headers.get("Authorization"),
                    "content_type": self.headers.get("Content-Type"), "body": json.loads(raw.decode("utf-8")),
                })
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: Any) -> None:
                return None

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _PostServer:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5.0)


@pytest.fixture()
def bearer_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Przestrzeń robocza z fikcyjnym sekretem instancji; `get_workspace_root` wskazuje na nią."""
    return _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)


@pytest.mark.parametrize(("argv", "body"), [
    (["answer", QID, CIT, "Tak, także manual."],
     {"action": "answer", "question_id": QID, "citation": CIT, "answer": "Tak, także manual."}),
    (["escalate", QID, "B", "A) Tak", "B) Nie", "C) Później"],
     {"action": "escalate", "question_id": QID, "recommended": "B", "options": ["A) Tak", "B) Nie", "C) Później"]}),
])
def test_a_one_post_with_bearer_and_one_line_on_stdout(
    bearer_ws: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
    argv: list[str], body: dict[str, Any],
) -> None:
    caplog.set_level(logging.DEBUG)
    with _PostServer(200, {"status": "ok", "delivered": True}) as srv:
        rc = ap_answer.main(argv, base_url=srv.base_url)
    out = capsys.readouterr()
    assert rc == 0 and out.err == ""
    assert out.out.count("\n") == 1 and out.out.strip()
    assert srv.requests == [{"path": "/api/supervisor/answers", "authorization": f"Bearer {FAKE_BEARER}",
                             "content_type": "application/json", "body": body}]
    assert FAKE_BEARER not in out.out + out.err + caplog.text


@pytest.mark.parametrize(("status", "payload", "needle"), [
    (400, {"status": "error", "reason": "citation_heading_not_found", "message": "Plik cytatu nie ma\nnagłówka."},
     "citation_heading_not_found: Plik cytatu nie ma nagłówka."),
    (200, {"status": "warning", "delivered": False, "message": "Odpowiedź niedostarczona."}, "Odpowiedź niedostarczona."),
    (502, {"zepsute": True}, "HTTP 502"),
])
def test_a_refusal_or_warning_exit_1_one_line_on_stderr(
    bearer_ws: Path, capsys: pytest.CaptureFixture[str], status: int, payload: dict[str, Any], needle: str,
) -> None:
    with _PostServer(status, payload) as srv:
        rc = ap_answer.main(["answer", QID, CIT, "Tak"], base_url=srv.base_url)
    out = capsys.readouterr()
    assert rc == 1 and out.out == "" and len(srv.requests) == 1
    assert out.err.count("\n") == 1 and needle in out.err and FAKE_BEARER not in out.err


@pytest.mark.parametrize("argv", [
    [], ["answer", QID, CIT], ["answer", QID, CIT, "Tak", "&&", "ls"], ["answer", "q-1", CIT, "Tak"],
    ["escalate", QID, "D", "A) a", "B) b"], ["escalate", QID, "A", "A) a"], ["read", "overview"],
])
def test_a_bad_shape_exit_2_without_request(bearer_ws: Path, capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    with _PostServer(200, {"status": "ok"}) as srv:
        rc = ap_answer.main(argv, base_url=srv.base_url)
    out = capsys.readouterr()
    assert rc == 2 and srv.requests == [] and out.out == ""
    assert out.err.startswith("Użycie: ap-answer answer")


def test_a_missing_secret_exit_1_without_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, None)
    with _PostServer(200, {"status": "ok"}) as srv:
        rc = ap_answer.main(["answer", QID, CIT, "Tak"], base_url=srv.base_url)
    assert rc == 1 and srv.requests == [] and "Brak sekretu" in capsys.readouterr().err


def test_a_non_local_address_refused(capsys: pytest.CaptureFixture[str]) -> None:
    assert ap_answer.main(["answer", QID, CIT, "Tak"], base_url="http://example.com:80") == 1
    assert "lokalny adres" in capsys.readouterr().err


def test_a_script_is_executable_and_runs_module() -> None:
    assert os.access(SCRIPT_PATH, os.X_OK)
    assert "python3 -m src.api.ap_answer" in SCRIPT_PATH.read_text(encoding="utf-8")
    proc = subprocess.run([str(SCRIPT_PATH), "answer", QID, CIT, "Tak", "&&", "ls"],
                          capture_output=True, text=True, timeout=60, check=False)
    assert proc.returncode == 2 and proc.stdout == "" and "Użycie:" in proc.stderr
