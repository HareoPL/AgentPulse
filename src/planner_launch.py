"""Uruchamianie Planisty Second Brain w karcie Herdr `planner` (AGP-040, AGP-045)."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess  # noqa: F401 — zachowany dla GUARDED_MODULES w tests/conftest.py (AGP-033)
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol

from src import herdr_ops, herdr_spaces
from src.agent_command import AgentCommandBuilder
from src.cli_tool import prompt_args, resolve_cli_tool
from src.herdr_supervisor import detect_agent_tool
from src.io_utils import atomic_write_text
from src.prompts import build_planner_prompt, planner_prompt_context
from src.second_brain_sync import resolve_second_brain_dir

logger = logging.getLogger("agentpulse.launcher")  # nazwa sprzed AGP-040: te same logi

PLANNER_TAB = "planner"
PLANNER_STARTING_S = 30.0
IDLE_SHELL_NAMES: frozenset[str] = frozenset({"bash", "sh", "zsh"})

_PLANNER_LOCK = threading.Lock()
_RECENT_LAUNCHES: dict[str, float] = {}


class PlannerHerdrClient(Protocol):
    """Port klienta Herdr dla startu Planisty (podzbiór `src.herdr_client.HerdrClient`)."""

    def get_snapshot(self) -> dict[str, Any] | None: ...

    def send_socket_request(
        self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1"
    ) -> dict[str, Any] | None: ...

    def send_terminal_input(self, name: str, text: str) -> bool: ...


class PlannerBusyError(RuntimeError):
    """Karta Herdr `planner` prowadzi już rozmowę albo nie ma jednoznacznej wolnej powłoki (HTTP 409)."""

    reason = "planner_busy"

    def __init__(self, message: str, saved_to: str = "") -> None:
        super().__init__(message)
        self.saved_to = saved_to


class PlannerTerminalUnavailableError(RuntimeError):
    """Brak gniazda Herdr, przestrzeni `Supervisor` albo nie udało się otworzyć karty `planner` (HTTP 503)."""

    reason = "terminal_unavailable"


def _shell_single_quote(text: str) -> str:
    """Cytuje tekst pojedynczymi apostrofami bezpiecznymi dla powłoki POSIX."""
    return "'" + text.replace("'", "'\\''") + "'"


def _build_planner_command_line(sb_dir: Path, cli_tool: str, cli_cmd: str) -> str:
    """Buduje jedną linię polecenia startowego do powłoki karty `planner`."""
    header = f"PLANISTA Second Brain ({cli_tool}) — kontener bez Dockera; jedna sesja Planisty naraz"
    return (
        f"cd {_shell_single_quote(sb_dir.as_posix())} && clear && "
        f"printf {_shell_single_quote(header + '\\n\\n')} && {cli_cmd}"
    )


def _live_client() -> Any | None:
    """Klient Herdr z aktywnym gniazdem albo None; w pytest zawsze None bez wywołań Herdr."""
    if "PYTEST_CURRENT_TEST" in os.environ:
        return None
    if not herdr_ops.is_herdr_available() or herdr_ops.get_herdr_bin() != "herdr":
        return None
    from src.herdr_client import HerdrClient

    client = HerdrClient()
    return client if client.is_socket_available() else None


def _is_pane_recently_launched(pane_id: str, now: float) -> bool:
    """True, jeśli do panelu wysłano polecenie startowe w ostatnich `PLANNER_STARTING_S` sekundach."""
    started_at = _RECENT_LAUNCHES.get(pane_id)
    if started_at is None:
        return False
    return (now - started_at) < PLANNER_STARTING_S


def _pane_foreground_processes(client: Any, pane_id: str) -> list[dict[str, Any]] | None:
    """Lista procesów pierwszego planu z `pane.process_info` albo None przy błędzie / braku pola."""
    pinfo = client.send_socket_request("pane.process_info", {"pane_id": pane_id})
    if not isinstance(pinfo, dict) or "error" in pinfo:
        return None
    result = pinfo.get("result")
    info = result.get("process_info") if isinstance(result, dict) else None
    fg = info.get("foreground_processes") if isinstance(info, dict) else None
    return fg if isinstance(fg, list) else None


def _snapshot_dicts(snap: dict[str, Any] | None, key: str) -> list[dict[str, Any]]:
    """Lista słowników z klucza `key` migawki Herdr (pusta przy braku albo złym typie)."""
    items = (snap or {}).get(key)
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _is_idle_shell_foreground(fg: list[dict[str, Any]] | None) -> bool:
    """True wyłącznie dla listy z dokładnie jednym procesem powłoki bash/sh/zsh bez agy/claude."""
    if fg is None or len(fg) != 1 or detect_agent_tool(fg) is not None:
        return False
    proc = fg[0]
    if not isinstance(proc, dict):
        return False
    return str(proc.get("name") or "").strip().lower() in IDLE_SHELL_NAMES


def _is_single_idle_shell_pane(client: Any, pane: dict[str, Any], now: float) -> bool:
    """True wyłącznie, gdy kafel ma pusty `agent`, spoza okna 30 s i dokładnie jedną powłokę bash/sh/zsh."""
    pane_id = str(pane.get("pane_id") or "")
    if not pane_id or _is_pane_recently_launched(pane_id, now):
        return False
    agent_val = pane.get("agent")
    if agent_val is not None and str(agent_val).strip():
        return False
    return _is_idle_shell_foreground(_pane_foreground_processes(client, pane_id))


def planner_tab_idle_pane(
    client: Any, snap: dict[str, Any] | None, tab_id: str, *, now: float | None = None
) -> str | None:
    """Zwraca `pane_id` pierwszego kafla karty, jeśli każdy jej kafel to wolna powłoka; inaczej None."""
    target = str(tab_id)
    panes = [p for p in _snapshot_dicts(snap, "panes") if str(p.get("tab_id") or "") == target]
    if not panes:
        return None
    check_now = time.monotonic() if now is None else now
    if not all(_is_single_idle_shell_pane(client, pane, check_now) for pane in panes):
        return None
    return str(panes[0].get("pane_id") or "") or None


def _is_planner_tab_entry(tab: dict[str, Any]) -> bool:
    return bool(tab.get("tab_id")) and str(tab.get("label") or "").strip().lower() == PLANNER_TAB


def _find_planner_tab(snap: dict[str, Any], supervisor_ws_id: str) -> dict[str, Any] | None:
    """Zwraca kartę `planner`: pierwszą w przestrzeni `Supervisor`, inaczej pierwszą w migawce."""
    tabs = [t for t in _snapshot_dicts(snap, "tabs") if _is_planner_tab_entry(t)]
    if not tabs:
        return None
    in_sup = next((t for t in tabs if str(t.get("workspace_id") or "") == supervisor_ws_id), None)
    return in_sup if in_sup is not None else tabs[0]


def _save_prompt_backups(
    backup_sb: Path,
    backup_target: Path | None,
    meta: tuple[str, str, str, str],
    prompt_text: str,
) -> None:
    """Zapisuje kopie zapasowe promptu w Second Brain i opcjonalnie w repozytorium docelowym."""
    target_repo, cli_tool, ticket, feature_description = meta
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    content = (
        f"# Ostatni prompt Planera Second Brain\n\n"
        f"- **Data:** {ts}\n- **Projekt:** {target_repo}\n- **Narzędzie:** {cli_tool}\n"
        f"- **Ticket:** {ticket or 'Nowy feature'}\n\n"
        f"## Oryginalny opis Właściciela\n\n{feature_description.strip() or '(brak dodatkowego opisu)'}\n\n"
        f"## Pełny wygenerowany prompt CLI\n\n```markdown\n{prompt_text}\n```\n"
    )
    try:
        atomic_write_text(backup_sb, content, encoding="utf-8")
        if backup_target is not None:
            atomic_write_text(backup_target, content, encoding="utf-8")
    except Exception as e:
        logger.warning("Nie udało się zapisać backupu promptu: %s", e)


def _open_or_reuse_planner_pane(
    herdr_client: Any,
    sb_dir: Path,
    command_line: str,
    saved_to: str,
) -> tuple[str, bool]:
    """Otwiera lub ponownie używa wolną kartę `planner` pod `_PLANNER_LOCK`; zwraca `(pane_id, reused_tab)`."""
    with _PLANNER_LOCK:
        snap = herdr_client.get_snapshot()
        sup_ws_id = herdr_spaces.find_space(snap, herdr_spaces.SUPERVISOR_SPACE) if isinstance(snap, dict) else None
        if not sup_ws_id:
            raise PlannerTerminalUnavailableError(
                "Zarządca i przestrzeń Supervisor nie wystartowały w Herdr — poczekaj na start lub otwórz Web Terminal."
            )
        existing = _find_planner_tab(snap, sup_ws_id)
        if existing is not None:
            pane_id = _prepare_existing_planner_tab(herdr_client, snap, str(existing["tab_id"]), saved_to)
            reused = True
        else:
            pane_id = _create_planner_tab(herdr_client, sb_dir)
            reused = False
        if not herdr_client.send_terminal_input(pane_id, command_line):
            raise PlannerTerminalUnavailableError(
                f"Nie udało się wysłać polecenia startowego do panelu Planisty ({pane_id})."
            )
        _RECENT_LAUNCHES[pane_id] = time.monotonic()
        return pane_id, reused


def _prepare_existing_planner_tab(herdr_client: Any, snap: dict[str, Any], tab_id: str, saved_to: str) -> str:
    """Sprawdza czy istniejąca karta `planner` jest wolna; zawsze przełącza na nią fokus."""
    idle_pane = planner_tab_idle_pane(herdr_client, snap, tab_id)
    herdr_client.send_socket_request("tab.focus", {"tab_id": tab_id})
    if idle_pane is None:
        raise PlannerBusyError(
            f"Rozmowa z Planistą w karcie {PLANNER_TAB} już trwa — przełączono fokus na kartę w Web Terminalu. "
            f"Prompt zapisano w: {saved_to}",
            saved_to=saved_to,
        )
    return idle_pane


def _create_planner_tab(herdr_client: Any, sb_dir: Path) -> str:
    """Tworzy nową kartę `planner` w przestrzeni `Supervisor` i zwraca jej główny `pane_id`."""
    created = herdr_spaces.open_tab_in_space(
        herdr_client, PLANNER_TAB, sb_dir, herdr_spaces.SUPERVISOR_SPACE, focus=True
    )
    if created is None:
        raise PlannerTerminalUnavailableError("Herdr nie utworzył karty Planisty (planner).")
    pane_id = herdr_spaces.root_pane_id(created)
    if not pane_id:
        raise PlannerTerminalUnavailableError("Herdr nie zwrócił identyfikatora panelu dla karty Planisty.")
    return pane_id


def launch_planner_cli(
    ticket: str = "",
    feature_description: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    repo_name: str = "",
    repo_key: str = "",
    second_brain_dir: Path | str | None = None,
    target_repo_path: Path | str | None = None,
    dry_run: bool = False,
    client: Any | None = None,
) -> dict[str, Any]:
    """Uruchamia Planistę Second Brain w karcie Herdr `planner` w przestrzeni `Supervisor`."""
    sb_dir = resolve_second_brain_dir(second_brain_dir)
    target_path = Path(target_repo_path).resolve() if target_repo_path else None
    cli_tool = resolve_cli_tool((ai_tool or "").strip().lower())
    canon_file = "GEMINI.md" if cli_tool == "agy" else "CLAUDE.md"

    if not dry_run:
        if not shutil.which(cli_tool):
            raise RuntimeError(f"Narzędzie CLI '{cli_tool}' nie zostało odnalezione w zmiennej PATH systemu.")
        if not sb_dir.is_dir():
            raise RuntimeError(f"Katalog Second Brain '{sb_dir}' nie istnieje.")

    ctx = planner_prompt_context(sb_dir, target_path, canon_file, repo_name=repo_name, repo_key=repo_key)
    target_repo = ctx.target_repo
    prompt_text = build_planner_prompt(ctx, ticket=ticket, feature_description=feature_description)
    builder = (
        AgentCommandBuilder(cli_tool)
        .with_model(model)
        .with_effort(effort)
        .with_mode(mode)
        .with_sandbox(sandbox)
        .with_skip_permissions(skip_permissions)
        .with_interactive(interactive)
        .with_prompt(prompt_text)
        .with_work_dir(sb_dir)
    )
    cmd_args = [cli_tool] + builder.build_flags() + prompt_args(cli_tool, interactive, builder.prompt)
    command_line = _build_planner_command_line(sb_dir, cli_tool, builder.build_worker_cli_command())
    backup_sb = sb_dir / "docs" / "plans" / ".last_planner_prompt.md"
    backup_target = (target_path / "docs" / "plans" / ".last_planner_prompt.md") if target_path and target_path.is_dir() else None

    if dry_run:
        return {
            "status": "ok",
            "verified": True,
            "tab": PLANNER_TAB,
            "pane_id": None,
            "reused_tab": False,
            "command": cmd_args,
            "command_line": command_line,
            "prompt": builder.prompt,
            "saved_to": str(backup_sb),
            "message": f"Uruchomiono Planistę ({cli_tool}) w karcie {PLANNER_TAB} dla {ticket or target_repo}.",
        }

    _save_prompt_backups(backup_sb, backup_target, (target_repo, cli_tool, ticket, feature_description), builder.prompt)
    herdr_client = client if client is not None else _live_client()
    if herdr_client is None:
        raise PlannerTerminalUnavailableError(
            "Gniazdo Herdr Socket API jest niedostępne — nie można otworzyć karty Planisty."
        )
    pane_id, reused_tab = _open_or_reuse_planner_pane(herdr_client, sb_dir, command_line, str(backup_sb))
    return {
        "status": "ok",
        "verified": True,
        "tab": PLANNER_TAB,
        "pane_id": pane_id,
        "reused_tab": reused_tab,
        "command": cmd_args,
        "command_line": command_line,
        "prompt": builder.prompt,
        "saved_to": str(backup_sb),
        "message": f"Uruchomiono Planistę ({cli_tool}) w karcie {PLANNER_TAB} dla {ticket or target_repo}.",
    }
