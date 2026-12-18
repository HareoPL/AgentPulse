"""Testy odczytu trybu bramki scalenia `GET /api/merge-gate/{repo_id}/mode` (AGP-239, D1, Wyrocznia a).

Wyrocznia: specyfikacja `docs/tasks/AGP-239.md` (D1, „Zachowanie po zmianie” 1), kontrakt `contracts/pulse-api.json`
1.52.0 i `$defs/merge_gate_mode_response` / `$defs/merge_gate_error_response` z `contracts/pulse-api.schema.json`
oraz reguły pliku trybów z `AGP-111` p. 6 (brak pliku albo wpisu ⇒ `off`, plik nieczytelny ⇒ `block`).
Plik trybów test pisze sam (`json.dumps`), więc oczekiwany tryb nie pochodzi z kodu, który odczyt wykonuje.
"""
from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from collections.abc import Generator
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.adapters.merge_gate_store import mode_config_path
from src.db import init_schema, open_db, save_repository_scan
from src.scanner import scan_repository
from src.server import create_server
from tests.conftest import TEST_INSTANCE_TOKEN

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
REPO_NAME = "ModeRepo"
TICKET = "TST-020"
BEARER = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}"}
REQUEST_TIMEOUT_S = 15


def _validate(payload: dict[str, Any], def_name: str) -> None:
    defs = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))["$defs"]
    jsonschema.validate(payload, {"$ref": f"#/$defs/{def_name}", "$defs": defs})


def _request(url: str, *, method: str = "GET", body: dict[str, Any] | None = None,
             headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any], dict[str, str]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.build_opener().open(req, timeout=REQUEST_TIMEOUT_S) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers.items())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8")), dict(err.headers.items())


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)


def _make_repo(tmp_path: Path) -> Path:
    repo = tmp_path / REPO_NAME
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    (repo / "docs" / "plans" / "backlog.md").write_text(
        f"| `{TICKET}` | Test | `src/a.py` | **ZAPLANOWANY** |\n", encoding="utf-8")
    (repo / "docs" / "tasks" / f"{TICKET}.md").write_text(
        f"# {TICKET} — tryb\n\n> **Rola:** ui-developer\n\n## Dozwolone ścieżki\n- `src/a\\.py`\n", encoding="utf-8")
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): init\n\nRefs: {TICKET}")
    return repo


@pytest.fixture
def server_url(tmp_path: Path) -> Generator[str, None, None]:
    repo = _make_repo(tmp_path)
    db_path = tmp_path / "agentpulse.db"
    conn = open_db(db_path)
    init_schema(conn)
    save_repository_scan(conn, scan_repository(repo))
    conn.close()
    server = create_server("127.0.0.1", 0, db_path=db_path, repo_root=tmp_path, web_dir=tmp_path / "web")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        if getattr(server, "merge_gate", None) is not None:
            server.merge_gate.stop()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3.0)


def _write_modes(tmp_path: Path, repositories: dict[str, str]) -> None:
    path = mode_config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"repositories": repositories}), encoding="utf-8")


def _get_mode(url: str, repo: str = REPO_NAME, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    code, data, _ = _request(f"{url}/api/merge-gate/{repo}/mode", headers=BEARER if headers is None else headers)
    return code, data


@pytest.mark.parametrize("mode", ["off", "warn", "block"])
def test_mode_from_file_with_bearer(server_url: str, tmp_path: Path, mode: str) -> None:
    _write_modes(tmp_path, {REPO_NAME: mode, "InneRepo": "block" if mode != "block" else "off"})
    code, data = _get_mode(server_url)
    assert code == 200
    assert data == {"status": "ok", "repo": REPO_NAME, "mode": mode}
    _validate(data, "merge_gate_mode_response")


def test_missing_file_is_off(server_url: str, tmp_path: Path) -> None:
    assert not mode_config_path(tmp_path).exists()
    code, data = _get_mode(server_url)
    assert code == 200 and data == {"status": "ok", "repo": REPO_NAME, "mode": "off"}
    _validate(data, "merge_gate_mode_response")


def test_missing_repo_entry_is_off(server_url: str, tmp_path: Path) -> None:
    _write_modes(tmp_path, {"InneRepo": "block"})
    code, data = _get_mode(server_url)
    assert code == 200 and data["mode"] == "off"


def test_unreadable_file_is_block(server_url: str, tmp_path: Path) -> None:
    path = mode_config_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ to nie jest JSON", encoding="utf-8")
    code, data = _get_mode(server_url)
    assert code == 200 and data == {"status": "ok", "repo": REPO_NAME, "mode": "block"}
    _validate(data, "merge_gate_mode_response")


def test_unknown_repo_is_404_not_found(server_url: str) -> None:
    code, data = _get_mode(server_url, repo="NieznaneRepo")
    assert code == 404 and data["status"] == "error" and data["reason"] == "not_found"
    assert "NieznaneRepo" in data["message"]
    _validate(data, "merge_gate_error_response")


def test_browser_session_also_reads_mode(server_url: str, tmp_path: Path) -> None:
    _write_modes(tmp_path, {REPO_NAME: "warn"})
    code, data, hdrs = _request(f"{server_url}/api/session", method="POST", body={"token": TEST_INSTANCE_TOKEN})
    assert code == 200 and data["status"] == "ok"
    cookie = hdrs.get("Set-Cookie", "").split(";", 1)[0]
    assert cookie.startswith("ap_session=")
    code, data = _get_mode(server_url, headers={"Cookie": cookie})
    assert code == 200 and data == {"status": "ok", "repo": REPO_NAME, "mode": "warn"}


def test_without_credentials_is_refused(server_url: str) -> None:
    code, _ = _get_mode(server_url, headers={})
    assert code == 401


def test_task_status_route_unchanged(server_url: str, tmp_path: Path) -> None:
    _write_modes(tmp_path, {REPO_NAME: "warn"})
    code, data, _ = _request(f"{server_url}/api/merge-gate/{REPO_NAME}/{TICKET}", headers=BEARER)
    assert code == 200 and data["ticket"] == TICKET and data["mode"] == "warn"
    _validate(data, "merge_gate_response")
    code, data, _ = _request(f"{server_url}/api/merge-gate/{REPO_NAME}/TST-999", headers=BEARER)
    assert code == 404 and data["reason"] == "not_found"
