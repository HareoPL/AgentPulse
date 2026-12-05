"""Pomiar `/tmp` Strażnika poza szybkim rytmem i izolacja domyślnego katalogu w testach (AGP-201)."""
from __future__ import annotations

import tempfile
import threading
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import src.adapters.runtime_retention as retention
from src.adapters.runtime_retention import FilesystemDiskUsageReader, default_tmp_dir
from src.api.runtime_guard import RuntimeGuardDeps, RuntimeGuardService
from src.db import init_schema, open_db
from src.domain.runtime_guard import MIB
from src.server import create_server
from tests.test_runtime_guard import _cg, _FakeCgroup, _FakeDiskReader, _FakeProcTable, _raw_request, _schema_validator, NOW

HEALTH_SCHEMA = _schema_validator("runtime_health")


class _CountingDisk(_FakeDiskReader):
    def __init__(self) -> None:
        self.calls: list[str] = []

    def read_db(self, db_path: Path) -> int:
        self.calls.append("db")
        return super().read_db(db_path)

    def read_tmp(self, tmp_dir: Path) -> int:
        self.calls.append(f"tmp:{tmp_dir}")
        return super().read_tmp(tmp_dir)


def _deps(disk: Any, **extra: Any) -> RuntimeGuardDeps:
    return RuntimeGuardDeps(
        cgroup_reader=_FakeCgroup(_cg(400.0, 12.0)), proc_table=_FakeProcTable([]), disk_reader=disk,
        snapshot_provider=lambda: {"panes": [], "tabs": []}, repos_provider=lambda: [],
        closed_tickets_provider=lambda: set(), products_provider=lambda: [], daemon_control_provider=lambda: {},
        server_pid=10, now_fn=lambda: NOW, **extra,
    )


def test_a_default_tmp_dir_follows_tempfile(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "custom"))
    assert default_tmp_dir() == tmp_path / "custom"


def test_a_service_uses_isolated_default_and_explicit_tmp_dir_wins(
    tmp_path: Path, _isolate_runtime_guard_tmp: Path
) -> None:
    default_service = RuntimeGuardService(repo_root=tmp_path)
    assert default_service._tmp_dir == _isolate_runtime_guard_tmp
    assert default_service._tmp_dir != Path("/tmp") and tmp_path not in default_service._tmp_dir.parents
    explicit = tmp_path / "explicit"
    assert RuntimeGuardService(repo_root=tmp_path, deps=RuntimeGuardDeps(tmp_dir=explicit))._tmp_dir == explicit


def test_b_fast_refresh_and_first_snapshot_do_not_measure_tmp(tmp_path: Path) -> None:
    disk = _CountingDisk()
    service = RuntimeGuardService(repo_root=tmp_path, db_path=tmp_path / "x.db", deps=_deps(disk))
    first = service.snapshot()
    second = service.refresh_fast()
    assert not [c for c in disk.calls if c.startswith("tmp")]
    for health in (first, second):
        assert health["disk"]["tmp"] == {"bytes": None, "measured_at": None, "warn_mb": 512, "crit_mb": 1536, "level": "ok"}
        assert health["disk"]["db"]["bytes"] == 2 * MIB
        jsonschema.validate(instance=health, schema=HEALTH_SCHEMA)


def test_c_slow_scan_measures_tmp_once_with_shared_timestamp(tmp_path: Path) -> None:
    disk, tmp_dir = _CountingDisk(), tmp_path / "scan-tmp"
    service = RuntimeGuardService(repo_root=tmp_path, db_path=tmp_path / "x.db", deps=_deps(disk, tmp_dir=tmp_dir))
    service.refresh_apcfg_disk()
    health = service.refresh_fast()
    assert [c for c in disk.calls if c.startswith("tmp")] == [f"tmp:{tmp_dir}"]
    tmp = health["disk"]["tmp"]
    assert tmp["bytes"] == 12 * MIB
    assert tmp["measured_at"] == health["disk"]["apcfg"]["measured_at"] == health["measured_at"]
    jsonschema.validate(instance=health, schema=HEALTH_SCHEMA)


def test_d_filesystem_reader_walks_tmp_only_in_slow_scan(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tmp_dir = tmp_path / "files-tmp"
    tmp_dir.mkdir()
    for idx in range(50):
        (tmp_dir / f"f{idx:02d}").write_bytes(b"x" * 10)
    walked: list[Path] = []
    original = retention._dir_size_bytes

    def spy(root: Path) -> int:
        walked.append(root)
        return original(root)

    monkeypatch.setattr(retention, "_dir_size_bytes", spy)
    service = RuntimeGuardService(repo_root=tmp_path, db_path=tmp_path / "x.db", deps=_deps(FilesystemDiskUsageReader(), tmp_dir=tmp_dir))
    service.snapshot()
    service.refresh_fast()
    assert walked == []
    service.refresh_apcfg_disk()
    assert walked == [tmp_dir]
    assert service.refresh_fast()["disk"]["tmp"]["bytes"] == 500


def test_e_http_first_pulse_has_no_tmp_measurement(tmp_path: Path, _isolate_runtime_guard_tmp: Path) -> None:
    db_file = tmp_path / "pulse.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    (web_dir / "index.html").write_text("<h1>Test</h1>", encoding="utf-8")
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        auth = {"Authorization": f"Bearer {server.instance_token}"}
        status, _, data = _raw_request(server.server_address[1], "GET", "/api/pulse", headers=auth)
    finally:
        server.shutdown()
        server.server_close()
    assert status == 200 and data is not None
    assert server.runtime_guard._tmp_dir == _isolate_runtime_guard_tmp
    tmp = data["runtime_health"]["disk"]["tmp"]
    assert tmp["bytes"] is None and tmp["measured_at"] is None
    jsonschema.validate(instance=data, schema=_schema_validator())
