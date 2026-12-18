"""Czysta logika skrzynki zdarzeń Agenta Zarządcy (etap Z2, część 1; AGP-048, D-26).

Moduł bez I/O: poziom Zarządcy, decyzja routingu nowego pytania workera, decyzja zapasu (konsultacja Planisty),
decyzja i tekst linii budzika, zdarzenia skrzynki `GET /api/supervisor/inbox` (pytania `QUESTION` i zdarzenia
`READY_FOR_REVIEW` z `supervisor_review`, AGP-180), widok `ap-read inbox` z liniami obu rodzajów zdarzeń oraz
zestawienia pytań czekających na Zarządcę i rozwiązanych przez Zarządcę (AGP-185) dla `GET /api/herdr/questions`.
Nie importuje `supervisor_session` (to `supervisor_session` składa odczyt `inbox` z widoku `render_inbox`).
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol

LEVEL_Z1 = "Z1"
LEVEL_Z2 = "Z2"
SUPERVISOR_LEVELS: tuple[str, ...] = (LEVEL_Z1, LEVEL_Z2)
SUPERVISOR_LEVEL_KEY = "supervisor_level"

FALLBACK_TIMEOUT_S = 300.0
WAKE_DEBOUNCE_S = 30.0
WAKE_CARD_STATES: frozenset[str] = frozenset({"idle", "done"})
MAX_EVENT_QUESTION_CHARS = 2000
RESOLVED_BY_SUPERVISOR_LIMIT = 20
WORKTREE_PATH_MARKER = "/.worktrees/"

EVENT_KIND_QUESTION = "QUESTION"
EVENT_KIND_READY_FOR_REVIEW = "READY_FOR_REVIEW"
EVENT_KIND_QA_FAILED = "QA_FAILED"
SHORT_HEAD_LEN = 7
REVIEW_COMMAND = "ap-answer review <id> '<zmieniono>' '<zmierzono>' '<nie uruchomiono>' '<co by to obaliło>'"
REVIEW_QUOTING_RULE = (
    "każdy argument w apostrofach, apostrof w tekście jako '\\'', nowa linia jako \\n, bez cudzysłowów podwójnych "
    "(backticki i $ w Markdownie zostają dosłowne), wyłącznie fakty, w „nie uruchomiono” punkty wyroczni na żywo."
)
REVIEW_INSTRUCTION_LINE = (
    f"Szkic odbioru po zdarzeniu {EVENT_KIND_READY_FOR_REVIEW} wysyłasz poleceniem {REVIEW_COMMAND} — "
    f"{REVIEW_QUOTING_RULE}"
)
DIAGNOSE_COMMAND = "ap-answer diagnose <id> <A|B|C> '<przyczyna>' '<uzasadnienie>'"
DIAGNOSE_QUOTING_RULE = (
    "opcja z katalogu (A: nowa runda wykonawcy z diagnozą, B: poprawka płotu, C: ręczny audyt QA), "
    "każdy tekst w apostrofach, apostrof jako '\\'', nowa linia jako \\n, bez cudzysłowów podwójnych, wyłącznie fakty."
)
DIAGNOSE_INSTRUCTION_LINE = (
    f"Diagnozę po zdarzeniu {EVENT_KIND_QA_FAILED} wysyłasz poleceniem {DIAGNOSE_COMMAND} — {DIAGNOSE_QUOTING_RULE}"
)

REASON_TIMEOUT = "timeout"
REASON_NO_SUPERVISOR = "no_supervisor"
REASON_LEVEL_Z1 = "level_z1"
WORKER_NOT_WAITING_REASON = "worker już nie czeka na to pytanie"


class InboxQuestion(Protocol):
    """Pytanie z bufora widziane przez domenę skrzynki (strukturalnie `QuestionItem`)."""

    id: str
    ticket: str
    worker_name: str
    question: str
    state: str
    created_at: float

    def to_dict(self) -> dict[str, Any]: ...


def normalize_level(value: Any) -> str:
    """Poziom Zarządcy z wartości konfiguracji: `Z2` wyłącznie dla dokładnie `"Z2"`, wszystko inne ⇒ `Z1`."""
    return LEVEL_Z2 if value == LEVEL_Z2 else LEVEL_Z1


def validate_level_update(body: Mapping[str, Any]) -> str | None:
    """Komunikat błędu dla `supervisor_level` spoza {Z1, Z2} w żądaniu `POST /api/config`; brak klucza ⇒ `None`."""
    if SUPERVISOR_LEVEL_KEY not in body:
        return None
    value = body[SUPERVISOR_LEVEL_KEY]
    if isinstance(value, str) and value in SUPERVISOR_LEVELS:
        return None
    return f"Niepoprawny poziom Zarządcy {value!r} (dozwolone: {', '.join(SUPERVISOR_LEVELS)})."


def routes_to_supervisor(level: str, supervisor_present: bool) -> bool:
    """Nowe pytanie workera trafia do skrzynki wyłącznie przy `Z2` i obecnej karcie Zarządcy."""
    return level == LEVEL_Z2 and supervisor_present


def fallback_reason(level: str, supervisor_present: bool, age_s: float) -> str | None:
    """Powód zapasu (konsultacji Planisty) dla pytania w skrzynce albo `None`, gdy pytanie zostaje w skrzynce."""
    if level != LEVEL_Z2:
        return REASON_LEVEL_Z1
    if not supervisor_present:
        return REASON_NO_SUPERVISOR
    if age_s >= FALLBACK_TIMEOUT_S:
        return REASON_TIMEOUT
    return None


def _is_worktree_pane(pane: Mapping[str, Any]) -> bool:
    cwd = str(pane.get("cwd") or pane.get("foreground_cwd") or "").replace("\\", "/")
    return WORKTREE_PATH_MARKER in cwd


def _tab_panes(snapshot: Mapping[str, Any], tab_id: str) -> list[Mapping[str, Any]]:
    panes = snapshot.get("panes")
    if not isinstance(panes, list):
        return []
    return [p for p in panes if isinstance(p, Mapping) and str(p.get("tab_id") or "") == tab_id]


def select_single_tab_pane(snapshot: Mapping[str, Any] | None, tab_id: str | None) -> str | None:
    """`pane_id` jedynego panelu karty `tab_id` w snapshocie Herdr; brak karty, panelu albo kilka paneli ⇒ `None`.

    Panel w katalogu worktree zadania nigdy nie jest kartą Zarządcy: `supervisor_tab_id` wskazuje kartę wyłącznie
    po etykiecie `supervisor` (AGP-238), a karta tak nazwana w worktree to błąd układu — budzik nie pisze do workera.
    """
    if not tab_id or not isinstance(snapshot, Mapping):
        return None
    matching = _tab_panes(snapshot, tab_id)
    if len(matching) != 1 or _is_worktree_pane(matching[0]):
        return None
    return str(matching[0].get("pane_id") or "") or None


def parse_agent_info(response: Mapping[str, Any] | None) -> tuple[str | None, str]:
    """`(agent, status)` z odpowiedzi `agent.get` Herdr; brak danych ⇒ `(None, "unknown")`."""
    result = response.get("result") if isinstance(response, Mapping) else None
    agent = result.get("agent") if isinstance(result, Mapping) else None
    if not isinstance(agent, Mapping):
        return None, "unknown"
    name = agent.get("agent")
    status = agent.get("agent_status") or agent.get("status") or "unknown"
    return (str(name).lower() if name else None), str(status).lower()


def can_type_into_card(card_status: str) -> bool:
    """Budzik pisze do karty Zarządcy wyłącznie w stanie `idle` albo `done` (pomiar DZ-43)."""
    return card_status in WAKE_CARD_STATES


def unannounced_ids(pending_ids: Sequence[str], announced: Iterable[str]) -> list[str]:
    """Identyfikatory zdarzeń skrzynki, których budzik jeszcze nie zapowiedział (kolejność wejścia)."""
    seen = set(announced)
    return [event_id for event_id in pending_ids if event_id not in seen]


def should_wake(level: str, card_status: str, new_event_count: int, last_wake_at: float | None, now: float) -> bool:
    """Decyzja budzika: `Z2`, karta `idle`/`done`, co najmniej jedno nowe zdarzenie i ≥ 30 s od poprzedniego wpisania."""
    if level != LEVEL_Z2 or new_event_count < 1 or not can_type_into_card(card_status):
        return False
    return last_wake_at is None or (now - last_wake_at) >= WAKE_DEBOUNCE_S


def wake_line(new_event_count: int, ap_read_command: str) -> str:
    """Jedna linia budzika wpisywana w pole karty Zarządcy (bez Enter; Enter wysyła osobny krok)."""
    return f"📥 {new_event_count} nowych zdarzeń — sprawdź: {ap_read_command} inbox"


def build_inbox_events(items: Iterable[InboxQuestion], now: float) -> list[dict[str, Any]]:
    """Zdarzenia `QUESTION` skrzynki, najstarsze pierwsze; treść pytania obcięta do 2000 znaków."""
    ordered = sorted(items, key=lambda item: item.created_at)
    return [
        {
            "id": item.id,
            "kind": EVENT_KIND_QUESTION,
            "ticket": item.ticket,
            "worker_name": item.worker_name,
            "question": item.question[:MAX_EVENT_QUESTION_CHARS],
            "created_at": item.created_at,
            "waiting_s": max(0, int(now - item.created_at)),
        }
        for item in ordered
    ]


def build_inbox_payload(
    level: str,
    items: Iterable[InboxQuestion],
    now: float,
    review_events: Iterable[Mapping[str, Any]] = (),
    escalation_events: Iterable[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    """Odpowiedź `GET /api/supervisor/inbox`: pytania, `READY_FOR_REVIEW` i `QA_FAILED` według `created_at`."""
    merged = [
        *build_inbox_events(items, now),
        *(dict(event) for event in review_events),
        *(dict(event) for event in escalation_events),
    ]
    events = sorted(merged, key=lambda event: float(event["created_at"]))
    return {"status": "ok", "level": normalize_level(level), "events": events, "count": len(events)}


def summarize_pending_supervisor(items: Iterable[InboxQuestion], state: str) -> dict[str, Any]:
    """Pola `pending_supervisor` (pytania w stanie `state` pogrupowane po ticketach) i `total_pending_supervisor_count`."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        if item.state == state:
            grouped.setdefault(item.ticket, []).append(item.to_dict())
    return {
        "pending_supervisor": grouped,
        "total_pending_supervisor_count": sum(len(questions) for questions in grouped.values()),
    }


def summarize_resolved_by_supervisor(items: Iterable[InboxQuestion], state: str) -> dict[str, Any]:
    """Pola `resolved_by_supervisor` (ostatnie 20 pytań w stanie `state`) i `total_resolved_by_supervisor_count` (AGP-185)."""
    resolved = [item.to_dict() for item in items if item.state == state]
    return {
        "resolved_by_supervisor": resolved[-RESOLVED_BY_SUPERVISOR_LIMIT:],
        "total_resolved_by_supervisor_count": len(resolved),
    }


def render_review_lines(event: Mapping[str, Any]) -> list[str]:
    """Linia zdarzenia `READY_FOR_REVIEW` widoku `ap-read inbox` i linia instrukcji dla Zarządcy (AGP-180)."""
    event_id, repo, ticket = event.get("id", ""), event.get("repo", ""), event.get("ticket", "")
    head = str(event.get("head", ""))[:SHORT_HEAD_LEN]
    command = REVIEW_COMMAND.replace("<id>", str(event_id))
    return [
        f"- [{EVENT_KIND_READY_FOR_REVIEW}] {event_id} | {repo}/{ticket} @ {head} | czeka {event.get('waiting_s', 0)} s",
        f"  Przeczytaj ap-read draft {repo} {ticket} (fakty: commity ze stopkami, numstat, szkic z faktów) i płot "
        f"docs/tasks/{ticket}.md, napisz Właścicielowi podsumowanie zmiany w 3 zdaniach w karcie, potem {command} — "
        f"{REVIEW_QUOTING_RULE}",
    ]


def _question_lines(ev: Mapping[str, Any]) -> list[str]:
    return [
        f"- [{ev.get('kind', '')}] {ev.get('id', '')} | {ev.get('ticket', '')} ({ev.get('worker_name', '')})"
        f" | czeka {ev.get('waiting_s', 0)} s",
        f"  {ev.get('question', '')}",
    ]


def render_escalation_lines(event: Mapping[str, Any]) -> list[str]:
    """Linia zdarzenia `QA_FAILED` widoku `ap-read inbox` i linia instrukcji dla Zarządcy (AGP-222)."""
    eid, repo, ticket = event.get("id", ""), event.get("repo", ""), event.get("ticket", "")
    rnd, head = event.get("round", 0), str(event.get("head", ""))[:SHORT_HEAD_LEN]
    command = DIAGNOSE_COMMAND.replace("<id>", str(eid))
    return [
        f"- [{EVENT_KIND_QA_FAILED}] {eid} | {repo}/{ticket} runda {rnd} @ {head} | czeka {event.get('waiting_s', 0)} s",
        f"  Przeczytaj ap-read escalation {repo} {ticket} (raporty FAIL rund, commity ze stopkami, numstat) i płot "
        f"docs/tasks/{ticket}.md, napisz Właścicielowi w karcie diagnozę w 3 zdaniach (każde twierdzenie ze źródłem), "
        f"potem {command} — {DIAGNOSE_QUOTING_RULE}",
    ]


def _event_lines(ev: Mapping[str, Any]) -> list[str]:
    kind = ev.get("kind")
    if kind == EVENT_KIND_QA_FAILED:
        return render_escalation_lines(ev)
    return render_review_lines(ev) if kind == EVENT_KIND_READY_FOR_REVIEW else _question_lines(ev)


def _inbox_instruction_lines(events_list: list[Mapping[str, Any]]) -> list[str]:
    kinds = {ev.get("kind") for ev in events_list}
    lines: list[str] = []
    if EVENT_KIND_QA_FAILED in kinds:
        lines.append(DIAGNOSE_INSTRUCTION_LINE)
    if EVENT_KIND_READY_FOR_REVIEW in kinds:
        lines.append(REVIEW_INSTRUCTION_LINE)
    lines.append(
        'Odpowiedz workerowi poleceniem ap-answer answer <id> <ścieżka#Nagłówek H2> "<odpowiedź>" '
        'albo przekaż pytanie Właścicielowi: ap-answer escalate <id> <A|B|C> "A) …" "B) …" ["C) …"].'
    )
    return lines


def render_inbox(payload: Mapping[str, Any]) -> str:
    """Widok `ap-read inbox`: poziom, liczba zdarzeń i zdarzenia najstarsze pierwsze."""
    level = str(payload.get("level") or LEVEL_Z1)
    events = payload.get("events")
    events_list = [ev for ev in events if isinstance(ev, Mapping)] if isinstance(events, list) else []
    if not events_list:
        return f"Skrzynka Zarządcy (poziom {level}): brak zdarzeń.\n"
    lines = [f"Skrzynka Zarządcy (poziom {level}): {len(events_list)} zdarzeń, najstarsze pierwsze."]
    for ev in events_list:
        lines.extend(_event_lines(ev))
    lines.extend(_inbox_instruction_lines(events_list))
    return "\n".join(lines) + "\n"
