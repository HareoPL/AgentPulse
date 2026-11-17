"""`POST /api/session` (logowanie sekretem instancji) i `DELETE /api/session` (wylogowanie) — D-19, AGP-104.

Moduł nie importuje `src.server`: dostaje handler HTTP, `SessionStore` i sekret jako argumenty. Wartość sekretu
ani identyfikator sesji nie trafiają do logów (`agentpulse.security`).
"""
from __future__ import annotations

import hmac
import json
import logging
from http.cookies import CookieError, SimpleCookie
from typing import Any, BinaryIO, Protocol

from src.domain.sessions import SessionStore

security_logger = logging.getLogger("agentpulse.security")

SESSION_COOKIE = "ap_session"
COOKIE_ATTRIBUTES = "HttpOnly; Secure; SameSite=Strict; Path=/"
MAX_LOGIN_BODY_BYTES = 4096
REASON_INVALID_TOKEN = "invalid_token"
BEARER_PREFIX = "bearer "


class HttpExchange(Protocol):
    """Część `BaseHTTPRequestHandler`, której używa obsługa sesji."""

    command: str
    path: str
    headers: Any
    rfile: BinaryIO
    wfile: BinaryIO
    client_address: Any

    def send_response(self, code: int, message: str | None = None) -> None: ...

    def send_header(self, keyword: str, value: str) -> None: ...

    def end_headers(self) -> None: ...


def bearer_matches(authorization: str | None, token: str) -> bool:
    """`Authorization: Bearer <sekret>` zgodny z sekretem instancji (porównanie w stałym czasie)."""
    if not authorization or not token or not authorization.lower().startswith(BEARER_PREFIX):
        return False
    return secrets_equal(authorization[len(BEARER_PREFIX):].strip(), token)


def secrets_equal(candidate: str, token: str) -> bool:
    """`hmac.compare_digest` na bajtach UTF-8; pusty kandydat nigdy nie pasuje."""
    if not candidate or not token:
        return False
    return hmac.compare_digest(candidate.encode("utf-8"), token.encode("utf-8"))


def session_id_from_cookie(cookie_header: str | None) -> str | None:
    """Wartość cookie `ap_session` z nagłówka `Cookie`; nagłówek uszkodzony albo bez sesji ⇒ `None`."""
    if not cookie_header:
        return None
    jar: SimpleCookie = SimpleCookie()
    try:
        jar.load(cookie_header)
    except CookieError:
        return None
    morsel = jar.get(SESSION_COOKIE)
    return morsel.value if morsel is not None and morsel.value else None


def handle_login(handler: HttpExchange, store: SessionStore, token: str) -> None:
    """Poprawny sekret ⇒ 200 i cookie sesji; inny ⇒ 401 `invalid_token` (bez rozróżniania przyczyny)."""
    candidate = _token_from_body(handler)
    if candidate is None or not secrets_equal(candidate, token):
        log_refusal(handler, 401, REASON_INVALID_TOKEN)
        _send_json(handler, 401, {
            "status": "error", "reason": REASON_INVALID_TOKEN, "message": "Niepoprawny sekret instancji.",
        })
        return
    sid = store.create()
    security_logger.info("Zalogowano sesję przeglądarki (klient %s)", _client(handler))
    _send_json(handler, 200, {"status": "ok"}, cookie=f"{SESSION_COOKIE}={sid}; {COOKIE_ATTRIBUTES}")


def handle_logout(handler: HttpExchange, store: SessionStore) -> None:
    """Unieważnia sesję z cookie (jeśli jest) i każe przeglądarce usunąć cookie (`Max-Age=0`)."""
    sid = session_id_from_cookie(handler.headers.get("Cookie"))
    if sid:
        store.revoke(sid)
    security_logger.info("Wylogowano sesję przeglądarki (klient %s)", _client(handler))
    _send_json(handler, 200, {"status": "ok"}, cookie=f"{SESSION_COOKIE}=; {COOKIE_ATTRIBUTES}; Max-Age=0")


def log_refusal(handler: HttpExchange, status: int, reason: str) -> None:
    """Wpis `WARNING` zdarzenia bezpieczeństwa: metoda, ścieżka bez zapytania, klient, kod i powód."""
    security_logger.warning(
        "Odmowa %s %s od %s: %d %s", handler.command, handler.path.split("?", 1)[0], _client(handler), status, reason
    )


def _token_from_body(handler: HttpExchange) -> str | None:
    try:
        length = int(handler.headers.get("Content-Length") or 0)
    except ValueError:
        return None
    if length <= 0 or length > MAX_LOGIN_BODY_BYTES:
        return None
    try:
        body = json.loads(handler.rfile.read(length).decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    candidate = body.get("token") if isinstance(body, dict) else None
    return candidate if isinstance(candidate, str) else None


def _client(handler: HttpExchange) -> str:
    address = handler.client_address
    return str(address[0]) if isinstance(address, tuple) and address else str(address)


def _send_json(handler: HttpExchange, status: int, data: dict[str, Any], cookie: str | None = None) -> None:
    body = json.dumps(data, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("Cache-Control", "no-store")
    if cookie:
        handler.send_header("Set-Cookie", cookie)
    handler.end_headers()
    handler.wfile.write(body)
