"""Magazyn SQLite bramki scalenia (`merge_gate_runs`, `merge_gate_results`, `merge_gate_anchors`)
oraz atomowy plik trybów `.apcfg/merge_gate.json` (AGP-111, D-20, D4).

Warstwa `adapters`: nie importuje `src.domain.*` ani `src.api.*`. Błędy SQLite rzucają
`MergeGateStoreError`, aby blokada odbioru (`block`) i API zawsze zwracały `merge_gate_unavailable`.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.db import open_db
from src.io_utils import atomic_write_json, resolve_apcfg_path
from src.ports.merge_gate import GateResult

logger = logging.getLogger("agentpulse.merge_gate_store")

DB_FILENAME = "agentpulse.db"
MODE_FILENAME = "merge_gate.json"
MEMORY_DB = ":memory:"
RETENTION_S = 30 * 86400
VALID_MODES: frozenset[str] = frozenset({"off", "warn", "block"})
_UPDATABLE_RUN_COLS: frozenset[str] = frozenset({
    "status", "main_sha", "main_filtered_hash", "fence_hash", "tree_hash",
    "fence_diff", "summary", "work_dir", "started_at", "finished_at",
})
_RUN_INSERT_SQL = (
    "INSERT OR REPLACE INTO merge_gate_runs ("
    "repo, ticket, sha, status, main_sha, main_filtered_hash, fence_hash, tree_hash, "
    "fence_diff, summary, work_dir, started_at, finished_at, updated_at, "
    "confirmed_at, confirmed_reason, confirmed_session_hash, confirmed_tree_hash"
    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_RESULT_INSERT_SQL = (
    "INSERT OR REPLACE INTO merge_gate_results ("
    "repo, ticket, sha, gate_id, position, status, exit_code, duration_ms, "
    "summary, log_tail, tool_versions_json"
    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS merge_gate_runs (
    repo TEXT NOT NULL, ticket TEXT NOT NULL, sha TEXT NOT NULL, status TEXT NOT NULL,
    main_sha TEXT NOT NULL DEFAULT '', main_filtered_hash TEXT NOT NULL DEFAULT '',
    fence_hash TEXT NOT NULL DEFAULT '', tree_hash TEXT NOT NULL DEFAULT '',
    fence_diff TEXT NOT NULL DEFAULT '', summary TEXT NOT NULL DEFAULT '',
    work_dir TEXT NOT NULL DEFAULT '', started_at REAL, finished_at REAL, updated_at REAL NOT NULL,
    confirmed_at REAL, confirmed_reason TEXT, confirmed_session_hash TEXT, confirmed_tree_hash TEXT,
    PRIMARY KEY (repo, ticket, sha));
CREATE TABLE IF NOT EXISTS merge_gate_results (
    repo TEXT NOT NULL, ticket TEXT NOT NULL, sha TEXT NOT NULL, gate_id TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0, status TEXT NOT NULL, exit_code INTEGER,
    duration_ms INTEGER NOT NULL DEFAULT 0, summary TEXT NOT NULL DEFAULT '',
    log_tail TEXT NOT NULL DEFAULT '', tool_versions_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (repo, ticket, sha, gate_id));
CREATE TABLE IF NOT EXISTS merge_gate_anchors (repo TEXT PRIMARY KEY, main_sha TEXT NOT NULL, updated_at REAL NOT NULL);
"""


class MergeGateStoreError(RuntimeError):
    """Błąd odczytu lub zapisu magazynu SQLite bramki scalenia."""


@dataclass(frozen=True)
class RunStartSpec:
    """Parametry otwarcia nowego przebiegu w `merge_gate_runs`."""
    repo: str
    ticket: str
    sha: str
    status: str
    main_sha: str
    main_filtered_hash: str
    fence_hash: str
    now: float
    work_dir: str = ""
    started_at: float | None = None


@dataclass(frozen=True)
class ConfirmRecord:
    """Parametry potwierdzenia obejścia lub zmiany płotu."""
    tree_hash: str
    reason: str
    session_hash: str
    now: float


def _result_dict(row: sqlite3.Row) -> dict[str, Any]:
    try:
        raw = json.loads(str(row["tool_versions_json"] or "{}"))
        versions = raw if isinstance(raw, dict) else {}
    except ValueError:
        versions = {}
    return {
        "gate_id": str(row["gate_id"]), "sha": str(row["sha"]), "status": str(row["status"]),
        "exit_code": row["exit_code"], "duration_ms": int(row["duration_ms"] or 0),
        "summary": str(row["summary"] or ""), "log_tail": str(row["log_tail"] or ""),
        "tool_versions": versions,
    }


def mode_config_path(repo_root: Path | None = None) -> Path:
    """Ścieżka do pliku trybów `.apcfg/merge_gate.json` dla podanego korzenia."""
    return resolve_apcfg_path(repo_root, MODE_FILENAME)


def read_repo_mode(repo_name: str, repo_root: Path | None = None) -> str:
    """Odczytuje tryb bramki dla `repo_name`; brak pliku/wpisu ⇒ `off`, błąd/zła wartość ⇒ `block` + WARNING."""
    path = mode_config_path(repo_root)
    if not path.exists():
        return "off"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("Bramka scalenia: nieczytelny plik trybu %s (%s) — przyjmuję block.", path, exc)
        return "block"
    repos = data.get("repositories") if isinstance(data, dict) else False
    if repos is None:
        return "off"
    if not isinstance(repos, dict):
        logger.warning("Bramka scalenia: zły format %s — przyjmuję block.", path)
        return "block"
    if repo_name not in repos:
        return "off"
    mode = repos[repo_name]
    if not isinstance(mode, str) or mode not in VALID_MODES:
        logger.warning("Bramka scalenia: nieznany tryb %r dla %s w %s — przyjmuję block.", mode, repo_name, path)
        return "block"
    return mode


def write_repo_mode(repo_name: str, mode: str, repo_root: Path | None = None) -> dict[str, Any]:
    """Zapisuje atomowo tryb repozytorium do `.apcfg/merge_gate.json`; uszkodzony plik odtwarza z WARNING."""
    if mode not in VALID_MODES:
        raise ValueError(f"Nieprawidłowy tryb bramki: {mode!r}")
    path = mode_config_path(repo_root)
    repositories: dict[str, str] = {}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            raw = existing.get("repositories") if isinstance(existing, dict) else None
            if isinstance(raw, dict):
                repositories = {str(k): str(v) for k, v in raw.items() if isinstance(v, str)}
            else:
                logger.warning("Bramka scalenia: zły format %s — zapisuję nowy plik trybów.", path)
        except (OSError, ValueError) as exc:
            logger.warning("Bramka scalenia: nieczytelny plik %s (%s) — zapisuję nowy plik trybów.", path, exc)
    repositories[repo_name] = mode
    payload: dict[str, Any] = {"repositories": repositories}
    atomic_write_json(path, payload)
    return payload


class MergeGateStore:
    """Magazyn SQLite przebiegów, wyników bramek i punktów odniesienia `main`."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            self.db_path: str | Path = resolve_apcfg_path(None, DB_FILENAME)
        elif str(db_path) == MEMORY_DB:
            self.db_path = MEMORY_DB
        else:
            self.db_path = Path(db_path)
        self._lock = threading.Lock()
        self._mem_conn: sqlite3.Connection | None = None
        self._schema_ready = False

    def _open(self) -> sqlite3.Connection:
        if str(self.db_path) != MEMORY_DB:
            conn = open_db(self.db_path)
        else:
            if self._mem_conn is None:
                self._mem_conn = sqlite3.connect(MEMORY_DB, check_same_thread=False)
                self._mem_conn.row_factory = sqlite3.Row
            conn = self._mem_conn
        conn.isolation_level = None
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        if not self._schema_ready:
            conn.executescript(_SCHEMA)
            self._schema_ready = True

    @contextmanager
    def _tx(self, begin: str = "BEGIN IMMEDIATE") -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                conn = self._open()
            except (sqlite3.Error, OSError) as exc:
                raise MergeGateStoreError(f"Nie udało się otworzyć bazy bramki: {exc}") from exc
            try:
                self._ensure_schema(conn)
                conn.execute(begin)
                try:
                    yield conn
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            except sqlite3.Error as exc:
                raise MergeGateStoreError(f"Błąd SQLite magazynu bramki: {exc}") from exc
            finally:
                if conn is not self._mem_conn:
                    conn.close()

    def shutdown(self) -> None:
        with self._lock:
            if self._mem_conn is not None:
                self._mem_conn.close()
                self._mem_conn = None
                self._schema_ready = False

    def create_or_replace_run(self, spec: RunStartSpec) -> None:
        """Zapisuje nowy przebieg (nadpisując poprzedni dla tego samego klucza) i sprząta przeterminowane."""
        with self._tx() as conn:
            conn.execute(
                "DELETE FROM merge_gate_results WHERE repo = ? AND ticket = ? AND sha = ?",
                (spec.repo, spec.ticket, spec.sha),
            )
            conn.execute(_RUN_INSERT_SQL, (
                spec.repo, spec.ticket, spec.sha, spec.status, spec.main_sha, spec.main_filtered_hash,
                spec.fence_hash, "", "", "", spec.work_dir, spec.started_at, None, spec.now,
                None, None, None, None,
            ))
            self._purge(conn, spec.now)

    def update_run(self, repo: str, ticket: str, sha: str, *, now: float, **fields: Any) -> None:
        """Aktualizuje wybrane pola istniejącego przebiegu."""
        updates = {k: v for k, v in fields.items() if k in _UPDATABLE_RUN_COLS}
        updates["updated_at"] = now
        cols = ", ".join(f"{k} = ?" for k in updates)
        with self._tx() as conn:
            conn.execute(
                f"UPDATE merge_gate_runs SET {cols} WHERE repo = ? AND ticket = ? AND sha = ?",
                (*updates.values(), repo, ticket, sha),
            )

    def save_gate_result(self, repo: str, ticket: str, sha: str, position: int, result: GateResult) -> None:
        """Zapisuje pojedynczy wynik `GateResult` w `merge_gate_results`."""
        with self._tx() as conn:
            conn.execute(_RESULT_INSERT_SQL, (
                repo, ticket, sha, result.gate_id, position, result.status, result.exit_code,
                int(result.duration_ms), result.summary, result.log_tail,
                json.dumps(dict(result.tool_versions), ensure_ascii=False),
            ))

    def _attach_results(self, conn: sqlite3.Connection, run_row: sqlite3.Row) -> dict[str, Any]:
        run = {key: run_row[key] for key in run_row.keys()}
        rows = conn.execute(
            "SELECT * FROM merge_gate_results WHERE repo = ? AND ticket = ? AND sha = ? ORDER BY position, gate_id",
            (run["repo"], run["ticket"], run["sha"]),
        ).fetchall()
        run["gates"] = [_result_dict(r) for r in rows]
        return run

    def get_run(self, repo: str, ticket: str, sha: str) -> dict[str, Any] | None:
        """Pobiera przebieg dla dokładnego klucza `(repo, ticket, sha)` wraz z listą bramek."""
        with self._tx("BEGIN") as conn:
            row = conn.execute("SELECT * FROM merge_gate_runs WHERE repo = ? AND ticket = ? AND sha = ?", (repo, ticket, sha)).fetchone()
            return self._attach_results(conn, row) if row is not None else None

    def get_latest_run(self, repo: str, ticket: str) -> dict[str, Any] | None:
        """Pobiera najnowszy przebieg dla `(repo, ticket)` niezależnie od SHA."""
        with self._tx("BEGIN") as conn:
            row = conn.execute("SELECT * FROM merge_gate_runs WHERE repo = ? AND ticket = ? ORDER BY updated_at DESC LIMIT 1", (repo, ticket)).fetchone()
            return self._attach_results(conn, row) if row is not None else None

    def confirm_run(self, repo: str, ticket: str, sha: str, confirm: ConfirmRecord) -> None:
        """Zapisuje potwierdzenie obejścia lub zmiany płotu dla pojedynczego SHA i drzewa."""
        with self._tx() as conn:
            conn.execute(
                "UPDATE merge_gate_runs SET confirmed_at = ?, confirmed_reason = ?, "
                "confirmed_session_hash = ?, confirmed_tree_hash = ?, updated_at = ? "
                "WHERE repo = ? AND ticket = ? AND sha = ?",
                (confirm.now, confirm.reason, confirm.session_hash, confirm.tree_hash, confirm.now, repo, ticket, sha),
            )

    def alias_run_to_sha(self, repo: str, ticket: str, old_sha: str, new_sha: str, now: float) -> bool:
        """Przepisuje wynik i potwierdzenie przebiegu na nowe SHA gałęzi po rebase."""
        if not old_sha or not new_sha or old_sha == new_sha:
            return old_sha == new_sha and bool(old_sha)
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM merge_gate_runs WHERE repo = ? AND ticket = ? AND sha = ?", (repo, ticket, old_sha)).fetchone()
            if row is None:
                return False
            gates = conn.execute("SELECT * FROM merge_gate_results WHERE repo = ? AND ticket = ? AND sha = ? ORDER BY position, gate_id", (repo, ticket, old_sha)).fetchall()
            conn.execute("DELETE FROM merge_gate_results WHERE repo = ? AND ticket = ? AND sha = ?", (repo, ticket, new_sha))
            conn.execute(_RUN_INSERT_SQL, (
                repo, ticket, new_sha, row["status"], row["main_sha"], row["main_filtered_hash"],
                row["fence_hash"], row["tree_hash"], row["fence_diff"], row["summary"], "",
                row["started_at"], row["finished_at"], now, row["confirmed_at"],
                row["confirmed_reason"], row["confirmed_session_hash"], row["confirmed_tree_hash"],
            ))
            for g in gates:
                conn.execute(_RESULT_INSERT_SQL, (
                    repo, ticket, new_sha, g["gate_id"], g["position"], g["status"],
                    g["exit_code"], g["duration_ms"], g["summary"], g["log_tail"], g["tool_versions_json"],
                ))
            return True

    def delete_interrupted_runs(self) -> list[str]:
        """Usuwa przerwane przebiegi (`queued`/`running`) i zwraca ich katalogi robocze."""
        with self._tx() as conn:
            rows = conn.execute("SELECT repo, ticket, sha, work_dir FROM merge_gate_runs WHERE status IN ('queued', 'running')").fetchall()
            dirs = [str(r["work_dir"]) for r in rows if r["work_dir"]]
            for r in rows:
                self._delete_key(conn, r["repo"], r["ticket"], r["sha"])
            return dirs

    def get_main_anchor(self, repo: str) -> str | None:
        """Zwraca zapisany punkt odniesienia `main` dla repozytorium albo `None`."""
        with self._tx("BEGIN") as conn:
            row = conn.execute("SELECT main_sha FROM merge_gate_anchors WHERE repo = ?", (repo,)).fetchone()
            return str(row["main_sha"]) if row is not None else None

    def set_main_anchor(self, repo: str, main_sha: str, now: float) -> None:
        """Zapisuje punkt odniesienia `main` dla repozytorium."""
        with self._tx() as conn:
            conn.execute("INSERT OR REPLACE INTO merge_gate_anchors (repo, main_sha, updated_at) VALUES (?, ?, ?)", (repo, main_sha, now))

    def purge(self, now: float) -> int:
        """Usuwa zakończone przebiegi starsze niż 30 dni; zwraca liczbę usuniętych przebiegów."""
        with self._tx() as conn:
            return self._purge(conn, now)

    @staticmethod
    def _delete_key(conn: sqlite3.Connection, repo: str, ticket: str, sha: str) -> None:
        conn.execute("DELETE FROM merge_gate_results WHERE repo = ? AND ticket = ? AND sha = ?", (repo, ticket, sha))
        conn.execute("DELETE FROM merge_gate_runs WHERE repo = ? AND ticket = ? AND sha = ?", (repo, ticket, sha))

    @classmethod
    def _purge(cls, conn: sqlite3.Connection, now: float) -> int:
        old = conn.execute(
            "SELECT repo, ticket, sha FROM merge_gate_runs WHERE status NOT IN ('queued', 'running') AND updated_at < ?",
            (now - RETENTION_S,),
        ).fetchall()
        for r in old:
            cls._delete_key(conn, r["repo"], r["ticket"], r["sha"])
        return len(old)
