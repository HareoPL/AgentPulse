"""Czysta logika domenowa trybu pracy i bezczynności AgentPulse (AGP-166).

Moduł bez I/O z wstrzykiwanym zegarem:
- normalizacja i ograniczanie do zakresu ustawień `poll_interval_sec`, `idle_poll_interval_sec`, `idle_after_sec`,
- wątkowo-bezpieczny stan ostatniej aktywności (`ActivityTracker`) z wyznaczaniem trybu `active` / `idle` i odstępu cyklu,
- czyste predykaty oceny źródeł aktywności (snapshot Herdr `agents[]`, lista `busy`, stan przełącznika AI).
"""
from __future__ import annotations

import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

MODE_ACTIVE = "active"
MODE_IDLE = "idle"

POLL_INTERVAL_MIN = 1
POLL_INTERVAL_MAX = 300
DEFAULT_POLL_INTERVAL_SEC = 5

IDLE_POLL_INTERVAL_MIN = 5
IDLE_POLL_INTERVAL_MAX = 600
DEFAULT_IDLE_POLL_INTERVAL_SEC = 30

IDLE_AFTER_MIN = 0
IDLE_AFTER_MAX = 3600
DEFAULT_IDLE_AFTER_SEC = 120

IDLE_FULL_SCAN_S = 600

ACTIVE_HERDR_STATUSES: frozenset[str] = frozenset({"working", "blocked"})
ACTIVITY_BUSY_KINDS: frozenset[str] = frozenset({"signoff", "launch", "qa"})


@dataclass(frozen=True)
class ActivitySettings:
    """Znormalizowane ustawienia odstępów i czasu przejścia w bezczynność (sekundy)."""

    poll_interval_sec: int = DEFAULT_POLL_INTERVAL_SEC
    idle_poll_interval_sec: int = DEFAULT_IDLE_POLL_INTERVAL_SEC
    idle_after_sec: int = DEFAULT_IDLE_AFTER_SEC


def clamp_int(value: Any, *, minimum: int, maximum: int, default: int) -> int:
    """Ogranicza liczbę całkowitą do zakresu [minimum, maximum]; wartość niecałkowita ⇒ `default`."""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    if value < minimum:
        return minimum
    if value > maximum:
        return maximum
    return value


def normalize_activity_settings(cfg: Mapping[str, Any] | None) -> ActivitySettings:
    """Wyznacza ograniczone ustawienia aktywności z `daemon_control.json`; `idle_poll_interval_sec >= poll_interval_sec`."""
    source: Mapping[str, Any] = cfg if isinstance(cfg, Mapping) else {}
    poll = clamp_int(
        source.get("poll_interval_sec"),
        minimum=POLL_INTERVAL_MIN,
        maximum=POLL_INTERVAL_MAX,
        default=DEFAULT_POLL_INTERVAL_SEC,
    )
    idle_poll = clamp_int(
        source.get("idle_poll_interval_sec"),
        minimum=IDLE_POLL_INTERVAL_MIN,
        maximum=IDLE_POLL_INTERVAL_MAX,
        default=DEFAULT_IDLE_POLL_INTERVAL_SEC,
    )
    if idle_poll < poll:
        idle_poll = poll
    idle_after = clamp_int(
        source.get("idle_after_sec"),
        minimum=IDLE_AFTER_MIN,
        maximum=IDLE_AFTER_MAX,
        default=DEFAULT_IDLE_AFTER_SEC,
    )
    return ActivitySettings(
        poll_interval_sec=poll,
        idle_poll_interval_sec=idle_poll,
        idle_after_sec=idle_after,
    )


def has_active_herdr_agent(snapshot: Mapping[str, Any] | None) -> bool:
    """True, gdy w `snapshot["agents"]` istnieje wpis z `agent_status` równym `working` albo `blocked`."""
    if not isinstance(snapshot, Mapping):
        return False
    agents = snapshot.get("agents")
    if not isinstance(agents, Sequence) or isinstance(agents, (str, bytes)):
        return False
    for entry in agents:
        if not isinstance(entry, Mapping):
            continue
        status = str(entry.get("agent_status") or "").strip().lower()
        if status in ACTIVE_HERDR_STATUSES:
            return True
    return False


def has_activity_busy_item(busy_items: Sequence[Mapping[str, Any]]) -> bool:
    """True, gdy lista operacji w toku zawiera `signoff`, `launch` albo `qa` (`scan` nie jest aktywnością)."""
    for item in busy_items:
        if isinstance(item, Mapping) and item.get("kind") in ACTIVITY_BUSY_KINDS:
            return True
    return False


def is_ai_switch_active(ai_switch_status: Mapping[str, Any] | None) -> bool:
    """True, gdy stan przełącznika AI jest różny od `idle` (np. `pending`, `switching`, `failed`)."""
    if not isinstance(ai_switch_status, Mapping):
        return False
    state = ai_switch_status.get("state")
    if not isinstance(state, str):
        return False
    normalized = state.strip().lower()
    return bool(normalized) and normalized != MODE_IDLE


def _format_utc(moment: datetime) -> str:
    utc_dt = moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)
    return utc_dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _default_wall_clock() -> datetime:
    return datetime.now(timezone.utc)


class ActivityTracker:
    """Wątkowo-bezpieczny rejestr ostatniej aktywności z wyznaczaniem trybu `active` / `idle`."""

    def __init__(
        self,
        clock: Callable[[], float] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock: Callable[[], float] = clock or time.monotonic
        self._wall_clock: Callable[[], datetime] = wall_clock or _default_wall_clock
        self._lock = threading.Lock()
        # Start procesu liczy się jako początkowa aktywność.
        self._last_activity_mono: float = float(self._clock())
        self._last_activity_at: str | None = _format_utc(self._wall_clock())

    def note_activity(self, now: float | None = None, at: datetime | None = None) -> str:
        """Zapisuje bieżącą (lub przekazaną) chwilę aktywności i zwraca znacznik ISO 8601 UTC."""
        with self._lock:
            mono = float(self._clock()) if now is None else float(now)
            moment = self._wall_clock() if at is None else at
            formatted = _format_utc(moment)
            self._last_activity_mono = mono
            self._last_activity_at = formatted
            return formatted

    def mode(self, settings: ActivitySettings, now: float | None = None) -> str:
        """Zwraca `active`, gdy od ostatniej aktywności minęło mniej niż `idle_after_sec`, inaczej `idle`."""
        current_mode, _ = self.snapshot(settings, now=now)
        return current_mode

    def interval_for(self, settings: ActivitySettings, now: float | None = None) -> int:
        """Zwraca odstęp cyklu właściwy dla bieżącego trybu aktywności."""
        if self.mode(settings, now=now) == MODE_ACTIVE:
            return settings.poll_interval_sec
        return settings.idle_poll_interval_sec

    def last_activity_at(self) -> str | None:
        """Zwraca znacznik ISO 8601 UTC ostatniej aktywności."""
        with self._lock:
            return self._last_activity_at

    def snapshot(self, settings: ActivitySettings, now: float | None = None) -> tuple[str, str | None]:
        """Atomowo odczytuje bieżący tryb (`active` | `idle`) oraz `last_activity_at`."""
        with self._lock:
            current = float(self._clock()) if now is None else float(now)
            elapsed = max(0.0, current - self._last_activity_mono)
            current_mode = MODE_ACTIVE if elapsed < settings.idle_after_sec else MODE_IDLE
            return current_mode, self._last_activity_at
