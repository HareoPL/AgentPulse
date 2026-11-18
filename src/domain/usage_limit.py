"""Czysta logika limitu konta narzędzia recenzenta QA (AGP-137, D-16).

Moduł bez operacji I/O — importuje wyłącznie bibliotekę standardową i płaski moduł `src.prompts`
(pkt 6 `kb_layer_packages.md`). Odpowiada za:
- rozpoznanie limitu z rekordów transkryptu `claude` (wiersz `assistant` z `error == "rate_limit"`),
- rozpoznanie limitu z odczytu ekranu („You've hit your … limit · resets …”) jako źródło zapasowe,
- decyzję nadzoru po próbie bez werdyktu: czekanie do resetu, okno łaski, jedno wznowienie albo zwykła porażka,
- treść krótkiego zlecenia wznowienia recenzji w tej samej karcie.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from src.prompts import REVIEW_END_MARKER

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
# Czas od resetu, w którym czekamy na automatyczną kontynuację Claude Code (pomiar: 58–87 s po resecie).
LIMIT_RESUME_GRACE_S = 180.0
# Odstęp sprawdzeń w oknie łaski.
GRACE_RECHECK_S = 30.0
# Przedział wyboru wystąpienia godziny z ekranu: (teraz − 12 h, teraz + 12 h].
SCREEN_CLOCK_WINDOW = timedelta(hours=12)
LIMIT_ERROR_CODE = "usage_limit"
REVIEWER_TOOL = "claude"
STATE_LIMIT_WAIT = "limit_wait"

ACTION_WAIT = "wait"
ACTION_GRACE = "grace"
ACTION_RESUME = "resume"
ACTION_FAIL = "fail"

_TRANSCRIPT_TURN_TYPES = ("user", "assistant")
_RATE_LIMIT_ERROR = "rate_limit"
_SCREEN_LIMIT_RE = re.compile(
    r"You['’]ve hit your (?P<kind>[^\n·]*?) ?limit[ \t]*·[ \t]*resets[ \t]+(?P<clock>[^\n(]+?)[ \t]*\((?P<zone>[^)\n]+)\)"
)
_SCREEN_RESET_RE = re.compile(r"usage limit has reset", re.IGNORECASE)
_CLOCK_RE = re.compile(r"^(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?[ \t]*(?P<half>am|pm)$", re.IGNORECASE)


@dataclass(frozen=True)
class UsageLimit:
    """Rozpoznany limit konta: czas resetu (UTC, `None` = nieznany) i rodzaj (np. `five_hour`, `5-hour`)."""

    reset_at: datetime | None
    kind: str = ""


@dataclass(frozen=True)
class LimitDecision:
    """Decyzja po próbie bez werdyktu: akcja, pola rekordu nadzoru i czy to nowy limit (ostrzeżenie w logu)."""

    action: str
    fields: dict[str, Any] = field(default_factory=dict)
    is_new_limit: bool = False


def format_utc(moment: datetime) -> str:
    """Znacznik czasu w formacie rekordu nadzoru (UTC, sekundy)."""
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def parse_utc(value: str | None) -> datetime | None:
    """Odczyt znacznika `format_utc`; błąd formatu ⇒ `None`."""
    if not value:
        return None
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _epoch_to_utc(value: Any) -> datetime | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return datetime.fromtimestamp(float(value), tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def _quota_info(record: Mapping[str, Any]) -> Mapping[str, Any]:
    quota = record.get("quotaLimits")
    if isinstance(quota, Mapping) and quota.get("resetsAt") is not None:
        return quota
    params = record.get("apiErrorParams")
    info = params.get("rate_limit_info") if isinstance(params, Mapping) else None
    if isinstance(info, Mapping):
        return info
    return quota if isinstance(quota, Mapping) else {}


def limit_from_records(records: Iterable[Mapping[str, Any]]) -> UsageLimit | None:
    """Limit z transkryptu: ostatni rekord `user`/`assistant` to `assistant` z `error == "rate_limit"`."""
    last: Mapping[str, Any] | None = None
    for record in records:
        if isinstance(record, Mapping) and record.get("type") in _TRANSCRIPT_TURN_TYPES:
            last = record
    if last is None or last.get("type") != "assistant" or last.get("error") != _RATE_LIMIT_ERROR:
        return None
    info = _quota_info(last)
    return UsageLimit(_epoch_to_utc(info.get("resetsAt")), str(info.get("rateLimitType") or ""))


def _nearest_clock(clock: str, zone: str, now: datetime) -> datetime | None:
    """Godzina `H[:MM]am|pm` w strefie UTC jako wystąpienie najbliższe „teraz” w (teraz − 12 h, teraz + 12 h]."""
    match = _CLOCK_RE.match(clock.strip())
    if zone.strip().upper() != "UTC" or match is None:
        return None
    hour, minute = int(match.group("hour")), int(match.group("minute") or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    hour = hour % 12 + (12 if match.group("half").lower() == "pm" else 0)
    base = now.astimezone(timezone.utc).replace(hour=hour, minute=minute, second=0, microsecond=0)
    for candidate in (base - timedelta(days=1), base, base + timedelta(days=1)):
        if now - SCREEN_CLOCK_WINDOW < candidate <= now + SCREEN_CLOCK_WINDOW:
            return candidate
    return None


def limit_from_screen(screen: str, now: datetime) -> UsageLimit | None:
    """Limit z odczytu ekranu po ostatnim `REVIEW_END_MARKER` (bez znacznika — cały odczyt)."""
    text = screen or ""
    idx = text.rfind(REVIEW_END_MARKER)
    tail = text[idx + len(REVIEW_END_MARKER):] if idx >= 0 else text
    lines = tail.splitlines()
    found: tuple[int, re.Match[str]] | None = None
    for index, line in enumerate(lines):
        match = _SCREEN_LIMIT_RE.search(line)
        if match is not None:
            found = (index, match)
    if found is None:
        return None
    index, match = found
    if any(_SCREEN_RESET_RE.search(line) for line in lines[index + 1:]):
        return None
    reset_at = _nearest_clock(match.group("clock"), match.group("zone"), now)
    return UsageLimit(reset_at, match.group("kind").strip())


def describe_limit(reset_at: datetime, kind: str = "") -> str:
    """Opis do `last_error` bez treści ekranu, np. `usage_limit: claude five_hour — wznowienie po 16:20 UTC`."""
    label = f"{REVIEWER_TOOL} {kind}".strip()
    return f"{LIMIT_ERROR_CODE}: {label} — wznowienie po {reset_at.astimezone(timezone.utc):%H:%M} UTC"


def _wait_decision(rec: Mapping[str, Any], reset_at: datetime, kind: str) -> LimitDecision:
    stamp = format_utc(reset_at)
    is_new = rec.get("limit_until") != stamp
    fields: dict[str, Any] = {
        "state": STATE_LIMIT_WAIT, "next_retry_at": stamp, "limit_until": stamp, "last_error": describe_limit(reset_at, kind),
    }
    if is_new:
        fields["limit_resends"] = 0
    return LimitDecision(ACTION_WAIT, fields, is_new_limit=is_new)


def decide_limit_step(
    rec: Mapping[str, Any] | None, limit: UsageLimit | None, now: datetime, cooldown_s: float,
) -> LimitDecision:
    """Decyzja po zakończeniu próby bez werdyktu (`wait` / `grace` / `resume` / `fail`) z polami rekordu nadzoru."""
    current = rec or {}
    until = parse_utc(current.get("limit_until"))
    resends = int(current.get("limit_resends") or 0)
    extra: dict[str, Any] = {}
    kind = limit.kind if limit is not None else ""
    if limit is not None:
        reset_at = limit.reset_at or until or now + timedelta(seconds=cooldown_s)
        if reset_at > now:
            return _wait_decision(current, reset_at, kind)
        if until is None:
            until, resends = reset_at, 0
            extra = {"limit_until": format_utc(reset_at), "limit_resends": 0}
    if until is None:
        return LimitDecision(ACTION_FAIL)
    if now < until + timedelta(seconds=LIMIT_RESUME_GRACE_S):
        fields = {
            **extra, "state": STATE_LIMIT_WAIT, "next_retry_at": format_utc(now + timedelta(seconds=GRACE_RECHECK_S)),
            "last_error": describe_limit(until, kind),
        }
        return LimitDecision(ACTION_GRACE, fields)
    if resends == 0:
        return LimitDecision(ACTION_RESUME, extra)
    return LimitDecision(ACTION_FAIL)


def build_resume_order(ticket: str, rel_path: str, nonce: str | None) -> str:
    """Krótkie zlecenie wznowienia recenzji po resecie limitu (bez gotowej linii werdyktu i bez znacznika końca)."""
    code = f", łącznik, kod próby `{nonce}`" if nonce else ""
    return (
        f"Limit konta się odnowił. Dokończ zlecenie recenzji z pliku `{rel_path}` w bieżącym katalogu roboczym "
        f"dla zadania {ticket} (tryb TYLKO DO ODCZYTU, bez powtarzania pracy już wykonanej) "
        f"(ostatnia linia odpowiedzi: słowo WERDYKT{code}, dwukropek, spacja i jedno ze słów PASS albo FAIL)."
    )
