"""Trwały stan nadzoru przekazania zadania recenzentowi QA (AGP-092, D-16).

Jeden plik `.apcfg/qa_dispatch.json` (ten sam katalog co `daemon_control.json`), klucz `"<repo>::<ticket>"`.
Stan przeżywa restart kontenera: po starcie `QASupervisor` adoptuje recenzenta wskazanego przez `pane_id`,
`terminal_id` i `agent_session` zamiast zlecać recenzję drugi raz.

`updated_at` zmienia się wyłącznie przy zmianie stanu, liczby prób albo `reviewer_status`, żeby ETag
`/api/pulse` (AGP-064) nie unieważniał się bez zmiany treści.
"""
from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.io_utils import atomic_read_json, atomic_write_json

logger = logging.getLogger("agentpulse.qa_dispatch_state")

STATE_QUEUED = "queued"
STATE_STARTING = "starting"
STATE_RUNNING = "running"
STATE_BLOCKED = "blocked"
STATE_COOLDOWN = "cooldown"
STATE_EXHAUSTED = "exhausted"
STATE_AWAITING_FIX = "awaiting_fix"
STATE_ESCALATED = "escalated"
STATE_CONFIG_ERROR = "config_error"
STATE_LIMIT_WAIT = "limit_wait"
STATES = (
    STATE_QUEUED, STATE_STARTING, STATE_RUNNING, STATE_BLOCKED, STATE_COOLDOWN,
    STATE_EXHAUSTED, STATE_AWAITING_FIX, STATE_ESCALATED, STATE_CONFIG_ERROR, STATE_LIMIT_WAIT,
)
# Stany, w których recenzent jest (albo może być) żywy — karty worktree nie wolno wtedy sprzątać
# (`limit_wait`, AGP-137: karta recenzenta czeka na reset limitu konta).
ACTIVE_STATES = (STATE_QUEUED, STATE_STARTING, STATE_RUNNING, STATE_BLOCKED, STATE_LIMIT_WAIT)
REVIEWER_STATUSES = ("working", "idle", "done", "blocked", "missing")

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Pola, których zmiana odświeża `updated_at` (reszta zmienia treść bez zmiany znacznika).
_STAMPING_FIELDS = ("state", "attempts", "reviewer_status")
_RECORD_FIELDS = (
    "round", "state", "attempts", "last_error", "next_retry_at", "started_at", "updated_at",
    "pane_id", "terminal_id", "agent_session", "tab_id", "reviewer_status", "nonce", "reviewed_head",
    "fix_state", "fix_last", "fix_attempts", "fix_retry_at", "fix_pane_id", "fix_seq", "fix_commit",
    "limit_until", "limit_resends",
)


def utc_now() -> datetime:
    """Bieżąca chwila UTC (domyślny zegar magazynu)."""
    return datetime.now(timezone.utc)


def format_time(moment: datetime) -> str:
    """Znacznik czasu w formacie kontraktu (`date-time`, UTC)."""
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def parse_time(value: str | None) -> datetime | None:
    """Odczyt znacznika zapisanego przez `format_time`; błąd formatu ⇒ None."""
    if not value:
        return None
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def make_key(repo: str, ticket: str) -> str:
    return f"{repo}::{ticket}"


class QADispatchStore:
    """Atomowy magazyn rekordów nadzoru; bezpieczny wątkowo, zapis tylko przy realnej zmianie."""

    def __init__(self, path: Path | str, *, clock: Callable[[], datetime] = utc_now) -> None:
        self._path = Path(path)
        self._clock = clock
        self._lock = threading.Lock()
        self._records: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        data = atomic_read_json(self._path, default={})
        if not isinstance(data, dict):
            logger.warning("Plik stanu %s ma niepoprawny kształt — start z pustym stanem nadzoru QA.", self._path)
            return {}
        return {str(k): dict(v) for k, v in data.items() if isinstance(v, dict)}

    def _flush(self) -> None:
        try:
            atomic_write_json(self._path, self._records)
        except OSError as exc:
            logger.error("Nie zapisano stanu nadzoru QA %s: %s", self._path, exc)

    def get(self, repo: str, ticket: str) -> dict[str, Any] | None:
        with self._lock:
            rec = self._records.get(make_key(repo, ticket))
            return dict(rec) if rec is not None else None

    def for_repo(self, repo: str) -> dict[str, dict[str, Any]]:
        """Rekordy repozytorium w postaci `{ticket: rekord}`."""
        prefix = make_key(repo, "")
        with self._lock:
            return {k[len(prefix):]: dict(v) for k, v in self._records.items() if k.startswith(prefix)}

    def update(self, repo: str, ticket: str, **fields: Any) -> dict[str, Any]:
        """Scala `fields` z rekordem (tworzy go, gdy brak); zapis i `updated_at` tylko przy zmianie treści."""
        unknown = set(fields) - set(_RECORD_FIELDS)
        if unknown:
            raise ValueError(f"Nieznane pola rekordu nadzoru QA: {sorted(unknown)}")
        key = make_key(repo, ticket)
        with self._lock:
            old = self._records.get(key)
            new = dict(old) if old is not None else {"attempts": 0, "started_at": None}
            new.update(fields)
            changed = old is None or any(new.get(f) != old.get(f) for f in _RECORD_FIELDS if f != "updated_at")
            if not changed:
                return dict(new)
            if old is None or any(new.get(f) != old.get(f) for f in _STAMPING_FIELDS):
                new["updated_at"] = format_time(self._clock())
            else:
                new["updated_at"] = old.get("updated_at") or format_time(self._clock())
            self._records[key] = new
            self._flush()
            return dict(new)

    def delete(self, repo: str, ticket: str) -> bool:
        with self._lock:
            if self._records.pop(make_key(repo, ticket), None) is None:
                return False
            self._flush()
            return True
