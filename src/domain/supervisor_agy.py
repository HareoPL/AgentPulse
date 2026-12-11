"""Czysta logika domeny narzędzia Zarządcy (`claude` / `agy`) i jego modelu oraz bramki poleceń `agy` (AGP-226, D-26).

Moduł warstwy `domain/` bez I/O: klucze `supervisor_tool` / `supervisor_model` w `agentpulse.json`, ich normalizacja
i walidacja, słowniki `agy-settings.json` (warstwa 1 — silnik uprawnień `agy`) i `.agents/hooks.json` (warstwa 2 —
hook `PreToolUse` z bramką `scripts/ap-gate`), linia startowa karty `agy`, baner karty oraz decyzja bramki.
Reguły silnika `agy` 1.5.9 wynikają z pomiarów S1–S10b (`agp226-agy-supervisor-z1-z2.md`, `agp226-agy-hooks-failure.md`):
`allow` działa jako prefiks bez `*` w parze `command`/`unsandboxed`, `command(*)` w `deny` wygrywa z `allow`, a
`--add-dir` ładuje i wykonuje hooki repozytorium — dlatego odczyt repozytoriów daje `allowNonWorkspaceAccess`.
"""
from __future__ import annotations

import re
import shlex
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from src.domain.supervisor_inbox import LEVEL_Z1, LEVEL_Z2, SUPERVISOR_LEVEL_KEY, normalize_level
from src.domain.supervisor_session import (
    SUPERVISOR_AGENT_ROLE,
    SUPERVISOR_PROFILE_REL_PATH,
    SUPERVISOR_REL_DIR,
    ap_answer_path,
    ap_read_path,
)

SUPERVISOR_TOOL_KEY = "supervisor_tool"
SUPERVISOR_MODEL_KEY = "supervisor_model"
SUPERVISOR_TOOL_CONFIG_KEYS: frozenset[str] = frozenset({SUPERVISOR_TOOL_KEY, SUPERVISOR_MODEL_KEY})

DEFAULT_SUPERVISOR_TOOL = "claude"
SUPPORTED_SUPERVISOR_TOOLS: tuple[str, ...] = ("claude", "agy")
SUPERVISOR_MODEL_MAX_LEN = 128
SUPERVISOR_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{0,128}$")

AGY_SETTINGS_FILENAME = "agy-settings.json"
AGY_HOOKS_REL_PATH = Path(".agents") / "hooks.json"
AP_GATE_REL_PATH = "AgentPulse/scripts/ap-gate"
AGY_HOOK_NAME = "agentpulse-supervisor-gate"
AGY_HOOK_MATCHER = "run_command"
AGY_HOOK_TIMEOUT_S = 10
# AGP-180: argument polecenia w bramce — gołe słowo (`#` nie na początku), ciąg segmentów w apostrofach z jedyną
# ucieczką `'\''` między segmentami albo jeden segment w cudzysłowie podwójnym bez znaków interpretowanych przez powłokę.
GATE_ARG_RE = re.compile(
    r"[\w.:/@+=,%-][\w.:/@+=,%#-]*"
    r"|'[^'\n\r]*'(?:\\''[^'\n\r]*')*"
    r'|"[^"$`\\!\n\r]*"'
)
SAFE_CLI_PATH_RE = re.compile(r"^[A-Za-z0-9._/:@+-]+$")

# Reguły `deny` niezależne od przestrzeni: zapis, sieć, MCP i narzędzia sieciowe powłoki (pomiar S1–S6d).
AGY_STATIC_DENY: tuple[str, ...] = (
    "write_file(*)", "read_url(*)", "execute_url(*)", "mcp(*)", "command(curl)", "command(wget)",
)
AGY_PROC_DENY = "read_file(/proc)"
WORKTREES_DIRNAME = ".worktrees"
_ALWAYS_ALLOWED_ENTRIES: frozenset[str] = frozenset({SUPERVISOR_REL_DIR.parts[0], SUPERVISOR_PROFILE_REL_PATH.parts[0]})

_BANNER_TOOL_LABELS: dict[str, str] = {"claude": "claude", "agy": "Antigravity"}


def _posix(path: Path | str) -> str:
    return str(path).replace("\\", "/").rstrip("/")


def _effective_level(level: str) -> str:
    return LEVEL_Z2 if level == LEVEL_Z2 else LEVEL_Z1


def normalize_supervisor_tool(value: Any) -> str:
    """Normalizuje narzędzie Zarządcy; `None` lub pusty ciąg ⇒ `claude`."""
    if value is None:
        return DEFAULT_SUPERVISOR_TOOL
    return str(value).strip().lower() or DEFAULT_SUPERVISOR_TOOL


def normalize_supervisor_model(value: Any) -> str:
    """Normalizuje opcjonalny model Zarządcy; `None` ⇒ pusty ciąg (model domyślny narzędzia)."""
    return "" if value is None else str(value).strip()


def normalize_supervisor_config_value(key: str, value: Any) -> Any:
    """Normalizuje `supervisor_tool` albo `supervisor_model`; inne klucze zwraca bez zmian."""
    if key == SUPERVISOR_TOOL_KEY:
        return normalize_supervisor_tool(value)
    if key == SUPERVISOR_MODEL_KEY:
        return normalize_supervisor_model(value)
    return value


def _validate_tool(raw_tool: Any) -> str | None:
    allowed = ", ".join(SUPPORTED_SUPERVISOR_TOOLS)
    if not isinstance(raw_tool, str) or not raw_tool.strip():
        return f"Pole {SUPERVISOR_TOOL_KEY} musi być niepustym napisem (dozwolone: {allowed})."
    if raw_tool.strip().lower() not in SUPPORTED_SUPERVISOR_TOOLS:
        return f"Nieobsługiwane narzędzie Zarządcy '{raw_tool.strip()}' (dozwolone: {allowed})."
    return None


def _validate_model(raw_model: Any) -> str | None:
    if not isinstance(raw_model, str):
        return f"Pole {SUPERVISOR_MODEL_KEY} musi być napisem."
    cleaned = raw_model.strip()
    if len(cleaned) > SUPERVISOR_MODEL_MAX_LEN:
        return f"Pole {SUPERVISOR_MODEL_KEY} przekracza limit {SUPERVISOR_MODEL_MAX_LEN} znaków."
    if not SUPERVISOR_MODEL_RE.fullmatch(cleaned):
        return (
            f"Pole {SUPERVISOR_MODEL_KEY} zawiera niedozwolone znaki "
            "(dozwolone: litery, cyfry oraz . _ : / -; bez spacji i znaków powłoki)."
        )
    return None


def validate_supervisor_tool_config(body: Mapping[str, Any]) -> str | None:
    """Waliduje `supervisor_tool` i `supervisor_model` z ciała `POST /api/config`; `None` = poprawne."""
    if SUPERVISOR_TOOL_KEY in body:
        err = _validate_tool(body[SUPERVISOR_TOOL_KEY])
        if err:
            return err
    if SUPERVISOR_MODEL_KEY in body:
        return _validate_model(body[SUPERVISOR_MODEL_KEY])
    return None


def _repo_first_components(ws_posix: str, repos: Sequence[str]) -> set[str]:
    """Pierwszy składnik ścieżki względem `<ws>` każdego repozytorium leżącego w `<ws>`."""
    root = PurePosixPath(ws_posix)
    names: set[str] = set()
    for repo in repos:
        try:
            names.add(PurePosixPath(repo).relative_to(root).parts[0])
        except (ValueError, IndexError):
            continue
    return names


def _nested_worktrees(ws_posix: str, repos: Sequence[str]) -> list[str]:
    """`<repo.parent>/.worktrees` repozytoriów na głębokości 2 (`<ws>/<produkt>/<repo>`), bez duplikatów."""
    root = PurePosixPath(ws_posix)
    result: list[str] = []
    for repo in repos:
        try:
            depth = len(PurePosixPath(repo).relative_to(root).parts)
        except ValueError:
            continue
        rule = f"read_file({PurePosixPath(repo).parent.as_posix()}/{WORKTREES_DIRNAME})"
        if depth == 2 and rule not in result:
            result.append(rule)
    return result


def build_supervisor_agy_settings(
    ws: Path | str, monitored_repos: Sequence[Path | str], level: str, workspace_entries: Sequence[str],
) -> dict[str, Any]:
    """Słownik `<ws>/.apcfg/supervisor/agy-settings.json` (warstwa 1); `Z2` dokłada parę reguł `ap-answer`."""
    ws_posix = _posix(ws)
    repos = [_posix(repo) for repo in monitored_repos]
    allow = [f"command({ap_read_path(ws)})", f"unsandboxed({ap_read_path(ws)})"]
    if _effective_level(level) == LEVEL_Z2:
        allow += [f"command({ap_answer_path(ws)})", f"unsandboxed({ap_answer_path(ws)})"]
    exempt = _ALWAYS_ALLOWED_ENTRIES | _repo_first_components(ws_posix, repos)
    deny = [*AGY_STATIC_DENY, f"read_file({ws_posix}/{SUPERVISOR_REL_DIR.parts[0]})", AGY_PROC_DENY]
    deny += [f"read_file({ws_posix}/{name})" for name in workspace_entries if name not in exempt]
    deny += _nested_worktrees(ws_posix, repos)
    for repo in repos:
        deny += [f"read_file({repo}/.env)", f"read_file({repo}/.git/config)"]
    return {
        "trustedWorkspaces": [f"{ws_posix}/{SUPERVISOR_REL_DIR.as_posix()}"],
        "toolPermission": "request-review",
        "allowNonWorkspaceAccess": True,
        "permissions": {"allow": allow, "deny": deny},
    }


def build_supervisor_agy_hooks(ws: Path | str, level: str) -> dict[str, Any]:
    """Słownik `<ws>/.apcfg/supervisor/.agents/hooks.json` (warstwa 2): hook `PreToolUse` z bramką `ap-gate`."""
    ws_posix = _posix(ws)
    command = (
        f"{shlex.quote(ws_posix + '/' + AP_GATE_REL_PATH)} --level {_effective_level(level)} "
        f"--ws {shlex.quote(ws_posix)}"
    )
    hook = {"type": "command", "command": command, "timeout": AGY_HOOK_TIMEOUT_S}
    return {AGY_HOOK_NAME: {"PreToolUse": [{"matcher": AGY_HOOK_MATCHER, "hooks": [hook]}]}}


def shell_single_quote(text: str) -> str:
    """Cytuje napis pojedynczymi apostrofami bezpiecznymi dla powłoki POSIX."""
    return "'" + text.replace("'", "'\\''") + "'"


def supervisor_banner(ws: Path | str, level: str, tool: str = DEFAULT_SUPERVISOR_TOOL) -> str:
    """Nagłówek powitalny karty Zarządcy (bez średnika i bez nazwy `agy`; AGP-123, AGP-221)."""
    safe_ws = Path(ws).as_posix().replace("\\", "\\\\").replace("%", "%%")
    label = _BANNER_TOOL_LABELS.get(tool, DEFAULT_SUPERVISOR_TOOL)
    return (
        f"\\033[1m\\033[36m👑 AGENT ZARZĄDCA (SUPERVISOR) — Czat Orkiestracji ({label})\\033[0m\\n"
        f"\\033[90mPrzestrzeń: {safe_ws} | Rola: {SUPERVISOR_AGENT_ROLE} ({level})\\033[0m\\n\\n"
    )


def build_agy_supervisor_command(
    sup_dir: Path | str, settings_file: Path | str, model: str, prompt: str, banner: str,
) -> str | None:
    """Linia startowa karty `agy`; `None` (fail-closed), gdy ścieżka albo model nie nadają się do powłoki.

    Prompt idzie po `-i` jako ostatni argument: `agy` 1.5.9 odrzuca prompt pozycyjny (`unexpected argument`) i czyta
    go tylko z `-p`/`-i`/stdin; `-i` uruchamia prompt i zostawia sesję interaktywną (AGP-228).
    """
    sup_posix, settings_posix = _posix(sup_dir), _posix(settings_file)
    if not (SAFE_CLI_PATH_RE.match(sup_posix) and SAFE_CLI_PATH_RE.match(settings_posix)):
        return None
    if not isinstance(model, str) or not SUPERVISOR_MODEL_RE.fullmatch(model):
        return None
    model_flags = f"--model {model} " if model else ""
    quoted_prompt = shell_single_quote(prompt.replace(chr(34), chr(39)))
    agy_cmd = f"agy {model_flags}--settings {settings_posix} -i {quoted_prompt}"
    return f"cd {shell_single_quote(sup_posix)} && clear && printf {shell_single_quote(banner)} && {agy_cmd}"


def supervisor_restart_change(previous: Mapping[str, Any], saved: Mapping[str, Any]) -> tuple[bool, str | None]:
    """`(restart, opis_narzędzia)`: zmiana narzędzia albo modelu ⇒ opis `<narzędzie> / <model>`, sam poziom ⇒ `None`."""
    tool = normalize_supervisor_tool(saved.get(SUPERVISOR_TOOL_KEY))
    model = normalize_supervisor_model(saved.get(SUPERVISOR_MODEL_KEY))
    tool_changed = tool != normalize_supervisor_tool(previous.get(SUPERVISOR_TOOL_KEY))
    model_changed = model != normalize_supervisor_model(previous.get(SUPERVISOR_MODEL_KEY))
    if tool_changed or model_changed:
        return True, f"{tool} / {model or 'model domyślny'}"
    level_changed = normalize_level(saved.get(SUPERVISOR_LEVEL_KEY)) != normalize_level(previous.get(SUPERVISOR_LEVEL_KEY))
    return level_changed, None


def _deny(reason: str) -> dict[str, str]:
    return {"decision": "deny", "reason": reason}


def _command_line(payload: Mapping[str, Any]) -> str | None:
    """`toolCall.args.CommandLine` zdarzenia `run_command` albo `None` (inne narzędzie, brak pól, nie-`str`)."""
    tool_call = payload.get("toolCall") if isinstance(payload, Mapping) else None
    if not isinstance(tool_call, Mapping) or tool_call.get("name") != AGY_HOOK_MATCHER:
        return None
    args = tool_call.get("args")
    command = args.get("CommandLine") if isinstance(args, Mapping) else None
    return command if isinstance(command, str) else None


def _program_decision(program: str, ws: Path | str, level: str) -> dict[str, str]:
    if program == ap_read_path(ws):
        return {"decision": "allow"}
    if program != ap_answer_path(ws):
        return _deny("Dozwolone są wyłącznie polecenia ap-read i ap-answer z pełną ścieżką.")
    if _effective_level(level) == LEVEL_Z2:
        return {"decision": "allow"}
    return _deny("Polecenie ap-answer jest dozwolone wyłącznie na poziomie Z2.")


def gate_decision(payload: Mapping[str, Any], ws: Path | str, level: str) -> dict[str, str]:
    """Decyzja hooka `PreToolUse`: `allow` wyłącznie dla samodzielnego `ap-read` (i `ap-answer` w `Z2`).

    Całe polecenie musi pasować do gramatyki `<ścieżka ap-read|ap-answer>( +<GATE_ARG_RE>)*` (`re.fullmatch`):
    `` ` `` i `$` wyłącznie w apostrofach, `; | & < >` w apostrofach albo cudzysłowie podwójnym, bez globów, tyld,
    nawiasów, komentarzy, tabulatora i nowej linii poza cytowaniem (AGP-180).
    """
    command = _command_line(payload)
    if command is None:
        return _deny("Bramka Zarządcy przepuszcza wyłącznie polecenia run_command z napisem polecenia.")
    programs = f"(?:{re.escape(ap_read_path(ws))}|{re.escape(ap_answer_path(ws))})"
    if re.fullmatch(f"{programs}(?: +(?:{GATE_ARG_RE.pattern}))*", command) is None:
        return _deny("Łańcuchy, potoki, przekierowania, podstawienia i cytowanie spoza gramatyki bramki są zabronione.")
    try:
        argv = shlex.split(command)
    except ValueError:
        return _deny("Niepoprawne cytowanie polecenia.")
    return _program_decision(argv[0] if argv else "", ws, level)
