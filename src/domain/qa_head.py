"""Czysta logika wiązania werdyktu QA z ocenionym commitem (AGP-182).

Błędy „nieaktualnej” recenzji (`head_changed`, `worktree_dirty`) nie liczą się do prób nadzoru: rekord przechodzi
w `cooldown` bez zmiany `attempts`, a dane karty recenzenta i SHA ocenionego commita są zerowane. Commit werdyktu
przy znanym SHA dostaje stopkę `Recenzja-HEAD:`. Moduł bez I/O i bez importów z warstwy nadzoru.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

HEAD_CHANGED = "head_changed"
WORKTREE_DIRTY = "worktree_dirty"
STALE_PREFIXES = (HEAD_CHANGED, WORKTREE_DIRTY)
STATE_COOLDOWN = "cooldown"
REVIEWED_HEAD_FOOTER = "Recenzja-HEAD"
_REFS_PREFIX = "Refs:"
_CLEARED_CARD_FIELDS = ("pane_id", "terminal_id", "agent_session", "tab_id", "reviewer_status", "nonce", "reviewed_head")


def is_stale_error(error: str | None) -> bool:
    """True, gdy błąd próby oznacza recenzję nieaktualnego albo brudnego stanu worktree."""
    return bool(error) and str(error).startswith(STALE_PREFIXES)


def stale_record_fields(error: str, now: datetime, cooldown_s: float) -> dict[str, Any]:
    """Pola rekordu nadzoru po błędzie nieaktualnej recenzji (bez `attempts` — próba się nie liczy).

    `head_changed` ⇒ ponowienie od razu (nowa recenzja nowego HEAD); `worktree_dirty` ⇒ po `cooldown_s`.
    """
    delay = 0.0 if error.startswith(HEAD_CHANGED) else cooldown_s
    fields: dict[str, Any] = {
        "state": STATE_COOLDOWN,
        "last_error": error,
        "next_retry_at": now + timedelta(seconds=delay),
    }
    fields.update(dict.fromkeys(_CLEARED_CARD_FIELDS))
    return fields


def with_reviewed_head(message: str, sha: str) -> str:
    """Dopisuje `Recenzja-HEAD: <sha>` bezpośrednio przed ostatnią linią `Refs:` (bez niej — na końcu)."""
    lines = message.split("\n")
    footer = f"{REVIEWED_HEAD_FOOTER}: {sha}"
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].startswith(_REFS_PREFIX):
            return "\n".join([*lines[:index], footer, *lines[index:]])
    return f"{message.rstrip(chr(10))}\n{footer}"
