"""Moduł bazy danych SQLite z wymuszonym trybem WAL i obsługą współbieżności.

Zgodny z decyzją D-02 i wzorcem architektonicznym Second Brain:
- PRAGMA journal_mode = WAL;
- PRAGMA busy_timeout = 5000;
- PRAGMA synchronous = NORMAL;
"""
from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def open_db(db_path: str | Path = ":memory:", timeout: float = 5.0) -> sqlite3.Connection:
    """Otwiera połączenie z bazą danych SQLite z wymuszeniem trybu WAL i busy_timeout.

    Args:
        db_path: Ścieżka do pliku bazy lub ':memory:'.
        timeout: Domyślny timeout sterownika w sekundach (domyślnie 5.0 s).

    Returns:
        Zainicjalizowany obiekt połączenia sqlite3.Connection.
    """
    conn = sqlite3.connect(str(db_path), timeout=timeout)

    # 1. Wymuszenie trybu WAL (dla baz plikowych)
    conn.execute("PRAGMA journal_mode = WAL;")

    # 2. Timeout oczekiwania na zwolnienie blokady pisarza (5000 ms wg D-02)
    conn.execute("PRAGMA busy_timeout = 5000;")

    # 3. Zmniejszenie liczby fsync przy zachowaniu pełnego bezpieczeństwa WAL
    conn.execute("PRAGMA synchronous = NORMAL;")

    # 4. Włączenie kluczy obcych
    conn.execute("PRAGMA foreign_keys = ON;")

    # 5. Dostęp do kolumn przez nazwy
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Inicjalizuje schemat tabel bazy danych AgentPulse."""
    with conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS repositories (
                name TEXT PRIMARY KEY,
                path TEXT NOT NULL,
                branch TEXT NOT NULL,
                clean INTEGER NOT NULL,
                last_sync TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS trailers (
                repo_name TEXT PRIMARY KEY,
                oracle_count INTEGER NOT NULL DEFAULT 0,
                mutation_count INTEGER NOT NULL DEFAULT 0,
                bench_count INTEGER NOT NULL DEFAULT 0,
                missing_trailers INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY (repo_name) REFERENCES repositories (name) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo_name TEXT NOT NULL,
                ticket TEXT NOT NULL,
                title TEXT NOT NULL,
                status TEXT NOT NULL,
                allowed_paths TEXT NOT NULL,
                depends_on TEXT NOT NULL DEFAULT '[]',
                is_blocked INTEGER NOT NULL DEFAULT 0,
                blocked_by TEXT NOT NULL DEFAULT '[]',
                path_conflicts_with TEXT NOT NULL DEFAULT '[]',
                worktree_path TEXT,
                UNIQUE (repo_name, ticket),
                FOREIGN KEY (repo_name) REFERENCES repositories (name) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS contracts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                repo_name TEXT NOT NULL,
                name TEXT NOT NULL,
                path TEXT NOT NULL,
                version TEXT NOT NULL,
                status TEXT NOT NULL,
                deviations_count INTEGER NOT NULL DEFAULT 0,
                UNIQUE (repo_name, name),
                FOREIGN KEY (repo_name) REFERENCES repositories (name) ON DELETE CASCADE
            );
            """
        )

        # Migracja tabeli tasks (dodanie nowych kolumn jeśli tabela istniała wcześniej)
        task_cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks);").fetchall()}
        if "depends_on" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN depends_on TEXT NOT NULL DEFAULT '[]';")
        if "is_blocked" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN is_blocked INTEGER NOT NULL DEFAULT 0;")
        if "blocked_by" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN blocked_by TEXT NOT NULL DEFAULT '[]';")
        if "path_conflicts_with" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN path_conflicts_with TEXT NOT NULL DEFAULT '[]';")
        if "worktree_path" not in task_cols:
            conn.execute("ALTER TABLE tasks ADD COLUMN worktree_path TEXT;")


def save_repository_scan(conn: sqlite3.Connection, repo_data: dict[str, Any]) -> None:
    """Zapisuje atomowo kompletny stan skanu pojedynczego repozytorium."""
    with conn:
        # 1. Repozytorium
        conn.execute(
            """
            INSERT INTO repositories (name, path, branch, clean, last_sync)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(name) DO UPDATE SET
                path = excluded.path,
                branch = excluded.branch,
                clean = excluded.clean,
                last_sync = excluded.last_sync;
            """,
            (
                repo_data["name"],
                repo_data["path"],
                repo_data["branch"],
                1 if repo_data["clean"] else 0,
                repo_data["last_sync"],
            ),
        )

        repo_name = repo_data["name"]

        # 2. Stopki nawyków seniora
        trailers = repo_data.get("trailers_summary", {})
        conn.execute(
            """
            INSERT INTO trailers (repo_name, oracle_count, mutation_count, bench_count, missing_trailers)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(repo_name) DO UPDATE SET
                oracle_count = excluded.oracle_count,
                mutation_count = excluded.mutation_count,
                bench_count = excluded.bench_count,
                missing_trailers = excluded.missing_trailers;
            """,
            (
                repo_name,
                trailers.get("oracle_count", 0),
                trailers.get("mutation_count", 0),
                trailers.get("bench_count", 0),
                trailers.get("missing_trailers", 0),
            ),
        )

        # 3. Płoty zadań (czyszczenie starych i wstawienie aktualnych)
        conn.execute("DELETE FROM tasks WHERE repo_name = ?;", (repo_name,))
        for task in repo_data.get("tasks", []):
            conn.execute(
                """
                INSERT INTO tasks (repo_name, ticket, title, status, allowed_paths, depends_on, is_blocked, blocked_by, path_conflicts_with, worktree_path)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    repo_name,
                    task["ticket"],
                    task["title"],
                    task["status"],
                    json.dumps(task.get("allowed_paths", []), ensure_ascii=False),
                    json.dumps(task.get("depends_on", []), ensure_ascii=False),
                    1 if task.get("is_blocked", False) else 0,
                    json.dumps(task.get("blocked_by", []), ensure_ascii=False),
                    json.dumps(task.get("path_conflicts_with", []), ensure_ascii=False),
                    task.get("worktree_path"),
                ),
            )

        # 4. Kontrakty maszynowe
        conn.execute("DELETE FROM contracts WHERE repo_name = ?;", (repo_name,))
        for contract in repo_data.get("contracts", []):
            conn.execute(
                """
                INSERT INTO contracts (repo_name, name, path, version, status, deviations_count)
                VALUES (?, ?, ?, ?, ?, ?);
                """,
                (
                    repo_name,
                    contract["name"],
                    contract["path"],
                    contract["version"],
                    contract["status"],
                    contract.get("deviations_count", 0),
                ),
            )


def list_repository_rows(conn: sqlite3.Connection) -> list[dict[str, str]]:
    """Lekki odczyt wierszy `repositories` (nazwa, ścieżka, `last_sync`) bez zadań i kontraktów — dla czyszczenia bazy (AGP-076)."""
    rows = conn.execute("SELECT name, path, last_sync FROM repositories ORDER BY name;").fetchall()
    return [{"name": r["name"], "path": r["path"], "last_sync": r["last_sync"]} for r in rows]


def delete_repositories(conn: sqlite3.Connection, names: Iterable[str]) -> list[str]:
    """Usuwa wskazane wiersze `repositories` w jednej transakcji; zwraca nazwy faktycznie usunięte (AGP-076, D-14).

    `tasks`, `trailers` i `contracts` znikają przez `ON DELETE CASCADE` — wymaga `PRAGMA foreign_keys = ON` z `open_db`.
    O tym, *które* wiersze usunąć, decyduje wywołujący (`workspace_repos.prune_unmonitored_repositories`).
    """
    deleted: list[str] = []
    with conn:
        for name in dict.fromkeys(names):
            if conn.execute("DELETE FROM repositories WHERE name = ?;", (name,)).rowcount:
                deleted.append(name)
    return deleted


def get_all_repositories(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Pobiera listę wszystkich repozytoriów wraz ze szczegółami zadań i kontraktów."""
    repos: list[dict[str, Any]] = []
    repo_rows = conn.execute("SELECT * FROM repositories ORDER BY name;").fetchall()

    for r in repo_rows:
        repo_name = r["name"]

        # Stopki
        trailer_row = conn.execute(
            "SELECT * FROM trailers WHERE repo_name = ?;", (repo_name,)
        ).fetchone()
        if trailer_row:
            trailers_summary = {
                "oracle_count": trailer_row["oracle_count"],
                "mutation_count": trailer_row["mutation_count"],
                "bench_count": trailer_row["bench_count"],
                "missing_trailers": trailer_row["missing_trailers"],
            }
        else:
            trailers_summary = {
                "oracle_count": 0,
                "mutation_count": 0,
                "bench_count": 0,
                "missing_trailers": 0,
            }

        # Zadania
        task_rows = conn.execute(
            "SELECT * FROM tasks WHERE repo_name = ? ORDER BY ticket;", (repo_name,)
        ).fetchall()
        tasks = []
        for t in task_rows:
            row_keys = t.keys()
            item = {
                "ticket": t["ticket"],
                "title": t["title"],
                "status": t["status"],
                "allowed_paths": json.loads(t["allowed_paths"]),
                "depends_on": json.loads(t["depends_on"]) if "depends_on" in row_keys and t["depends_on"] else [],
                "is_blocked": bool(t["is_blocked"]) if "is_blocked" in row_keys else False,
                "blocked_by": json.loads(t["blocked_by"]) if "blocked_by" in row_keys and t["blocked_by"] else [],
                "path_conflicts_with": json.loads(t["path_conflicts_with"]) if "path_conflicts_with" in row_keys and t["path_conflicts_with"] else [],
                "worktree_path": t["worktree_path"] if "worktree_path" in row_keys else None,
            }
            tasks.append(item)

        # Kontrakty
        contract_rows = conn.execute(
            "SELECT * FROM contracts WHERE repo_name = ? ORDER BY name;", (repo_name,)
        ).fetchall()
        contracts = [
            {
                "name": c["name"],
                "path": c["path"],
                "version": c["version"],
                "status": c["status"],
                "deviations_count": c["deviations_count"],
            }
            for c in contract_rows
        ]

        repos.append(
            {
                "name": r["name"],
                "path": r["path"],
                "branch": r["branch"],
                "clean": bool(r["clean"]),
                "last_sync": r["last_sync"],
                "trailers_summary": trailers_summary,
                "tasks": tasks,
                "contracts": contracts,
            }
        )

    return repos


def get_pulse_summary(conn: sqlite3.Connection) -> dict[str, int]:
    """Oblicza zagregowane metryki dla całego workspace'u."""
    total_repos = conn.execute("SELECT COUNT(*) FROM repositories;").fetchone()[0] or 0
    clean_repos = (
        conn.execute("SELECT COUNT(*) FROM repositories WHERE clean = 1;").fetchone()[0] or 0
    )
    active_fences = (
        conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE status IN ('OPEN', 'IN_PROGRESS');"
        ).fetchone()[0]
        or 0
    )
    open_tasks = (
        conn.execute("SELECT COUNT(*) FROM tasks WHERE status = 'OPEN';").fetchone()[0] or 0
    )
    missing_oracles = (
        conn.execute("SELECT COALESCE(SUM(missing_trailers), 0) FROM trailers;").fetchone()[0]
        or 0
    )
    open_deviations = (
        conn.execute("SELECT COALESCE(SUM(deviations_count), 0) FROM contracts;").fetchone()[0]
        or 0
    )

    return {
        "total_repositories": total_repos,
        "clean_repositories": clean_repos,
        "active_fences": active_fences,
        "open_tasks": open_tasks,
        "missing_oracles": missing_oracles,
        "open_deviations": open_deviations,
    }


def build_pulse_payload(
    conn: sqlite3.Connection, version: str = "0.1.0"
) -> dict[str, Any]:
    """Tworzy pełną strukturę odpowiedzi GET /api/pulse na podstawie bazy danych."""
    summary = get_pulse_summary(conn)
    repositories = get_all_repositories(conn)

    # Obliczenie ogólnego statusu serwera
    if summary["missing_oracles"] > 0 or summary["open_deviations"] > 0:
        status = "warning"
    else:
        status = "ok"

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "status": status,
        "timestamp": timestamp,
        "version": version,
        "summary": summary,
        "repositories": repositories,
    }
