"""Endpointy HTTP strażnika zasobów: puls, sprzątanie sierot, konfiguracja (AGP-098: podział `tests/test_runtime_guard.py`).

Serwer testowy, atrapy i pomocniki zostają w `tests/test_runtime_guard.py`.
"""
from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.api.runtime_guard import GUARD_CLEANUP_ORPHANS_PATH, RuntimeGuardDeps, RuntimeGuardService
from src.api.session_api import SESSION_COOKIE
from src.domain.runtime_guard import MIB
from tests.test_runtime_guard import (
    _cg,
    _FakeCgroup,
    _FakeDiskReader,
    _FakeProcTable,
    _proc,
    _raw_request,
    _schema_validator,
    NOW,
)
from tests.test_runtime_guard import guard_http_server  # noqa: F401,F811  fixture serwera z pliku oryginalnego


def test_e_pulse_exposes_runtime_health_with_stable_etag_304(guard_http_server: dict[str, Any]) -> None:
    """Wyrocznia (e1): `GET /api/pulse` zwraca `runtime_health` zgodne ze schematem i stabilny `ETag` (`304`)."""
    port = guard_http_server["port"]
    auth = {"Authorization": f"Bearer {guard_http_server['server'].instance_token}"}
    st1, h1, data1 = _raw_request(port, "GET", "/api/pulse", headers=auth)
    assert st1 == 200 and data1 is not None and data1["runtime_health"] is not None
    jsonschema.validate(instance=data1, schema=_schema_validator())
    etag = h1["etag"]

    st2, h2, data2 = _raw_request(port, "GET", "/api/pulse", headers={**auth, "If-None-Match": etag})
    assert st2 == 304 and data2 is None and h2["etag"] == etag


def test_e_cleanup_orphans_d19_reload_pending_and_success(guard_http_server: dict[str, Any]) -> None:
    """Wyrocznia (e2): `POST /api/guard/cleanup-orphans` ⇒ 401 bez sesji, 403 obcy Origin, 409 reload_pending, 200 sukces."""
    port = guard_http_server["port"]
    srv = guard_http_server["server"]

    st_401, _, body_401 = _raw_request(port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={})
    assert st_401 == 401 and body_401 and body_401["reason"] == "unauthenticated"

    sid = srv.session_store.create()
    st_403, _, body_403 = _raw_request(
        port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={},
        headers={"Cookie": f"{SESSION_COOKIE}={sid}", "Origin": "https://evil.example"},
    )
    assert st_403 == 403 and body_403 and body_403["reason"] == "forbidden_origin"

    auth = {"Authorization": f"Bearer {srv.instance_token}"}
    srv.reload_pending = True
    st_409, _, body_409 = _raw_request(port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={}, headers=auth)
    assert st_409 == 409 and body_409 and body_409["reason"] == "reload_pending"
    srv.reload_pending = False

    st_200, _, body_200 = _raw_request(
        port, "POST", GUARD_CLEANUP_ORPHANS_PATH, body={},
        headers={"Cookie": f"{SESSION_COOKIE}={sid}", "Origin": f"http://127.0.0.1:{port}"},
    )
    assert st_200 == 200 and body_200 is not None
    assert body_200["terminated_count"] == 1
    assert body_200["runtime_health"]["groups"]["orphaned"]["count"] == 0
    jsonschema.validate(instance=body_200, schema=_schema_validator("guard_cleanup_orphans_response"))


def test_e_post_config_accepts_guard_keys_and_rejects_invalid(guard_http_server: dict[str, Any]) -> None:
    """Wyrocznia (e3): `POST /api/config` przyjmuje poprawne klucze strażnika, odrzuca `crit <= warn` i nieznane klucze."""
    port = guard_http_server["port"]
    auth = {"Authorization": f"Bearer {guard_http_server['server'].instance_token}"}

    st_ok, _, data_ok = _raw_request(port, "POST", "/api/config", body={"guard_warn_pct": 75, "logs_auto_cleanup": False}, headers=auth)
    assert st_ok == 200 and data_ok is not None
    assert data_ok["config"]["guard_warn_pct"] == 75 and data_ok["config"]["logs_auto_cleanup"] is False
    stored = json.loads((guard_http_server["tmp_path"] / "agentpulse.json").read_text(encoding="utf-8"))
    assert stored == {"guard_warn_pct": 75, "logs_auto_cleanup": False}

    st_bad, _, data_bad = _raw_request(port, "POST", "/api/config", body={"guard_warn_pct": 99, "guard_crit_pct": 80}, headers=auth)
    assert st_bad == 400 and data_bad is not None and data_bad["status"] == "error"

    st_unk, _, data_unk = _raw_request(port, "POST", "/api/config", body={"unknown_guard_flag": 1}, headers=auth)
    assert st_unk == 400 and data_unk is not None and data_unk["reason"] == "invalid_config_key"


def test_e_service_live_reload_refresh_and_retention_logging(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """`snapshot()` odświeża na żywo `reload_server.available`; retencja loguje `INFO` wyłącznie przy >= 1 usunięciu."""
    busy_state: list[dict[str, str]] = [{"kind": "scan"}]

    class _Cleaner:
        def __init__(self, count: int) -> None:
            self.count = count

        def cleanup_tmp(self, *a: Any, **k: Any) -> tuple[int, int, bool]:
            return self.count, self.count * 100, False

        def cleanup_tool_logs(self, *a: Any, **k: Any) -> tuple[int, int, int, int]:
            return 0, 0, 0, 0

    cleaner = _Cleaner(0)
    deps = RuntimeGuardDeps(
        cgroup_reader=_FakeCgroup(_cg(300.0, 12.0)),
        proc_table=_FakeProcTable([_proc(10, ppid=1, rss_bytes=300 * MIB)]),
        disk_reader=_FakeDiskReader(),
        retention_cleaner=cleaner,
        snapshot_provider=lambda: {"panes": [], "tabs": []},
        question_purger=lambda days, now: 0,
        repos_provider=lambda: [],
        closed_tickets_provider=lambda: set(),
        products_provider=lambda: [],
        daemon_control_provider=lambda: {},
        busy_provider=lambda: list(busy_state),
        reload_pending_provider=lambda: False,
        server_pid=10,
        now_fn=lambda: NOW,
    )
    svc = RuntimeGuardService(repo_root=tmp_path, db_path=tmp_path / "x.db", deps=deps)
    snap1 = svc.snapshot()
    rec1 = next(r for r in snap1["recommendations"] if r["id"] == "reload_server")
    assert rec1["available"] is False

    busy_state.clear()
    snap2 = svc.snapshot()
    rec2 = next(r for r in snap2["recommendations"] if r["id"] == "reload_server")
    assert rec2["available"] is True and snap2["measured_at"] == snap1["measured_at"]

    with caplog.at_level(logging.INFO, logger="agentpulse.runtime_guard"):
        svc.run_retention()
        assert "Retencja strażnika" not in caplog.text
        cleaner.count = 2
        svc.run_retention()
        assert "Retencja strażnika" in caplog.text
