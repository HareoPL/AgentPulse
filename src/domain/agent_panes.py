"""Rozpoznanie panelu Herdr z działającym agentem CLI na migawce `session.snapshot` (AGP-196).

Czysta logika bez I/O. Kształt migawki zmierzony w kontenerze (płot AGP-196, „Stan obecny” pkt 3): panel z
uruchomionym `claude` / `agy` ma niepuste pole `agent` w `panes[]` i wpis w `agents[]`; sama powłoka i panel po
zakończeniu agenta mają `agent: null` i brak wpisu w `agents[]`.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_SNAPSHOT_LISTS: tuple[str, ...] = ("panes", "agents")


def _has_agent_entry(entries: Any, pane_id: str) -> bool:
    if not isinstance(entries, list):
        return False
    return any(
        isinstance(entry, Mapping) and entry.get("pane_id") == pane_id and bool(entry.get("agent"))
        for entry in entries
    )


def is_agent_pane(snapshot: Mapping[str, Any] | None, pane_id: str | None) -> bool:
    """`True` wyłącznie, gdy `panes[]` albo `agents[]` migawki ma wpis z tym `pane_id` i niepustym polem `agent`."""
    if not isinstance(snapshot, Mapping) or not pane_id:
        return False
    return any(_has_agent_entry(snapshot.get(key), pane_id) for key in _SNAPSHOT_LISTS)
