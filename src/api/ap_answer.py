"""Nakładka CLI odpowiedzi Agenta Zarządcy na pytanie workera (`scripts/ap-answer`; AGP-185, D-26).

`ap-answer answer <id> <ścieżka#Nagłówek H2> "<odpowiedź>"` albo `ap-answer escalate <id> <A|B|C> "A) …" "B) …"
["C) …"]` wykonuje dokładnie jedno `POST /api/supervisor/answers`, a `ap-answer review <id> <4 pola>` (AGP-180) —
jedno `POST /api/supervisor/reviews` na lokalny serwer AgentPulse (adres jak `ap-read`,
`src.api.ap_read._parse_endpoint`) z `Authorization: Bearer` z `<ws>/.apcfg/instance_token`. Wynik jednym wierszem:
`stdout` przy `status: ok` (kod 0), inaczej `stderr` (kod 1); zły kształt argumentów albo identyfikatora
(`question_id`, dla `review` — `event_id`) ⇒ kod 2 i linia użycia. Sekret nigdy nie trafia na `stdout`, `stderr` ani do
logu.
"""
from __future__ import annotations

import http.client
import json
import logging
import sys
from collections.abc import Sequence
from typing import Any

from src import herdr_ops
from src.adapters.instance_token import read_token
from src.api.ap_read import DEFAULT_TIMEOUT_S, _parse_endpoint
from src.domain.supervisor_answers import USAGE, is_valid_question_id, request_from_argv
from src.domain.supervisor_escalation import ACTION_DIAGNOSE, is_valid_escalation_id
from src.domain.supervisor_review import ACTION_REVIEW, is_valid_review_id

logger = logging.getLogger("agentpulse.ap_answer")

ANSWERS_PATH = "/api/supervisor/answers"
REVIEWS_PATH = "/api/supervisor/reviews"
DIAGNOSES_PATH = "/api/supervisor/diagnoses"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
DELIVERED_LINE = "Odpowiedź dostarczona do workera."
ESCALATED_LINE = "Pytanie przekazane Właścicielowi z opcjami."
REVIEW_SAVED_LINE = "Szkic odbioru zapisany dla {ticket}."
DIAGNOSIS_SAVED_LINE = "Diagnoza zapisana dla {ticket} (opcja {option})."


def _post_json(host: str, port: int, request: tuple[str, dict[str, Any]], token: str) -> tuple[int, bytes]:
    """Jedno żądanie `POST` `(ścieżka, ciało)` bez globalnego openera `urllib`, proxy ani przekierowań."""
    path, body = request
    conn = http.client.HTTPConnection(host, port, timeout=DEFAULT_TIMEOUT_S)
    try:
        conn.request(
            "POST",
            path,
            body=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            },
        )
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


def _one_line(text: str) -> str:
    return " ".join(text.split())


def _parse_payload(status_code: int, raw: bytes) -> tuple[dict[str, Any] | None, str]:
    """Słownik odpowiedzi serwera albo `(None, wiersz błędu)` przy odpowiedzi innej niż obiekt JSON."""
    try:
        payload = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None, f"Błąd HTTP {status_code}: odpowiedź nie jest JSON."
    if not isinstance(payload, dict):
        return None, f"Błąd HTTP {status_code}: niepoprawna struktura odpowiedzi."
    return payload, ""


def _ok_line(payload: dict[str, Any], message: str) -> str:
    """Wiersz sukcesu: diagnoza (`option`), szkic odbioru (`event_id`), eskalacja albo odpowiedź."""
    if "option" in payload and "event_id" in payload:
        return DIAGNOSIS_SAVED_LINE.format(
            ticket=_one_line(str(payload.get("ticket") or "")),
            option=_one_line(str(payload.get("option") or "")),
        )
    if "event_id" in payload:
        return REVIEW_SAVED_LINE.format(ticket=_one_line(str(payload.get("ticket") or "")))
    return _one_line(message or (ESCALATED_LINE if payload.get("escalated") else DELIVERED_LINE))


def _result_line(status_code: int, raw: bytes) -> tuple[bool, str]:
    """`(ok, wiersz)` z odpowiedzi serwera; `ok` wyłącznie przy `status: ok`."""
    payload, error_line = _parse_payload(status_code, raw)
    if payload is None:
        return False, error_line
    status = str(payload.get("status", ""))
    message = str(payload.get("message") or "")
    if status == "ok":
        return True, _ok_line(payload, message)
    reason = str(payload.get("reason") or status or f"HTTP {status_code}")
    return False, _one_line(f"{reason}: {message}" if message else reason)


def _request(args: list[str]) -> tuple[str, dict[str, Any]] | None:
    """`(ścieżka POST, ciało)` dla argumentów; identyfikator sprawdzany wg akcji."""
    body = request_from_argv(args)
    if body is None:
        return None
    action = args[0] if args else ""
    if action == ACTION_DIAGNOSE:
        return (DIAGNOSES_PATH, body) if is_valid_escalation_id(body["event_id"]) else None
    if action == ACTION_REVIEW:
        return (REVIEWS_PATH, body) if is_valid_review_id(body["event_id"]) else None
    return (ANSWERS_PATH, body) if is_valid_question_id(body["question_id"]) else None


def main(argv: Sequence[str] | None = None, *, base_url: str | None = None) -> int:
    """Punkt wejścia CLI `ap-answer`: 0 = `status: ok`, 1 = odmowa / błąd API, 2 = użycie."""
    args = list(sys.argv[1:] if argv is None else argv)
    request = _request(args)
    if request is None:
        sys.stderr.write(f"Użycie: {USAGE}\n")
        return EXIT_USAGE
    try:
        host, port = _parse_endpoint(base_url)
    except ValueError as exc:
        sys.stderr.write(f"Błąd konfiguracji adresu API: {exc}\n")
        return EXIT_ERROR
    token = read_token(herdr_ops.get_workspace_root() / ".apcfg" / "instance_token")
    if not token:
        sys.stderr.write("Brak sekretu instancji AgentPulse — nie można wysłać odpowiedzi.\n")
        return EXIT_ERROR
    try:
        status_code, raw = _post_json(host, port, request, token)
    except (OSError, http.client.HTTPException) as exc:
        sys.stderr.write(f"Błąd połączenia z serwerem AgentPulse: {type(exc).__name__}\n")
        return EXIT_ERROR
    ok, line = _result_line(status_code, raw)
    (sys.stdout if ok else sys.stderr).write(line + "\n")
    return EXIT_OK if ok else EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
