"""`POST /api/server/restarts/ack` i normalizacja potwierdzeń restartów (AGP-161; AGP-098: podział `tests/test_server_control.py`).

Serwer testowy, atrapy i pomocniki zostają w `tests/test_server_control.py`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import src.api.server_control as server_control_mod
from src.adapters.server_restarts import read_restarts_ack, RESTARTS_ACK_FILENAME, write_restarts_ack
from src.domain.server_reload import (
    is_blocked_during_reload,
    normalize_ack_ts,
    REASON_INVALID_ACK_TS,
    REASON_RELOAD_PENDING,
    SERVER_RESTARTS_ACK_PATH,
)
from tests.test_server_control import _http_request, _raw_http_request
from tests.test_server_control import control_server  # noqa: F401,F811  fixture serwera z pliku oryginalnego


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
