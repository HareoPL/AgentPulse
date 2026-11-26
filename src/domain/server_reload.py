"""Czysta logika domenowa przeładowania serwera AgentPulse (AGP-135).

Moduł bez I/O: stałe wyjścia i drenażu, budowanie listy aktywnych operacji `busy`
w ustalonej kolejności (`signoff`, `launch`, `qa`, `scan`), reguła blokady
żądań `POST`/`DELETE` w czasie zaplanowanego przeładowania oraz wyznaczanie `src_changed`.
"""
from __future__ import annotations

from collections.abc import Sequence
from pathlib import PurePosixPath
from typing import Any

RELOAD_EXIT_CODE = 3
RELOAD_DRAIN_S = 30

REASON_SERVER_BUSY = "server_busy"
REASON_RELOAD_PENDING = "reload_pending"
REASON_INVALID_ACK_TS = "invalid_ack_ts"

SERVER_RELOAD_PATH = "/api/server/reload"
SERVER_RESTARTS_PATH = "/api/server/restarts"
SERVER_RESTARTS_ACK_PATH = "/api/server/restarts/ack"
RELOAD_PENDING_EXEMPT_POST = frozenset({SERVER_RELOAD_PATH, "/api/session"})


def _launch_repo_name(repo_key: str) -> str:
    """Nazwa katalogu repozytorium z klucza `LaunchGuard` (małymi literami, AGP-155)."""
    normalized = str(repo_key).replace("\\", "/").rstrip("/")
    return PurePosixPath(normalized).name if normalized else ""


def build_busy_list(
    running_signoffs: Sequence[tuple[str, str]],
    active_launches: Sequence[tuple[str, str]],
    qa_busy: bool,
    scan_busy: bool,
) -> list[dict[str, str]]:
    """Buduje listę operacji blokujących przeładowanie w kolejności: signoff, launch, qa, scan."""
    busy: list[dict[str, str]] = []
    for repo, ticket in sorted(running_signoffs):
        busy.append({"kind": "signoff", "repo": str(repo), "ticket": str(ticket)})
    for repo_key, ticket in sorted(active_launches):
        busy.append({"kind": "launch", "repo": _launch_repo_name(repo_key), "ticket": str(ticket)})
    if qa_busy:
        busy.append({"kind": "qa"})
    if scan_busy:
        busy.append({"kind": "scan"})
    return busy


def format_busy_message(busy: Sequence[dict[str, str]]) -> str:
    """Zwraca czytelny opis po polsku dla odpowiedzi 409 `server_busy`."""
    parts: list[str] = []
    for item in busy:
        kind = item.get("kind")
        if kind == "signoff":
            parts.append(f"odbiór {item.get('repo', '')}/{item.get('ticket', '')}")
        elif kind == "launch":
            parts.append(f"start workera {item.get('repo', '')}/{item.get('ticket', '')}")
        elif kind == "qa":
            parts.append("weryfikacja QA")
        elif kind == "scan":
            parts.append("skan repozytoriów")
    if not parts:
        return "Nie można przeładować serwera — trwają aktywne operacje."
    return f"Nie można przeładować serwera — w toku: {', '.join(parts)}."


def build_busy_payload(busy: Sequence[dict[str, str]]) -> dict[str, Any]:
    """Buduje ciało odpowiedzi 409 `server_busy` zgodne z kontraktem `pulse-api`."""
    return {
        "status": "error",
        "reason": REASON_SERVER_BUSY,
        "message": format_busy_message(busy),
        "busy": list(busy),
    }


def build_reload_pending_payload() -> dict[str, str]:
    """Buduje ciało odpowiedzi 409 `reload_pending` dla żądań odrzuconych w czasie przeładowania."""
    return {
        "status": "error",
        "reason": REASON_RELOAD_PENDING,
        "message": "Trwa przeładowanie serwera — ponów żądanie za kilka sekund.",
    }


def is_blocked_during_reload(method: str, path: str) -> bool:
    """True dla każdego `POST` i `DELETE` poza `POST /api/server/reload` i `POST /api/session`."""
    upper = method.upper()
    clean_path = path.split("?", 1)[0].rstrip("/")
    if upper == "POST":
        return clean_path not in RELOAD_PENDING_EXEMPT_POST
    return upper == "DELETE"


def compute_src_changed(src_tree_at_start: str | None, src_tree_now: str | None) -> bool | None:
    """Porównuje skróty drzewa `HEAD:src`: oba niepuste ⇒ `at_start != now`, inaczej `None`."""
    start = (src_tree_at_start or "").strip()
    now = (src_tree_now or "").strip()
    if not start or not now:
        return None
    return start != now


def normalize_ack_ts(value: Any) -> str | None:
    """Zwraca niepusty znacznik czasu po `.strip()`, a dla pustego lub złego typu `None`."""
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def build_invalid_ack_payload(message: str = "Niepoprawne pole acknowledged_ts.") -> dict[str, str]:
    """Buduje ciało odpowiedzi 400 `invalid_ack_ts` dla `POST /api/server/restarts/ack`."""
    return {
        "status": "error",
        "reason": REASON_INVALID_ACK_TS,
        "message": message,
    }
