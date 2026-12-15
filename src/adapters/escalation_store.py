"""Magazyn zdarzeń `QA_FAILED` i diagnoz Zarządcy w tabeli `supervisor_escalations` (AGP-222, D-09, D-26)."""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.db import open_db
from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.escalation_store")

DB_FILENAME, MEMORY_DB = "agentpulse.db", ":memory:"
STATE_PENDING, STATE_DIAGNOSED, STATE_CLOSED = "PENDING_SUPERVISOR", "DIAGNOSED", "CLOSED"
RETENTION_S = 30 * 86400
SAVE_OK, SAVE_NOT_FOUND, SAVE_CLOSED = "ok", "not_found", "closed"
RESERVE_OK, RESERVE_NOT_FOUND, RESERVE_CLOSED, RESERVE_NOT_DIAGNOSED, RESERVE_ALREADY = (
    "ok", "not_found", "closed", "not_diagnosed", "already",
)
_COLUMNS = "id, repo, ticket, round, head, state, created_at, diagnosed_at, closed_at, fix_sent_at, diagnosis_json"
_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS supervisor_escalations ("
    "id TEXT PRIMARY KEY, repo TEXT NOT NULL, ticket TEXT NOT NULL, round INTEGER NOT NULL, head TEXT NOT NULL, "
    "state TEXT NOT NULL, created_at REAL NOT NULL, diagnosed_at REAL, closed_at REAL, fix_sent_at REAL, "
    "diagnosis_json TEXT, UNIQUE (repo, ticket));"
)


class EscalationStore:
    """Tabela `supervisor_escalations`; baza otwierana leniwie przy pierwszym użyciu."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        if db_path is None:
            self.db_path: str | Path = resolve_apcfg_path(None, DB_FILENAME)
        else:
            self.db_path = MEMORY_DB if str(db_path) == MEMORY_DB else Path(db_path)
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

    @contextmanager
    def _tx(self, begin: str = "BEGIN IMMEDIATE") -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = self._open()
            try:
                if not self._schema_ready:
                    conn.executescript(_SCHEMA)
                    self._schema_ready = True
                conn.execute(begin)
                try:
                    yield conn
                except BaseException:
                    conn.execute("ROLLBACK")
                    raise
                conn.execute("COMMIT")
            finally:
                if conn is not self._mem_conn:
                    conn.close()

    def shutdown(self) -> None:
        with self._lock:
            if self._mem_conn is not None:
                self._mem_conn.close()
                self._mem_conn, self._schema_ready = None, False

    def record_escalated(self, repo: str, ticket: str, round_num: int, head: str, *now_and_id: Any) -> str:
        """Zapis `QA_FAILED`: `(repo, ticket, round, head, now, new_id)` ⇒ `id` albo `""` (już zamknięte / błąd)."""
        now, new_id = float(now_and_id[0]), str(now_and_id[1])
        try:
            with self._tx() as conn:
                event_id = self._upsert(conn, (repo, ticket, round_num, head, now, new_id))
                self._purge(conn, now)
            return event_id
        except sqlite3.Error as exc:
            logger.warning("Magazyn eskalacji QA: zapis %s/%s nieudany: %s", repo, ticket, exc)
            return ""

    @staticmethod
    def _upsert(conn: sqlite3.Connection, item: tuple[str, str, int, str, float, str]) -> str:
        repo, ticket, round_num, head, now, new_id = item
        row = conn.execute("SELECT id, state, round, head FROM supervisor_escalations WHERE repo = ? AND ticket = ?", (repo, ticket)).fetchone()
        same = row is not None and int(row["round"]) == round_num and str(row["head"]) == head
        if row is not None and row["state"] == STATE_CLOSED and same:
            return ""
        if row is not None and row["state"] != STATE_CLOSED:
            if same:
                return str(row["id"])
            conn.execute(
                "UPDATE supervisor_escalations SET id = ?, round = ?, head = ?, created_at = ?, state = ?, "
                "diagnosed_at = NULL, closed_at = NULL, fix_sent_at = NULL, diagnosis_json = NULL WHERE id = ?",
                (new_id, round_num, head, now, STATE_PENDING, row["id"]),
            )
            return new_id
        if row is not None:
            conn.execute("DELETE FROM supervisor_escalations WHERE id = ?", (row["id"],))
        conn.execute(
            "INSERT INTO supervisor_escalations (id, repo, ticket, round, head, state, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (new_id, repo, ticket, round_num, head, STATE_PENDING, now),
        )
        return new_id

    def _select(self, where: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        try:
            with self._tx("BEGIN") as conn:
                return [{k: r[k] for k in r.keys()} for r in conn.execute(f"SELECT {_COLUMNS} FROM supervisor_escalations WHERE {where}", params)]
        except sqlite3.Error as exc:
            logger.warning("Magazyn eskalacji QA: odczyt nieudany: %s", exc)
            return []

    def last_round(self, repo: str, ticket: str) -> int | None:
        rows = self._select("repo = ? AND ticket = ?", (repo, ticket))
        return int(rows[0]["round"]) if rows else None

    def pending(self, now: float) -> list[dict[str, Any]]:
        return self._select("state = ? AND created_at <= ? ORDER BY created_at, id", (STATE_PENDING, now))

    def list_open(self) -> list[dict[str, Any]]:
        return self._select("state IN (?, ?) ORDER BY created_at, id", (STATE_PENDING, STATE_DIAGNOSED))

    def get(self, event_id: str) -> dict[str, Any] | None:
        rows = self._select("id = ?", (event_id,))
        return rows[0] if rows else None

    def save_diagnosis(self, event_id: str, diagnosis: Mapping[str, Any], now: float) -> str:
        payload = json.dumps({k: str(diagnosis[k]) for k in ("option", "cause", "rationale")}, ensure_ascii=False)
        try:
            with self._tx() as conn:
                if conn.execute(
                    "UPDATE supervisor_escalations SET state = ?, diagnosed_at = ?, diagnosis_json = ? WHERE id = ? AND state != ?",
                    (STATE_DIAGNOSED, now, payload, event_id, STATE_CLOSED),
                ).rowcount:
                    return SAVE_OK
                row = conn.execute("SELECT state FROM supervisor_escalations WHERE id = ?", (event_id,)).fetchone()
            return SAVE_CLOSED if row is not None else SAVE_NOT_FOUND
        except sqlite3.Error as exc:
            logger.warning("Magazyn eskalacji QA: zapis diagnozy %s nieudany: %s", event_id, exc)
            return SAVE_NOT_FOUND

    def reserve_fix(self, event_id: str, now: float) -> str:
        try:
            with self._tx() as conn:
                if conn.execute(
                    "UPDATE supervisor_escalations SET fix_sent_at = ? WHERE id = ? AND state = ? AND fix_sent_at IS NULL",
                    (now, event_id, STATE_DIAGNOSED),
                ).rowcount:
                    return RESERVE_OK
                row = conn.execute("SELECT state FROM supervisor_escalations WHERE id = ?", (event_id,)).fetchone()
            if row is None:
                return RESERVE_NOT_FOUND
            return RESERVE_CLOSED if row["state"] == STATE_CLOSED else (RESERVE_NOT_DIAGNOSED if row["state"] != STATE_DIAGNOSED else RESERVE_ALREADY)
        except sqlite3.Error as exc:
            logger.warning("Magazyn eskalacji QA: rezerwacja opcji A %s nieudana: %s", event_id, exc)
            return RESERVE_NOT_FOUND

    def _exec(self, sql: str, params: tuple[Any, ...], purge_now: float | None = None) -> None:
        try:
            with self._tx() as conn:
                conn.execute(sql, params)
                if purge_now is not None:
                    self._purge(conn, purge_now)
        except sqlite3.Error as exc:
            logger.warning("Magazyn eskalacji QA: zapis nieudany: %s", exc)

    def release_fix(self, event_id: str) -> None:
        self._exec("UPDATE supervisor_escalations SET fix_sent_at = NULL WHERE id = ?", (event_id,))

    def close(self, repo: str, ticket: str, now: float) -> None:
        self._exec("UPDATE supervisor_escalations SET state = ?, closed_at = ? WHERE repo = ? AND ticket = ? AND state != ?", (STATE_CLOSED, now, repo, ticket, STATE_CLOSED), now)

    def close_before_round(self, repo: str, ticket: str, round_num: int, now: float) -> None:
        self._exec("UPDATE supervisor_escalations SET state = ?, closed_at = ? WHERE repo = ? AND ticket = ? AND state != ? AND round < ?", (STATE_CLOSED, now, repo, ticket, STATE_CLOSED, round_num), now)

    def purge(self, now: float) -> int:
        try:
            with self._tx() as conn:
                return self._purge(conn, now)
        except sqlite3.Error as exc:
            logger.warning("Magazyn eskalacji QA: retencja nieudana: %s", exc)
            return 0

    @staticmethod
    def _purge(conn: sqlite3.Connection, now: float) -> int:
        return conn.execute("DELETE FROM supervisor_escalations WHERE state = ? AND closed_at < ?", (STATE_CLOSED, now - RETENTION_S)).rowcount


_GLOBAL_STORE: EscalationStore | None = None
_STORE_INIT_LOCK = threading.Lock()


def get_escalation_store(db_path: str | Path | None = None) -> EscalationStore:
    global _GLOBAL_STORE
    with _STORE_INIT_LOCK:
        if _GLOBAL_STORE is None or (db_path is not None and str(_GLOBAL_STORE.db_path) != str(db_path)):
            if _GLOBAL_STORE is not None:
                _GLOBAL_STORE.shutdown()
            _GLOBAL_STORE = EscalationStore(db_path)
        return _GLOBAL_STORE


def reset_escalation_store(db_path: str | Path | None = None) -> EscalationStore | None:
    global _GLOBAL_STORE
    with _STORE_INIT_LOCK:
        if _GLOBAL_STORE is not None:
            _GLOBAL_STORE.shutdown()
        _GLOBAL_STORE = EscalationStore(db_path) if db_path is not None else None
        return _GLOBAL_STORE
