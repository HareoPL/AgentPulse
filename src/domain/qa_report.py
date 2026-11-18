"""Czysta logika domenowa raportu recenzenta QA i zlecenia poprawki po FAIL (AGP-100, D-09, D-15, D-16).

Moduł bez operacji I/O — importuje wyłącznie bibliotekę standardową oraz płaski moduł `src.prompts`
(pkt 6 `kb_layer_packages.md`). Odpowiada za:
- wycięcie raportu recenzenta z odczytu ekranu terminala i oczyszczenie znaków sterujących,
- neutralizację raportu przed osadzeniem w treści commita werdyktu (ochrona czytników stopek i hooka `commit-msg`),
- budowę treści commita werdyktu z raportem i odczyt raportu z treści commita,
- budowę pliku zlecenia poprawki `.agentpulse/prompts/<T>-fix-r<N>.md` i krótkiego zlecenia jednowierszowego,
- czyste reguły przejść stanu dostarczania zlecenia poprawki (`fix_*`) dla `QASupervisor`,
- oczekiwanie zlecenia poprawki na reset limitu konta wykonawcy `claude` (`limit_wait`, AGP-137).
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from src.domain.usage_limit import LIMIT_RESUME_GRACE_S
from src.prompts import NONCE_VERDICT_LINE_RE, REVIEW_END_MARKER, VERDICT_LINE_RE

MAX_REPORT_CHARS = 20_000
MAX_FIX_ROUNDS = 2
TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"

FIX_STATE_SENDING = "sending"
FIX_STATE_DELIVERED = "delivered"
FIX_STATE_GAVE_UP = "gave_up"
FIX_STATE_NO_REPORT = "no_report"
FIX_STATE_LIMIT_WAIT = "limit_wait"
FIX_STATES: tuple[str | None, ...] = (
    None, FIX_STATE_SENDING, FIX_STATE_DELIVERED, FIX_STATE_GAVE_UP, FIX_STATE_NO_REPORT, FIX_STATE_LIMIT_WAIT,
)
FINAL_FIX_STATES: tuple[str, ...] = (FIX_STATE_DELIVERED, FIX_STATE_GAVE_UP, FIX_STATE_NO_REPORT)

STEP_SKIP = "skip"
STEP_RUN = "run"
FIX_RESEND = "resend"

TRANSIENT_OUTCOMES: tuple[str, ...] = ("busy", "no_executor", "ambiguous", "herdr_unavailable")
FAILURE_OUTCOMES: tuple[str, ...] = ("unconfirmed", "error")
GAVE_UP_MESSAGE = "zlecenie poprawki nie dotarło — wymagany Właściciel"

# Znaki sterujące U+0000–U+001F z wyjątkiem \t (U+0009) oraz U+007F.
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0a-\x1f\x7f]")
_REFS_RE = re.compile(r"refs[ \t]*:", re.IGNORECASE)
_ORACLE_RE = re.compile(r"wyrocznia[ \t]*:", re.IGNORECASE)
_GEN_WITH_RE = re.compile(r"generated[ \t]+with", re.IGNORECASE)
_NOREPLY_RE = re.compile(r"noreply@anthropic\.com", re.IGNORECASE)
_REPORT_HEADER_RE = re.compile(
    r"^Raport recenzenta \(cytat z ekranu karty [^\r\n)]+-qa\):[ \t]*$", re.MULTILINE,
)


@dataclass(frozen=True)
class FixOrder:
    """Zlecenie poprawki dla wykonawcy po werdykcie FAIL: ścieżka i treść pliku oraz jednowierszowy prompt."""

    ticket: str
    round_num: int
    verdict_commit: str
    rel_path: str
    file_content: str
    short_prompt: str


@dataclass(frozen=True)
class FixTransition:
    """Wynik przejścia stanu zlecenia poprawki: nowe pola `fix_*`, poziom logu (`None` = bez wpisu) i komunikat."""

    fields: dict[str, Any]
    log_level: str | None
    message: str


def _format_utc(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime(TIME_FORMAT)


def _parse_utc(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, TIME_FORMAT).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def split_clean_lines(text: str, *, rstrip: bool = True) -> list[str]:
    """Dzieli tekst wg `str.splitlines()`, po czym usuwa z każdej linii znaki C0 (poza `\\t`) i U+007F."""
    cleaned: list[str] = []
    for raw_line in (text or "").splitlines():
        line = _CONTROL_CHARS_RE.sub("", raw_line)
        cleaned.append(line.rstrip() if rstrip else line)
    return cleaned


def _trim_empty_bounds(lines: list[str]) -> list[str]:
    """Pomija puste linie na początku i na końcu listy linii."""
    trimmed = list(lines)
    while trimmed and not trimmed[0]:
        trimmed.pop(0)
    while trimmed and not trimmed[-1]:
        trimmed.pop()
    return trimmed


def _matches_verdict_line(line: str, nonce: str | None) -> bool:
    """Sprawdza, czy pojedyncza linia jest linią werdyktu dla danego kodu próby (`nonce`)."""
    if nonce is None:
        return bool(VERDICT_LINE_RE.match(line))
    match = NONCE_VERDICT_LINE_RE.match(line)
    return bool(match and match.group("nonce") == nonce)


def extract_qa_report(
    screen: str, nonce: str | None = None, *, max_chars: int = MAX_REPORT_CHARS,
) -> str:
    """Wycina raport recenzenta po ostatnim `REVIEW_END_MARKER` do ostatniej linii werdyktu z kodem próby włącznie."""
    if not screen:
        return ""
    idx = screen.rfind(REVIEW_END_MARKER)
    tail = screen[idx + len(REVIEW_END_MARKER) :] if idx >= 0 else screen
    lines = split_clean_lines(tail, rstrip=True)
    verdict_indices = [i for i, ln in enumerate(lines) if _matches_verdict_line(ln, nonce)]
    if not verdict_indices:
        return ""
    selected = _trim_empty_bounds(lines[: verdict_indices[-1] + 1])
    report = "\n".join(selected)
    if len(report) > max_chars:
        omitted = len(report) - max_chars
        return f"[… początek raportu obcięty: pominięto {omitted} znaków …]\n{report[-max_chars:]}"
    return report


def _neutralize_line(line: str) -> str:
    """Neutralizuje wzorce czytników stopek i hooka `commit-msg` w pojedynczej linii raportu."""
    text = _REFS_RE.sub("refs (cytat):", line)
    text = _ORACLE_RE.sub("wyrocznia (cytat):", text)
    text = _GEN_WITH_RE.sub("generated (cytat) with", text)
    text = _NOREPLY_RE.sub("noreply (at) anthropic.com", text)
    return text.replace("🤖", "[robot]")


def neutralize_report(report: str) -> str:
    """Dzieli raport na linie, usuwa znaki sterujące, neutralizuje wzorce i poprzedza każdą linię `> ` (`>` dla pustej)."""
    if not report:
        return ""
    quoted: list[str] = []
    for line in split_clean_lines(report, rstrip=True):
        safe = _neutralize_line(line)
        quoted.append(f"> {safe}" if safe else ">")
    return "\n".join(quoted)


def build_verdict_commit_message(ticket: str, verdict: str, role: str, report: str = "") -> str:
    """Buduje treść commita werdyktu: dla pustego raportu identyczną z dotychczasową, dla niepustego z cytatem nad stopkami."""
    subject = f"docs(qa): werdykt weryfikacji zadania {ticket} ({verdict})"
    trailers = f"Etap: weryfikacja\nWeryfikacja: {verdict}\nRecenzent: {role}\nRefs: {ticket}"
    lines = _trim_empty_bounds(split_clean_lines(report, rstrip=True))
    if not lines:
        return f"{subject}\n\n{trailers}"
    quoted = neutralize_report("\n".join(lines))
    header = f"Raport recenzenta (cytat z ekranu karty {ticket}-qa):"
    return f"{subject}\n\n{header}\n\n{quoted}\n\n{trailers}"


def build_verdict_commit_from_screen(
    ticket: str, verdict: str, role: str, screen: str = "", nonce: str | None = None,
) -> str:
    """Wycina raport z ekranu recenzenta i składa pełną treść commita werdyktu."""
    return build_verdict_commit_message(ticket, verdict, role, extract_qa_report(screen, nonce))


def _unquote_line(qline: str) -> str:
    """Zdejmuje przedrostek `> ` lub `>` z pojedynczej linii cytowanego raportu."""
    if qline.rstrip() == ">":
        return ""
    return qline[2:] if qline.startswith("> ") else qline[1:]


def extract_report_from_commit(commit_body: str) -> str | None:
    """Odczytuje raport recenzenta z treści commita werdyktu (zdejmuje `> ` / `>`, zachowuje neutralizację); brak ⇒ `None`."""
    match = _REPORT_HEADER_RE.search(commit_body or "")
    if match is None:
        return None
    quote_lines: list[str] = []
    for raw_line in commit_body[match.end() :].splitlines():
        if not quote_lines and not raw_line.strip():
            continue
        if not raw_line.startswith(">"):
            break
        quote_lines.append(raw_line)
    if not quote_lines:
        return None
    return "\n".join(_unquote_line(q) for q in quote_lines)


def build_fix_order(ticket: str, round_num: int, verdict_commit: str, report: str) -> FixOrder:
    """Buduje treść pliku zlecenia poprawki `.agentpulse/prompts/<T>-fix-r<N>.md` oraz jednowierszowe zlecenie."""
    rel_path = f".agentpulse/prompts/{ticket}-fix-r{round_num}.md"
    next_round = round_num + 1
    file_content = (
        f"# Zlecenie poprawki po weryfikacji QA — {ticket} (runda {round_num})\n\n"
        f"- **Zadanie:** `{ticket}`\n"
        f"- **Runda weryfikacji zakończona FAIL:** {round_num}\n"
        f"- **Commit werdyktu recenzenta:** `{verdict_commit}`\n"
        f"- **Uwaga o limicie rund:** runda {next_round} jest ostatnią przed eskalacją zadania do Właściciela.\n\n"
        f"## Instrukcja wykonania poprawki\n"
        f"1. **Pre-flight płotu:** przeczytaj `docs/tasks/{ticket}.md` i porównaj z ustaleniami raportu poniżej. "
        f"Jeśli ustalenia raportu są sprzeczne z płotem zadania lub wymagają zmiany pliku spoza sekcji "
        f"`## Dozwolone ścieżki` — zatrzymaj się bez zmian w plikach i zadaj pytanie Właścicielowi.\n"
        f"2. **Zakres zmian:** popraw wszystkie ustalenia recenzenta ściśle w granicach sekcji `## Dozwolone ścieżki` "
        f"płotu `docs/tasks/{ticket}.md`. Nie zmieniaj samego płotu zadania ani sekcji `## Odbiór (po zmianie, pisze człowiek)`.\n"
        f"3. **Testy i dokumentacja:** uruchom wymagane testy i zaktualizuj `docs/CHANGELOG.md` (jeśli dotyczy).\n"
        f"4. **Commit przekazujący do rundy {next_round}:** zakończ poprawkę nowym commitem na gałęzi zadania "
        f"ze sprawdzalnymi stopkami jak w zleceniu startowym (`Refs: {ticket}`, `Wyrocznia: ...`, `Mutacja: ...` przy zmianie testów) "
        f"oraz obowiązkowo wpisz w osobnej linii:\n"
        f"   `Etap: implementacja-gotowa`\n\n"
        f"## Raport recenzenta QA (runda {round_num}, commit {verdict_commit})\n\n"
        f"{report.strip()}\n"
    )
    short_prompt = (
        f"Recenzent QA zgłosił FAIL zadania {ticket} (runda {round_num}, commit werdyktu {verdict_commit}). "
        f"Przeczytaj plik {rel_path} w bieżącym katalogu roboczym i wykonaj zlecenie z tego pliku."
    )
    return FixOrder(ticket, round_num, verdict_commit, rel_path, file_content, short_prompt)


def qa_failed_record_fields(
    rec: Mapping[str, Any] | None, round_num: int, max_rounds: int = MAX_FIX_ROUNDS,
) -> dict[str, Any]:
    """Pola rekordu nadzoru dla `QA_FAILED`: zachowuje `fix_*` w tej samej rundzie, zeruje przy zmianie rundy."""
    state = "escalated" if round_num >= max_rounds else "awaiting_fix"
    fields: dict[str, Any] = {
        "round": round_num, "state": state, "attempts": 0, "last_error": None, "next_retry_at": None,
        "pane_id": None, "terminal_id": None, "agent_session": None, "tab_id": None, "reviewer_status": None, "nonce": None,
    }
    if rec is None or int(rec.get("round") or 0) != round_num:
        fields.update(
            fix_state=None, fix_last=None, fix_attempts=0, fix_retry_at=None,
            fix_pane_id=None, fix_seq=None, fix_commit=None,
        )
    return fields


def _unpack_step_args(rest: tuple[Any, ...], kw: dict[str, Any]) -> tuple[bool, int, datetime | None]:
    has_review_fn = bool(rest[0] if len(rest) >= 1 else kw.get("has_review_fn", False))
    max_attempts = int(rest[1] if len(rest) >= 2 else kw.get("max_attempts", 3))
    now: datetime | None = rest[2] if len(rest) >= 3 else kw.get("now")
    return has_review_fn, max_attempts, now


def _active_round_record(rec: Mapping[str, Any] | None, round_num: int) -> Mapping[str, Any]:
    if rec is not None and int(rec.get("round") or 0) == round_num:
        return rec
    return {}


def _is_retry_cooling(active_rec: Mapping[str, Any], now: datetime | None) -> bool:
    retry_at = _parse_utc(active_rec.get("fix_retry_at"))
    return retry_at is not None and now is not None and now < retry_at


def decide_fix_step(
    rec: Mapping[str, Any] | None, round_num: int, allow_auto: bool = True, *rest: Any, **kw: Any,
) -> str:
    """Decyduje lokalnie (bez gita i Herdr), czy uruchomić krok zlecenia poprawki (`run` albo `skip`)."""
    has_review_fn, max_attempts, now = _unpack_step_args(rest, kw)
    if round_num < 1 or round_num >= MAX_FIX_ROUNDS or not allow_auto or has_review_fn:
        return STEP_SKIP
    active_rec = _active_round_record(rec, round_num)
    fix_state = active_rec.get("fix_state")
    if fix_state in FINAL_FIX_STATES:
        return STEP_SKIP
    if fix_state == FIX_STATE_SENDING:
        return STEP_RUN
    if fix_state == FIX_STATE_LIMIT_WAIT:
        return STEP_SKIP if _is_retry_cooling(active_rec, now) else STEP_RUN
    if int(active_rec.get("fix_attempts") or 0) >= max_attempts or _is_retry_cooling(active_rec, now):
        return STEP_SKIP
    return STEP_RUN


def check_sending_recovery(
    rec: Mapping[str, Any] | None, pane_status: str | None, current_seq: int | None,
) -> str:
    """Po restarcie z `fix_state=sending`: `delivered`, gdy panel jest `working` albo zmienił `completion_seq`, inaczej `retry`."""
    if pane_status is None:
        return "retry"
    saved_seq = (rec or {}).get("fix_seq")
    if pane_status == "working" or current_seq != saved_seq:
        return FIX_STATE_DELIVERED
    return "retry"


def _failure_transition(
    old_last: Any, attempts: int, norm: str, outcome: str, retry_at: str,
) -> FixTransition:
    """Przejście dla błędu próby (`unconfirmed` / `error`) poniżej albo na progu `max_attempts`."""
    if not retry_at:
        return FixTransition(
            fields={"fix_state": FIX_STATE_GAVE_UP, "fix_last": FIX_STATE_GAVE_UP, "fix_attempts": attempts, "fix_retry_at": None},
            log_level="error" if old_last != FIX_STATE_GAVE_UP else None,
            message=f"{GAVE_UP_MESSAGE} ({outcome})",
        )
    return FixTransition(
        fields={"fix_state": None, "fix_last": norm, "fix_attempts": attempts, "fix_retry_at": retry_at},
        log_level="warning" if old_last != norm else None,
        message=f"próba {attempts} nieudana ({outcome})",
    )


def apply_fix_outcome(
    rec: Mapping[str, Any] | None, outcome: str, now: datetime, cooldown_s: float = 300.0, max_attempts: int = 3,
) -> FixTransition:
    """Wyznacza nowe pola `fix_*` i poziom wpisu w logu po kroku adaptera (log tylko przy zmianie `fix_last`)."""
    current = rec or {}
    old_last = current.get("fix_last")
    norm = outcome.split(":", 1)[0].strip()
    if norm == FIX_STATE_DELIVERED:
        return FixTransition(
            fields={"fix_state": FIX_STATE_DELIVERED, "fix_last": FIX_STATE_DELIVERED, "fix_retry_at": None},
            log_level="info" if old_last != FIX_STATE_DELIVERED else None,
            message="dostarczono zlecenie poprawki wykonawcy",
        )
    if norm == FIX_STATE_NO_REPORT:
        return FixTransition(
            fields={"fix_state": FIX_STATE_NO_REPORT, "fix_last": FIX_STATE_NO_REPORT, "fix_retry_at": None},
            log_level="warning" if old_last != FIX_STATE_NO_REPORT else None,
            message="brak commita FAIL albo commit werdyktu bez raportu recenzenta",
        )
    if norm in TRANSIENT_OUTCOMES:
        return FixTransition(
            fields={"fix_state": None, "fix_last": norm, "fix_retry_at": None, "fix_pane_id": None, "fix_seq": None},
            log_level="warning" if old_last != norm else None,
            message=f"oczekiwanie na wykonawcę ({norm})",
        )
    new_attempts = int(current.get("fix_attempts") or 0) + 1
    retry_at = "" if new_attempts >= max_attempts else _format_utc(now + timedelta(seconds=cooldown_s))
    return _failure_transition(old_last, new_attempts, norm, outcome, retry_at)


def fix_limit_wait_transition(
    rec: Mapping[str, Any] | None, reset_at: datetime | None, completion_seq: int | None, now: datetime,
    cooldown_s: float = 300.0,
) -> FixTransition:
    """Wykonawca odpowiedział limitem konta po zleceniu poprawki ⇒ `limit_wait` do resetu + okno łaski (bez próby)."""
    _ = rec
    if reset_at is not None:
        retry_at = reset_at + timedelta(seconds=LIMIT_RESUME_GRACE_S)
        when = f"reset {_format_utc(reset_at)}"
    else:
        retry_at = now + timedelta(seconds=cooldown_s)
        when = "czas resetu nieznany"
    return FixTransition(
        fields={
            "fix_state": FIX_STATE_LIMIT_WAIT, "fix_last": FIX_STATE_LIMIT_WAIT,
            "fix_retry_at": _format_utc(retry_at), "fix_seq": completion_seq,
        },
        log_level="warning",
        message=f"wykonawca czeka na reset limitu konta ({when}) — sprawdzenie po {_format_utc(retry_at)}",
    )


def decide_after_fix_limit(
    executor_status: str | None, completion_seq: int | None, fix_seq: int | None, last_is_limit: bool,
) -> str:
    """Po oczekiwaniu na reset: kontynuacja wykonawcy ⇒ `delivered`, inaczej jedno ponowne dostarczenie (`resend`)."""
    if executor_status is None:
        return FIX_RESEND
    if executor_status == "working" or completion_seq != fix_seq or not last_is_limit:
        return FIX_STATE_DELIVERED
    return FIX_RESEND
