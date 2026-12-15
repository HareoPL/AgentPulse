"""Czysta logika domenowa sesji Agenta Zarządcy w roli `supervisor` (Z1 tylko odczyt, Z2 skrzynka i `ap-answer`; AGP-123, AGP-158, AGP-048, AGP-185, D-26).

Moduł bez I/O: jedno źródło tabeli odczytów `ap-read` (ścieżki GET + funkcje widoków),
walidacji jej argumentów, słownika uprawnień `<ws>/.apcfg/supervisor/.claude/settings.json`
oraz promptu sesji Zarządcy. Odczyty `inbox` (Z2, AGP-048) i `draft` (szkic odbioru z faktów dla zdarzenia
`READY_FOR_REVIEW`, AGP-180) leżą poza `READ_ENDPOINTS` w `INBOX_READ_ENDPOINTS`.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.domain.supervisor_inbox import LEVEL_Z1, LEVEL_Z2, render_inbox
from src.domain.supervisor_question_views import render_questions
from src.domain.supervisor_views import (
    TASK_STATUSES,
    render_overview,
    render_sprint,
    render_task,
    render_tasks,
)

SUPERVISOR_TOOL = "claude"
SUPERVISOR_AGENT_ROLE = "supervisor"
SUPERVISOR_REL_DIR = Path(".apcfg") / "supervisor"
SUPERVISOR_PROFILE_REL_PATH = Path("AgentPulse") / ".claude" / "agents" / "supervisor.md"
AP_READ_REL_PATH = "AgentPulse/scripts/ap-read"
AP_ANSWER_REL_PATH = "AgentPulse/scripts/ap-answer"

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TICKET_RE = re.compile(r"^[A-Z][A-Z0-9]+-[0-9]{1,5}$")
SPRINT_RE = re.compile(r"^S-[0-9]{1,3}$")
STATUS_RE = re.compile(r"^(?:" + "|".join(re.escape(status) for status in TASK_STATUSES) + r")$")

SUPERVISOR_PROMPT_LEVEL_LINE = "POZIOM: {level}\n"
# AGP-226: `agy` nie ma `--agent`, więc karta `agy` czyta profil roli z pliku (odczyt spoza workspace, pomiar S10).
SUPERVISOR_PROMPT_PROFILE_LINE = (
    "Najpierw przeczytaj plik {profile} — to Twój profil roli; stosuj go w całej rozmowie.\n"
)
CLAUDE_READ_TOOL_PHRASE = "narzędziem Read"
AGY_READ_TOOL_PHRASE = "narzędziem odczytu plików"
SUPERVISOR_PROMPT_TEMPLATE = (
    "Stan AgentPulse czytasz wyłącznie poleceniem {ap_read} <odczyt> "
    "(dozwolone odczyty: {reads}), "
    "a płoty (docs/tasks/), backlogi i ROADMAP.md narzędziem Read z monitorowanych katalogów{repos_note}.\n"
    "Na pytania o stan, odbiory, pytania workerów i karty zacznij od {ap_read} overview, "
    "a po szczegóły sięgaj odczytami task, tasks, questions, sprint.\n"
    "Wywołuj {ap_read} samodzielnie, bez potoków, przekierowań i innych poleceń, bo są odrzucane.\n"
    "{inbox_note}"
    "Przedstaw się jednym zdaniem i czekaj na pytanie Właściciela."
)
SUPERVISOR_PROMPT_INBOX_NOTE = (
    "Po linii „📥 …” w polu wpisywania czytasz skrzynkę poleceniem {ap_read} inbox.\n"
    "Na pytanie workera, na które odpowiedź jest w pliku przeczytanym narzędziem Read, odpowiadasz wyłącznie "
    "poleceniem {ap_answer} answer <id> <ścieżka#Nagłówek H2> \"<odpowiedź>\" — cytat to ścieżka pliku .md "
    "względem {ws} i nagłówek H2 tego pliku bez znaków ##, a przy pytaniu z numerowanymi opcjami odpowiedzią "
    "jest sam numer opcji.\n"
    "Gdy odpowiedzi nie ma w faktach, przekazujesz pytanie Właścicielowi poleceniem "
    "{ap_answer} escalate <id> <A|B|C> \"A) …\" \"B) …\" [\"C) …\"] z 2 albo 3 opcjami, "
    "gdzie litera wskazuje opcję zalecaną.\n"
    "Wywołuj {ap_answer} samodzielnie, bez potoków, przekierowań i innych poleceń. "
    "Nie piszesz do kart workerów, odpowiedź dostarcza AgentPulse.\n"
    "Pytanie nieobsłużone w 5 minut AgentPulse przekazuje Planiście.\n"
    "Po zdarzeniu READY_FOR_REVIEW czytasz {ap_read} draft <repo> <TICKET> i płot docs/tasks/<TICKET>.md, piszesz "
    "Właścicielowi podsumowanie zmiany w 3 zdaniach i wysyłasz szkic czterech pól odbioru poleceniem "
    "{ap_answer} review wyłącznie z faktów, bez wypełniania pliku płotu.\n"
    "Po zdarzeniu QA_FAILED czytasz {ap_read} escalation <repo> <TICKET> i płot docs/tasks/<TICKET>.md, piszesz "
    "Właścicielowi diagnozę w 3 zdaniach i wysyłasz {ap_answer} diagnose z jedną opcją z katalogu, "
    "wyłącznie z faktów, niczego nie uruchamiając.\n"
)


class InvalidReadCommandError(ValueError):
    """Niepoprawna nazwa odczytu albo argument spoza dozwolonego wzorca w `ap-read`."""


@dataclass(frozen=True)
class ReadArg:
    """Pojedynczy argument pozycji odczytu `ap-read` z wzorcem walidacji."""

    name: str
    key: str
    pattern: re.Pattern[str]
    optional: bool = False
    for_view: bool = False

    @property
    def placeholder(self) -> str:
        return f"[{self.name}]" if self.optional else f"<{self.name}>"


@dataclass(frozen=True)
class ReadEndpoint:
    """Pojedynczy dozwolony odczyt GET w zamkniętej tabeli nakładki `ap-read`."""

    name: str
    args: tuple[ReadArg, ...]
    path_templates: tuple[str, ...]
    view: Callable[..., str] | None = None

    def __post_init__(self) -> None:
        if not self.path_templates:
            raise ValueError(f"Odczyt '{self.name}' musi definiować co najmniej jedną ścieżkę GET.")
        if self.view is None and len(self.path_templates) != 1:
            raise ValueError(f"Surowy odczyt '{self.name}' musi mieć dokładnie jedną ścieżkę GET.")
        if any(arg.optional for arg in self.args[:-1]):
            raise ValueError(f"Odczyt '{self.name}' może mieć argument opcjonalny wyłącznie na końcu.")

    @property
    def usage(self) -> str:
        if not self.args:
            return self.name
        rendered = " ".join(arg.placeholder for arg in self.args)
        return f"{self.name} {rendered}"


@dataclass(frozen=True)
class ResolvedRead:
    """Zwalidowane wywołanie `ap-read`: uporządkowane ścieżki GET, funkcja widoku i parametry."""

    name: str
    paths: tuple[str, ...]
    view: Callable[..., str] | None
    view_kwargs: dict[str, str]


READ_ENDPOINTS: tuple[ReadEndpoint, ...] = (
    ReadEndpoint(
        "overview",
        (),
        ("/api/pulse", "/api/terminal/agents", "/api/daemon/status"),
        render_overview,
    ),
    ReadEndpoint(
        "tasks",
        (
            ReadArg("repo", "repo", SAFE_ID_RE, optional=False, for_view=True),
            ReadArg("STATUS", "status", STATUS_RE, optional=True, for_view=True),
        ),
        ("/api/pulse", "/api/daemon/status"),
        render_tasks,
    ),
    ReadEndpoint(
        "task",
        (
            ReadArg("repo", "repo", SAFE_ID_RE, optional=False, for_view=True),
            ReadArg("TICKET", "ticket", TICKET_RE, optional=False, for_view=True),
        ),
        ("/api/pulse",),
        render_task,
    ),
    ReadEndpoint("questions", (), ("/api/herdr/questions",), render_questions),
    ReadEndpoint(
        "sprint",
        (
            ReadArg("id", "id", SAFE_ID_RE, optional=False, for_view=False),
            ReadArg("SPRINT", "sprint_id", SPRINT_RE, optional=True, for_view=True),
        ),
        ("/api/products/{id}",),
        render_sprint,
    ),
    ReadEndpoint("daemon", (), ("/api/daemon/status",)),
    ReadEndpoint("agents", (), ("/api/terminal/agents",)),
    ReadEndpoint("ai-switch", (), ("/api/ai-switch",)),
    ReadEndpoint(
        "signoff",
        (
            ReadArg("repo", "repo_id", SAFE_ID_RE, optional=False, for_view=False),
            ReadArg("TICKET", "ticket", TICKET_RE, optional=False, for_view=False),
        ),
        ("/api/tasks/{repo_id}/{ticket}/signoff-progress",),
    ),
)

INBOX_READ_ENDPOINTS: tuple[ReadEndpoint, ...] = (
    ReadEndpoint("inbox", (), ("/api/supervisor/inbox",), render_inbox),
    ReadEndpoint(
        "draft",
        (
            ReadArg("repo", "repo_id", SAFE_ID_RE, optional=False, for_view=False),
            ReadArg("TICKET", "ticket", TICKET_RE, optional=False, for_view=False),
        ),
        ("/api/tasks/{repo_id}/{ticket}/signoff-draft?source=agentpulse",),
    ),
    ReadEndpoint(
        "escalation",
        (
            ReadArg("repo", "repo_id", SAFE_ID_RE, optional=False, for_view=False),
            ReadArg("TICKET", "ticket", TICKET_RE, optional=False, for_view=False),
        ),
        ("/api/supervisor/escalations/{repo_id}/{ticket}",),
    ),
)

_ENDPOINTS_BY_NAME: dict[str, ReadEndpoint] = {ep.name: ep for ep in (*READ_ENDPOINTS, *INBOX_READ_ENDPOINTS)}


def _norm_posix(path: Path | str) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def supervisor_dir(ws: Path | str) -> Path:
    """Katalog roboczy karty Zarządcy: `<ws>/.apcfg/supervisor` (D-10, D-26)."""
    return Path(ws) / SUPERVISOR_REL_DIR


def supervisor_profile_source(ws: Path | str) -> Path:
    """Kanoniczny plik profilu roli Zarządcy w repozytorium AgentPulse."""
    return Path(ws) / SUPERVISOR_PROFILE_REL_PATH


def ap_read_path(ws: Path | str) -> str:
    """Bezwzględna ścieżka POSIX nakładki odczytu `<ws>/AgentPulse/scripts/ap-read`."""
    return f"{_norm_posix(ws)}/{AP_READ_REL_PATH}"


def ap_answer_path(ws: Path | str) -> str:
    """Bezwzględna ścieżka POSIX nakładki odpowiedzi `<ws>/AgentPulse/scripts/ap-answer` (AGP-185)."""
    return f"{_norm_posix(ws)}/{AP_ANSWER_REL_PATH}"


def format_read_usage() -> str:
    """Jednowierszowa lista wszystkich dozwolonych odczytów z `READ_ENDPOINTS`."""
    return ", ".join(ep.usage for ep in READ_ENDPOINTS)


def format_read_usage_for_level(level: str) -> str:
    """Lista odczytów w prompcie: `Z1` jak `format_read_usage()`, `Z2` z dopisanymi `inbox` i `draft`."""
    if level != LEVEL_Z2:
        return format_read_usage()
    return ", ".join([format_read_usage(), *(ep.usage for ep in INBOX_READ_ENDPOINTS)])


def resolve_read_command(argv: Sequence[str]) -> ResolvedRead:
    """Waliduje argumenty `ap-read` wobec zamkniętej tabeli i zwraca ścieżki GET oraz widok."""
    if not argv:
        raise InvalidReadCommandError(f"Brak nazwy odczytu. Dozwolone odczyty: {format_read_usage()}")
    endpoint = _ENDPOINTS_BY_NAME.get(argv[0])
    if endpoint is None:
        raise InvalidReadCommandError(f"Nieznany odczyt '{argv[0]}'. Dozwolone odczyty: {format_read_usage()}")

    raw_args = argv[1:]
    min_args = sum(1 for arg in endpoint.args if not arg.optional)
    if not (min_args <= len(raw_args) <= len(endpoint.args)):
        raise InvalidReadCommandError(
            f"Niepoprawna liczba argumentów dla '{endpoint.usage}'. Dozwolone odczyty: {format_read_usage()}"
        )

    path_params: dict[str, str] = {}
    view_kwargs: dict[str, str] = {}
    for arg_spec, value in zip(endpoint.args, raw_args):
        if not arg_spec.pattern.fullmatch(value):
            raise InvalidReadCommandError(
                f"Niepoprawny argument {arg_spec.placeholder} dla '{endpoint.usage}'. Dozwolone odczyty: {format_read_usage()}"
            )
        path_params[arg_spec.key] = value
        if arg_spec.for_view:
            view_kwargs[arg_spec.key] = value

    paths = tuple(tpl.format(**path_params) for tpl in endpoint.path_templates)
    return ResolvedRead(name=endpoint.name, paths=paths, view=endpoint.view, view_kwargs=view_kwargs)


def build_supervisor_settings(
    ws: Path | str, monitored_repos: Sequence[Path | str], level: str = LEVEL_Z1,
) -> dict[str, Any]:
    """Buduje słownik `<ws>/.apcfg/supervisor/.claude/settings.json` (D-26); `Z2` dokłada do `allow` `ap-answer`."""
    ws_posix = _norm_posix(ws)
    ws_no_leading = ws_posix.lstrip("/")
    allow = [f"Bash({ws_posix}/{AP_READ_REL_PATH}:*)"]
    if level == LEVEL_Z2:
        allow.append(f"Bash({ap_answer_path(ws)}:*)")
    return {
        "permissions": {
            "defaultMode": "dontAsk",
            "allow": allow,
            "deny": [
                "Bash(curl:*)",
                "Bash(wget:*)",
                f"Read(//{ws_no_leading}/.apcfg/**)",
                "Read(//**/.env*)",
                "Read(//**/*.pem)",
                "Read(//**/*.key)",
                "Read(//**/credentials.*)",
                "Read(//**/secrets.*)",
                "Read(//**/.credentials.json)",
                "Read(//**/.git/config)",
            ],
            "additionalDirectories": [_norm_posix(repo) for repo in monitored_repos],
        }
    }


def build_supervisor_prompt(
    ws: Path | str, monitored_repos: Sequence[Path | str] = (), level: str = LEVEL_Z1, tool: str = SUPERVISOR_TOOL,
) -> str:
    """Prompt sesji Zarządcy ze wspólnej tabeli odczytów bez URL-i ani sekretów; `Z2` dodaje skrzynkę.

    Dla `agy` (AGP-226) prompt zaczyna się linią odczytu profilu roli, a „narzędziem Read” zastępuje nazwa ogólna.
    """
    repos = [_norm_posix(repo) for repo in monitored_repos]
    repos_note = f" ({', '.join(repos)})" if repos else ""
    ap_read = ap_read_path(ws)
    effective = LEVEL_Z2 if level == LEVEL_Z2 else LEVEL_Z1
    inbox_note = ""
    if effective == LEVEL_Z2:
        inbox_note = SUPERVISOR_PROMPT_INBOX_NOTE.format(ap_read=ap_read, ap_answer=ap_answer_path(ws), ws=_norm_posix(ws))
    body = SUPERVISOR_PROMPT_TEMPLATE.format(
        ap_read=ap_read,
        reads=format_read_usage_for_level(effective),
        repos_note=repos_note,
        inbox_note=inbox_note,
    )
    head = SUPERVISOR_PROMPT_LEVEL_LINE.format(level=effective)
    if tool == SUPERVISOR_TOOL:
        return head + body
    profile = SUPERVISOR_PROMPT_PROFILE_LINE.format(profile=supervisor_profile_source(ws).as_posix())
    return head + profile + body.replace(CLAUDE_READ_TOOL_PHRASE, AGY_READ_TOOL_PHRASE)
