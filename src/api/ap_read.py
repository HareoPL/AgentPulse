"""Nakładka CLI tylko do odczytu API AgentPulse dla Agenta Zarządcy (`scripts/ap-read`; AGP-123, D-26).

Wykonuje wyłącznie żądania `GET` z zamkniętej tabeli `src.domain.supervisor_session.READ_ENDPOINTS`
na lokalny serwer AgentPulse z nagłówkiem `Authorization: Bearer` czytanym z `<ws>/.apcfg/instance_token`.
Używa własnego `http.client.HTTPConnection` (nigdy globalnego openera `urllib`); sekret nigdy nie trafia
na `stdout`, `stderr` ani do logu.
"""
from __future__ import annotations

import http.client
import logging
import sys
import urllib.parse
from collections.abc import Sequence

from src import herdr_ops
from src.adapters.instance_token import read_token
from src.domain.supervisor_session import InvalidReadCommandError, resolve_read_path

logger = logging.getLogger("agentpulse.ap_read")

DEFAULT_API_HOST = "127.0.0.1"
DEFAULT_API_PORT = 8765
DEFAULT_TIMEOUT_S = 30.0
ALLOWED_LOCAL_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})


def _parse_endpoint(base_url: str | None) -> tuple[str, int]:
    """Wyznacza `(host, port)` docelowego lokalnego serwera AgentPulse; domyślnie `127.0.0.1:8765`."""
    if base_url is None:
        return DEFAULT_API_HOST, DEFAULT_API_PORT
    parsed = urllib.parse.urlsplit(base_url)
    if parsed.scheme != "http" or parsed.hostname not in ALLOWED_LOCAL_HOSTS:
        raise ValueError("base_url musi wskazywać lokalny adres http://127.0.0.1:<port>.")
    port = parsed.port
    if port is None:
        raise ValueError("base_url musi zawierać numer portu.")
    return parsed.hostname, port


def _fetch_get(host: str, port: int, path: str, token: str) -> tuple[int, str, bytes]:
    """Wykonuje pojedyncze żądanie GET bez globalnego openera `urllib`, proxy ani przekierowań."""
    conn = http.client.HTTPConnection(host, port, timeout=DEFAULT_TIMEOUT_S)
    try:
        conn.request("GET", path, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        response = conn.getresponse()
        body = response.read()
        return response.status, response.reason, body
    finally:
        conn.close()


def main(argv: Sequence[str] | None = None, *, base_url: str | None = None) -> int:
    """Punkt wejścia CLI `ap-read`: 0 = sukces (odpowiedź na stdout), 1 = błąd API/tokenu, 2 = złe użycie."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        path = resolve_read_path(args)
    except InvalidReadCommandError as exc:
        sys.stderr.write(f"{exc}\n")
        return 2

    try:
        host, port = _parse_endpoint(base_url)
    except ValueError as exc:
        sys.stderr.write(f"Błąd konfiguracji adresu API: {exc}\n")
        return 1

    token_path = herdr_ops.get_workspace_root() / ".apcfg" / "instance_token"
    token = read_token(token_path)
    if not token:
        sys.stderr.write("Brak sekretu instancji AgentPulse — nie można wykonać odczytu API.\n")
        return 1

    try:
        status, reason, body = _fetch_get(host, port, path, token)
    except (OSError, http.client.HTTPException) as exc:
        sys.stderr.write(f"Błąd połączenia z serwerem AgentPulse: {type(exc).__name__}\n")
        return 1

    if status != 200:
        sys.stderr.write(f"Błąd HTTP {status} {reason} dla GET {path}\n")
        return 1

    sys.stdout.write(body.decode("utf-8", errors="replace"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
