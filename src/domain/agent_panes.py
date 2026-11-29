"""Rozpoznanie panelu Herdr z działającym agentem CLI na migawce `session.snapshot` (AGP-196).

Czysta logika bez I/O. Kształt migawki zmierzony w kontenerze (płot AGP-196, „Stan obecny” pkt 3): panel z
uruchomionym `claude` / `agy` ma niepuste pole `agent` w `panes[]` i wpis w `agents[]`; sama powłoka i panel po
zakończeniu agenta mają `agent: null` i brak wpisu w `agents[]`. `pane_agent` podaje nazwę narzędzia dla pola
`agent` listy `GET /api/terminal/agents` (AGP-199).
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_SNAPSHOT_LISTS: tuple[str, ...] = ("panes", "agents")


def _entry_agent(entries: Any, pane_id: str) -> str | None:
    if not isinstance(entries, list):
        return None
    for entry in entries:
        if isinstance(entry, Mapping) and entry.get("pane_id") == pane_id and entry.get("agent"):
            return str(entry["agent"]).lower()
    return None


def pane_agent(snapshot: Mapping[str, Any] | None, pane_id: str | None) -> str | None:
    """Nazwa narzędzia z pola `agent` wpisu `panes[]` albo `agents[]` o tym `pane_id` (małe litery), inaczej `None`."""
    if not isinstance(snapshot, Mapping) or not pane_id:
        return None
    for key in _SNAPSHOT_LISTS:
        agent = _entry_agent(snapshot.get(key), pane_id)
        if agent is not None:
            return agent
    return None


def is_agent_pane(snapshot: Mapping[str, Any] | None, pane_id: str | None) -> bool:
    """`True` wyłącznie, gdy `panes[]` albo `agents[]` migawki ma wpis z tym `pane_id` i niepustym polem `agent`."""
    return pane_agent(snapshot, pane_id) is not None
