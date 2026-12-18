"""Testy API bramki scalenia, sesji człowieka, potwierdzenia i kontraktu pulse-api 1.52.0 (AGP-111, 9(viii)–(ix)).

Wyrocznia: kontrakt `contracts/pulse-api.json` 1.52.0, schemat `contracts/pulse-api.schema.json`,
specyfikacja `docs/tasks/AGP-111.md` (D4, D5, D8, pkt 7, 9(viii)–(ix)) oraz mutacje (8), (9), (12).
"""
from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.adapters.merge_gate_store import MergeGateStore, mode_config_path, read_repo_mode, write_repo_mode
from src.daemon import TaskDaemon
from src.db import init_schema, open_db, save_repository_scan
from src.domain.merge_gate import (
    MODE_BLOCK,
    MODE_OFF,
    MODE_WARN,
    REASON_FAILED,
    REASON_HUMAN_SESSION_REQUIRED,
    REASON_INVALID_MODE,
    REASON_NOT_CONFIRMABLE,
    REASON_OFF,
    REASON_REASON_REQUIRED,
    REASON_RUNNING,
    REASON_STALE,
    REASON_UNAVAILABLE,
    SIGNOFF_GATE_REASONS,
    VERDICT_CONFIRMED,
    VERDICT_FAIL,
    VERDICT_NEEDS_CONFIRMATION,
    VERDICT_PASS,
)
from src.ports.merge_gate import GateEnv, GateResult, GateSpec
from src.scanner import scan_repository
from src.server import create_server
from tests.conftest import TEST_INSTANCE_TOKEN

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
SIGNOFF_BODY = {
    "zmieniono": "zmiana",
    "zmierzono": "test",
    "nie_uruchomiono": "brak",
    "co_by_to_obaliło": "pad testu",
}


def _schema() -> dict[str, Any]:
    return json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


def _validator(def_name: str) -> dict[str, Any]:
    schema = _schema()
    return {"$ref": f"#/$defs/{def_name}", "$defs": schema["$defs"]}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True).stdout.strip()


def _raw_request(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any], dict[str, str]]:
    """Wysyła żądanie bez automatycznego `LocalBearerHandler` (używa własnego openera)."""
    opener = urllib.request.build_opener()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with opener.open(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8")), dict(resp.headers.items())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8")), dict(err.headers.items())


def _login_session(url: str) -> dict[str, str]:
    code, data, hdrs = _raw_request(f"{url}/api/session", method="POST", body={"token": TEST_INSTANCE_TOKEN})
    assert code == 200 and data["status"] == "ok"
    cookie = hdrs.get("Set-Cookie", "").split(";", 1)[0]
    assert cookie.startswith("ap_session=")
    return {"Cookie": cookie, "Origin": url}


class _StubHostExecutor:
    env: GateEnv = "host"

    def __init__(self, status: str = "fail") -> None:
        self.status = status
        self.block_ev: threading.Event | None = None
        self.started_ev: threading.Event | None = None

    def reset_cancel(self) -> None:
        pass

    def cancel(self) -> None:
        if self.block_ev is not None:
            self.block_ev.set()

    def run(self, spec: GateSpec, worktree: Path, sha: str) -> GateResult:
        if self.started_ev is not None:
            self.started_ev.set()
        if self.block_ev is not None:
            self.block_ev.wait(timeout=3.0)
        code = 0 if self.status == "pass" else 1
        return GateResult(spec.id, sha, self.status, code, 3, "OK" if code == 0 else "FAIL")  # type: ignore[arg-type]


def _setup_api_server(tmp_path: Path, executor: _StubHostExecutor | None = None) -> tuple[Any, threading.Thread, str, Path]:
    repo = tmp_path / "ApiRepo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "src").mkdir()
    (repo / "src" / "a.py").write_text("A = 1\n", encoding="utf-8")
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    (repo / "docs" / "plans" / "backlog.md").write_text("| `TST-010` | Test | `src/a.py` | **ZAPLANOWANY** |\n", encoding="utf-8")
    (repo / "docs" / "tasks" / "TST-010.md").write_text(
        "# TST-010 — API\n\n> **Rola:** python-backend-developer ➔ contract-fence-reviewer\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): init\n\nRefs: TST-010")
    _git(repo, "checkout", "-b", "feat/TST-010-api")
    (repo / "src" / "a.py").write_text("A = 2\n", encoding="utf-8")
    _git(repo, "add", "src/a.py")
    _git(repo, "commit", "-m", "feat: api\n\nRefs: TST-010")
    _git(repo, "checkout", "main")

    db_path = tmp_path / "agentpulse.db"
    conn = open_db(db_path)
    init_schema(conn)
    save_repository_scan(conn, scan_repository(repo))
    conn.close()
    daemon = TaskDaemon(target_repos=[repo], control_file=tmp_path / "daemon_control.json", dry_run=True)
    server = create_server("127.0.0.1", 0, db_path=db_path, repo_root=tmp_path, web_dir=tmp_path / "web", daemon=daemon)
    if executor is not None:
        server.merge_gate._executors["host"] = executor
        server.merge_gate.tmp_root = tmp_path / "gates-tmp"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_address[1]}", repo


def _teardown(server: Any, thread: threading.Thread) -> None:
    if getattr(server, "merge_gate", None) is not None:
        server.merge_gate.stop()
    server.shutdown()
    server.server_close()
    thread.join(timeout=3.0)


# --- (viii) Sesja człowieka, Bearer ⇒ 403, kody błędów, potwierdzenie, daemon/control i uszkodzony plik trybu ---

def test_viii_mode_run_bearer_403_and_daemon_control_isolation(tmp_path: Path) -> None:
    stub = _StubHostExecutor("fail")
    server, thread, url, repo = _setup_api_server(tmp_path, stub)
    bearer_hdr = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}"}
    try:
        human_hdr = _login_session(url)
        c, d, _ = _raw_request(f"{url}/api/merge-gate/NoSuchRepo/TST-010", headers=bearer_hdr)
        assert c == 404 and d["reason"] == "not_found"
        jsonschema.validate(d, _validator("merge_gate_error_response"))
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-999", headers=bearer_hdr)
        assert c == 404 and d["reason"] == "not_found"

        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010", headers=bearer_hdr)
        assert c == 200 and d["verdict"] == "off"
        jsonschema.validate(d, _validator("merge_gate_response"))
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/run", method="POST", body={}, headers=bearer_hdr)
        assert c == 409 and d["reason"] == REASON_OFF
        jsonschema.validate(d, _validator("merge_gate_error_response"))

        # Bearer ⇒ 403 human_session_required w mode bez zapisu
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/mode", method="POST", body={"mode": MODE_BLOCK}, headers=bearer_hdr)
        assert c == 403 and d["reason"] == REASON_HUMAN_SESSION_REQUIRED
        assert read_repo_mode(repo.name, tmp_path) == MODE_OFF

        # Sesja człowieka: 400 invalid_mode, potem 200 block
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/mode", method="POST", body={"mode": "bogus"}, headers=human_hdr)
        assert c == 400 and d["reason"] == REASON_INVALID_MODE
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/mode", method="POST", body={"mode": MODE_BLOCK}, headers=human_hdr)
        assert c == 200 and d == {"status": "ok", "repo": repo.name, "mode": MODE_BLOCK}
        jsonschema.validate(d, _validator("merge_gate_mode_response"))

        # POST /api/daemon/control z ładunkiem GUI nie zmienia trybu bramki
        gui_payload = {"mode": "manual", "repositories": {repo.name: {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 2}}}
        c, _, _ = _raw_request(f"{url}/api/daemon/control", method="POST", body=gui_payload, headers=human_hdr)
        assert c == 200 and read_repo_mode(repo.name, tmp_path) == MODE_BLOCK

        # Przebieg w toku ⇒ 409 merge_gate_running na drugie /run
        stub.started_ev, stub.block_ev = threading.Event(), threading.Event()
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/run", method="POST", body={}, headers=bearer_hdr)
        assert c == 202
        jsonschema.validate(d, _validator("merge_gate_response"))
        assert stub.started_ev.wait(timeout=5.0)
        c2, d2, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/run", method="POST", body={}, headers=bearer_hdr)
        assert c2 == 409 and d2["reason"] == REASON_RUNNING
        stub.block_ev.set()
        assert server.merge_gate.wait_idle(10.0)
    finally:
        _teardown(server, thread)


def test_viii_confirm_session_validation_fence_empty_reason_and_new_commit_invalidates(tmp_path: Path) -> None:
    stub = _StubHostExecutor("fail")
    server, thread, url, repo = _setup_api_server(tmp_path, stub)
    bearer_hdr = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}"}
    try:
        human_hdr = _login_session(url)
        head = _git(repo, "rev-parse", "feat/TST-010-api")
        write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
        c, _, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/run", method="POST", body={}, headers=bearer_hdr)
        assert c == 202 and server.merge_gate.wait_idle(10.0)

        # Bearer ⇒ 403 w confirm bez zapisu
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/confirm", method="POST", body={"head": head, "reason": "powod ponad 10 znakow"}, headers=bearer_hdr)
        assert c == 403 and d["reason"] == REASON_HUMAN_SESSION_REQUIRED
        c, d_get, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010", headers=bearer_hdr)
        assert c == 200 and d_get["verdict"] == VERDICT_FAIL and d_get["confirmation"] is None

        # Sesja człowieka: zły head ⇒ 409 stale; krótki powód ⇒ 400 reason_required; poprawny ⇒ 200 confirmed; drugie ⇒ 409 not_confirmable
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/confirm", method="POST", body={"head": "0" * 40, "reason": "powod ponad 10 znakow"}, headers=human_hdr)
        assert c == 409 and d["reason"] == REASON_STALE
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/confirm", method="POST", body={"head": head, "reason": "   krotki   "}, headers=human_hdr)
        assert c == 400 and d["reason"] == REASON_REASON_REQUIRED
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/confirm", method="POST", body={"head": head, "reason": "Akceptuje znany blad hooka"}, headers=human_hdr)
        assert c == 200 and d["verdict"] == VERDICT_CONFIRMED
        jsonschema.validate(d, _validator("merge_gate_response"))
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/confirm", method="POST", body={"head": head, "reason": "drugie potwierdzenie"}, headers=human_hdr)
        assert c == 409 and d["reason"] == REASON_NOT_CONFIRMABLE

        # Nowy commit + nowy czerwony przebieg po potwierdzeniu ⇒ odbiór zablokowany merge_gate_failed!
        _git(repo, "checkout", "feat/TST-010-api")
        (repo / "src" / "a.py").write_text("A = 3\n", encoding="utf-8")
        _git(repo, "add", "src/a.py")
        _git(repo, "commit", "-m", "feat: next commit\n\nRefs: TST-010")
        _git(repo, "checkout", "main")
        c, _, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/run", method="POST", body={}, headers=bearer_hdr)
        assert c == 202 and server.merge_gate.wait_idle(10.0)
        c, d, _ = _raw_request(f"{url}/api/tasks/{repo.name}/TST-010/signoff", method="POST", body=SIGNOFF_BODY, headers=human_hdr)
        assert c == 409 and d["reason"] == REASON_FAILED
    finally:
        _teardown(server, thread)


def test_viii_fence_confirm_corrupt_mode_file_and_db_503(tmp_path: Path) -> None:
    stub = _StubHostExecutor("pass")
    server, thread, url, repo = _setup_api_server(tmp_path, stub)
    bearer_hdr = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}"}
    try:
        human_hdr = _login_session(url)
        write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
        (repo / "docs" / "tasks" / "TST-010.md").write_text(
            "# TST-010 — API v2\n\n> **Rola:** python-backend-developer ➔ contract-fence-reviewer\n\n"
            "## Dozwolone ścieżki\n- `src/a\\.py`\n- `src/b\\.py`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n",
            encoding="utf-8",
        )
        _git(repo, "add", "docs/tasks/TST-010.md")
        _git(repo, "commit", "-m", "docs(tasks): update fence\n\nRefs: TST-010")
        c, _, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/run", method="POST", body={}, headers=bearer_hdr)
        assert c == 202 and server.merge_gate.wait_idle(10.0)
        new_head = _git(repo, "rev-parse", "feat/TST-010-api")
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010", headers=bearer_hdr)
        assert c == 200 and d["verdict"] == VERDICT_NEEDS_CONFIRMATION and d["fence_diff"]
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010/confirm", method="POST", body={"head": new_head, "reason": ""}, headers=human_hdr)
        assert c == 200 and d["verdict"] == VERDICT_CONFIRMED

        # Nieczytelny plik trybu ⇒ block, a po POST .../mode znów czytelny
        mode_config_path(tmp_path).write_text("{{{broken", encoding="utf-8")
        assert read_repo_mode(repo.name, tmp_path) == MODE_BLOCK
        c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/mode", method="POST", body={"mode": MODE_WARN}, headers=human_hdr)
        assert c == 200 and d["mode"] == MODE_WARN and read_repo_mode(repo.name, tmp_path) == MODE_WARN

        # Błąd SQLite ⇒ 503 merge_gate_unavailable we wszystkich trasach zadania
        bad_db = tmp_path / "broken.db"
        bad_db.write_bytes(b"not sqlite")
        server.merge_gate.store = MergeGateStore(bad_db)
        for m, suffix, bdy in (("GET", "", None), ("POST", "/run", {}), ("POST", "/confirm", {"head": new_head, "reason": "ok"})):
            c, d, _ = _raw_request(f"{url}/api/merge-gate/{repo.name}/TST-010{suffix}", method=m, body=bdy, headers=human_hdr)
            assert c == 503 and d["reason"] == REASON_UNAVAILABLE
            jsonschema.validate(d, _validator("merge_gate_error_response"))
    finally:
        _teardown(server, thread)


# --- (ix) Kontrakt pulse-api 1.52.0 i parzystość powodów ---

def test_ix_contract_1_52_0_and_reasons_parity() -> None:
    schema = _schema()
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=contract, schema=schema)
    assert contract["version"] == "1.53.0"

    defs = schema["$defs"]
    for def_name in (
        "merge_gate_response", "merge_gate_confirm_request", "merge_gate_mode_request",
        "merge_gate_mode_response", "merge_gate_error_response",
    ):
        assert def_name in defs, f"Brak $defs/{def_name}"

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    for key in (
        ("/api/merge-gate/{repo_id}/{ticket}", "GET"),
        ("/api/merge-gate/{repo_id}/{ticket}/run", "POST"),
        ("/api/merge-gate/{repo_id}/{ticket}/confirm", "POST"),
        ("/api/merge-gate/{repo_id}/mode", "POST"),
        ("/api/merge-gate/{repo_id}/mode", "GET"),
    ):
        assert key in endpoints, f"Brak endpointu {key}"
        ep = endpoints[key]
        resp_schema_name = ep["response"]["schema_ref"].split("/")[-1]
        jsonschema.validate(ep["response"]["example"], _validator(resp_schema_name))
        for err in ep["response"].get("error_responses", {}).values():
            jsonschema.validate(err["example"], _validator("merge_gate_error_response"))

    signoff_409 = endpoints[("/api/tasks/{repo_id}/{ticket}/signoff", "POST")]["response"]["error_responses"]["409"]["reasons"]
    signoff_enum = defs["signoff_error_response"]["properties"]["reason"]["enum"]
    for reason in SIGNOFF_GATE_REASONS:
        assert reason in signoff_409 and reason in signoff_enum

    api_error_enum = set(defs["merge_gate_error_response"]["properties"]["reason"]["enum"])
    documented_api_reasons = {
        r
        for key in (
            ("/api/merge-gate/{repo_id}/{ticket}", "GET"),
            ("/api/merge-gate/{repo_id}/{ticket}/run", "POST"),
            ("/api/merge-gate/{repo_id}/{ticket}/confirm", "POST"),
            ("/api/merge-gate/{repo_id}/mode", "POST"),
            ("/api/merge-gate/{repo_id}/mode", "GET"),
        )
        for err in endpoints[key]["response"].get("error_responses", {}).values()
        for r in err.get("reasons", [])
    }
    assert documented_api_reasons == api_error_enum
    assert VERDICT_PASS in defs["merge_gate_response"]["properties"]["verdict"]["enum"]
