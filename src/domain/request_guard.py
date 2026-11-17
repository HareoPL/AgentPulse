"""Straż żądań HTTP AgentPulse: `Host`, `Origin`, typ treści i uwierzytelnienie (D-19, AGP-104).

Czysta logika bez I/O. Wejście: metoda, ścieżka bez zapytania, wybrane nagłówki, wynik sprawdzenia tokenu
(`Authorization: Bearer`) i cookie sesji oraz polityka hostów i originów. Wynik: `None` (przepuść) albo
`GuardDecision` z kodem i powodem. Kolejność kroków (a)–(f) jest częścią kontraktu D-19.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

API_PREFIX = "/api/"
WS_PREFIX = "/ws/"
SESSION_PATH = "/api/session"
JSON_MEDIA_TYPE = "application/json"
BODY_METHODS = frozenset({"POST", "DELETE"})

STATUS_PREFLIGHT = 204
REASON_PREFLIGHT = "preflight"
REASON_FORBIDDEN_HOST = "forbidden_host"
REASON_UNAUTHENTICATED = "unauthenticated"
REASON_UNSUPPORTED_MEDIA_TYPE = "unsupported_media_type"
REASON_FORBIDDEN_ORIGIN = "forbidden_origin"

REFUSAL_MESSAGES: dict[str, str] = {
    REASON_PREFLIGHT: "Zapytania z innych originów nie są obsługiwane (brak CORS).",
    REASON_FORBIDDEN_HOST: "Nagłówek Host spoza listy dozwolonych adresów AgentPulse.",
    REASON_UNAUTHENTICATED: "Wymagane zalogowanie sekretem instancji (POST /api/session).",
    REASON_UNSUPPORTED_MEDIA_TYPE: "Ciało żądania musi mieć Content-Type: application/json.",
    REASON_FORBIDDEN_ORIGIN: "Nagłówek Origin brakujący albo spoza listy dozwolonych originów.",
}

LOCAL_HOST_NAMES = ("localhost", "127.0.0.1", "[::1]")
LOCAL_ORIGIN_HOST_NAMES = ("localhost", "127.0.0.1")
DEFAULT_PORT_SUFFIX = {"http": ":80", "https": ":443"}

_REPO_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


@dataclass(frozen=True)
class GuardPolicy:
    """Dozwolone wartości nagłówka `Host` i `Origin` (małe litery)."""

    allowed_hosts: frozenset[str]
    allowed_origins: frozenset[str]


@dataclass(frozen=True)
class GuardRequest:
    """Dane żądania potrzebne straży; nagłówki jako surowe wartości (`None` = brak nagłówka)."""

    method: str
    path: str
    host: str | None = None
    origin: str | None = None
    content_type: str | None = None
    content_length: str | None = None
    upgrade: str | None = None
    bearer_valid: bool = False
    session_valid: bool = False


@dataclass(frozen=True)
class GuardDecision:
    """Odmowa (albo odpowiedź 204 na `OPTIONS`) z kodem HTTP i powodem z kontraktu `pulse-api`."""

    status: int
    reason: str

    @property
    def message(self) -> str:
        return REFUSAL_MESSAGES[self.reason]


def build_policy(port: int, public_origin: str | None = None, trusted_hosts: tuple[str, ...] = ()) -> GuardPolicy:
    """Polityka D-19: adresy lokalne na porcie serwera, host i origin z `public_origin`, hosty z `trusted_hosts`."""
    hosts = {f"{name}:{port}" for name in LOCAL_HOST_NAMES}
    origins = {f"http://{name}:{port}" for name in LOCAL_ORIGIN_HOST_NAMES}
    public = normalize_origin(public_origin)
    if public:
        origins.add(public)
        hosts.add(urlsplit(public).netloc)
    hosts.update(h.strip().lower() for h in trusted_hosts if h.strip())
    return GuardPolicy(allowed_hosts=frozenset(hosts), allowed_origins=frozenset(origins))


def normalize_origin(origin: str | None) -> str | None:
    """`scheme://host[:port]` małymi literami albo `None`, gdy wartość nie jest originem HTTP(S).

    Port domyślny schematu (`:80` dla `http`, `:443` dla `https`) jest usuwany, bo przeglądarka nie wysyła go
    ani w `Origin`, ani w `Host`.
    """
    if not isinstance(origin, str) or not origin.strip():
        return None
    parts = urlsplit(origin.strip().lower())
    if parts.scheme not in ("http", "https") or not parts.netloc or parts.path not in ("", "/"):
        return None
    netloc = parts.netloc.removesuffix(DEFAULT_PORT_SUFFIX[parts.scheme])
    return f"{parts.scheme}://{netloc}"


def check_request(request: GuardRequest, policy: GuardPolicy) -> GuardDecision | None:
    """Kroki (a)–(f) D-19; `None` = żądanie przechodzi do obsługi."""
    method = request.method.upper()
    if (request.host or "").strip().lower() not in policy.allowed_hosts:
        return GuardDecision(403, REASON_FORBIDDEN_HOST)
    if method == "OPTIONS":
        return GuardDecision(STATUS_PREFLIGHT, REASON_PREFLIGHT)
    media_refusal = _media_type_refusal(method, request)
    if is_public_path(method, request.path):
        return media_refusal
    if not (request.bearer_valid or request.session_valid):
        return GuardDecision(401, REASON_UNAUTHENTICATED)
    if media_refusal:
        return media_refusal
    if not request.bearer_valid and _needs_origin(method, request):
        origin = (request.origin or "").strip().lower()
        if origin not in policy.allowed_origins:
            return GuardDecision(403, REASON_FORBIDDEN_ORIGIN)
    return None


def is_public_path(method: str, path: str) -> bool:
    """Ścieżki bez uwierzytelnienia: wszystko poza `/api/` i `/ws/` oraz `POST /api/session`."""
    if method.upper() == "POST" and path.rstrip("/") == SESSION_PATH:
        return True
    return not (path.startswith(API_PREFIX) or path.startswith(WS_PREFIX))


def is_valid_repo_id(repo_id: str) -> bool:
    """Nazwa repozytorium bez separatorów ścieżki i bez `..` (R16)."""
    return isinstance(repo_id, str) and bool(_REPO_ID_RE.match(repo_id)) and ".." not in repo_id


def _media_type_refusal(method: str, request: GuardRequest) -> GuardDecision | None:
    if method not in BODY_METHODS or not _has_body(request.content_length):
        return None
    media_type = (request.content_type or "").split(";", 1)[0].strip().lower()
    if media_type == JSON_MEDIA_TYPE:
        return None
    return GuardDecision(415, REASON_UNSUPPORTED_MEDIA_TYPE)


def _has_body(content_length: str | None) -> bool:
    """Niepusty `Content-Length`; wartość nieliczbowa traktowana jak ciało (odmowa zamiast zgadywania)."""
    if content_length is None or not content_length.strip():
        return False
    try:
        return int(content_length.strip()) > 0
    except ValueError:
        return True


def _needs_origin(method: str, request: GuardRequest) -> bool:
    if method in BODY_METHODS:
        return True
    is_upgrade = (request.upgrade or "").strip().lower() == "websocket"
    return method == "GET" and is_upgrade and request.path.startswith(WS_PREFIX)
