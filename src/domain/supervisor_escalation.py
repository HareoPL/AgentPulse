"""Czysta logika zdarzenia `QA_FAILED` skrzynki Zarządcy, diagnozy A/B/C i opcji A (AGP-222, D-09, D-26)."""
from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from src.domain.qa_report import FixOrder
from src.domain.supervisor_review import MAX_REVIEW_FIELD_CHARS, decode_field, is_draft_stale

EVENT_KIND_QA_FAILED = "QA_FAILED"
ESCALATION_ID_RE = re.compile(r"^e-[A-Z][A-Z0-9]*-[0-9]+-[0-9a-f]{6}$")
ESCALATION_RETENTION_S, ACTION_DIAGNOSE, DIAGNOSE_ARGC, SHORT_HEAD_LEN = 30 * 86400, "diagnose", 5, 7
ESCALATION_PENDING, ESCALATION_DIAGNOSED, ESCALATION_CLOSED = "PENDING_SUPERVISOR", "DIAGNOSED", "CLOSED"

OPTION_CATALOG: tuple[tuple[str, str], ...] = (
    ("A", "Nowa runda wykonawcy z diagnozą Zarządcy jako wskazówką (przycisk w Centrum Decyzji)."),
    ("B", "Poprawka płotu przez Właściciela z Planistą, potem nowa runda wykonawcy."),
    ("C", "Ręczny audyt QA albo odrzucenie werdyktu recenzenta przez Właściciela."),
)
OPTION_KEYS: tuple[str, ...] = tuple(k for k, _ in OPTION_CATALOG)
OPTION_TEXT_BY_KEY: Mapping[str, str] = dict(OPTION_CATALOG)

REASON_INVALID_REQUEST, REASON_INVALID_DIAGNOSIS, REASON_SUPERVISOR_LEVEL_Z1 = (
    "invalid_request", "invalid_diagnosis", "supervisor_level_z1",
)
REASON_ESCALATION_NOT_FOUND, REASON_ESCALATION_CLOSED = "escalation_not_found", "escalation_closed"
ESCALATION_REASONS: tuple[str, ...] = (
    REASON_INVALID_REQUEST, REASON_INVALID_DIAGNOSIS, REASON_SUPERVISOR_LEVEL_Z1,
    REASON_ESCALATION_NOT_FOUND, REASON_ESCALATION_CLOSED,
)
REASON_NOT_DIAGNOSED, REASON_FIX_ALREADY_SENT = "not_diagnosed", "fix_already_sent"
REASON_HEAD_STALE, REASON_TASK_NOT_ESCALATED = "head_stale", "task_not_escalated"
REASON_REPORT_UNAVAILABLE, REASON_EXECUTOR_UNAVAILABLE = "report_unavailable", "executor_unavailable"
REASON_DELIVERY_FAILED, REASON_SESSION_REQUIRED = "delivery_failed", "session_required"
FIX_REASONS: tuple[str, ...] = (
    REASON_ESCALATION_NOT_FOUND, REASON_ESCALATION_CLOSED, REASON_NOT_DIAGNOSED, REASON_FIX_ALREADY_SENT,
    REASON_HEAD_STALE, REASON_TASK_NOT_ESCALATED, REASON_REPORT_UNAVAILABLE, REASON_EXECUTOR_UNAVAILABLE,
    REASON_DELIVERY_FAILED, REASON_SESSION_REQUIRED,
)

DIAGNOSE_COMMAND = "ap-answer diagnose <id> <A|B|C> '<przyczyna>' '<uzasadnienie>'"
DIAGNOSE_QUOTING_RULE = (
    "opcja z katalogu (A: nowa runda wykonawcy z diagnozą, B: poprawka płotu, C: ręczny audyt QA), "
    "każdy tekst w apostrofach, apostrof jako '\\'', nowa linia jako \\n, bez cudzysłowów podwójnych, wyłącznie fakty."
)
DIAGNOSE_INSTRUCTION_LINE = f"Diagnozę po zdarzeniu {EVENT_KIND_QA_FAILED} wysyłasz poleceniem {DIAGNOSE_COMMAND} — {DIAGNOSE_QUOTING_RULE}"

_DIAGNOSIS_KEYS: frozenset[str] = frozenset({"event_id", "option", "cause", "rationale"})
_FOOTER_RE = re.compile(r"^([A-ZĄĆĘŁŃÓŚŹŻ][A-Za-z0-9ąćęłńóśźżĄĆĘŁŃÓŚŹŻ_-]*):[ \t]*(\S.*)$")
_FAIL_VERDICT_RE = re.compile(r"^Weryfikacja:[ \t]*FAIL\b", re.MULTILINE | re.IGNORECASE)


class EscalationListener(Protocol):
    def escalated(self, repo: str, ticket: str, round: int, worktree_path: str | None) -> None: ...
    def round_started(self, repo: str, ticket: str, round: int) -> None: ...


@dataclass(frozen=True)
class Diagnosis:
    event_id: str
    option: str
    cause: str
    rationale: str

    def to_dict(self) -> dict[str, str]:
        return {"option": self.option, "cause": self.cause, "rationale": self.rationale}


def new_escalation_id(ticket: str, token_hex6: str) -> str:
    return f"e-{ticket}-{token_hex6}"


def is_valid_escalation_id(value: Any) -> bool:
    return isinstance(value, str) and bool(ESCALATION_ID_RE.match(value))


def commit_footers(body: str) -> list[tuple[str, str]]:
    return [(m.group(1), m.group(2).strip()) for ln in (body or "").splitlines() if (m := _FOOTER_RE.match(ln))]


def is_fail_verdict(body: str, ticket: str) -> bool:
    if not body or not ticket or not _FAIL_VERDICT_RE.search(body):
        return False
    return bool(re.search(rf"^Refs:[ \t]*{re.escape(ticket)}\b", body, re.MULTILINE | re.IGNORECASE))


def _decode_text(raw: Any) -> str | None:
    if not isinstance(raw, str) or len(raw) > MAX_REVIEW_FIELD_CHARS:
        return None
    decoded = decode_field(raw)
    if not decoded or any(ch != "\n" and unicodedata.category(ch) == "Cc" for ch in decoded):
        return None
    return decoded


def parse_diagnosis_request(body: Any) -> Diagnosis | str:
    if not isinstance(body, Mapping) or set(body) != _DIAGNOSIS_KEYS or not is_valid_escalation_id(body.get("event_id")):
        return REASON_INVALID_REQUEST
    opt = body.get("option")
    if not isinstance(opt, str) or opt not in OPTION_KEYS:
        return REASON_INVALID_DIAGNOSIS
    cause, rationale = _decode_text(body.get("cause")), _decode_text(body.get("rationale"))
    return Diagnosis(str(body["event_id"]), opt, cause, rationale) if cause and rationale else REASON_INVALID_DIAGNOSIS


def diagnosis_request_from_argv(argv: Sequence[str]) -> dict[str, Any] | None:
    args = list(argv)
    if len(args) != DIAGNOSE_ARGC or args[0] != ACTION_DIAGNOSE or args[2] not in OPTION_KEYS:
        return None
    return {"event_id": args[1], "option": args[2], "cause": args[3], "rationale": args[4]}


def build_escalation_events(rows: Iterable[Mapping[str, Any]], now: float) -> list[dict[str, Any]]:
    pending = sorted((r for r in rows if r.get("state") == ESCALATION_PENDING), key=lambda r: float(r.get("created_at") or 0.0))
    return [
        {"id": str(r["id"]), "kind": EVENT_KIND_QA_FAILED, "ticket": str(r["ticket"]), "repo": str(r["repo"]),
         "round": int(r["round"]), "head": str(r["head"]), "created_at": float(r["created_at"]),
         "waiting_s": max(0, int(now - float(r["created_at"])))}
        for r in pending
    ]


def render_escalation_lines(event: Mapping[str, Any]) -> list[str]:
    eid, repo, ticket = event.get("id", ""), event.get("repo", ""), event.get("ticket", "")
    rnd, head = event.get("round", 0), str(event.get("head", ""))[:SHORT_HEAD_LEN]
    cmd = DIAGNOSE_COMMAND.replace("<id>", str(eid))
    return [
        f"- [{EVENT_KIND_QA_FAILED}] {eid} | {repo}/{ticket} runda {rnd} @ {head} | czeka {event.get('waiting_s', 0)} s",
        f"  Przeczytaj ap-read escalation {repo} {ticket} (raporty FAIL rund, commity ze stopkami, numstat) i płot "
        f"docs/tasks/{ticket}.md, napisz Właścicielowi w karcie diagnozę w 3 zdaniach (każde twierdzenie ze źródłem), "
        f"potem {cmd} — {DIAGNOSE_QUOTING_RULE}",
    ]


def _unpack_diagnosis(row: Mapping[str, Any]) -> dict[str, str] | None:
    raw = row.get("diagnosis")
    if raw is None and row.get("diagnosis_json"):
        try:
            raw = json.loads(str(row["diagnosis_json"]))
        except ValueError:
            return None
    if not isinstance(raw, Mapping) or not all(isinstance(raw.get(k), str) for k in ("option", "cause", "rationale")):
        return None
    return {k: str(raw[k]) for k in ("option", "cause", "rationale")}


def is_escalation_head_stale(event_head: str | None, branch_head: str | None) -> bool | None:
    return is_draft_stale(event_head, branch_head)


def escalation_view(row: Mapping[str, Any], branch_head: str | None, *, now: float | None = None) -> dict[str, Any]:
    created_at = float(row["created_at"])
    waiting_s = max(0, int(now - created_at)) if now is not None else max(0, int(row.get("waiting_s") or 0))
    return {
        "id": str(row["id"]), "repo": str(row["repo"]), "ticket": str(row["ticket"]), "round": int(row["round"]),
        "head": str(row["head"]), "state": str(row["state"]), "created_at": created_at, "waiting_s": waiting_s,
        "diagnosis": _unpack_diagnosis(row), "fix_sent": bool(row.get("fix_sent_at") is not None or row.get("fix_sent")),
        "head_stale": is_escalation_head_stale(str(row.get("head") or ""), branch_head),
    }


def build_escalation_fix_order(
    ticket: str, round_num: int, verdict_commit: str, report: str, diagnosis: Diagnosis | Mapping[str, Any],
) -> FixOrder:
    rel_path = f".agentpulse/prompts/{ticket}-fix-r{round_num}-owner.md"
    diag = diagnosis.to_dict() if isinstance(diagnosis, Diagnosis) else diagnosis
    opt = str(diag["option"])
    file_content = (
        f"# Zlecenie poprawki po eskalacji QA — {ticket} (runda {round_num}, decyzja Właściciela: opcja A)\n\n"
        f"- **Zadanie:** `{ticket}`\n- **Runda weryfikacji zakończona FAIL:** {round_num}\n- **Commit werdyktu recenzenta:** `{verdict_commit}`\n\n"
        f"## Instrukcja wykonania poprawki\n"
        f"1. **Pre-flight płotu:** przeczytaj `docs/tasks/{ticket}.md` i porównaj z ustaleniami raportu poniżej. "
        f"Jeśli ustalenia raportu są sprzeczne z płotem zadania lub wymagają zmiany pliku spoza sekcji `## Dozwolone ścieżki` — zatrzymaj się bez zmian w plikach i zadaj pytanie Właścicielowi.\n"
        f"2. **Zakres zmian:** popraw wszystkie ustalenia recenzenta ściśle w granicach sekcji `## Dozwolone ścieżki` płotu `docs/tasks/{ticket}.md`. Nie zmieniaj samego płotu zadania ani sekcji `## Odbiór (po zmianie, pisze człowiek)`.\n"
        f"3. **Testy i dokumentacja:** uruchom wymagane testy i zaktualizuj `docs/CHANGELOG.md` (jeśli dotyczy).\n"
        f"4. **Commit przekazujący do rundy {round_num + 1}:** zakończ poprawkę nowym commitem na gałęzi zadania ze sprawdzalnymi stopkami jak w zleceniu startowym (`Refs: {ticket}`, `Wyrocznia: ...`, `Mutacja: ...` przy zmianie testów) oraz obowiązkowo wpisz w osobnej linii:\n   `Etap: implementacja-gotowa`\n\n"
        f"## Diagnoza Zarządcy\n\n- **Rekomendowana opcja:** {opt} — {OPTION_TEXT_BY_KEY.get(opt, '')}\n"
        f"- **Przyczyna:** {str(diag['cause']).strip()}\n- **Uzasadnienie:** {str(diag['rationale']).strip()}\n\n"
        f"## Raport recenzenta QA (runda {round_num}, commit {verdict_commit})\n\n{report.strip()}\n"
    )
    short_prompt = (
        f"Właściciel zlecił nową rundę poprawki po eskalacji QA zadania {ticket} (opcja A, runda {round_num}, commit werdyktu {verdict_commit}). "
        f"Przeczytaj plik {rel_path} w bieżącym katalogu roboczym i wykonaj zlecenie z tego pliku."
    )
    return FixOrder(ticket, round_num, verdict_commit, rel_path, file_content, short_prompt)
