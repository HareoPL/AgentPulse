"""Czysta logika zdarzenia `READY_FOR_REVIEW` skrzynki Zarządcy i szkicu odbioru Zarządcy (AGP-180, D-26).

Moduł bez I/O: identyfikator zdarzenia, dekodowanie i walidacja czterech pól szkicu `POST /api/supervisor/reviews`,
kształt argumentów `ap-answer review`, ocena nieaktualności szkicu wobec HEAD gałęzi zadania oraz zdarzenia i linie
widoku `ap-read inbox`. Szkic Zarządcy nie trafia do pliku płotu — Właściciel wstawia go w oknie odbioru GUI.
Linie widoku (`render_review_lines`, `REVIEW_INSTRUCTION_LINE`) i rodzaj zdarzenia żyją w `supervisor_inbox`, bo widok
`ap-read inbox` jest tam i nie importuje modułów `src`; ten moduł je reeksportuje.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from src.domain.supervisor_inbox import (  # noqa: F401 — reeksport widoku zdarzenia READY_FOR_REVIEW
    EVENT_KIND_READY_FOR_REVIEW,
    REVIEW_COMMAND,
    REVIEW_INSTRUCTION_LINE,
    REVIEW_QUOTING_RULE,
    render_review_lines,
)

REVIEW_ID_RE = re.compile(r"^r-[A-Z][A-Z0-9]*-[0-9]+-[0-9a-f]{6}$")
REVIEW_FIELD_KEYS: tuple[str, ...] = ("zmieniono", "zmierzono", "nie_uruchomiono", "co_by_to_obaliło")
MAX_REVIEW_FIELD_CHARS = 4000
REVIEW_RETENTION_S = 30 * 86400
ACTION_REVIEW = "review"
REVIEW_ARGC = 6

REVIEW_PENDING = "PENDING_SUPERVISOR"
REVIEW_DRAFTED = "DRAFTED"
REVIEW_CLOSED = "CLOSED"

REASON_INVALID_REQUEST = "invalid_request"
REASON_INVALID_REVIEW = "invalid_review"
REASON_SUPERVISOR_LEVEL_Z1 = "supervisor_level_z1"
REASON_REVIEW_NOT_FOUND = "review_not_found"
REASON_REVIEW_CLOSED = "review_closed"
REVIEW_REASONS: tuple[str, ...] = (
    REASON_INVALID_REQUEST, REASON_INVALID_REVIEW, REASON_SUPERVISOR_LEVEL_Z1, REASON_REVIEW_NOT_FOUND,
    REASON_REVIEW_CLOSED,
)

_ESCAPE_RE = re.compile(r"\\([\\n])")
_NEWLINE = "\n"


@dataclass(frozen=True)
class ReviewDraft:
    """Zwalidowany szkic Zarządcy: zdarzenie i cztery pola odbioru po dekodowaniu `\\n` i `\\\\`."""

    event_id: str
    fields: Mapping[str, str]


def new_review_id(ticket: str, token_hex6: str) -> str:
    """Identyfikator zdarzenia `r-<TICKET>-<6 znaków hex>`."""
    return f"r-{ticket}-{token_hex6}"


def is_valid_review_id(value: Any) -> bool:
    """Identyfikator zdarzenia zgodny z `REVIEW_ID_RE`."""
    return isinstance(value, str) and bool(REVIEW_ID_RE.match(value))


def decode_field(text: str) -> str:
    """`\\\\` ⇒ `\\`, `\\n` ⇒ nowa linia, inne sekwencje bez zmian; potem `strip()`."""
    decoded = _ESCAPE_RE.sub(lambda m: "\\" if m.group(1) == "\\" else _NEWLINE, text)
    return decoded.strip()


def _has_forbidden_control(text: str) -> bool:
    return any(ch != _NEWLINE and unicodedata.category(ch) == "Cc" for ch in text)


def _field_error(raw: Any) -> str | None:
    if not isinstance(raw, str) or len(raw) > MAX_REVIEW_FIELD_CHARS:
        return REASON_INVALID_REVIEW
    decoded = decode_field(raw)
    if not decoded or _has_forbidden_control(decoded):
        return REASON_INVALID_REVIEW
    return None


def parse_review_request(body: Any) -> ReviewDraft | str:
    """Ciało `POST /api/supervisor/reviews` ⇒ szkic albo kod powodu odmowy (`invalid_request` / `invalid_review`)."""
    if not isinstance(body, Mapping) or not is_valid_review_id(body.get("event_id")):
        return REASON_INVALID_REQUEST
    fields = body.get("fields")
    if not isinstance(fields, Mapping) or set(fields) != set(REVIEW_FIELD_KEYS):
        return REASON_INVALID_REQUEST
    for key in REVIEW_FIELD_KEYS:
        error = _field_error(fields[key])
        if error is not None:
            return error
    decoded = {key: decode_field(fields[key]) for key in REVIEW_FIELD_KEYS}
    return ReviewDraft(str(body["event_id"]), decoded)


def review_request_from_argv(argv: Sequence[str]) -> dict[str, Any] | None:
    """Ciało żądania z `ap-answer review <id> <4 pola>` (wartości surowe, dekoduje serwer); inny kształt ⇒ `None`."""
    args = list(argv)
    if len(args) != REVIEW_ARGC or args[0] != ACTION_REVIEW:
        return None
    return {"event_id": args[1], "fields": dict(zip(REVIEW_FIELD_KEYS, args[2:]))}


def is_draft_stale(draft_head: str | None, branch_head: str | None) -> bool | None:
    """`True`, gdy szkic dotyczy innego commitu niż HEAD gałęzi; brak któregoś ⇒ `None`.

    HEAD zdarzenia pochodzi z commitu werdyktu QA, który nadzór zapisuje skrótem SHA (`head_short_sha`), a HEAD
    gałęzi z `rev-parse` pełnym SHA — dlatego porównanie prefiksowe.
    """
    draft = (draft_head or "").strip().lower()
    branch = (branch_head or "").strip().lower()
    if not draft or not branch:
        return None
    return not (branch.startswith(draft) or draft.startswith(branch))


def build_review_events(rows: Iterable[Mapping[str, Any]], now: float) -> list[dict[str, Any]]:
    """Zdarzenia `READY_FOR_REVIEW` skrzynki z wierszy `PENDING_SUPERVISOR` magazynu, najstarsze pierwsze."""
    pending = [row for row in rows if row.get("state") == REVIEW_PENDING]
    pending.sort(key=lambda row: float(row.get("created_at") or 0.0))
    return [
        {
            "id": str(row["id"]),
            "kind": EVENT_KIND_READY_FOR_REVIEW,
            "ticket": str(row["ticket"]),
            "repo": str(row["repo"]),
            "head": str(row["head"]),
            "created_at": float(row["created_at"]),
            "waiting_s": max(0, int(now - float(row["created_at"]))),
        }
        for row in pending
    ]
