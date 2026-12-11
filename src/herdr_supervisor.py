"""Agent Zarządca w Herdr: polecenie startowe, restart, karty aktywnych worktree i serwer Herdr (AGP-035, AGP-040)."""
from __future__ import annotations

import logging
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src import herdr_layout, herdr_ops, herdr_spaces
from src.adapters.runtime_retention import rotate_herdr_server_log
from src.adapters.supervisor_config import read_supervisor_level, read_supervisor_model, read_supervisor_tool
from src.adapters.supervisor_workspace import list_workspace_entries, prepare_supervisor_agy_workspace, prepare_supervisor_workspace
from src.agent_command import AgentCommandBuilder
from src.domain.supervisor_agy import AGY_SETTINGS_FILENAME, build_agy_supervisor_command, build_supervisor_agy_hooks, build_supervisor_agy_settings
from src.domain.supervisor_agy import shell_single_quote as _shell_single_quote
from src.domain.supervisor_agy import supervisor_banner as _supervisor_banner
from src.domain.supervisor_session import (
    SUPERVISOR_AGENT_ROLE,
    build_supervisor_prompt,
    build_supervisor_settings,
    supervisor_dir,
    supervisor_profile_source,
)
from src.workspace_repos import workspace_monitored_repos

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi


_SUPERVISOR_BOOTSTRAPPED_PANES: set[str] = set()

HERDR_SERVER_START_TIMEOUT_S = 5.0
HERDR_SERVER_RETRY_S = 30.0
SUPERVISOR_SETTLE_TIMEOUT_S = 5.0

_HERDR_SERVER_LOCK = threading.Lock()
_HERDR_SERVER_FAILED_AT: list[float] = []
_SUPERVISOR_LOCK = threading.RLock()


def _agy_supervisor_cmd(ws: Path, sup_dir: Path, monitored: list[Path], level: str, model: str) -> str | None:
    """Linia startowa karty `agy` (AGP-226); `None` przy każdym błędzie — nigdy sesja `agy` bez `--settings`."""
    entries = list_workspace_entries(ws)
    settings_file = None
    if entries is not None and supervisor_profile_source(ws).is_file():
        agy_settings = build_supervisor_agy_settings(ws, monitored, level, entries)
        settings_file = prepare_supervisor_agy_workspace(sup_dir, agy_settings, build_supervisor_agy_hooks(ws, level))
    prompt = build_supervisor_prompt(ws, monitored, level=level, tool="agy")
    banner = _supervisor_banner(ws, level, "agy")
    return build_agy_supervisor_command(sup_dir, settings_file, model, prompt, banner) if settings_file else None


def _resolve_supervisor_agent_cmd(ws: Path) -> str:
    """Komenda startowa Agenta Zarządcy w roli `supervisor` (narzędzie, model i poziom z `agentpulse.json`; AGP-226, D-26).

    Zmienna `AGENTPULSE_SUPERVISOR_AGENT` jest ignorowana. Brak narzędzia w PATH, błąd przygotowania
    `<ws>/.apcfg/supervisor/` albo linii `agy` powoduje start Herder TUI zamiast niechronionej sesji.
    """
    ws_root = Path(ws).resolve()
    herder_fallback = f'"{sys.executable}" -m src.terminal_bridge --herder'
    level, tool, model = read_supervisor_level(ws_root), read_supervisor_tool(ws_root), read_supervisor_model(ws_root)
    env_tool = os.environ.get("AGENTPULSE_SUPERVISOR_AGENT", "").strip()
    if env_tool and env_tool.lower() != tool:
        logger.warning("Agent Zarządca (%s): AGENTPULSE_SUPERVISOR_AGENT=%r zignorowane — Zarządca zawsze używa '%s'.",
                       level, env_tool, tool)
    if not shutil.which(tool):
        logger.warning("Agent Zarządca: narzędzie '%s' niedostępne w PATH — start Herder TUI.", tool)
        return herder_fallback
    sup_dir = supervisor_dir(ws_root)
    monitored = workspace_monitored_repos(ws_root)
    if tool == "agy":
        agy_cmd = _agy_supervisor_cmd(ws_root, sup_dir, monitored, level, model)
        if agy_cmd is None:
            logger.warning("Agent Zarządca: nie przygotowano sesji agy w %s — start Herder TUI.", sup_dir)
        return agy_cmd or herder_fallback
    settings = build_supervisor_settings(ws_root, monitored, level=level)
    if not prepare_supervisor_workspace(sup_dir, supervisor_profile_source(ws_root), settings):
        logger.warning(
            "Agent Zarządca: nie udało się przygotować katalogu %s — start Herder TUI zamiast '%s'.",
            sup_dir,
            tool,
        )
        return herder_fallback
    prompt = build_supervisor_prompt(ws_root, monitored, level=level)
    agent_cmd = (
        AgentCommandBuilder(tool)
        .with_model(model or None)
        .with_agent_profile(SUPERVISOR_AGENT_ROLE)
        .with_prompt(prompt)
        .build_worker_cli_command()
    )
    return (
        f"cd {_shell_single_quote(sup_dir.as_posix())} && clear && "
        f"printf {_shell_single_quote(_supervisor_banner(ws_root, level))} && {agent_cmd}"
    )


_AGENT_TOOL_RE = re.compile(r"(?:^|[\s/\\])(agy|claude)(?=$|[\s\-]|\.(?:js|exe|cmd)\b)", re.IGNORECASE)


def detect_agent_tool(foreground: list[dict[str, Any]] | None) -> str | None:
    """Rozpoznaje CLI agenta (agy / claude) wśród procesów pierwszego planu karty (`pane.process_info`)."""
    for proc in foreground or []:
        if not isinstance(proc, dict):
            continue
        parts: list[str] = []
        for key in ("name", "exe", "command", "cmdline", "argv", "args"):
            value = proc.get(key)
            if isinstance(value, list):
                parts.extend(str(v) for v in value)
            elif value:
                parts.append(str(value))
        m = _AGENT_TOOL_RE.search(" ".join(parts))
        if m:
            return m.group(1).lower()
    return None


def _expected_supervisor_tool(ws: Path) -> str | None:
    """CLI Zarządcy z `supervisor_tool` (AGP-226) albo None, gdy narzędzia nie ma w PATH."""
    tool = read_supervisor_tool(ws)
    return tool if shutil.which(tool) else None


def _agy_without_settings(foreground: list[dict[str, Any]], ws: Path) -> bool:
    """Linia poleceń karty `agy` bez `--settings <ws>/.apcfg/supervisor/agy-settings.json` albo nieczytelna (AGP-226)."""
    flag = f"--settings {(supervisor_dir(ws) / AGY_SETTINGS_FILENAME).as_posix()}"
    texts = [" ".join(map(str, v)) if isinstance(v, list) else str(v) for p in foreground if isinstance(p, dict)
             for v in (p.get(k) for k in ("argv", "args", "cmdline", "command")) if v]
    return not any(flag in text for text in texts)


def _find_pane(snap: dict[str, Any] | None, pane_id: str) -> dict[str, Any] | None:
    """Znajduje słownik panelu `pane_id` w snapshocie Herdr albo zwraca None."""
    panes = snap.get("panes") if isinstance(snap, dict) else None
    if not isinstance(panes, list):
        return None
    for pane in panes:
        if isinstance(pane, dict) and str(pane.get("pane_id") or "") == pane_id:
            return pane
    return None


def _pane_cwd(snap: dict[str, Any] | None, pane_id: str) -> str:
    """Katalog panelu ze snapshotu Herdr (`foreground_cwd`, a gdy pusty — `cwd`, bez „ (deleted)”)."""
    pane = _find_pane(snap, pane_id)
    if pane is None:
        return ""
    for key in ("foreground_cwd", "cwd"):
        cleaned = herdr_layout.strip_deleted_suffix(str(pane.get(key) or ""))
        if cleaned:
            return cleaned
    return ""


def _supervisor_wrong_cwd(snap: dict[str, Any] | None, pane_id: str, ws: Path) -> str | None:
    """Zwraca katalog panelu, gdy jest znany i inny niż `<ws>/.apcfg/supervisor`; None, gdy zgodny lub nieznany."""
    actual = _pane_cwd(snap, pane_id)
    if not actual:
        return None
    expected = herdr_layout.strip_deleted_suffix(supervisor_dir(ws).as_posix())
    return None if actual == expected else actual


def _pane_foreground(client: Any, pane_id: str) -> list[dict[str, Any]]:
    pinfo = client.send_socket_request("pane.process_info", {"pane_id": pane_id})
    fg = ((pinfo or {}).get("result") or {}).get("process_info", {}).get("foreground_processes", [])
    return fg if isinstance(fg, list) else []


def _pane_agent_field(client: Any, pane_id: str) -> str | None:
    """Pole `agent` panelu z `client.get_snapshot()['panes']` (pusty napis / brak ⇒ None; AGP-141)."""
    snap = client.get_snapshot()
    panes = snap.get("panes", []) if isinstance(snap, dict) else ()
    for pane in panes if isinstance(panes, list) else ():
        if isinstance(pane, dict) and str(pane.get("pane_id") or "") == pane_id:
            agent = str(pane.get("agent") or "").strip()
            return agent or None
    return None


def _settled_supervisor_foreground(client: Any, pane_id: str) -> list[dict[str, Any]]:
    """Czeka na pojawienie się wznawianego przez Herdr CLI (`agy`/`claude`) na pierwszym planie panelu (AGP-141)."""
    fg = _pane_foreground(client, pane_id)
    for _ in range(int(SUPERVISOR_SETTLE_TIMEOUT_S / 0.1)):
        if detect_agent_tool(fg) is not None:
            return fg
        if detect_agent_tool([{"name": _pane_agent_field(client, pane_id) or ""}]) is None:
            return fg
        time.sleep(0.1)
        fg = _pane_foreground(client, pane_id)
    return fg


_IDLE_SHELL_NAMES = frozenset({"bash", "sh", "zsh", ""})


def is_idle_shell(foreground: list[dict[str, Any]]) -> bool:
    """Na pierwszym planie co najwyżej sama powłoka (bez `agy` / `claude`) — reguła Zarządcy i kart zadań (AGP-080)."""
    return len(foreground) <= 1 and detect_agent_tool(foreground) is None and all(
        isinstance(p, dict) and str(p.get("name", "")).lower() in _IDLE_SHELL_NAMES for p in foreground
    )


def idle_shell_pane(client: Any, snap: dict[str, Any] | None, tab_id: str) -> str | None:
    """Panel karty, w której żaden panel nie ma nic poza bezczynną powłoką — cel polecenia agenta (AGP-080).

    None: karta ma działającego agenta, inny proces na pierwszym planie albo Herdr nie podał stanu procesów —
    wtedy karty nie ruszamy (zakaz drugiego agenta i wpisywania w działający program).
    """
    panes = [p for p in (snap or {}).get("panes", []) if isinstance(p, dict) and str(p.get("tab_id")) == str(tab_id)]
    if not panes:
        return None
    for pane in panes:
        pinfo = client.send_socket_request("pane.process_info", {"pane_id": str(pane.get("pane_id", ""))})
        info = ((pinfo or {}).get("result") or {}).get("process_info")
        fg = info.get("foreground_processes") if isinstance(info, dict) else None
        if not isinstance(fg, list) or not is_idle_shell(fg):
            return None
    return str(panes[0].get("pane_id", "")) or None


_STARTING_WORKTREES: set[str] = set()
_STARTING_LOCK = threading.Lock()


def _worktree_key(path: Path | str) -> str:
    return str(Path(path).resolve()).replace("\\", "/").lower()


@contextmanager
def worktree_starting(path: Path | str) -> Iterator[None]:
    """Oznacza worktree startowanego zadania: synchronizacja kart go pomija, karta należy do startu agenta (AGP-080)."""
    key = _worktree_key(path)
    with _STARTING_LOCK:
        _STARTING_WORKTREES.add(key)
    try:
        yield
    finally:
        with _STARTING_LOCK:
            _STARTING_WORKTREES.discard(key)


def _skipped_worktrees(skip_paths: Iterable[Path | str] | None) -> set[str]:
    with _STARTING_LOCK:
        starting = set(_STARTING_WORKTREES)
    return starting | {_worktree_key(p) for p in skip_paths or ()}


def _replace_supervisor_pane(client: Any, ws: Path) -> tuple[bool, str]:
    """Zastępuje kartę `supervisor` nową z bieżącym CLI (AGP-035); historia rozmowy świadomie przepada.

    Nowa karta powstaje PRZED zamknięciem starego panelu, więc przestrzeń robocza Herdr nigdy nie
    zostaje pusta. Polecenie startowe składa `_resolve_supervisor_agent_cmd` (narzędzie, model, effort, tryb).
    """
    old_pane = client.resolve_pane_id("supervisor")
    start_cmd = _resolve_supervisor_agent_cmd(ws)
    sup_dir = supervisor_dir(ws)
    tab_cwd = sup_dir if sup_dir.is_dir() else ws
    # AGP-061: nowa karta Zarządcy zawsze w przestrzeni `Supervisor`.
    result = herdr_spaces.open_tab_in_space(client, herdr_spaces.SUPERVISOR_TAB, tab_cwd, herdr_spaces.SUPERVISOR_SPACE, focus=True)
    if result is None:
        return False, "Herdr nie utworzył nowej karty Zarządcy (brak odpowiedzi gniazda lub błąd tab.create)."
    new_pane = herdr_spaces.root_pane_id(result)
    if not new_pane:
        return False, "Herdr nie zwrócił identyfikatora panelu nowej karty Zarządcy."
    if old_pane and old_pane != new_pane:
        client.send_socket_request("pane.close", {"pane_id": old_pane})
    herdr_layout._PANE_TAB_LABELS[new_pane] = "supervisor"
    _SUPERVISOR_BOOTSTRAPPED_PANES.add(new_pane)
    if not client.send_terminal_input(new_pane, start_cmd):
        return False, f"Nie udało się wysłać polecenia startowego do panelu Zarządcy {new_pane}."
    logger.info("Agent Zarządca uruchomiony ponownie w panelu %s (poprzedni: %s).", new_pane, old_pane or "brak")
    return True, ""


def restart_herdr_supervisor(workspace: Path | str | None = None) -> tuple[bool, str]:
    """Restartuje Agenta Zarządcę na AI z ustawień (AGP-035); bez Herdr nie ma czego restartować (sukces)."""
    if not herdr_ops.is_herdr_available():
        return True, ""
    ws = Path(workspace or herdr_ops.get_workspace_root()).resolve()
    hc = herdr_ops.get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient

        client = HerdrClient()
        if not client.is_socket_available():
            return False, "Gniazdo Herdr Socket API jest niedostępne."
        with _SUPERVISOR_LOCK:
            return _replace_supervisor_pane(client, ws)
    try:
        subprocess.run([hc, "kill", "supervisor"], capture_output=True, check=False, timeout=3.0)
        subprocess.run([hc, "rm", "supervisor"], capture_output=True, check=False, timeout=3.0)
        res = subprocess.run(
            [hc, "run", "--bg", "--name", "supervisor", "--cwd", str(ws), "bash", "-lc", _resolve_supervisor_agent_cmd(ws)],
            capture_output=True, check=False, timeout=5.0,
        )
    except Exception as e:
        return False, f"Błąd restartu Zarządcy przez {hc}: {e}"
    return (True, "") if res.returncode == 0 else (False, f"{hc} run zakończył się kodem {res.returncode}.")


def cleanup_orphaned_herdr_panes(client: Any | None = None) -> int:
    """Zamyka osierocone panele Herdr utworzone w skasowanych katalogach lub testach pytest (/tmp/pytest...).

    Kafle karty `supervisor` w przestrzeni `Supervisor` są chronione po etykiecie (AGP-055), nie po pozycji.
    """
    if client is None:
        from src.herdr_client import HerdrClient
        client = HerdrClient()
    if not client.is_socket_available():
        return 0
    snap = client.get_snapshot() or {}
    protected = herdr_spaces.supervisor_pane_ids(snap)
    closed = 0
    for p in snap.get("panes", []):
        pid = str(p.get("pane_id", ""))
        cwd = str(p.get("cwd", "")).replace("\\", "/")
        if pid in protected:
            continue
        if "/tmp/pytest" in cwd or "pytest-of-" in cwd or "(deleted)" in cwd:
            client.send_socket_request("pane.close", {"pane_id": pid})
            closed += 1
    return closed


def repair_worktree_gitdir_paths(wt_dir: Path) -> None:
    """Naprawia metadane worktree zapisane w innym środowisku przez `git worktree repair` po bieżącej stronie (AGP-036).

    Wcześniej plik `.git` był przepisywany na ścieżki względne, których git < 2.48 nie rozumie po stronie
    repozytorium — worktree zostawał `prunable`, a `git worktree prune` go wyrejestrowywał.
    """
    from src.git_ops import ensure_worktree_usable, resolve_base_repo

    try:
        wt = Path(wt_dir)
        if not (wt / ".git").is_file():
            return
        base = resolve_base_repo(wt)
        if base != wt.resolve():
            ensure_worktree_usable(base, wt)
    except Exception as e:
        logger.debug("Naprawa metadanych worktree %s nie powiodła się: %s", wt_dir, e)


def worktree_roots(ws: Path) -> list[Path]:
    """Istniejące korzenie `.worktrees`: przestrzeni (albo jej rodzica) i `repo.parent` każdego repozytorium (AGP-066)."""
    own = ws / ".worktrees"
    if not own.is_dir() and (ws.parent / ".worktrees").is_dir():
        own = ws.parent / ".worktrees"
    candidates = {own.resolve()} | {(repo.parent / ".worktrees").resolve() for repo in workspace_monitored_repos(ws)}
    return sorted(root for root in candidates if root.is_dir())


def sync_active_worktrees_to_herdr(workspace: Path | str | None = None, skip_paths: Iterable[Path | str] | None = None) -> int:
    """Otwiera w Herdr karty dla aktywnych katalogów worktree (.worktrees/<REPO>-<TICKET>) z poszanowaniem limitu Max agentów.

    Pomija `skip_paths` i worktree oznaczone `worktree_starting` — kartę startowanego zadania otwiera start agenta,
    nie Terminal Gita z banerem (AGP-080, przypadek SB-016).
    """
    if not herdr_ops.is_herdr_available() or herdr_ops.get_herdr_bin() != "herdr":
        return 0
    from src.herdr_client import HerdrClient
    ws = Path(workspace or herdr_ops.get_workspace_root()).resolve()
    wt_roots = worktree_roots(ws)
    if not wt_roots:
        return 0
    client = HerdrClient()
    if not client.is_socket_available():
        return 0
    cleanup_orphaned_herdr_panes(client)
    snap = client.get_snapshot() or {}
    existing_labels = {str(t.get("label", "")).strip().lower() for t in snap.get("tabs", [])}
    from src.agent_limits import can_start, snapshot_workers
    from src.git_ops import resolve_base_repo

    workers = list(snapshot_workers(client))
    skipped = _skipped_worktrees(skip_paths)
    opened = 0
    for item in [entry for root in wt_roots for entry in sorted(root.iterdir())]:
        if not item.is_dir() or item.name.startswith(".") or "pytest" in item.name.lower():
            continue
        if _worktree_key(item) in skipped:
            logger.info("Synchronizacja kart pomija worktree startowanego zadania: %s.", item)
            continue
        repair_worktree_gitdir_paths(item)
        parts = item.name.split("-")
        ticket_label = f"{parts[-2]}-{parts[-1]}" if len(parts) >= 3 and parts[-1].isdigit() else item.name
        if ticket_label.lower() in existing_labels or item.name.lower() in existing_labels:
            continue
        base = resolve_base_repo(item)
        decision = can_start(item, ticket=ticket_label, client=client, workers=workers)
        if not decision.allowed:
            logger.info("Pominięto kartę %s: %s", ticket_label, decision.message)
            continue
        w_cwd = str(item.resolve())
        space = herdr_spaces.space_label_for_repo(base)
        result = herdr_spaces.open_tab_in_space(client, ticket_label, w_cwd, space, focus=False)
        if result is not None:
            existing_labels.add(ticket_label.lower())
            opened += 1
            workers.append({"label": ticket_label, "ticket": ticket_label, "space": space, "worktree": w_cwd})
            pane_id = herdr_spaces.root_pane_id(result)
            if pane_id:
                banner_cmd = (
                    f'clear && printf "\\033[1;35m🟣 TERMINAL GITA — WORKER TASKA: {ticket_label}\\033[0m\\n'
                    f'\\033[90mWorktree: {w_cwd} | Skróty Git: gs, gl, gd, gw, tig | Agenci: agy / claude\\033[0m\\n\\n" && git status -sb'
                )
                client.send_terminal_input(str(pane_id), banner_cmd)
    return opened


def _bootstrap_supervisor_pane(client: Any, pane_id: str, foreground: list[dict[str, Any]], ws: Path) -> None:
    """Bezczynna powłoka w karcie `supervisor` dostaje polecenie startowe CLI raz na kafel w procesie (AGP-055).

    Liczba linii na ekranie nie decyduje: po nieudanym wznowieniu (`claude --resume <id>` → „No conversation found”)
    ekran ma komunikat błędu. Znacznik chroni powłokę, której Właściciel używa świadomie po starcie.
    """
    _SUPERVISOR_BOOTSTRAPPED_PANES.add(pane_id)
    if is_idle_shell(foreground):
        reason = "wznowienie sesji nie powiodło się — nowa sesja" if client.read_terminal_output(pane_id, lines=5).strip() else "pusta powłoka — start Zarządcy"
        logger.info("Karta supervisor (%s) bez agy / claude: %s.", pane_id, reason)
        client.send_terminal_input(pane_id, _resolve_supervisor_agent_cmd(ws))


def _spawn_herdr_server(client: Any, ws: Path) -> bool:
    """Uruchamia proces `herdr server` i czeka do `HERDR_SERVER_START_TIMEOUT_S` s na gniazdo (AGP-141)."""
    herdr_ops._ensure_herdr_config_file()
    # AGP-134: rotacja `herdr-server.log` wyłącznie tuż przed startem `herdr server` (katalog z `ws`, nie `Path.home()`).
    rotate_herdr_server_log(ws / ".apcfg" / "home" / ".config" / "herdr")
    try:
        subprocess.Popen(
            ["herdr", "server"],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd=str(ws),
        )
    except Exception as e:
        logger.warning("Nie udało się uruchomić serwera herdr: %s", e)
        return False
    for _ in range(int(HERDR_SERVER_START_TIMEOUT_S / 0.1)):
        time.sleep(0.1)
        if client.is_socket_available():
            _SUPERVISOR_BOOTSTRAPPED_PANES.clear()
            return True
    logger.warning("Serwer herdr nie otworzył gniazda w ciągu %.1f s.", HERDR_SERVER_START_TIMEOUT_S)
    return False


def ensure_herdr_server(client: Any | None = None, workspace: Path | str | None = None) -> bool:
    """Zapewnia dostępne gniazdo Herdr Socket API; w razie potrzeby uruchamia `herdr server` z przerwą po porażce (AGP-141)."""
    if not herdr_ops.is_herdr_available() or herdr_ops.get_herdr_bin() != "herdr":
        return True
    if client is None:
        from src.herdr_client import HerdrClient

        client = HerdrClient()
    ws = Path(workspace).resolve() if workspace else herdr_ops.get_workspace_root().resolve()
    with _HERDR_SERVER_LOCK:
        if client.is_socket_available():
            _HERDR_SERVER_FAILED_AT.clear()
            return True
        if _HERDR_SERVER_FAILED_AT and (time.monotonic() - _HERDR_SERVER_FAILED_AT[-1]) < HERDR_SERVER_RETRY_S:
            return False
        if _spawn_herdr_server(client, ws):
            _HERDR_SERVER_FAILED_AT.clear()
            return True
        _HERDR_SERVER_FAILED_AT[:] = [time.monotonic()]
        return False


def ensure_herdr_supervisor(workspace: Path | str | None = None) -> bool:
    """Uruchamia serwer Herdr, czat Agenta Zarządcy (supervisor) oraz karty aktywnych worktrees.

    AGP-061: katalog Zarządcy to zawsze `herdr_ops.get_workspace_root()`; argument `workspace` jest ignorowany
    (zgodność sygnatury), bo launcher podaje ścieżkę worktree — przestrzeń `Supervisor` z `cwd` w `.worktrees/`
    `repair_herdr_tab_labels` przemianowałby na ticket.
    """
    if not herdr_ops.is_herdr_available():
        return False
    ws = herdr_ops.get_workspace_root().resolve()
    hc = herdr_ops.get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        with _SUPERVISOR_LOCK:
            herdr_ops._ensure_herdr_config_file()
            client = HerdrClient()
            if ensure_herdr_server(client, ws):
                client.send_socket_request("server.reload_config", {})
                client.send_socket_request("popup.close", {})
                cleanup_orphaned_herdr_panes(client)
                snap = client.get_snapshot()
                created_ws = not snap or not snap.get("workspaces")
                # AGP-061: Zarządca mieszka w przestrzeni `Supervisor` (nowa, zmigrowana albo istniejąca).
                herdr_spaces.ensure_supervisor_space(client, ws)
                herdr_layout.repair_herdr_tab_labels(client)
                snap = client.get_snapshot()
                sup_tab_id = client.resolve_tab_id("supervisor") if snap and snap.get("tabs") else None
                sup_pane_id = client.resolve_pane_id("supervisor") if sup_tab_id else None
                if not sup_tab_id or not sup_pane_id:
                    logger.warning("Herdr: brak karty Zarządcy (supervisor) w przestrzeni %s — start Zarządcy pominięty.", herdr_spaces.SUPERVISOR_SPACE)
                else:
                    first_check = sup_pane_id not in _SUPERVISOR_BOOTSTRAPPED_PANES
                    fg = (
                        _settled_supervisor_foreground(client, sup_pane_id)
                        if first_check
                        else _pane_foreground(client, sup_pane_id)
                    )
                    running_tool = detect_agent_tool(fg)
                    expected_tool = _expected_supervisor_tool(ws) if running_tool else None
                    cur_snap = (client.get_snapshot() or snap) if first_check and running_tool == expected_tool else snap
                    wrong_cwd = _supervisor_wrong_cwd(cur_snap, sup_pane_id, ws) if running_tool and expected_tool and running_tool == expected_tool else None
                    stale_agy = first_check and running_tool == expected_tool == "agy" and _agy_without_settings(fg, ws)
                    if running_tool and expected_tool and (running_tool != expected_tool or wrong_cwd or stale_agy):
                        # AGP-035 / AGP-123: Zarządca Z1 działa wyłącznie jako `claude` w `<ws>/.apcfg/supervisor`.
                        if stale_agy and not wrong_cwd:
                            logger.info("Zarządca agy bez --settings — zastępuję kartę supervisor.")
                        elif running_tool != expected_tool:
                            logger.info("Zarządca działa na '%s', a ustawienie to '%s' — zastępuję kartę supervisor.", running_tool, expected_tool)
                        else:
                            logger.info("Zarządca działa w katalogu '%s' zamiast '%s' — zastępuję kartę supervisor.", wrong_cwd, supervisor_dir(ws).as_posix())
                        ok, error = _replace_supervisor_pane(client, ws)
                        if ok:
                            sup_tab_id = client.resolve_tab_id("supervisor") or sup_tab_id
                        else:
                            logger.warning("Nie udało się zastąpić Zarządcy: %s", error)
                    elif first_check:
                        _bootstrap_supervisor_pane(client, sup_pane_id, fg, ws)
                if created_ws or "__worktrees_synced__" not in _SUPERVISOR_BOOTSTRAPPED_PANES:
                    _SUPERVISOR_BOOTSTRAPPED_PANES.add("__worktrees_synced__")
                    opened = sync_active_worktrees_to_herdr(ws)
                    if sup_tab_id and (created_ws or opened > 0):
                        client.send_socket_request("tab.focus", {"tab_id": sup_tab_id})
                return True

    if herdr_ops.herdr_has_terminal("supervisor"):
        return True
    herder_cmd = f'"{sys.executable}" -m src.terminal_bridge --herder'
    try:
        cmd_args = [hc, "run", "--bg", "--name", "supervisor", "--cwd", str(ws)]
        cmd_args.extend(shlex.split(herder_cmd))
        res = subprocess.run(cmd_args, capture_output=True, check=False, timeout=5.0)
        return res.returncode == 0
    except Exception as e:
        logger.warning("Błąd uruchamiania Zarządcy w Herdr: %s", e)
        return False


def start_herdr_runtime_in_background() -> threading.Thread:
    """Uruchamia serwer Herdr i Zarządcę w tle razem z serwerem AgentPulse (AGP-141)."""

    def _run() -> None:
        try:
            ensure_herdr_supervisor()
        except Exception:
            logger.exception("Błąd startu runtime'u Herdr w tle.")

    thread = threading.Thread(target=_run, daemon=True, name="HerdrStartup")
    thread.start()
    return thread
