"""Czyste widoki tekstowe odczytu API AgentPulse dla Agenta Zarządcy (`ap-read`, AGP-158).

Moduł bez I/O (warstwa `domain/`): przyjmuje sparsowane słowniki odpowiedzi GET serwera,
zwraca zwięzły tekst bez JSON i ANSI oraz egzekwuje wspólny limit wyjścia `MAX_OUTPUT_CHARS`.
"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from typing import Any

MAX_OUTPUT_CHARS = 8000
ID_MAX_LEN, TIMESTAMP_MAX_LEN, TITLE_MAX_LEN, GOAL_MAX_LEN, QUESTION_MAX_LEN = 20, 24, 50, 80, 300
BLOCKED_BY_MAX_ITEMS, NOT_FOUND_LIST_LIMIT = 3, 20
OVERVIEW_SECTION_LIMIT, OVERVIEW_REPO_LIMIT, TASKS_ROW_LIMIT = 8, 5, 40
QUESTIONS_ROW_LIMIT, SPRINTS_ROW_LIMIT, SPRINT_ITEMS_ROW_LIMIT = 15, 15, 30

TRUNCATION_PREFIX = "… obcięto "
TRUNCATION_SUFFIX = " znaków — zawęź odczyt: overview, tasks, task, questions, sprint\n"

TASK_STATUSES: tuple[str, ...] = (
    "NEED_FENCE", "DRAFT", "FENCED", "IN_PROGRESS",
    "IN_VERIFICATION", "QA_FAILED", "READY_FOR_REVIEW", "CLOSED",
)
TASK_STATUS_SET: frozenset[str] = frozenset(TASK_STATUSES)
_SORTED_STATUSES: tuple[str, ...] = tuple(sorted(TASK_STATUSES))

_TASKS_PRIORITY: tuple[str, ...] = (
    "READY_FOR_REVIEW", "QA_FAILED", "IN_VERIFICATION",
    "IN_PROGRESS", "FENCED", "DRAFT", "NEED_FENCE",
)
_TASKS_PRIORITY_INDEX: dict[str, int] = {st: idx for idx, st in enumerate(_TASKS_PRIORITY)}

TASK_FIELD_ORDER: tuple[str, ...] = (
    "ticket", "title", "status", "allowed_paths", "depends_on",
    "is_blocked", "blocked_by", "path_conflicts_with", "worktree_path",
    "primary_role", "verifier_role", "verifier_kind", "verification_round",
    "dependency_warnings", "qa_dispatch", "role", "blocked_by_repo", "has_dependency_cycle",
)
_TASK_FIELD_SET: frozenset[str] = frozenset(TASK_FIELD_ORDER)

_WS_RE = re.compile(r"\s+")
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


class ViewLookupError(ValueError):
    """Nie znaleziono wskazanego repozytorium, zadania albo Sprintu w danych odpowiedzi API."""


def _text(mapping: Mapping[str, Any], key: str, default: str = "") -> str:
    val = mapping.get(key)
    return default if val is None or val == "" else str(val)


def _int(mapping: Mapping[str, Any], key: str, default: int = 0) -> int:
    val = mapping.get(key)
    return default if val is None else int(val)


def _mappings(value: Any) -> list[Mapping[str, Any]]:
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        return []
    return [item for item in value if isinstance(item, Mapping)]


def _shorten(value: Any, max_len: int) -> str:
    """Normalizuje białe znaki (bez ANSI) i skraca pole do `max_len` znaków z `…`."""
    if value is None:
        return ""
    clean = _WS_RE.sub(" ", _ANSI_RE.sub("", str(value))).strip()
    return clean if len(clean) <= max_len else f"{clean[: max_len - 1]}…"


def _fmt_status(status: Any) -> str:
    raw = "" if status is None else str(status)
    return raw if raw in TASK_STATUS_SET else _shorten(raw, ID_MAX_LEN)


def _format_blocked_by(blocked_by: Any) -> str:
    if not isinstance(blocked_by, Sequence) or isinstance(blocked_by, (str, bytes)):
        return ""
    items = [short for item in blocked_by if item is not None and (short := _shorten(item, ID_MAX_LEN))]
    if not items:
        return ""
    head = ",".join(items[:BLOCKED_BY_MAX_ITEMS])
    extra = len(items) - BLOCKED_BY_MAX_ITEMS
    return f" blokuje: {head},+{extra}" if extra > 0 else f" blokuje: {head}"


def _format_created_at(value: Any) -> str:
    """Formatuje `created_at` do UTC `RRRR-MM-DDTHH:MMZ` (obcięcie do pełnej minuty)."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value), tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
    if isinstance(value, str) and (raw := value.strip()):
        try:
            return datetime.fromtimestamp(float(raw), tz=timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError:
            return _shorten(raw, ID_MAX_LEN)
        dt_utc = dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
        return dt_utc.strftime("%Y-%m-%dT%H:%MZ")
    return "-"


def _limit_rows(rows: Sequence[str], limit: int, indent: str = "") -> list[str]:
    shown = [f"{indent}{row}" for row in rows[:limit]]
    extra = len(rows) - limit
    if extra > 0:
        shown.append(f"{indent}… +{extra}")
    return shown


def _not_found_error(kind: str, value: str, available: Sequence[str]) -> ViewLookupError:
    listed = ", ".join(available[:NOT_FOUND_LIST_LIMIT]) if available else "brak"
    return ViewLookupError(f"nieznane {kind} '{value}'; dostępne: {listed}")


def _outside_sprint_set(daemon: Mapping[str, Any], repo_name: str) -> frozenset[str]:
    repos = daemon.get("repositories")
    repo_info = repos.get(repo_name) if isinstance(repos, Mapping) else None
    skipped = repo_info.get("outside_sprint_skipped") if isinstance(repo_info, Mapping) else None
    if not isinstance(skipped, Sequence) or isinstance(skipped, (str, bytes)):
        return frozenset()
    return frozenset(str(ticket) for ticket in skipped)


def _find_repo(pulse: Mapping[str, Any], repo_name: str) -> Mapping[str, Any]:
    repos = _mappings(pulse.get("repositories"))
    for repo in repos:
        if repo.get("name") == repo_name:
            return repo
    raise _not_found_error("repozytorium", repo_name, [_text(r, "name") for r in repos if r.get("name")])


def truncate_output(text: str, limit: int = MAX_OUTPUT_CHARS) -> str:
    """Ogranicza wyjście `ap-read` do `limit` znaków, obcinając za ostatnim mieszczącym się `\\n` lub na znaku."""
    if len(text) <= limit:
        return text
    total = len(text)
    min_notice = len(f"{TRUNCATION_PREFIX}1{TRUNCATION_SUFFIX}")
    pos = text.rfind("\n", 0, min(total, max(0, limit - min_notice)))
    while pos >= 0:
        kept_len = pos + 1
        notice = f"{TRUNCATION_PREFIX}{total - kept_len}{TRUNCATION_SUFFIX}"
        if kept_len + len(notice) <= limit:
            return text[:kept_len] + notice
        pos = text.rfind("\n", 0, pos)

    kept_len = max(0, limit - min_notice - 1)
    while kept_len > 0:
        notice = f"{TRUNCATION_PREFIX}{total - kept_len}{TRUNCATION_SUFFIX}"
        if kept_len + 1 + len(notice) <= limit:
            return f"{text[:kept_len]}\n{notice}"
        kept_len -= 1
    return f"{TRUNCATION_PREFIX}{total}{TRUNCATION_SUFFIX}"


_OVERVIEW_STATUS_MAP: dict[str, str] = {
    "READY_FOR_REVIEW": "DO ODBIORU",
    "IN_VERIFICATION": "QA",
    "QA_FAILED": "QA",
    "IN_PROGRESS": "W TOKU",
}


def _collect_overview_tasks(
    repositories: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, list[tuple[str, Mapping[str, Any]]]], set[str]]:
    buckets: dict[str, list[tuple[str, Mapping[str, Any]]]] = {
        "DO ODBIORU": [], "QA": [], "W TOKU": [], "GOTOWE DO STARTU": [],
    }
    section_tickets: set[str] = set()
    for repo in repositories:
        repo_name = _text(repo, "name")
        for task in _mappings(repo.get("tasks")):
            status = _text(task, "status")
            section = "GOTOWE DO STARTU" if status == "FENCED" and not task.get("is_blocked") else _OVERVIEW_STATUS_MAP.get(status)
            if section is None:
                continue
            buckets[section].append((repo_name, task))
            if ticket := _text(task, "ticket"):
                section_tickets.add(ticket)
    return buckets, section_tickets


def _format_overview_task_row(
    task: Mapping[str, Any], section: str, cards_by_name: Mapping[str, Mapping[str, Any]], skipped: frozenset[str],
) -> str:
    raw_ticket = _text(task, "ticket")
    parts = [_shorten(raw_ticket, ID_MAX_LEN)]
    if section == "QA":
        parts.append(f" {_fmt_status(task.get('status'))} r{_int(task, 'verification_round', 1) or 1}")
        qa_dispatch = task.get("qa_dispatch")
        if isinstance(qa_dispatch, Mapping) and qa_dispatch.get("state"):
            parts.append(f" qa:{_shorten(qa_dispatch['state'], ID_MAX_LEN)}")
    elif section == "GOTOWE DO STARTU" and raw_ticket in skipped:
        parts.append(" (poza Sprintem)")
    card = cards_by_name.get(raw_ticket)
    if card is not None:
        q_flag = " PYTANIE" if card.get("has_pending_question") else ""
        parts.append(f" · karta: {_shorten(_text(card, 'status', '-'), ID_MAX_LEN)}{q_flag}")
    elif section == "W TOKU":
        parts.append(" · karta: brak")
    parts.append(f" — {_shorten(task.get('title'), TITLE_MAX_LEN)}")
    return "".join(parts)


def _format_overview_repo_row(repo: Mapping[str, Any]) -> str:
    name, branch = _shorten(_text(repo, "name", "-"), ID_MAX_LEN), _shorten(_text(repo, "branch", "-"), ID_MAX_LEN)
    clean_lbl = "czyste" if repo.get("clean") else "BRUDNE"
    counts: dict[str, int] = {}
    other = 0
    for task in _mappings(repo.get("tasks")):
        status = _text(task, "status")
        if status in TASK_STATUS_SET:
            counts[status] = counts.get(status, 0) + 1
        else:
            other += 1
    stat_parts = [f"{st}:{counts[st]}" for st in _SORTED_STATUSES if counts.get(st, 0) > 0]
    if other > 0:
        stat_parts.append(f"inne:{other}")
    return f"{name} {clean_lbl} {branch} · {' '.join(stat_parts)}" if stat_parts else f"{name} {clean_lbl} {branch}"


def _format_other_card_row(card: Mapping[str, Any]) -> str:
    q_flag = " PYTANIE" if card.get("has_pending_question") else ""
    return f"{_shorten(_text(card, 'name', '-'), ID_MAX_LEN)} ({_shorten(_text(card, 'role', '-'), ID_MAX_LEN)}) {_shorten(_text(card, 'status', '-'), ID_MAX_LEN)}{q_flag}"


def _cards_index(agent_list: Sequence[Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    index: dict[str, Mapping[str, Any]] = {}
    for card in agent_list:
        if card_name := _text(card, "name"):
            index.setdefault(card_name, card)
    return index


def render_overview(pulse: Mapping[str, Any], agents: Mapping[str, Any], daemon: Mapping[str, Any]) -> str:
    """Renderuje widok `overview`: sprawy do decyzji, stan kart i podsumowanie repozytoriów."""
    repositories = _mappings(pulse.get("repositories"))
    agent_list = _mappings(agents.get("agents"))
    cards_by_name = _cards_index(agent_list)
    buckets, section_tickets = _collect_overview_tasks(repositories)
    skipped_by_repo = {_text(r, "name"): _outside_sprint_set(daemon, _text(r, "name")) for r in repositories}

    def _section(title: str, rows: Sequence[str]) -> list[str]:
        return [f"{title} ({len(rows)})", *_limit_rows(rows, OVERVIEW_SECTION_LIMIT, indent="  ")]

    def _task_rows(section: str) -> list[str]:
        return [_format_overview_task_row(t, section, cards_by_name, skipped_by_repo[rn]) for rn, t in buckets[section]]

    ts, mode = _shorten(_text(pulse, "timestamp", "-"), TIMESTAMP_MAX_LEN), _shorten(_text(daemon, "mode", "-"), ID_MAX_LEN)
    pause = " PAUZA" if daemon.get("global_pause") else ""
    q_cards = [a for a in agent_list if a.get("has_pending_question")]
    q_rows = [f"{_shorten(_text(a, 'name', '-'), ID_MAX_LEN)} — pytań: {_int(a, 'pending_questions_count')}" for a in q_cards]
    other_rows = [_format_other_card_row(a) for a in agent_list if _text(a, "name") not in section_tickets]

    lines = [
        f"stan {ts} · demon {mode}{pause} · agenci {_int(daemon, 'active_agents_count')}/{_int(daemon, 'max_concurrent_agents')}",
        *_section("DO ODBIORU", _task_rows("DO ODBIORU")),
        *_section("PYTANIA", q_rows),
        *_section("QA", _task_rows("QA")),
        *_section("W TOKU", _task_rows("W TOKU")),
        *_section("GOTOWE DO STARTU", _task_rows("GOTOWE DO STARTU")),
        *_section("INNE KARTY", other_rows),
    ]
    if q_cards:
        lines.append("treść pytań: questions")
    lines.extend(_limit_rows([_format_overview_repo_row(r) for r in repositories], OVERVIEW_REPO_LIMIT))
    return "\n".join(lines) + "\n"


def render_tasks(pulse: Mapping[str, Any], daemon: Mapping[str, Any], repo: str, status: str | None = None) -> str:
    """Renderuje listę zadań jednego repozytorium (`tasks <repo> [STATUS]`)."""
    repo_tasks = _mappings(_find_repo(pulse, repo).get("tasks"))
    if status is not None:
        matching = [t for t in repo_tasks if t.get("status") == status]
    else:
        matching = sorted(
            (t for t in repo_tasks if t.get("status") != "CLOSED"),
            key=lambda t: _TASKS_PRIORITY_INDEX.get(_text(t, "status"), len(_TASKS_PRIORITY)),
        )
    skipped = _outside_sprint_set(daemon, repo)
    rows = [
        f"{_shorten(_text(t, 'ticket'), ID_MAX_LEN)} {_fmt_status(t.get('status'))}"
        f"{_format_blocked_by(t.get('blocked_by'))}"
        f"{' (poza Sprintem)' if _text(t, 'ticket') in skipped else ''} — {_shorten(t.get('title'), TITLE_MAX_LEN)}"
        for t in matching
    ]
    suffix = f" ({status})" if status is not None else ""
    lines = [f"{_shorten(repo, ID_MAX_LEN)} · {len(matching)} zadań{suffix}", *_limit_rows(rows, TASKS_ROW_LIMIT)]
    return "\n".join(lines) + "\n"


def _is_empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _format_task_list(items: Sequence[Any]) -> str:
    if all(isinstance(item, Mapping) for item in items):
        return " | ".join(part for item in items if (part := _format_task_value(item)))
    return ", ".join(_format_task_value(item) for item in items if not _is_empty(item))


def _format_task_value(value: Any) -> str:
    if isinstance(value, bool):
        return "tak" if value else "nie"
    if isinstance(value, Mapping):
        return ", ".join(f"{k}={_format_task_value(v)}" for k, v in value.items() if not _is_empty(v))
    if isinstance(value, list):
        return _format_task_list(value)
    return _ANSI_RE.sub("", str(value)).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")


def _find_task(repo_obj: Mapping[str, Any], ticket: str) -> Mapping[str, Any]:
    repo_tasks = _mappings(repo_obj.get("tasks"))
    for task in repo_tasks:
        if task.get("ticket") == ticket:
            return task
    raise _not_found_error("zadanie", ticket, [_text(t, "ticket") for t in repo_tasks if t.get("ticket")])


def render_task(pulse: Mapping[str, Any], repo: str, ticket: str) -> str:
    """Renderuje szczegóły pojedynczego zadania (`task <repo> <TICKET>`)."""
    task = _find_task(_find_repo(pulse, repo), ticket)
    keys = [k for k in TASK_FIELD_ORDER if k in task] + sorted(k for k in task if k not in _TASK_FIELD_SET)
    lines: list[str] = []
    for key in keys:
        if not _is_empty(task[key]) and (formatted := _format_task_value(task[key])) != "":
            lines.append(f"{key}: {formatted}")
    return "\n".join(lines) + "\n"


def render_questions(questions: Mapping[str, Any]) -> str:
    """Renderuje zwięzły widok oczekujących pytań bez `raw_output`, `planner_answer` i `human_answer`."""
    pending = questions.get("pending_human")
    rows: list[str] = []
    if isinstance(pending, Mapping):
        for ticket_key, items in pending.items():
            rows.extend(
                f"{_shorten(_text(it, 'ticket', str(ticket_key)), ID_MAX_LEN)} "
                f"{_shorten(_text(it, 'id', '-'), ID_MAX_LEN)} "
                f"{_format_created_at(it.get('created_at'))} — {_shorten(it.get('question'), QUESTION_MAX_LEN)}"
                for it in _mappings(items)
            )
    total_pending = _int(questions, "total_pending_human_count", len(rows))
    herdr_lbl = "dostępny" if questions.get("herdr_available") else "niedostępny"
    lines = [f"PYTANIA ({total_pending})", *_limit_rows(rows, QUESTIONS_ROW_LIMIT, indent="  ")]
    lines.append(f"rozwiązane przez Planistę: {_int(questions, 'total_resolved_count')} · herdr: {herdr_lbl}")
    return "\n".join(lines) + "\n"


def _select_sprint(sprints: Sequence[Mapping[str, Any]], sprint_id: str | None) -> Mapping[str, Any] | None:
    if sprint_id is not None:
        for sprint in sprints:
            if sprint.get("id") == sprint_id:
                return sprint
        raise _not_found_error("Sprint", sprint_id, [_text(s, "id") for s in sprints if s.get("id")])
    if not sprints:
        return None
    for state in ("active", "planned"):
        for sprint in sprints:
            if sprint.get("state") == state:
                return sprint
    return sprints[-1]


def render_sprint(payload: Mapping[str, Any], sprint_id: str | None = None) -> str:
    """Renderuje listę Sprintów produktu i pozycje wybranego Sprintu (`sprint <id> [SPRINT]`)."""
    product = payload.get("product") if isinstance(payload.get("product"), Mapping) else payload
    sprints = _mappings(product.get("sprints"))
    raw_outside = product.get("outside_sprint")
    outside_line = f"poza Sprintem: {len(raw_outside) if isinstance(raw_outside, list) else 0}"

    selected = _select_sprint(sprints, sprint_id)
    if selected is None:
        return f"{outside_line}\n"

    sprint_rows = [
        f"{_shorten(_text(s, 'id', '-'), ID_MAX_LEN)} {_shorten(_text(s, 'state', '-'), ID_MAX_LEN)} "
        f"{_int(s, 'done')}/{_int(s, 'total')} — {_shorten(s.get('goal'), GOAL_MAX_LEN)}"
        for s in sprints
    ]
    item_rows = [
        f"{_shorten(_text(it, 'ticket', '-'), ID_MAX_LEN)} {_fmt_status(it.get('status'))}"
        f"{_format_blocked_by(it.get('blocked_by'))} — {_shorten(it.get('title'), TITLE_MAX_LEN)}"
        for it in _mappings(selected.get("items"))
    ]
    sel_hdr = f"{_shorten(_text(selected, 'id', '-'), ID_MAX_LEN)} ({_shorten(_text(selected, 'state', '-'), ID_MAX_LEN)})"
    lines = [*_limit_rows(sprint_rows, SPRINTS_ROW_LIMIT), "", sel_hdr, *_limit_rows(item_rows, SPRINT_ITEMS_ROW_LIMIT), outside_line]
    return "\n".join(lines) + "\n"
