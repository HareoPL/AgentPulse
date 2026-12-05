"""Retencja `.apcfg`, czyszczenie `/tmp` i rotacja logu Herdr (AGP-098: podział `tests/test_runtime_guard.py`).

Atrapy i pomocniki zostają w `tests/test_runtime_guard.py`.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.adapters.runtime_retention import (
    cleanup_tmp_artifacts,
    cleanup_tool_logs,
    read_apcfg_disk,
    read_db_disk,
    read_tmp_disk,
    rotate_herdr_server_log,
)
from src.domain.runtime_guard import MIB
from tests.test_runtime_guard import _populate_apcfg_fixture, _set_dir_age, _touch_age, DAY, NOW


def test_d_cleanup_tmp_whitelist_24h_margin_and_active_workers(tmp_path: Path) -> None:
    """Wyrocznia (d): tylko stara biała lista znika; `< 24 h`, obce katalogi i aktywni workerzy chronieni."""
    old_pytest = tmp_path / "pytest-of-agent" / "pytest-0"
    fresh_pytest = tmp_path / "pytest-of-agent" / "pytest-1"
    old_pw = tmp_path / "playwright-1"
    foreign = tmp_path / "important"
    _touch_age(old_pytest / "a.txt", 5 * DAY, 100)
    _set_dir_age(old_pytest, 5 * DAY)
    _touch_age(fresh_pytest / "b.txt", 12 * 3600, 100)
    _set_dir_age(fresh_pytest, 12 * 3600)
    _touch_age(old_pw / "c.txt", 5 * DAY, 200)
    _set_dir_age(old_pw, 5 * DAY)
    _touch_age(foreign / "keep.txt", 30 * DAY, 300)
    _set_dir_age(foreign, 30 * DAY)

    rem_busy, freed_busy, skipped = cleanup_tmp_artifacts(tmp_path, older_than_days=3, active_workers_count=1, now=NOW)
    assert (rem_busy, freed_busy, skipped) == (0, 0, True)
    assert old_pytest.exists() and old_pw.exists()

    rem, freed, skipped2 = cleanup_tmp_artifacts(tmp_path, older_than_days=3, active_workers_count=0, now=NOW)
    assert skipped2 is False and rem == 2 and freed == 300
    assert not old_pytest.exists() and not old_pw.exists()
    assert fresh_pytest.exists() and foreign.exists()

    # Nawet older_than_days=0 musi zachować 24 h marginesu ochronnego.
    rem_zero, _, _ = cleanup_tmp_artifacts(tmp_path, older_than_days=0, active_workers_count=0, now=NOW)
    assert rem_zero == 0 and fresh_pytest.exists()


def test_d_read_apcfg_disk_breakdown(tmp_path: Path) -> None:
    """Wyrocznia (d): `read_apcfg_disk` wylicza rozbicie `ApcfgBreakdown` dla `agy`, `claude` i `herdr`."""
    p = _populate_apcfg_fixture(tmp_path)
    total, bd = read_apcfg_disk(p["apcfg"])
    assert total >= 1000 + 800 + 500 + 400 + 700 + 2048 + 256 + 27 * 50
    assert bd.gemini_conversations_bytes == 1000
    assert bd.gemini_brain_bytes == 800
    assert bd.gemini_logs_bytes == 900
    assert bd.claude_projects_bytes == 700
    assert bd.herdr_server_log_bytes == 2048
    assert bd.herdr_snapshots_count == 27


def test_d_cleanup_tool_logs_protects_conversations_fresh_and_herdr_log(tmp_path: Path) -> None:
    """Wyrocznia (d): usuwa stare `cli-*.log` i nadmiarowe migawki > 24 h; nie rusza `conversations/`, `brain/`, `herdr-server.log`."""
    p = _populate_apcfg_fixture(tmp_path)
    agy_rem, agy_freed, snap_rem, snap_freed = cleanup_tool_logs(p["apcfg"], retention_days=14, max_snapshots=20, now=NOW)
    assert (agy_rem, agy_freed, snap_rem, snap_freed) == (1, 500, 7, 350)
    assert not p["old_log"].exists()
    for protected_key in ("fresh_log", "conv", "brain", "summary_db", "claude_proj", "herdr_log", "session_json"):
        assert p[protected_key].exists(), f"chroniony plik {protected_key} zniknął!"
    assert len(list(p["snaps"].glob("session-*.json"))) == 20


def test_d_rotate_herdr_server_log_and_spawn_integration(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wyrocznia (d): rotacja przesuwa plik >= 10 MiB do `.1` (i `.1→.2`, `.2→.3`), poniżej progu nie rusza."""
    import src.herdr_ops as herdr_ops_mod
    import src.herdr_supervisor as sup

    herdr_dir = tmp_path / ".apcfg" / "home" / ".config" / "herdr"
    herdr_dir.mkdir(parents=True)
    small = herdr_dir / "herdr-server.log"
    small.write_bytes(b"a" * 1024)
    assert rotate_herdr_server_log(herdr_dir, max_bytes=10 * MIB) is False
    assert small.is_file() and not (herdr_dir / "herdr-server.log.1").exists()

    (herdr_dir / "herdr-server.log.1").write_bytes(b"old1")
    (herdr_dir / "herdr-server.log.2").write_bytes(b"old2")
    small.write_bytes(b"b" * (10 * MIB))
    assert rotate_herdr_server_log(herdr_dir, max_bytes=10 * MIB, keep=3) is True
    assert not small.exists()
    assert (herdr_dir / "herdr-server.log.1").stat().st_size == 10 * MIB
    assert (herdr_dir / "herdr-server.log.2").read_bytes() == b"old1"
    assert (herdr_dir / "herdr-server.log.3").read_bytes() == b"old2"

    # Integracja ze `_spawn_herdr_server(client, ws)`: rotacja następuje ZANIM wystartuje Popen.
    small.write_bytes(b"c" * (10 * MIB + 1))
    seen_before_popen: list[bool] = []

    def fake_popen(cmd: list[str], **kwargs: Any) -> object:
        seen_before_popen.append(not small.exists() and (herdr_dir / "herdr-server.log.1").is_file())
        return object()

    class _FakeClient:
        def is_socket_available(self) -> bool:
            return True

    monkeypatch.setattr(herdr_ops_mod, "_ensure_herdr_config_file", lambda cfg_dir=None: None)
    monkeypatch.setattr(sup.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(sup.time, "sleep", lambda _: None)
    assert sup._spawn_herdr_server(_FakeClient(), tmp_path) is True
    assert seen_before_popen == [True]


def test_d_read_tmp_and_db_disk_measure_tmp_and_sqlite_wal(tmp_path: Path) -> None:
    tmp_dir = tmp_path / "tmp"
    (tmp_dir / "sub").mkdir(parents=True)
    (tmp_dir / "sub" / "f.bin").write_bytes(b"0" * 512)
    db = tmp_path / "agentpulse.db"
    db.write_bytes(b"1" * 1000)
    Path(f"{db}-wal").write_bytes(b"2" * 400)
    Path(f"{db}-shm").write_bytes(b"3" * 100)
    assert read_tmp_disk(tmp_dir) == 512
    assert read_db_disk(db) == 1500
