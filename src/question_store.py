"""Trwały magazyn pytań agentów w bazie SQLite WAL (AGP-043, D-02, D-15).

Zapewnia trwałą retencję pytań zadawanych przez agentów w kartach Herdr:
- PRAGMA journal_mode = WAL oraz PRAGMA busy_timeout = 5000 (D-02).
- Tabela questions przechowująca stan, treść pytania, raw_output oraz odpowiedzi Planisty i Człowieka.
- Metody: save_question, get_question, list_questions, update_answer.
- Zgodny ze standardem Second Brain Python Architecture: SRP, Protocol (DIP), pełne typowanie.
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

from src.db import open_db
from src.domain.question_windows import is_yes_no_question, question_choices
from src.domain.supervisor_answers import unpack_payload
from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.question_store")

STATE_PENDING_PLANNER = "PENDING_PLANNER"
STATE_CONSULTING = "CONSULTING"
STATE_RESOLVED_BY_PLANNER = "RESOLVED_BY_PLANNER"
STATE_PENDING_HUMAN = "PENDING_HUMAN"
STATE_RESOLVED_BY_HUMAN = "RESOLVED_BY_HUMAN"
STATE_PENDING_SUPERVISOR = "PENDING_SUPERVISOR"  # AGP-048: pytanie czeka w skrzynce Zarządcy (poziom Z2)
STATE_SUPERVISOR_ANSWERING = "SUPERVISOR_ANSWERING"  # AGP-185: AgentPulse dostarcza odpowiedź Zarządcy
STATE_RESOLVED_BY_SUPERVISOR = "RESOLVED_BY_SUPERVISOR"  # AGP-185: odpowiedź Zarządcy z cytatem dostarczona
STATE_HUMAN_ANSWERING = "HUMAN_ANSWERING"  # AGP-188: AgentPulse dostarcza odpowiedź Właściciela
STATE_STALE = "STALE"  # AGP-188: karta workera już nie czeka na to pytanie
STATE_ACTIVE_STATES = (
    STATE_PENDING_PLANNER,
    STATE_CONSULTING,
    STATE_PENDING_HUMAN,
    STATE_PENDING_SUPERVISOR,
    STATE_SUPERVISOR_ANSWERING,
    STATE_HUMAN_ANSWERING,
)
STATE_RESOLVED_STATES = (STATE_RESOLVED_BY_HUMAN, STATE_RESOLVED_BY_PLANNER, STATE_RESOLVED_BY_SUPERVISOR)
STATE_PURGEABLE_STATES = (*STATE_RESOLVED_STATES, STATE_STALE)
SUPERVISOR_PAYLOAD_COLUMN = "supervisor_payload"
_SELECT_COLUMNS = """id, ticket, worker_name, question, raw_output,
               state, planner_answer, human_answer, created_at, updated_at, supervisor_payload"""


@dataclass
class QuestionItem:
    """Reprezentacja pojedynczego pytania zgłoszonego przez pracującego workera."""

    id: str
    ticket: str
    worker_name: str
    question: str
    raw_output: str = ""
    state: str = STATE_PENDING_PLANNER
    planner_answer: str | None = None
    human_answer: str | None = None
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    supervisor_payload: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Słownik pytania: cztery pola wyniku Zarządcy (AGP-185) oraz wyliczone `choices` i `yes_no` (AGP-221).

        Bez `raw_output` (AGP-238): surowy ekran workera zostaje w magazynie, nie trafia do odpowiedzi API.
        """
        data = asdict(self)
        data.pop("raw_output")
        data.update(unpack_payload(data.pop(SUPERVISOR_PAYLOAD_COLUMN)))
        data["choices"] = [{"number": num, "label": label} for num, label in question_choices(self.question)]
        data["yes_no"] = is_yes_no_question(self.question)
        return data


@runtime_checkable
class QuestionStoreProtocol(Protocol):
    """Port trwałego magazynu pytań SQLite WAL (odwrócenie zależności DIP)."""

    def save_question(self, question: QuestionItem | dict[str, Any]) -> QuestionItem:
        """Zapisuje lub aktualizuje pytanie w trwałym magazynie."""
        ...

    def get_question(self, question_id: str) -> QuestionItem | None:
        """Zwraca pytanie o wskazanym identyfikatorze lub None."""
        ...

    def list_questions(self, filter_state: str | None = None) -> list[QuestionItem]:
        """Zwraca listę pytań opcjonalnie odfiltrowaną po stanie."""
        ...

    def update_answer(self, question_id: str, answer: str, by: str = "HUMAN") -> bool:
        """Aktualizuje odpowiedź na pytanie i zmienia odpowiednio jego stan."""
        ...

    def set_supervisor_outcome(self, question_id: str, state: str, payload: str | None) -> bool:
        """Zapisuje stan i kolumnę `supervisor_payload` wyniku Zarządcy (AGP-185)."""
        ...

    def clear(self) -> None:
        """Czyści zawartość tabeli pytań."""
        ...


class QuestionStore:
    """Implementacja trwałego magazynu pytań SQLite WAL z transakcyjnością."""

    def __init__(self, db_path: str | Path | None = None, timeout: float = 5.0) -> None:
        self.timeout = timeout
        if db_path is None:
            self.db_path: str | Path = resolve_apcfg_path(None, "agentpulse.db")
        elif str(db_path) == ":memory:":
            self.db_path = ":memory:"
        else:
            self.db_path = Path(db_path)

        self._is_memory = str(self.db_path) == ":memory:"
        self._lock = threading.Lock()
        self._mem_conn: sqlite3.Connection | None = None

        if self._is_memory:
            self._mem_conn = sqlite3.connect(":memory:", check_same_thread=False, timeout=self.timeout)
            self._mem_conn.execute("PRAGMA busy_timeout = 5000;")
            self._mem_conn.execute("PRAGMA foreign_keys = ON;")
            self._mem_conn.row_factory = sqlite3.Row

        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Dostarcza połączenie do bazy SQLite chronione blokadą i trybem WAL."""
        with self._lock:
            if self._is_memory:
                if self._mem_conn is None:
                    raise RuntimeError("Połączenie z bazą :memory: zostało zamknięte")
                yield self._mem_conn
            else:
                conn = open_db(self.db_path, timeout=self.timeout)
                try:
                    yield conn
                finally:
                    conn.close()

    def _init_schema(self) -> None:
        """Inicjalizuje schemat tabeli pytań oraz indeksy."""
        with self._connect() as conn:
            with conn:
                conn.executescript(
                    """
                    CREATE TABLE IF NOT EXISTS questions (
                        id TEXT PRIMARY KEY,
                        ticket TEXT NOT NULL,
                        worker_name TEXT NOT NULL,
                        question TEXT NOT NULL,
                        raw_output TEXT NOT NULL DEFAULT '',
                        state TEXT NOT NULL,
                        planner_answer TEXT,
                        human_answer TEXT,
                        created_at REAL NOT NULL,
                        updated_at REAL NOT NULL,
                        supervisor_payload TEXT
                    );
                    CREATE INDEX IF NOT EXISTS idx_questions_ticket ON questions(ticket);
                    CREATE INDEX IF NOT EXISTS idx_questions_state ON questions(state);
                    """
                )
                self._migrate_supervisor_payload(conn)

    @staticmethod
    def _migrate_supervisor_payload(conn: sqlite3.Connection) -> None:
        """Baza sprzed AGP-185 dostaje kolumnę `supervisor_payload` (istniejące wiersze z `NULL`)."""
        columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(questions);").fetchall()}
        if SUPERVISOR_PAYLOAD_COLUMN not in columns:
            conn.execute(f"ALTER TABLE questions ADD COLUMN {SUPERVISOR_PAYLOAD_COLUMN} TEXT;")
            logger.info("Migracja bazy pytań: dodano kolumnę %s.", SUPERVISOR_PAYLOAD_COLUMN)

    def _row_to_item(self, row: sqlite3.Row) -> QuestionItem:
        """Konwertuje wiersz SQLite na obiekt QuestionItem."""
        return QuestionItem(
            id=str(row["id"]),
            ticket=str(row["ticket"]),
            worker_name=str(row["worker_name"]),
            question=str(row["question"]),
            raw_output=str(row["raw_output"] or ""),
            state=str(row["state"]),
            planner_answer=row["planner_answer"],
            human_answer=row["human_answer"],
            created_at=float(row["created_at"]),
            updated_at=float(row["updated_at"]),
            supervisor_payload=row["supervisor_payload"],
        )

    def save_question(self, question: QuestionItem | dict[str, Any]) -> QuestionItem:
        """Zapisuje lub aktualizuje rekord pytania w SQLite WAL."""
        if isinstance(question, QuestionItem):
            item = question
        elif isinstance(question, dict):
            item = QuestionItem(
                id=str(question["id"]),
                ticket=str(question["ticket"]),
                worker_name=str(question["worker_name"]),
                question=str(question["question"]),
                raw_output=str(question.get("raw_output", "")),
                state=str(question.get("state", STATE_PENDING_PLANNER)),
                planner_answer=question.get("planner_answer"),
                human_answer=question.get("human_answer"),
                created_at=float(question.get("created_at", time.time())),
                updated_at=float(question.get("updated_at", time.time())),
            )
        else:
            raise TypeError(f"Oczekiwano QuestionItem lub dict, otrzymano {type(question)}")

        sql = """
        INSERT INTO questions (
            id, ticket, worker_name, question, raw_output,
            state, planner_answer, human_answer, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            ticket = excluded.ticket,
            worker_name = excluded.worker_name,
            question = excluded.question,
            raw_output = excluded.raw_output,
            state = excluded.state,
            planner_answer = excluded.planner_answer,
            human_answer = excluded.human_answer,
            created_at = excluded.created_at,
            updated_at = excluded.updated_at;
        """
        params = (
            item.id,
            item.ticket,
            item.worker_name,
            item.question,
            item.raw_output,
            item.state,
            item.planner_answer,
            item.human_answer,
            item.created_at,
            item.updated_at,
        )
        with self._connect() as conn:
            with conn:
                conn.execute(sql, params)
        logger.debug("Zapisano pytanie %s (%s) w SQLite WAL", item.id, item.ticket)
        return item

    def get_question(self, question_id: str) -> QuestionItem | None:
        """Pobiera pojedyncze pytanie po identyfikatorze."""
        sql = f"SELECT {_SELECT_COLUMNS} FROM questions WHERE id = ?;"
        with self._connect() as conn:
            row = conn.execute(sql, (question_id,)).fetchone()
            if row is None:
                return None
            return self._row_to_item(row)

    def list_questions(self, filter_state: str | None = None) -> list[QuestionItem]:
        """Zwraca listę pytań posortowaną chronologicznie, opcjonalnie przefiltrowaną po stanie."""
        if filter_state:
            sql = f"SELECT {_SELECT_COLUMNS} FROM questions WHERE state = ? ORDER BY created_at ASC;"
            params: tuple[Any, ...] = (filter_state,)
        else:
            sql = f"SELECT {_SELECT_COLUMNS} FROM questions ORDER BY created_at ASC;"
            params = ()

        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_item(r) for r in rows]

    def update_answer(self, question_id: str, answer: str, by: str = "HUMAN") -> bool:
        """Aktualizuje odpowiedź na pytanie w bazie (HUMAN, PLANNER lub ESCALATE)."""
        now = time.time()
        by_upper = by.upper()
        if by_upper == "HUMAN":
            sql = "UPDATE questions SET human_answer = ?, state = ?, updated_at = ? WHERE id = ?;"
            params = (answer, STATE_RESOLVED_BY_HUMAN, now, question_id)
        elif by_upper == "PLANNER":
            sql = "UPDATE questions SET planner_answer = ?, state = ?, updated_at = ? WHERE id = ?;"
            params = (answer, STATE_RESOLVED_BY_PLANNER, now, question_id)
        elif by_upper in ("ESCALATE", "ESCALATION"):
            esc_text = f"[Eskalacja]: {answer}" if answer else "[Eskalacja]"
            sql = "UPDATE questions SET planner_answer = ?, state = ?, updated_at = ? WHERE id = ?;"
            params = (esc_text, STATE_PENDING_HUMAN, now, question_id)
        else:
            sql = "UPDATE questions SET human_answer = ?, updated_at = ? WHERE id = ?;"
            params = (answer, now, question_id)

        with self._connect() as conn:
            with conn:
                cur = conn.execute(sql, params)
                return cur.rowcount > 0

    def set_supervisor_outcome(self, question_id: str, state: str, payload: str | None) -> bool:
        """Zapisuje stan i kolumnę `supervisor_payload` wyniku Zarządcy; `save_question` jej nie zmienia (AGP-185)."""
        sql = "UPDATE questions SET state = ?, supervisor_payload = ?, updated_at = ? WHERE id = ?;"
        with self._connect() as conn:
            with conn:
                cur = conn.execute(sql, (state, payload, time.time(), question_id))
                return cur.rowcount > 0

    def delete_question(self, question_id: str) -> bool:
        """Usuwa pytanie o wskazanym identyfikatorze."""
        sql = "DELETE FROM questions WHERE id = ?;"
        with self._connect() as conn:
            with conn:
                cur = conn.execute(sql, (question_id,))
                return cur.rowcount > 0

    def purge_resolved_questions(self, retention_days: int = 60, now: float | None = None) -> int:
        """Usuwa wyłącznie zakończone pytania (`RESOLVED_*` i `STALE`) starsze niż `max(1, retention_days)` dni (AGP-134, AGP-188)."""
        now_ts = time.time() if now is None else float(now)
        cutoff = now_ts - max(1, int(retention_days)) * 86400.0
        placeholders = ", ".join("?" for _ in STATE_PURGEABLE_STATES)
        sql = f"DELETE FROM questions WHERE state IN ({placeholders}) AND updated_at < ?;"
        with self._connect() as conn:
            with conn:
                cur = conn.execute(sql, (*STATE_PURGEABLE_STATES, cutoff))
                return max(0, int(cur.rowcount))

    def clear(self) -> None:
        """Czyści całą tabelę pytań."""
        with self._connect() as conn:
            with conn:
                conn.execute("DELETE FROM questions;")

    def close(self) -> None:
        """Zamyka ewentualne stałe połączenie (:memory:)."""
        with self._lock:
            if self._mem_conn is not None:
                self._mem_conn.close()
                self._mem_conn = None
