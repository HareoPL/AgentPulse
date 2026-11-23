"""Czysta logika domenowa sesji Agenta Zarządcy w roli `supervisor` (etap Z1, tylko odczyt; AGP-123, D-26).

Moduł bez I/O: jedno źródło tabeli odczytów `ap-read`, walidacji jej argumentów, słownika uprawnień
`<ws>/.apcfg/supervisor/.claude/settings.json` oraz promptu sesji Zarządcy.
"""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SUPERVISOR_TOOL = "claude"
SUPERVISOR_AGENT_ROLE = "supervisor"
SUPERVISOR_LEVEL = "Z1"
SUPERVISOR_REL_DIR = Path(".apcfg") / "supervisor"
SUPERVISOR_PROFILE_REL_PATH = Path("AgentPulse") / ".claude" / "agents" / "supervisor.md"
AP_READ_REL_PATH = "AgentPulse/scripts/ap-read"

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
TICKET_RE = re.compile(r"^[A-Z][A-Z0-9]+-[0-9]{1,5}$")

SUPERVISOR_PROMPT_TEMPLATE = (
    "POZIOM: Z1\n"
    "Stan AgentPulse czytasz wyłącznie poleceniem {ap_read} <odczyt> "
    "(dozwolone odczyty: {reads}), "
    "a płoty (docs/tasks/), backlogi i ROADMAP.md narzędziem Read z monitorowanych katalogów{repos_note}.\n"
    "Przedstaw się jednym zdaniem i czekaj na pytanie Właściciela."
)


class InvalidReadCommandError(ValueError):
    """Niepoprawna nazwa odczytu albo argument spoza dozwolonego wzorca w `ap-read`."""


@dataclass(frozen=True)
class ReadEndpoint:
    """Pojedynczy dozwolony odczyt GET w zamkniętej tabeli nakładki `ap-read`."""

    name: str
    arg_names: tuple[str, ...]
    template_keys: tuple[str, ...]
    arg_patterns: tuple[re.Pattern[str], ...]
    path_template: str

    @property
    def usage(self) -> str:
        if not self.arg_names:
            return self.name
        args = " ".join(f"<{arg}>" for arg in self.arg_names)
        return f"{self.name} {args}"


READ_ENDPOINTS: tuple[ReadEndpoint, ...] = (
    ReadEndpoint("pulse", (), (), (), "/api/pulse"),
    ReadEndpoint("questions", (), (), (), "/api/herdr/questions"),
    ReadEndpoint("daemon", (), (), (), "/api/daemon/status"),
    ReadEndpoint("agents", (), (), (), "/api/terminal/agents"),
    ReadEndpoint("ai-switch", (), (), (), "/api/ai-switch"),
    ReadEndpoint("product", ("id",), ("id",), (SAFE_ID_RE,), "/api/products/{id}"),
    ReadEndpoint(
        "signoff",
        ("repo", "TICKET"),
        ("repo_id", "ticket"),
        (SAFE_ID_RE, TICKET_RE),
        "/api/tasks/{repo_id}/{ticket}/signoff-progress",
    ),
)

_ENDPOINTS_BY_NAME: dict[str, ReadEndpoint] = {ep.name: ep for ep in READ_ENDPOINTS}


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


def format_read_usage() -> str:
    """Jednowierszowa lista wszystkich dozwolonych odczytów z `READ_ENDPOINTS`."""
    return ", ".join(ep.usage for ep in READ_ENDPOINTS)


def resolve_read_path(argv: Sequence[str]) -> str:
    """Waliduje argumenty `ap-read` wobec zamkniętej tabeli i zwraca ścieżkę GET API."""
    if not argv:
        raise InvalidReadCommandError(f"Brak nazwy odczytu. Dozwolone odczyty: {format_read_usage()}")
    endpoint = _ENDPOINTS_BY_NAME.get(argv[0])
    if endpoint is None:
        raise InvalidReadCommandError(f"Nieznany odczyt '{argv[0]}'. Dozwolone odczyty: {format_read_usage()}")
    args = argv[1:]
    if len(args) != len(endpoint.arg_patterns):
        raise InvalidReadCommandError(
            f"Niepoprawna liczba argumentów dla '{endpoint.usage}'. Dozwolone odczyty: {format_read_usage()}"
        )
    params: dict[str, str] = {}
    for arg_name, key, pattern, value in zip(endpoint.arg_names, endpoint.template_keys, endpoint.arg_patterns, args):
        if not pattern.fullmatch(value):
            raise InvalidReadCommandError(
                f"Niepoprawny argument <{arg_name}> dla '{endpoint.usage}'. Dozwolone odczyty: {format_read_usage()}"
            )
        params[key] = value
    return endpoint.path_template.format(**params)


def build_supervisor_settings(ws: Path | str, monitored_repos: Sequence[Path | str]) -> dict[str, Any]:
    """Buduje słownik `<ws>/.apcfg/supervisor/.claude/settings.json` (etap Z1, D-26)."""
    ws_posix = _norm_posix(ws)
    ws_no_leading = ws_posix.lstrip("/")
    return {
        "permissions": {
            "defaultMode": "dontAsk",
            "allow": [
                f"Bash({ws_posix}/{AP_READ_REL_PATH}:*)",
            ],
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


def build_supervisor_prompt(ws: Path | str, monitored_repos: Sequence[Path | str] = ()) -> str:
    """Buduje prompt sesji Zarządcy (Z1) ze wspólnej tabeli `READ_ENDPOINTS` bez URL-i ani sekretów."""
    repos = [_norm_posix(repo) for repo in monitored_repos]
    repos_note = f" ({', '.join(repos)})" if repos else ""
    return SUPERVISOR_PROMPT_TEMPLATE.format(
        ap_read=ap_read_path(ws),
        reads=format_read_usage(),
        repos_note=repos_note,
    )
