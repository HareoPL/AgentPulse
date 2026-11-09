"""Testy jednostkowe modułu bazy danych SQLite WAL (src/db.py).

Weryfikuje:
- Wymuszone pragmy SQLite wg decyzji D-02: journal_mode=WAL, busy_timeout=5000, synchronous=NORMAL,
- Współbieżność odczytu i zapisu (WAL) bez błędów blokady bazy,
- Poprawność schematu tabel i operacji zapisu/odczytu,
- Zgodność generowanego payloadu z kontraktem Pulse API.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from pathlib import Path

import pytest

from src.db import (
    build_pulse_payload,
    delete_repositories,
    get_all_repositories,
    get_pulse_summary,
    init_schema,
    list_repository_rows,
    open_db,
    save_repository_scan,
)
from tests.contract.test_pulse_contract import validate_pulse_response


def test_db_wal_pragmas(tmp_path: Path):
    """Weryfikuje, że baza plikowa otwiera się z wymuszonymi pragmami WAL (D-02)."""
    db_file = tmp_path / "test_wal.db"
    conn = open_db(db_file)

    try:
        journal_mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
        busy_timeout = conn.execute("PRAGMA busy_timeout;").fetchone()[0]
        synchronous = conn.execute("PRAGMA synchronous;").fetchone()[0]
        foreign_keys = conn.execute("PRAGMA foreign_keys;").fetchone()[0]

        assert journal_mode.lower() == "wal", f"Oczekiwano trybu WAL, otrzymano: {journal_mode}"
        assert busy_timeout == 5000, f"Oczekiwano busy_timeout=5000, otrzymano: {busy_timeout}"
        # W SQLite synchronous: 0=OFF, 1=NORMAL, 2=FULL
        assert synchronous == 1, f"Oczekiwano synchronous=NORMAL (1), otrzymano: {synchronous}"
        assert foreign_keys == 1, "Oczekiwano włączonych kluczy obcych"
    finally:
        conn.close()


def test_db_wal_concurrency(tmp_path: Path):
    """Weryfikuje brak błędu 'database is locked' przy równoległym odczycie i zapisie (D-02)."""
    db_file = tmp_path / "concurrent.db"
    init_conn = open_db(db_file)
    init_schema(init_conn)
    init_conn.close()

    errors: list[Exception] = []
    stop_event = threading.Event()

    def writer_thread():
        try:
            conn = open_db(db_file)
            for i in range(25):
                with conn:
                    conn.execute(
                        "INSERT INTO repositories (name, path, branch, clean, last_sync) "
                        "VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT(name) DO UPDATE SET last_sync = excluded.last_sync;",
                        (f"repo_{i % 5}", f"/path/{i % 5}", "main", 1, f"2026-10-29T12:00:{i:02d}Z"),
                    )
                time.sleep(0.01)
            conn.close()
        except Exception as e:
            errors.append(e)

    def reader_thread():
        try:
            conn = open_db(db_file)
            while not stop_event.is_set():
                rows = conn.execute("SELECT COUNT(*) FROM repositories;").fetchone()[0]
                assert rows >= 0
                time.sleep(0.005)
            conn.close()
        except Exception as e:
            errors.append(e)

    w = threading.Thread(target=writer_thread)
    r = threading.Thread(target=reader_thread)

    r.start()
    w.start()
    w.join()
    stop_event.set()
    r.join()

    assert not errors, f"Błędy współbieżności w trybie WAL: {errors}"


def test_init_schema_creates_all_tables():
    """Weryfikuje utworzenie kompletu tabel bazy danych."""
    conn = open_db(":memory:")
    init_schema(conn)

    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table';"
        ).fetchall()
    }
    assert {"repositories", "trailers", "tasks", "contracts"}.issubset(tables)


def test_save_and_get_all_repositories():
    """Weryfikuje zapis i odczyt danych repozytorium wraz z relacjami."""
    conn = open_db(":memory:")
    init_schema(conn)

    sample_repo = {
        "name": "TestRepo",
        "path": "/code/TestRepo",
        "branch": "feature/test",
        "clean": True,
        "last_sync": "2026-10-29T12:00:00Z",
        "trailers_summary": {
            "oracle_count": 5,
            "mutation_count": 4,
            "bench_count": 1,
            "missing_trailers": 0,
        },
        "tasks": [
            {
                "ticket": "TST-001",
                "title": "Zadanie testowe",
                "status": "CLOSED",
                "allowed_paths": ["src/", "tests/"],
            }
        ],
        "contracts": [
            {
                "name": "test-contract",
                "path": "contracts/test.json",
                "version": "1.0.0",
                "status": "CLEAN",
                "deviations_count": 0,
            }
        ],
    }

    save_repository_scan(conn, sample_repo)
    repos = get_all_repositories(conn)

    assert len(repos) == 1
    r = repos[0]
    assert r["name"] == "TestRepo"
    assert r["branch"] == "feature/test"
    assert r["clean"] is True
    assert r["trailers_summary"]["oracle_count"] == 5
    assert len(r["tasks"]) == 1
    assert r["tasks"][0]["ticket"] == "TST-001"
    assert r["tasks"][0]["allowed_paths"] == ["src/", "tests/"]
    assert len(r["contracts"]) == 1
    assert r["contracts"][0]["name"] == "test-contract"


def test_get_pulse_summary_aggregates():
    """Weryfikuje obliczanie sumarycznych metryk workspace'u."""
    conn = open_db(":memory:")
    init_schema(conn)

    repo1 = {
        "name": "Repo1",
        "path": "/code/Repo1",
        "branch": "main",
        "clean": True,
        "last_sync": "2026-10-29T12:00:00Z",
        "trailers_summary": {"oracle_count": 2, "mutation_count": 2, "bench_count": 0, "missing_trailers": 0},
        "tasks": [
            {"ticket": "R1-001", "title": "T1", "status": "CLOSED", "allowed_paths": []},
            {"ticket": "R1-002", "title": "T2", "status": "OPEN", "allowed_paths": []},
        ],
        "contracts": [
            {"name": "c1", "path": "c1.json", "version": "1.0.0", "status": "CLEAN", "deviations_count": 0}
        ],
    }

    repo2 = {
        "name": "Repo2",
        "path": "/code/Repo2",
        "branch": "dev",
        "clean": False,
        "last_sync": "2026-10-29T12:00:00Z",
        "trailers_summary": {"oracle_count": 1, "mutation_count": 0, "bench_count": 0, "missing_trailers": 2},
        "tasks": [
            {"ticket": "R2-001", "title": "T3", "status": "IN_PROGRESS", "allowed_paths": []}
        ],
        "contracts": [
            {"name": "c2", "path": "c2.json", "version": "1.0.0", "status": "HAS_DEVIATIONS", "deviations_count": 3}
        ],
    }

    save_repository_scan(conn, repo1)
    save_repository_scan(conn, repo2)

    summary = get_pulse_summary(conn)
    assert summary["total_repositories"] == 2
    assert summary["clean_repositories"] == 1
    assert summary["active_fences"] == 2  # R1-002 (OPEN) + R2-001 (IN_PROGRESS)
    assert summary["open_tasks"] == 1    # R1-002 (OPEN)
    assert summary["missing_oracles"] == 2
    assert summary["open_deviations"] == 3


def test_build_pulse_payload_schema_valid():
    """Weryfikuje, że zbudowany payload spełnia maszynowy kontrakt Pulse API."""
    conn = open_db(":memory:")
    init_schema(conn)

    sample_repo = {
        "name": "AgentPulse",
        "path": "/Code/AgentPulse",
        "branch": "main",
        "clean": True,
        "last_sync": "2026-10-29T12:00:00Z",
        "trailers_summary": {"oracle_count": 2, "mutation_count": 2, "bench_count": 0, "missing_trailers": 0},
        "tasks": [
            {"ticket": "AGP-001", "title": "Inicjalizacja", "status": "CLOSED", "allowed_paths": ["docs/"]}
        ],
        "contracts": [
            {"name": "pulse-api", "path": "contracts/pulse-api.json", "version": "1.0.0", "status": "CLEAN", "deviations_count": 0}
        ],
    }
    save_repository_scan(conn, sample_repo)

    payload = build_pulse_payload(conn, version="0.1.0")
    assert payload["status"] == "ok"
    assert payload["version"] == "0.1.0"
    validate_pulse_response(payload)


def _repo_row(name: str) -> dict:
    return {
        "name": name,
        "path": f"/code/{name}",
        "branch": "main",
        "clean": True,
        "last_sync": "2026-11-06T13:17:40Z",
        "trailers_summary": {"oracle_count": 1, "mutation_count": 1, "bench_count": 0, "missing_trailers": 2},
        "tasks": [{"ticket": f"{name}-001", "title": "Zadanie", "status": "OPEN", "allowed_paths": ["src/"]}],
        "contracts": [{"name": "c", "path": "contracts/c.json", "version": "1.0.0", "status": "CLEAN", "deviations_count": 1}],
    }


def _count(conn: sqlite3.Connection, table: str, repo: str) -> int:
    column = "name" if table == "repositories" else "repo_name"
    return conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {column} = ?;", (repo,)).fetchone()[0]


# AGP-076 (a): usunięcie wiersza kasuje jego tasks, trailers i contracts (kaskada), inne repozytoria nietknięte
def test_agp076_delete_repositories_cascades_and_keeps_others(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "cascade.db")
    init_schema(conn)
    for name in ("workspace", "AgentPulse"):
        save_repository_scan(conn, _repo_row(name))

    assert delete_repositories(conn, ["workspace", "workspace", "brak"]) == ["workspace"]

    for table in ("repositories", "tasks", "trailers", "contracts"):
        assert _count(conn, table, "workspace") == 0, table
        assert _count(conn, table, "AgentPulse") == 1, table
    assert [r["name"] for r in list_repository_rows(conn)] == ["AgentPulse"]
    assert get_pulse_summary(conn)["open_deviations"] == 1
    conn.close()


def test_agp076_delete_repositories_empty_list_is_noop(tmp_path: Path) -> None:
    conn = open_db(tmp_path / "noop.db")
    init_schema(conn)
    save_repository_scan(conn, _repo_row("AgentPulse"))
    assert delete_repositories(conn, []) == []
    assert list_repository_rows(conn) == [
        {"name": "AgentPulse", "path": "/code/AgentPulse", "last_sync": "2026-11-06T13:17:40Z"}
    ]
    conn.close()
