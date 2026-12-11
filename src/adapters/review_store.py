"""Magazyn zdarzeń `READY_FOR_REVIEW` i szkiców Zarządcy w tabeli `supervisor_reviews` (AGP-180, D-02, D-26).

Ta sama baza co tabela `questions` (`.apcfg/agentpulse.db`, `src.db.open_db` — WAL, `busy_timeout`). Na ticket jeden
wiersz `(repo, ticket)` i jeden aktualny szkic; wiersze `CLOSED` żyją 30 dni od odbioru. Stałe stanów i retencji są
zapisane wprost (adapter nie importuje domeny); parzystość z `src.domain.supervisor_review` sprawdza test.
Błąd SQLite nie wychodzi do wywołującego: ostrzeżenie w logu i wynik pusty albo `"not_found"`.
"""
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

logger = logging.getLogger("agentpulse.review_store")

DB_FILENAME = "agentpulse.db"
MEMORY_DB = ":memory:"
STATE_PENDING = "PENDING_SUPERVISOR"
STATE_DRAFTED = "DRAFTED"
STATE_CLOSED = "CLOSED"
RETENTION_S = 30 * 86400
SAVE_OK, SAVE_NOT_FOUND, SAVE_CLOSED = "ok", "not_found", "closed"

_COLUMNS = "id, repo, ticket, head, state, created_at, drafted_at, closed_at, draft_head, draft_json"
_SCHEMA = """
CREATE TABLE IF NOT EXISTS supervisor_reviews (
    id TEXT PRIMARY KEY,
    repo TEXT NOT NULL,
    ticket TEXT NOT NULL,
    head TEXT NOT NULL,
    state TEXT NOT NULL,
    created_at REAL NOT NULL,
    drafted_at REAL,
    closed_at REAL,
    draft_head TEXT,
    draft_json TEXT,
    UNIQUE (repo, ticket)
);
"""


def _row_dict(row: sqlite3.Row) -> dict[str, Any]:
    return {key: row[key] for key in row.keys()}


class ReviewStore:
    """Tabela `supervisor_reviews`; baza otwierana leniwie przy pierwszym użyciu (fixture testów nie tworzy pliku)."""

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
        """Jedna transakcja (zapis: `BEGIN IMMEDIATE`) pod blokadą procesu; połączenie plikowe zamykane także przy wyjątku."""
        with self._lock:
            conn = self._open()
            try:
                self._ensure_schema(conn)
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
        """Zamyka połączenie `:memory:` (pliki otwierane są na czas jednej transakcji)."""
        with self._lock:
            if self._mem_conn is not None:
                self._mem_conn.close()
                self._mem_conn = None
                self._schema_ready = False

    def record_ready(self, repo: str, ticket: str, head: str, now: float, new_id: str) -> str:
        """Zdarzenie po `QA PASS`; zwraca `id` aktualnego zdarzenia ticketu albo `""` przy błędzie bazy.

        Otwarty wiersz z innym HEAD dostaje `new_id`, nowy HEAD i stan `PENDING_SUPERVISOR`, a szkic zostaje (staje się
        nieaktualny) — stary `id` daje od tej chwili `review_not_found`, więc szkic oparty na starszym HEAD nie zapisze się.
        """
        try:
            with self._tx() as conn:
                event_id = self._upsert_ready(conn, (repo, ticket), head, now, new_id)
                self._purge(conn, now)
            return event_id
        except sqlite3.Error as exc:
            logger.warning("Magazyn zdarzeń Zarządcy: zapis READY_FOR_REVIEW %s/%s nieudany: %s", repo, ticket, exc)
            return ""

    @staticmethod
    def _upsert_ready(conn: sqlite3.Connection, key: tuple[str, str], head: str, now: float, new_id: str) -> str:
        """Wiersz `key = (repo, ticket)` po `QA PASS` w otwartej transakcji; zwraca `id` aktualnego zdarzenia."""
        row = conn.execute("SELECT id, state, head FROM supervisor_reviews WHERE repo = ? AND ticket = ?", key).fetchone()
        is_open = row is not None and row["state"] != STATE_CLOSED
        if is_open and row["head"] == head:
            return str(row["id"])
        if is_open:
            conn.execute(
                "UPDATE supervisor_reviews SET id = ?, head = ?, created_at = ?, state = ? WHERE id = ?",
                (new_id, head, now, STATE_PENDING, row["id"]),
            )
            return new_id
        if row is not None:
            conn.execute("DELETE FROM supervisor_reviews WHERE id = ?", (row["id"],))
        conn.execute(
            "INSERT INTO supervisor_reviews (id, repo, ticket, head, state, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (new_id, *key, head, STATE_PENDING, now),
        )
        return new_id

    def _select(self, where: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
        try:
            with self._tx("BEGIN") as conn:
                rows = conn.execute(f"SELECT {_COLUMNS} FROM supervisor_reviews WHERE {where}", params).fetchall()
            return [_row_dict(row) for row in rows]
        except sqlite3.Error as exc:
            logger.warning("Magazyn zdarzeń Zarządcy: odczyt nieudany: %s", exc)
            return []

    def pending(self, now: float) -> list[dict[str, Any]]:
        """Wiersze `PENDING_SUPERVISOR` utworzone nie później niż `now` (zegar wywołującego), najstarsze pierwsze."""
        return self._select("state = ? AND created_at <= ? ORDER BY created_at, id", (STATE_PENDING, now))

    def get(self, event_id: str) -> dict[str, Any] | None:
        """Wiersz zdarzenia o identyfikatorze `event_id` albo `None`."""
        rows = self._select("id = ?", (event_id,))
        return rows[0] if rows else None

    def latest_draft(self, repo: str, ticket: str) -> dict[str, Any] | None:
        """Otwarty wiersz ticketu ze szkicem; `fields` = cztery pola szkicu (uszkodzony JSON ⇒ `None`)."""
        rows = self._select(
            "repo = ? AND ticket = ? AND state != ? AND draft_json IS NOT NULL", (repo, ticket, STATE_CLOSED),
        )
        if not rows:
            return None
        row = rows[0]
        try:
            fields = json.loads(str(row["draft_json"]))
        except ValueError as exc:
            logger.warning("Magazyn zdarzeń Zarządcy: uszkodzony szkic %s: %s", row["id"], exc)
            return None
        return {**row, "fields": fields} if isinstance(fields, dict) else None

    def save_draft(self, event_id: str, fields: Mapping[str, str], now: float) -> str:
        """Szkic dla zdarzenia: `"ok"` (stan `DRAFTED`, `draft_head` = HEAD zdarzenia), `"not_found"` albo `"closed"`."""
        try:
            with self._tx() as conn:
                updated = conn.execute(
                    "UPDATE supervisor_reviews SET state = ?, drafted_at = ?, draft_head = head, draft_json = ? "
                    "WHERE id = ? AND state != ?",
                    (STATE_DRAFTED, now, json.dumps(dict(fields), ensure_ascii=False), event_id, STATE_CLOSED),
                ).rowcount
                if updated:
                    return SAVE_OK
                row = conn.execute("SELECT state FROM supervisor_reviews WHERE id = ?", (event_id,)).fetchone()
            return SAVE_CLOSED if row is not None else SAVE_NOT_FOUND
        except sqlite3.Error as exc:
            logger.warning("Magazyn zdarzeń Zarządcy: zapis szkicu %s nieudany: %s", event_id, exc)
            return SAVE_NOT_FOUND

    def close(self, repo: str, ticket: str, now: float) -> None:
        """Zamyka otwarte zdarzenie ticketu po odbiorze (stan `CLOSED`, `closed_at`) i sprząta stare wiersze."""
        try:
            with self._tx() as conn:
                conn.execute(
                    "UPDATE supervisor_reviews SET state = ?, closed_at = ? WHERE repo = ? AND ticket = ? AND state != ?",
                    (STATE_CLOSED, now, repo, ticket, STATE_CLOSED),
                )
                self._purge(conn, now)
        except sqlite3.Error as exc:
            logger.warning("Magazyn zdarzeń Zarządcy: zamknięcie %s/%s nieudane: %s", repo, ticket, exc)

    def purge(self, now: float) -> int:
        """Usuwa wiersze `CLOSED` zamknięte ponad 30 dni przed `now`; zwraca liczbę usuniętych."""
        try:
            with self._tx() as conn:
                return self._purge(conn, now)
        except sqlite3.Error as exc:
            logger.warning("Magazyn zdarzeń Zarządcy: retencja nieudana: %s", exc)
            return 0

    @staticmethod
    def _purge(conn: sqlite3.Connection, now: float) -> int:
        return conn.execute(
            "DELETE FROM supervisor_reviews WHERE state = ? AND closed_at < ?", (STATE_CLOSED, now - RETENTION_S),
        ).rowcount


_GLOBAL_STORE: ReviewStore | None = None
_STORE_INIT_LOCK = threading.Lock()


def get_review_store(db_path: str | Path | None = None) -> ReviewStore:
    """Jeden magazyn w procesie (wzorem `get_question_buffer`); `db_path` inny niż bieżący zastępuje obiekt."""
    global _GLOBAL_STORE
    with _STORE_INIT_LOCK:
        if _GLOBAL_STORE is None:
            _GLOBAL_STORE = ReviewStore(db_path)
        elif db_path is not None and str(_GLOBAL_STORE.db_path) != str(db_path):
            _GLOBAL_STORE.shutdown()
            _GLOBAL_STORE = ReviewStore(db_path)
        return _GLOBAL_STORE


def reset_review_store(db_path: str | Path | None = None) -> ReviewStore | None:
    """Testy: zamyka poprzedni magazyn i ustawia nowy na `db_path` (`None` ⇒ wybór przy następnym `get_review_store`)."""
    global _GLOBAL_STORE
    with _STORE_INIT_LOCK:
        if _GLOBAL_STORE is not None:
            _GLOBAL_STORE.shutdown()
        _GLOBAL_STORE = ReviewStore(db_path) if db_path is not None else None
        return _GLOBAL_STORE
