"""Sesje przeglądarki AgentPulse w pamięci procesu (D-19, AGP-104).

Sesja nie wygasa: restart serwera czyści magazyn, więc po restarcie potrzebne jest nowe logowanie (D-19).
"""
from __future__ import annotations

import secrets
import threading

SESSION_ID_BYTES = 32


class SessionStore:
    """Zbiór ważnych identyfikatorów sesji; bezpieczny dla wątków serwera `ThreadingHTTPServer`."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sessions: set[str] = set()

    def create(self) -> str:
        """Nowa sesja z losowym identyfikatorem (`secrets.token_urlsafe`)."""
        sid = secrets.token_urlsafe(SESSION_ID_BYTES)
        with self._lock:
            self._sessions.add(sid)
        return sid

    def is_valid(self, sid: str) -> bool:
        """True wyłącznie dla identyfikatora z `create()`, który nie został unieważniony."""
        if not sid:
            return False
        with self._lock:
            return sid in self._sessions

    def revoke(self, sid: str) -> None:
        """Unieważnia sesję; nieznany identyfikator nic nie zmienia."""
        with self._lock:
            self._sessions.discard(sid)
