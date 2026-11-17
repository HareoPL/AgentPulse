"""Testy HTTP logowania i straży żądań serwera AgentPulse (D-19, AGP-104) — wyrocznie (a), (b) i (e).

Klient: `urllib.request.build_opener()` bez nagłówka `Authorization` dokładanego w `tests/conftest.py`.
Sekret: prawdziwy `load_or_create_token` w `.apcfg/instance_token` katalogu testu (zamiast stałego tokenu fikstury).
"""
from __future__ import annotations

import json
import logging
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Generator
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

import src.server as srv
from src.adapters.instance_token import load_or_create_token
from src.db import init_schema, open_db

OPENER = urllib.request.build_opener()
TIMEOUT_S = 10
EVIL_ORIGIN = "http://evil.example"


class LiveServer:
    """Serwer testowy na porcie dynamicznym z sekretem z pliku."""

    def __init__(self, repo_root: Path) -> None:
        db_file = repo_root / "session_api.db"
        conn = open_db(db_file)
        init_schema(conn)
        conn.close()
        web_dir = repo_root / "web"
        web_dir.mkdir(exist_ok=True)
        (web_dir / "index.html").write_text("<h1>AgentPulse</h1>", encoding="utf-8")
        self.server = srv.create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=repo_root)
        self.port = self.server.server_address[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.origin = self.url
        self.token = (repo_root / ".apcfg" / "instance_token").read_text(encoding="utf-8").strip()
        self.config_file = repo_root / ".apcfg" / "agentpulse.json"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=TIMEOUT_S)


@pytest.fixture
def live(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[LiveServer, None, None]:
    monkeypatch.setattr(srv, "load_or_create_token", load_or_create_token)
    (tmp_path / ".apcfg").mkdir()
    server = LiveServer(tmp_path)
    try:
        yield server
    finally:
        server.close()


def call(
    url: str, method: str = "GET", headers: dict[str, str] | None = None, body: Any = None, raw: bytes | None = None,
) -> tuple[int, Message, bytes]:
    data = raw if raw is not None else (json.dumps(body).encode("utf-8") if body is not None else None)
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with OPENER.open(req, timeout=TIMEOUT_S) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


def reason(body: bytes) -> str:
    return json.loads(body.decode("utf-8"))["reason"]


def login(live: LiveServer, secret: str | None = None) -> tuple[int, Message, bytes]:
    return call(f"{live.url}/api/session", "POST", {"Content-Type": "application/json"},
                {"token": live.token if secret is None else secret})


def session_cookie(live: LiveServer) -> str:
    status, headers, _ = login(live)
    assert status == 200
    return headers["Set-Cookie"].split(";", 1)[0]


def ws_handshake(live: LiveServer, extra_headers: str) -> str:
    with socket.create_connection(("127.0.0.1", live.port), timeout=TIMEOUT_S) as sock:
        request = (
            "GET /ws/terminal HTTP/1.1\r\n"
            f"Host: 127.0.0.1:{live.port}\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n"
            f"{extra_headers}\r\n"
        )
        sock.sendall(request.encode("utf-8"))
        chunks: list[bytes] = []
        while chunk := sock.recv(4096):
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8", errors="replace")


def test_a_pulse_without_cookie_and_token_is_401(live: LiveServer) -> None:
    status, headers, body = call(f"{live.url}/api/pulse")
    assert status == 401 and reason(body) == "unauthenticated"
    assert json.loads(body)["status"] == "error" and json.loads(body)["message"]
    assert headers.get("Access-Control-Allow-Origin") is None


def test_a_foreign_host_is_403_even_with_valid_bearer(live: LiveServer) -> None:
    status, _, body = call(f"{live.url}/api/pulse", headers={"Host": "evil.example",
                                                             "Authorization": f"Bearer {live.token}"})
    assert status == 403 and reason(body) == "forbidden_host"
    status, _, body = call(f"{live.url}/index.html", headers={"Host": "192.168.1.10:8765"})
    assert status == 403 and reason(body) == "forbidden_host"


def test_a_options_with_foreign_origin_is_204_without_cors_headers(live: LiveServer) -> None:
    status, headers, body = call(f"{live.url}/api/config", "OPTIONS", {"Origin": EVIL_ORIGIN,
                                                                         "Access-Control-Request-Method": "POST"})
    assert status == 204 and body == b""
    assert not [name for name in headers.keys() if name.lower().startswith("access-control-allow-")]


def test_a_websocket_with_foreign_origin_is_403_without_pty_session(
    live: LiveServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    pty = MagicMock()
    monkeypatch.setattr(srv, "handle_websocket", pty)
    cookie = session_cookie(live)
    response = ws_handshake(live, f"Cookie: {cookie}\r\nOrigin: {EVIL_ORIGIN}\r\n")
    assert response.startswith("HTTP/1.0 403") and "forbidden_origin" in response
    response = ws_handshake(live, f"Cookie: {cookie}\r\n")
    assert response.startswith("HTTP/1.0 403") and "forbidden_origin" in response
    assert not pty.called

    ws_handshake(live, f"Cookie: {cookie}\r\nOrigin: {live.origin}\r\n")
    assert pty.call_count == 1


def test_a_post_config_as_text_plain_is_415_and_file_unchanged(live: LiveServer) -> None:
    live.config_file.write_text('{"scan_interval_seconds": 30}\n', encoding="utf-8")
    cookie = session_cookie(live)
    status, _, body = call(f"{live.url}/api/config", "POST",
                           {"Cookie": cookie, "Origin": live.origin, "Content-Type": "text/plain"},
                           {"default_ai_tool": "claude"})
    assert status == 415 and reason(body) == "unsupported_media_type"
    assert live.config_file.read_text(encoding="utf-8") == '{"scan_interval_seconds": 30}\n'


def test_b_login_sets_strict_cookie_and_cookie_opens_api(live: LiveServer) -> None:
    status, headers, body = login(live)
    assert status == 200 and json.loads(body) == {"status": "ok"}
    cookie_header = headers["Set-Cookie"]
    name_value, *attributes = [part.strip() for part in cookie_header.split(";")]
    assert name_value.startswith("ap_session=") and len(name_value) > len("ap_session=") + 40
    assert {"HttpOnly", "Secure", "SameSite=Strict", "Path=/"} <= set(attributes)
    status, _, _ = call(f"{live.url}/api/pulse", headers={"Cookie": name_value})
    assert status == 200


def test_b_wrong_secret_is_401_and_logged_without_secret(live: LiveServer, caplog: pytest.LogCaptureFixture) -> None:
    wrong = "zly-sekret-fikcyjny-123"
    with caplog.at_level(logging.INFO, logger="agentpulse.security"):
        status, headers, body = login(live, wrong)
    assert status == 401 and reason(body) == "invalid_token"
    assert "Set-Cookie" not in headers
    records = [r for r in caplog.records if r.name == "agentpulse.security" and r.levelno == logging.WARNING]
    assert records and "invalid_token" in records[-1].getMessage()
    assert wrong not in caplog.text and live.token not in caplog.text


@pytest.mark.parametrize("raw", [b"", b"nie-json", b'{"token": 5}', b'["x"]', b'{"secret": "x"}'])
def test_b_malformed_login_body_is_invalid_token(live: LiveServer, raw: bytes) -> None:
    status, _, body = call(f"{live.url}/api/session", "POST", {"Content-Type": "application/json"}, raw=raw)
    assert status == 401 and reason(body) == "invalid_token"


def test_b_login_as_text_plain_is_415(live: LiveServer) -> None:
    status, _, body = call(f"{live.url}/api/session", "POST", {"Content-Type": "text/plain"}, {"token": live.token})
    assert status == 415 and reason(body) == "unsupported_media_type"


def test_b_logout_revokes_cookie(live: LiveServer, caplog: pytest.LogCaptureFixture) -> None:
    cookie = session_cookie(live)
    with caplog.at_level(logging.INFO, logger="agentpulse.security"):
        status, headers, body = call(f"{live.url}/api/session", "DELETE", {"Cookie": cookie, "Origin": live.origin})
    assert status == 200 and json.loads(body) == {"status": "ok"}
    assert "Max-Age=0" in headers["Set-Cookie"] and headers["Set-Cookie"].startswith("ap_session=;")
    assert cookie.split("=", 1)[1] not in caplog.text
    status, _, body = call(f"{live.url}/api/pulse", headers={"Cookie": cookie})
    assert status == 401 and reason(body) == "unauthenticated"


def test_b_cookie_only_post_without_origin_is_403(live: LiveServer) -> None:
    cookie = session_cookie(live)
    status, _, body = call(f"{live.url}/api/daemon/control", "POST",
                           {"Cookie": cookie, "Content-Type": "application/json"}, {"poll_interval_sec": 5})
    assert status == 403 and reason(body) == "forbidden_origin"
    status, _, body = call(f"{live.url}/api/daemon/control", "POST",
                           {"Cookie": cookie, "Content-Type": "application/json", "Origin": EVIL_ORIGIN},
                           {"poll_interval_sec": 5})
    assert status == 403 and reason(body) == "forbidden_origin"


def test_b_bearer_post_without_origin_is_200(live: LiveServer) -> None:
    status, _, body = call(f"{live.url}/api/config", "POST",
                           {"Authorization": f"Bearer {live.token}", "Content-Type": "application/json"},
                           {"scan_interval_seconds": 30})
    assert status == 200 and json.loads(body)["status"] == "ok"
    status, _, body = call(f"{live.url}/api/pulse", headers={"Authorization": "Bearer zly-fikcyjny"})
    assert status == 401 and reason(body) == "unauthenticated"


def test_e_secret_file_is_0600_stable_and_never_in_responses_or_logs(
    live: LiveServer, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    token_file = tmp_path / ".apcfg" / "instance_token"
    assert token_file.stat().st_mode & 0o777 == 0o600
    with caplog.at_level(logging.DEBUG):
        responses = [
            login(live),
            login(live, "zly"),
            call(f"{live.url}/api/pulse", headers={"Authorization": f"Bearer {live.token}"}),
            call(f"{live.url}/api/config", headers={"Authorization": f"Bearer {live.token}"}),
            call(f"{live.url}/api/pulse"),
        ]
        second = LiveServer(tmp_path)
        second.close()
    assert second.token == live.token
    for _, headers, body in responses:
        assert live.token not in body.decode("utf-8") and live.token not in str(headers)
    assert live.token not in caplog.text
