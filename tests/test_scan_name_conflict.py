"""Testy AGP-192: klon z tą samą „⛔ Nazwą projektu” nie przejmuje wiersza `repositories` żywego repozytorium.

Wyrocznia: płot `docs/tasks/AGP-192.md` (pkt 3 „Zachowania po zmianie”) i incydent 2026-12-05 (`/tmp/ap201v` przejął
wiersz `AgentPulse`); oczekiwane ścieżki i nazwy zapisane jawnie. Baza w `tmp_path`, bez zależności od UID.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import pytest

from src.api.scan import repository as repository_mod
from src.api.scan.repository import scan_and_save, scan_multiple_repositories
from src.db import init_schema, list_repository_rows, open_db

PROJECT = "Projekt"


@pytest.fixture(autouse=True)
def fresh_warnings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(repository_mod, "_logged_conflicts", set())


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = open_db(tmp_path / "agentpulse.db")
    init_schema(connection)
    yield connection
    connection.close()


def _repo(path: Path, project: str = PROJECT) -> Path:
    (path / ".git").mkdir(parents=True)
    profile = path / "docs" / "PROJECT_PROFILE.md"
    profile.parent.mkdir(parents=True)
    profile.write_text(f"| ⛔ Nazwa projektu | {project} |\n", encoding="utf-8")
    return path.resolve()


def _rows(conn: sqlite3.Connection) -> list[dict[str, str]]:
    return [{"name": r["name"], "path": r["path"]} for r in list_repository_rows(conn)]


def _conflict_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [r.getMessage() for r in caplog.records if "Pominięto zapis skanu" in r.getMessage()]


def test_h_clone_with_same_project_name_does_not_take_the_row(
    tmp_path: Path, conn: sqlite3.Connection, caplog: pytest.LogCaptureFixture
) -> None:
    live = _repo(tmp_path / "ws" / PROJECT)
    clone = _repo(tmp_path / "tmp" / "klon_x")
    scan_and_save(live, conn)

    with caplog.at_level(logging.WARNING):
        scan_and_save(clone, conn)
        scan_and_save(clone, conn)
        result = scan_multiple_repositories([clone], conn)

    assert _rows(conn) == [{"name": PROJECT, "path": live.as_posix()}]
    assert result == []
    warnings = _conflict_warnings(caplog)
    assert len(warnings) == 1
    assert clone.as_posix() in warnings[0] and live.as_posix() in warnings[0]


def test_i_registered_path_without_git_is_replaced(tmp_path: Path, conn: sqlite3.Connection) -> None:
    old = _repo(tmp_path / "old" / PROJECT)
    new = _repo(tmp_path / "new" / PROJECT)
    scan_and_save(old, conn)
    (old / ".git").rmdir()

    scan_and_save(new, conn)

    assert _rows(conn) == [{"name": PROJECT, "path": new.as_posix()}]


def test_j_unknown_state_keeps_the_registered_row(
    tmp_path: Path, conn: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = _repo(tmp_path / "ws" / PROJECT)
    other = _repo(tmp_path / "other" / PROJECT)
    scan_and_save(live, conn)
    monkeypatch.setattr(repository_mod, "git_repository_state", lambda path: None)

    scan_and_save(other, conn)

    assert _rows(conn) == [{"name": PROJECT, "path": live.as_posix()}]


def test_k_empty_db_directory_named_like_project_wins_over_earlier_sorted_clone(
    tmp_path: Path, conn: sqlite3.Connection
) -> None:
    clone = _repo(tmp_path / "a_tmp" / "ap_klon")
    live = _repo(tmp_path / "z_ws" / PROJECT)

    result = scan_multiple_repositories(sorted([clone, live]), conn)

    assert [r["path"] for r in result] == [clone.as_posix(), live.as_posix()]
    assert _rows(conn) == [{"name": PROJECT, "path": live.as_posix()}]
    scan_and_save(clone, conn)
    assert _rows(conn) == [{"name": PROJECT, "path": live.as_posix()}]
