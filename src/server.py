"""Lekki serwer HTTP REST AgentPulse wystawiający endpoint GET /api/pulse oraz zasoby statyczne.

Zgodny z decyzją D-01 (zero zewnętrznych zależności, czysty Python)
oraz maszynowym kontraktem contracts/pulse-api.json (D-03).

Endpoint GET /api/pulse zwraca strukturę JSON z kluczami:
- status
- timestamp
- version
- summary
- repositories
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.parse
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

# Zapewnienie dostępności głównego katalogu repozytorium w sys.path przy bezpośrednim wywołaniu python src/server.py
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Bezpieczne kodowanie konsoli UTF-8 w środowisku Windows (np. cp1252)
if sys.stdout and hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
if sys.stderr and hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

from src import herdr_supervisor
from src.__version__ import __version__
from src.adapters.instance_token import load_or_create_token
from src.api.process_cleanup import ProcessCleaningTerminalPort
from src.api.runtime_guard import GUARD_CLEANUP_ORPHANS_PATH, RuntimeGuardService, handle_cleanup_orphans
from src.api.server_control import (
    drain_before_reload,
    handle_server_control_post,
    handle_server_restarts,
    init_server_control_state,
    is_server_active,
    reject_if_reload_pending,
)
from src.api.session_api import bearer_matches, handle_login, handle_logout, log_refusal, session_id_from_cookie
from src.domain.activity_mode import IDLE_FULL_SCAN_S, MODE_IDLE
from src.domain.backlog_row import is_closed_row
from src.domain.runtime_guard import GUARD_CONFIG_DEFAULTS, GUARD_CONFIG_KEYS, validate_guard_config
from src.domain.server_reload import (
    RELOAD_EXIT_CODE,
    SERVER_RELOAD_PATH,
    SERVER_RESTARTS_ACK_PATH,
    SERVER_RESTARTS_PATH,
)
from src.domain.request_guard import (
    SESSION_PATH,
    STATUS_PREFLIGHT,
    GuardRequest,
    build_policy,
    check_request,
    is_valid_repo_id,
    normalize_origin,
)
from src.domain.sessions import SessionStore
from src.agent_limits import agent_slots, effective_repo_config, execution_mode_from_config, load_control, slot_workers_snapshot
from src.cross_repo_deps import apply_cross_repo_overlay, resolve_cross_repo
from src.ai_switch import PENDING_REASON, AiSwitchService
from src.daemon import (
    TaskDaemon,
    get_daemon_status,
    load_daemon_control,
    save_daemon_control,
)
from src.db import build_pulse_payload, init_schema, list_repository_rows, open_db
from src.fence_parser import ACTIVE_STATUSES, compute_task_status
from src.cli_tool import SUPPORTED_TOOLS, resolve_cli_tool, tool_capabilities, validate_tool_settings
from src.io_utils import atomic_read_json, atomic_write_json, resolve_apcfg_path  # noqa: F401  re-eksport zgodności wstecznej (AGP-032)
from src.conflict_api import handle_conflicts_api
from src.product_api import handle_products_api
from src.git_runner import GIT_IDENTITY_KEYS, apply_global_git_identity, read_global_git_identity, validate_git_identity
from src.launcher import TerminalUnavailableError, discover_available_models
from src.planner_launch import PlannerBusyError, PlannerTerminalUnavailableError
from src.qa_supervisor import QASupervisor
from src.scan_cache import compute_repo_fingerprint, invalidate as invalidate_scan_cache, peek_cached_tasks
from src.scanner import (
    extract_task_role,
    peek_scan_warnings,
    scan_and_save,
    scan_multiple_repositories,
    scan_tasks,
    scan_worktrees,
)
from src.second_brain_sync import resolve_second_brain_dir
from src.signoff_progress import get_signoff_progress_tracker
from src.workspace_repos import is_git_repository, monitored_repos, prune_unmonitored_repositories
from src.task_assets import (
    AssetMediaTypeError,
    AssetNotFoundError,
    AssetSecurityError,
    get_asset_bytes_and_headers,
)
from src.task_manager import (
    RebaseConflictError,
    SignoffError,
    TaskBlockedError,
    WorktreePermissionError,
    cleanup_task_worktree,
    delete_idea,
    launch_agent_cli,
    launch_planner_cli,
    list_ideas,
    parse_task_file,
    save_idea,
    signoff_task,
    update_idea_status,
)
from src.terminal_bridge import (
    HerdrTaskTerminalPort,
    close_terminal_tab,
    create_terminal_tab,
    get_active_agents_list,
    get_terminal_status,
    handle_websocket,
    herdr_close_worker,
    herdr_list_terminals,
    herdr_pane_extra_action,
    is_herdr_available,
    is_tmux_available,
    sync_herder_grid,
    tmux_enter_copy_mode,
    tmux_has_session,
    tmux_kill_current_pane,
    tmux_list_panes,
    tmux_select_layout,
    tmux_select_next_pane,
    tmux_select_pane,
    tmux_send_keys,
    tmux_split_window,
)

logger = logging.getLogger("agentpulse.server")
security_logger = logging.getLogger("agentpulse.security")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_INTERVAL_SECONDS = 60
SUPERVISOR_RESET_PATH = "/api/herdr/supervisor/reset"  # AGP-055: ręczny reset sesji Zarządcy
# Pola potoku ról (AGP-028) i ostrzeżenia pola Wymaga (AGP-063) dokładane do zadań `/api/pulse` z pamięci skanu —
# baza SQLite ich nie przechowuje
PIPELINE_TASK_FIELDS = ("primary_role", "verifier_role", "verifier_kind", "verification_round", "dependency_warnings")

# AGP-036: przyczyna dla błędów odbioru spoza `SignoffError` (np. odrzucenie commita przez bramkę gita).
SIGNOFF_GENERIC_REASON = "signoff_failed"

# AGP-104 (D-19) / AGP-134: klucze zapisywane przez `POST /api/config` (GUI + progi i retencja strażnika).
CONFIG_WRITABLE_KEYS: frozenset[str] = frozenset({
    "default_ai_tool", "default_model", "agent_mode", "effort", "interactive", "sandbox", "skip_permissions",
    "scan_interval_seconds", "git_user_name", "git_user_email",
}) | GUARD_CONFIG_KEYS
# AGP-104 (D-19): tryb bez kontroli uprawnień nigdy z ciała żądania startu (tylko z pliku konfiguracji).
BYPASS_PERMISSIONS_MODE = "bypassPermissions"
REASON_INVALID_MODE = "invalid_mode"
REASON_INVALID_CONFIG_KEY = "invalid_config_key"
REASON_INVALID_REPO_ID = "invalid_repo_id"
INSTANCE_TOKEN_FILE = "instance_token"

# AGP-064: pole odpowiedzi `/api/pulse` z czasem wygenerowania — zmienia się co sekundę, więc nie wchodzi do ETag.
PULSE_ETAG_VOLATILE_KEYS = ("timestamp",)


def compute_pulse_etag(payload: dict[str, Any]) -> str:
    """Silny ETag `/api/pulse`: SHA-256 treści bez pól zależnych wyłącznie od chwili odpowiedzi (AGP-064)."""
    stable = {key: value for key, value in payload.items() if key not in PULSE_ETAG_VOLATILE_KEYS}
    digest = hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return f'"{digest}"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Porównanie słabe z RFC 9110 §13.1.2: lista ETagów po przecinku, `*` i prefiks `W/` (AGP-064)."""
    if not if_none_match:
        return False
    candidates = [part.strip() for part in if_none_match.split(",")]
    return any(c == "*" or c.removeprefix("W/") == etag for c in candidates)

DEFAULT_CONFIG: dict[str, Any] = {
    "repositories": ["."],
    "discover_directories": ["../"],
    "scan_interval_seconds": DEFAULT_INTERVAL_SECONDS,
    "default_ai_tool": "agy",
    "default_model": "gemini-3.8-flash-high",
    "agent_mode": "accept-edits",
    "effort": "high",
    "interactive": True,
    "sandbox": False,
    "skip_permissions": False,
    "host": DEFAULT_HOST,
    "port": DEFAULT_PORT,
    **GUARD_CONFIG_DEFAULTS,
}


def load_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Wczytuje plik konfiguracyjny agentpulse.json (z .apcfg lub katalogu bieżącego) lub zwraca pusty słownik."""
    target_file: Path | None = None
    if config_path:
        target_file = Path(config_path)
    else:
        default_file = resolve_apcfg_path(Path.cwd(), "agentpulse.json")
        if default_file.is_file():
            target_file = default_file

    if target_file and target_file.is_file():
        try:
            return json.loads(target_file.read_text(encoding="utf-8"))
        except Exception as e:
            logger.warning("Nie udało się odczytać pliku konfiguracyjnego %s: %s", target_file, e)

    return {}


def get_merged_config(config_path: str | Path | None = None) -> dict[str, Any]:
    """Wczytuje konfigurację z pliku złączoną z wartościami domyślnymi."""
    loaded = load_config(config_path)
    merged = dict(DEFAULT_CONFIG)
    merged.update(loaded)
    return merged


def save_config(config_data: dict[str, Any], config_path: str | Path | None = None) -> dict[str, Any]:
    """Zapisuje do agentpulse.json wyłącznie klucze jawne: wysłane teraz albo już obecne w pliku (AGP-036).

    Wartości z `DEFAULT_CONFIG` (m.in. `host`, `port`, `repositories`, `discover_directories`) nie trafiają do
    pliku — inaczej np. `"host": "127.0.0.1"` lub `"repositories": ["."]` z domyślnych psują serwer w kontenerze.
    Zwracana jest konfiguracja scalona z domyślnymi (jak `GET /api/config`).
    """
    target_file = Path(config_path) if config_path else resolve_apcfg_path(Path.cwd(), "agentpulse.json")
    stored = dict(load_config(target_file))
    stored.update(config_data)

    atomic_write_json(target_file, stored)
    merged = dict(DEFAULT_CONFIG)
    merged.update(stored)
    return merged


def rescan_repo_into_db(repo_path: Path, db_path: str | Path) -> bool:
    """Synchronicznie odświeża stan repozytorium w SQLite na własnym połączeniu (AGP-064, AGP-052).

    Błąd skanu jest logowany i daje `False` — wołający (handler HTTP, słuchacz werdyktu QA) nie dostaje wyjątku.
    """
    invalidate_scan_cache(repo_path)
    conn: sqlite3.Connection | None = None
    try:
        conn = open_db(db_path)
        scan_and_save(repo_path, conn)
        return True
    except Exception as e_db:
        logger.warning("Błąd synchronicznego odświeżenia bazy SQLite dla %s: %s", repo_path.name, e_db)
        return False
    finally:
        if conn is not None:
            conn.close()


def resolve_target_repositories(
    repos: list[str] | None = None,
    discover: list[str] | None = None,
    config: dict[str, Any] | None = None,
    default_root: Path | None = None,
) -> list[Path]:
    """Scala i deduplikuje listę repozytoriów z CLI, auto-discovery oraz pliku konfiguracyjnego.

    AGP-066: deleguje do `workspace_repos.monitored_repos` bez pamięci (reguły AGP-036 bez zmian).
    """
    return monitored_repos(repos=repos, discover=discover, config=config, default_root=default_root, max_age_s=0)


def drop_missing_repositories(payload: dict[str, Any]) -> list[str]:
    """Usuwa z odpowiedzi `/api/pulse` repozytoria, których `path` nie jest już repozytorium Git (AGP-066, AGP-076).

    Brak katalogu albo brak `.git` ukrywa repozytorium od razu; wiersz w SQLite usuwa dopiero cykl skanu
    (`prune_unmonitored_repositories`, D-14). Nieustalony stan ścieżki ⇒ repozytorium zostaje. `summary` liczone z bazy jest przeliczane
    z pozostałych repozytoriów, żeby liczniki i `status` nie obejmowały usuniętego katalogu. Zwraca nazwy pominiętych.
    """
    repos = payload.get("repositories", [])
    kept = [r for r in repos if r.get("path") and is_git_repository(r["path"]) is not False]
    dropped = [str(r.get("name", "")) for r in repos if r not in kept]
    if not dropped:
        return []
    payload["repositories"] = kept
    summary = payload.get("summary")
    if isinstance(summary, dict):
        summary["total_repositories"] = len(kept)
        summary["clean_repositories"] = sum(1 for r in kept if r.get("clean"))
        summary["missing_oracles"] = sum(int((r.get("trailers_summary") or {}).get("missing_trailers") or 0) for r in kept)
        summary["open_deviations"] = sum(int(c.get("deviations_count") or 0) for r in kept for c in r.get("contracts", []))
        if payload.get("status") in ("ok", "warning"):
            payload["status"] = "warning" if summary["missing_oracles"] > 0 or summary["open_deviations"] > 0 else "ok"
    logger.debug("Pominięto w /api/pulse repozytoria bez katalogu lub .git: %s", ", ".join(dropped))
    return dropped


class BackgroundScanner(threading.Thread):
    """Wątek cyklicznego skanowania zarejestrowanych repozytoriów w tle."""

    def __init__(
        self,
        db_path: Path,
        target_repos: list[Path],
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
        repos_provider: Callable[[], list[Path]] | None = None,
        activity_mode_provider: Callable[[], str] | None = None,
    ) -> None:
        super().__init__(daemon=True, name="BackgroundScanner")
        self.db_path = db_path
        self.target_repos = target_repos
        self.interval_seconds = interval_seconds
        self.repos_provider = repos_provider
        self.activity_mode_provider = activity_mode_provider
        self.stop_event = threading.Event()
        self.is_scanning = False
        self._clock: Callable[[], float] | None = None
        self._last_scan_state: dict[str, tuple[Any, float]] = {}

    def stop(self) -> None:
        """Sygnalizuje zatrzymanie wątku."""
        self.stop_event.set()

    def run(self) -> None:
        """Pętla cyklicznego odświeżania stanu repozytoriów w bazie SQLite WAL."""
        logger.info(
            "Uruchomiono cykliczny skaner w tle (interwał: %s s, repozytoria: %d)",
            self.interval_seconds,
            len(self.target_repos),
        )
        while not self.stop_event.wait(self.interval_seconds):
            self.scan_once()

    def refresh_repos(self) -> list[Path]:
        """Lista repozytoriów bieżącego cyklu od dostawcy (AGP-066); błąd dostawcy ⇒ ostatnia znana lista."""
        if self.repos_provider is not None:
            try:
                self.target_repos = list(self.repos_provider())
            except Exception as e:
                logger.warning("Nie odświeżono listy repozytoriów (zostaje %d): %s", len(self.target_repos), e)
        return self.target_repos

    def _now(self) -> float:
        return self._clock() if self._clock is not None else time.monotonic()

    def _is_idle(self) -> bool:
        if self.activity_mode_provider is None:
            return False
        try:
            return self.activity_mode_provider() == MODE_IDLE
        except Exception as exc:
            logger.debug("Skaner: błąd odczytu trybu aktywności: %s", exc)
            return False

    @staticmethod
    def _safe_fingerprint(repo: Path) -> Any:
        try:
            return compute_repo_fingerprint(repo)
        except Exception as exc:
            logger.debug("Skaner: błąd odcisku %s: %s", repo, exc)
            return None

    @staticmethod
    def _should_skip_idle_repo(prev: tuple[Any, float] | None, fp: Any, now: float) -> bool:
        if fp is None or prev is None:
            return False
        prev_fp, prev_at = prev
        return prev_fp == fp and (now - prev_at) < IDLE_FULL_SCAN_S

    def _select_repos_to_scan(
        self,
        repos: list[Path],
        now: float,
        idle: bool,
    ) -> tuple[list[Path], dict[str, Any]]:
        """Wybiera repozytoria do pełnego skanu; w `idle` pomija niezmienione młodsze niż `IDLE_FULL_SCAN_S`."""
        current_keys = {Path(r).resolve().as_posix() for r in repos}
        self._last_scan_state = {k: v for k, v in self._last_scan_state.items() if k in current_keys}
        if self.activity_mode_provider is None:
            return list(repos), {}
        to_scan: list[Path] = []
        fingerprints: dict[str, Any] = {}
        for repo in repos:
            key = Path(repo).resolve().as_posix()
            fp = self._safe_fingerprint(repo)
            if idle and self._should_skip_idle_repo(self._last_scan_state.get(key), fp, now):
                continue
            to_scan.append(repo)
            if fp is not None:
                fingerprints[key] = fp
        return to_scan, fingerprints

    def _run_scan_db(
        self,
        repos: list[Path],
        to_scan: list[Path],
        fingerprints: dict[str, Any],
        now: float,
        idle: bool,
    ) -> None:
        conn = open_db(self.db_path)
        try:
            if to_scan or not idle:
                scan_multiple_repositories(to_scan, conn)
                for key, fp in fingerprints.items():
                    self._last_scan_state[key] = (fp, now)
            prune_unmonitored_repositories(conn, repos)
        finally:
            conn.close()

    def scan_once(self) -> None:
        """Jeden cykl: odświeżenie listy repozytoriów, zapis ich stanu w SQLite WAL i czyszczenie wierszy niemonitorowanych (D-14)."""
        self.is_scanning = True
        try:
            repos = self.refresh_repos()
            idle = self._is_idle()
            now = self._now()
            to_scan, fingerprints = self._select_repos_to_scan(repos, now, idle)
            self._run_scan_db(repos, to_scan, fingerprints, now, idle)
            logger.debug("Zaktualizowano stan %d/%d repozytoriów w tle (idle=%s)", len(to_scan), len(repos), idle)
        except Exception as e:
            logger.warning("Błąd podczas cyklicznego skanowania repozytoriów: %s", e)
        finally:
            self.is_scanning = False


def _deliver_human_answer(ticket: str, answer: str, buf: Any, q_id: str) -> dict[str, Any]:
    """Przekazuje odpowiedź człowieka przez `reply(allow_option=True)`; przy niedostarczeniu cofa do `pending_human`."""
    from src.herdr_agents import AgentResult, HerdrAgentChannel
    from src.herdr_client import HerdrClient

    hc = HerdrClient()
    pane_id = hc.resolve_pane_id(ticket)
    res = HerdrAgentChannel(hc).reply(pane_id, answer, allow_option=True) if pane_id else AgentResult(status="not_found")
    sent = res.status == "sent"
    if sent:
        msg = f"Odpowiedź przekazana do workera {ticket}."
    elif res.status == "needs_human":
        msg = f"Okno zgody na narzędzie workera {ticket} przyjmuje tylko jednocyfrowy numer opcji — nic nie wpisano."
    else:
        msg = f"Odpowiedź zapisana w buforze, ale terminal {ticket} nie przyjął wejścia."
    if not sent and q_id:
        buf.mark_escalated_to_human(q_id, reason=msg)
    return {"status": "ok" if sent else "warning", "ticket": ticket, "question_id": q_id, "sent_to_terminal": sent, "message": msg}


class PulseRequestHandler(SimpleHTTPRequestHandler):
    """Handler zapytań HTTP dla serwera AgentPulse."""

    server_version = f"AgentPulse/{__version__}"

    def __init__(
        self,
        *args: Any,
        directory: str | Path | None = None,
        db_path: str | Path | None = None,
        db_conn: sqlite3.Connection | None = None,
        repo_root: Path | None = None,
        **kwargs: Any,
    ) -> None:
        self.db_path = db_path
        self.db_conn = db_conn
        self.repo_root = repo_root or Path.cwd()
        # Bezpieczne ustawienie katalogu web/
        web_dir = Path(directory) if directory else (self.repo_root / "web")
        if not web_dir.exists():
            web_dir.mkdir(parents=True, exist_ok=True)
        super().__init__(*args, directory=str(web_dir), **kwargs)

    def do_GET(self) -> None:
        """Obsługuje zapytania GET do REST API oraz plików statycznych."""
        if self._refuse_request():
            return
        parsed_path = self.path.split("?")[0]
        if parsed_path in ("/api/pulse", "/api/pulse/"):
            self._handle_pulse()
            return
        if parsed_path.rstrip("/") == SERVER_RESTARTS_PATH:
            handle_server_restarts(self, self.server)
            return
        if self._handle_terminal("GET", parsed_path):
            return
        if self._handle_daemon("GET", parsed_path):
            return
        if self._handle_ai_switch("GET", parsed_path):
            return
        if self._handle_config("GET", parsed_path):
            return
        if self._handle_models("GET", parsed_path):
            return
        if self._handle_products("GET", parsed_path):
            return
        if self._handle_tasks("GET", parsed_path):
            return
        if self._handle_ideas("GET", parsed_path):
            return
        super().do_GET()

    def _wake_daemon(self) -> None:
        """Budzi demona po przyjętym żądaniu `POST` (AGP-166); brak demona ⇒ brak wywołania."""
        daemon_instance = getattr(self.server, "daemon", None)
        wake = getattr(daemon_instance, "wake", None)
        if callable(wake):
            wake()

    def do_POST(self) -> None:
        """Obsługuje zapytania POST do REST API (signoff, launcher, ideas, config, models, daemon, terminal)."""
        if self._refuse_request():
            return
        parsed_path = self.path.split("?")[0]
        if reject_if_reload_pending(self, self.server, "POST", parsed_path):
            return
        self._wake_daemon()
        if parsed_path.rstrip("/") == SESSION_PATH:
            handle_login(self, self.server.session_store, self.server.instance_token)
            return
        if parsed_path.rstrip("/") in (SERVER_RELOAD_PATH, SERVER_RESTARTS_ACK_PATH):
            handle_server_control_post(self, self.server, parsed_path)
            return
        if parsed_path.rstrip("/") == GUARD_CLEANUP_ORPHANS_PATH:
            handle_cleanup_orphans(self, self.server)
            return
        if self._handle_terminal("POST", parsed_path):
            return
        if self._handle_daemon("POST", parsed_path):
            return
        if self._handle_ai_switch("POST", parsed_path):
            return
        if parsed_path.rstrip("/") == SUPERVISOR_RESET_PATH:
            self._handle_supervisor_reset()
            return
        if self._handle_config("POST", parsed_path):
            return
        if self._handle_models("POST", parsed_path):
            return
        if self._handle_tasks("POST", parsed_path):
            return
        if self._handle_repos("POST", parsed_path):
            return
        if self._handle_launch("POST", parsed_path):
            return
        if self._handle_ideas("POST", parsed_path):
            return
        self._send_json(404, {"status": "error", "message": f"Nieznany endpoint POST: {parsed_path}"})

    def do_DELETE(self) -> None:
        """Obsługuje zapytania DELETE do REST API (usuwanie pomysłów, wylogowanie)."""
        if self._refuse_request():
            return
        parsed_path = self.path.split("?")[0]
        if reject_if_reload_pending(self, self.server, "DELETE", parsed_path):
            return
        if parsed_path.rstrip("/") == SESSION_PATH:
            handle_logout(self, self.server.session_store)
            return
        if self._handle_ideas("DELETE", parsed_path):
            return
        self._send_json(404, {"status": "error", "message": f"Nieznany endpoint DELETE: {parsed_path}"})

    def _handle_tasks(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla endpointów zadań (/api/tasks/...)."""
        if method == "GET":
            if m := re.match(r"^/api/tasks/([^/]+)/assets/?$", parsed_path):
                self._handle_get_task_asset(m.group(1))
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/signoff-progress/?$", parsed_path):
                self._handle_get_signoff_progress(m.group(1), m.group(2))
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/conflicts(?:/([^/]+))?/?$", parsed_path):
                self._handle_conflicts_api(m.group(1), m.group(2), m.group(3), method="GET")
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/?$", parsed_path):
                self._handle_get_task(m.group(1), m.group(2))
                return True
        elif method == "POST":
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/conflicts(?:/([^/]+))?/?$", parsed_path):
                self._handle_conflicts_api(m.group(1), m.group(2), m.group(3), method="POST")
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/signoff/?$", parsed_path):
                self._handle_task_signoff(m.group(1), m.group(2))
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/cleanup-worktree/?$", parsed_path):
                self._handle_cleanup_worktree(m.group(1), m.group(2))
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/verify/?$", parsed_path):
                self._handle_task_verify(m.group(1), m.group(2))
                return True
        return False

    def _handle_ideas(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla skrzynki pomysłów (/api/ideas/...)."""
        if method == "GET":
            if m := re.match(r"^/api/ideas/([^/]+)/?$", parsed_path):
                self._handle_list_ideas(m.group(1))
                return True
        elif method == "POST":
            if m := re.match(r"^/api/ideas/([^/]+)/([^/]+)/status/?$", parsed_path):
                self._handle_update_idea_status(m.group(1), m.group(2))
                return True
            if m := re.match(r"^/api/ideas/([^/]+)/?$", parsed_path):
                self._handle_save_idea(m.group(1))
                return True
            if m := re.match(r"^/api/ideas/([^/]+)/([^/]+)/delete/?$", parsed_path):
                self._handle_delete_idea(m.group(1), m.group(2))
                return True
        elif method == "DELETE":
            if m := re.match(r"^/api/ideas/([^/]+)/([^/]+)/?$", parsed_path):
                self._handle_delete_idea(m.group(1), m.group(2))
                return True
        return False

    def _handle_launch(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla operacji uruchamiania agenta i planera."""
        if method == "POST":
            if m := re.match(r"^/api/tasks/([^/]+)/launch-planner/?$", parsed_path):
                self._handle_launch_planner(m.group(1))
                return True
            if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/launch-agent/?$", parsed_path):
                self._handle_launch_agent(m.group(1), m.group(2))
                return True
        return False

    def _handle_repos(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla operacji na repozytoriach (/api/repos/...)."""
        if method != "POST":
            return False
        if m := re.match(r"^/api/repos/([^/]+)/archive/?$", parsed_path):
            self._handle_repo_archive(urllib.parse.unquote(m.group(1)))
            return True
        if m := re.match(r"^/api/repos/([^/]+)/restore/?$", parsed_path):
            self._handle_repo_restore(urllib.parse.unquote(m.group(1)))
            return True
        return False

    def _handle_config(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla konfiguracji (/api/config)."""
        if parsed_path in ("/api/config", "/api/config/"):
            if method == "GET":
                self._handle_get_config()
                return True
            if method == "POST":
                self._handle_save_config()
                return True
        return False

    def _handle_products(self, method: str, parsed_path: str) -> bool:
        """Endpointy produktów GET /api/products i GET /api/products/{id} (AGP-068)."""
        return handle_products_api(self, method, parsed_path)

    def _ai_switch_service(self) -> AiSwitchService:
        """Przełącznik AI serwera (AGP-035); bez wstrzykniętego — usługa dla `.apcfg` w repo_root."""
        service = getattr(self.server, "ai_switch", None)
        return service if service is not None else AiSwitchService(self.repo_root)

    def _handle_ai_switch(self, method: str, parsed_path: str) -> bool:
        """`GET /api/ai-switch` (stan przełączenia) i `POST /api/ai-switch/retry` (ponowienie po `failed`)."""
        path = parsed_path.rstrip("/")
        if path not in ("/api/ai-switch", "/api/ai-switch/retry"):
            return False
        if (method, path) not in (("GET", "/api/ai-switch"), ("POST", "/api/ai-switch/retry")):
            self._send_json(405, {"status": "error", "message": f"Metoda {method} nie jest obsługiwana dla {path}."})
            return True
        try:
            service = self._ai_switch_service()
            self._send_json(200, service.status() if method == "GET" else service.retry())
        except Exception as e:
            logger.exception("Błąd przełącznika AI (%s %s): %s", method, path, e)
            self._send_json(500, {"status": "error", "message": str(e)})
        return True

    def _handle_supervisor_reset(self) -> None:
        """`POST /api/herdr/supervisor/reset` (AGP-055): nowa sesja Zarządcy; karty workerów nietknięte, historia przepada."""
        try:
            ok, error = self._ai_switch_service().reset_supervisor()
        except Exception as e:
            logger.exception("Błąd resetu sesji Agenta Zarządcy: %s", e)
            ok, error = False, str(e)
        if ok:
            self._send_json(200, {"status": "ok", "message": "Sesja Agenta Zarządcy zresetowana — nowa rozmowa w karcie supervisor."})
        else:
            self._send_json(503, {"status": "error", "message": f"Nie udało się zresetować sesji Agenta Zarządcy: {error}"})

    def _handle_models(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla modeli AI (/api/models/...)."""
        if parsed_path in ("/api/models/available", "/api/models/available/", "/api/models/fetch", "/api/models/fetch/"):
            self._handle_get_available_models()
            return True
        return False

    def _handle_daemon(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla demona nadzorującego DAG (/api/daemon/...)."""
        if parsed_path in ("/api/daemon/status", "/api/daemon/status/"):
            if method == "GET":
                self._handle_daemon_status()
                return True
        elif parsed_path in ("/api/daemon/control", "/api/daemon/control/"):
            if method == "GET":
                self._handle_daemon_control_get()
                return True
            if method == "POST":
                self._handle_daemon_control_post()
                return True
        return False

    def _handle_terminal(self, method: str, parsed_path: str) -> bool:
        """Dedykowany handler domenowy dla Web Terminala PTY (/terminal, /ws/terminal, /api/terminal/status, /api/terminal/layout, /api/terminal/grid)."""
        if method == "GET":
            if parsed_path in ("/terminal", "/terminal/"):
                self.path = "/terminal.html"
                super().do_GET()
                return True
            if parsed_path in ("/api/terminal/status", "/api/terminal/status/"):
                self._send_json(200, get_terminal_status())
                return True
            if parsed_path in ("/api/terminal/config", "/api/terminal/config/"):
                from src.terminal_config import get_terminal_ui_config
                cfg = get_terminal_ui_config()
                self._send_json(200, {"status": "ok", "config": cfg})
                return True
            if parsed_path in ("/api/terminal/agents", "/api/terminal/agents/"):
                from src.herdr_workers import get_workspaces_summary
                agents = get_active_agents_list()
                workspaces, active_ws_id = get_workspaces_summary(agents)
                self._send_json(200, {
                    "status": "ok",
                    "agents_count": len(agents),
                    "agents": agents,
                    "workspaces": workspaces,
                    "active_workspace_id": active_ws_id,
                })
                return True
            if parsed_path in ("/api/terminal/grid", "/api/terminal/grid/"):
                panes = tmux_list_panes()
                herdr_avail = is_herdr_available()
                terminals = herdr_list_terminals() if herdr_avail else []
                self._send_json(200, {
                    "status": "ok",
                    "tmux_available": is_tmux_available(),
                    "herdr_available": herdr_avail,
                    "panes": panes,
                    "terminals": terminals,
                })
                return True
            if parsed_path in ("/api/herdr/questions", "/api/herdr/questions/"):
                from src.herdr_client import HerdrClient
                from src.planner_consultant import process_pending_questions_cycle
                from src.question_buffer import get_question_buffer

                hc = HerdrClient()
                try:
                    process_pending_questions_cycle(hc)
                except Exception as e:
                    logger.debug("Błąd cyklu pytań Herdr: %s", e)
                db_path = getattr(self, "db_path", None)
                buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
                summary = buf.get_grouped_summary()
                summary["status"] = "ok"
                summary["herdr_available"] = is_herdr_available()
                self._send_json(200, summary)
                return True
            if parsed_path in ("/ws/terminal", "/ws/terminal/"):
                upgrade = self.headers.get("Upgrade", "").strip().lower()
                if upgrade == "websocket":
                    key = self.headers.get("Sec-WebSocket-Key", "").strip()
                    if not key:
                        self.send_error(400, "Brak nagłówka Sec-WebSocket-Key")
                        return True
                    self.close_connection = True
                    cols, rows = 100, 30
                    terminal_name = "supervisor"
                    if "?" in self.path:
                        try:
                            import urllib.parse
                            q = urllib.parse.parse_qs(self.path.split("?", 1)[1])
                            if "terminal" in q and q["terminal"][0]:
                                terminal_name = q["terminal"][0].strip()
                            if "cols" in q and q["cols"][0].isdigit():
                                cols = int(q["cols"][0])
                            if "rows" in q and q["rows"][0].isdigit():
                                rows = int(q["rows"][0])
                        except Exception:
                            pass
                    handle_websocket(self.connection, key, cols=cols, rows=rows, terminal_name=terminal_name)
                    return True
                self.send_error(400, "Wymagany protokół WebSocket (nagłówek Upgrade: websocket)")
                return True
        elif method == "POST":
            if parsed_path in ("/api/terminal/config", "/api/terminal/config/"):
                content_len_header = self.headers.get("Content-Length", "").strip()
                try:
                    content_len = int(content_len_header) if content_len_header else 0
                except ValueError:
                    content_len = 0
                if content_len <= 0:
                    self._send_json(400, {
                        "status": "error",
                        "reason": "invalid_terminal_config",
                        "message": "Missing or empty request body",
                    })
                    return True
                raw_body = self.rfile.read(content_len)
                try:
                    payload = json.loads(raw_body.decode("utf-8"))
                except Exception as e:
                    self._send_json(400, {
                        "status": "error",
                        "reason": "invalid_terminal_config",
                        "message": f"Malformed JSON: {e}",
                    })
                    return True
                if not isinstance(payload, dict):
                    self._send_json(400, {
                        "status": "error",
                        "reason": "invalid_terminal_config",
                        "message": "JSON body must be an object",
                    })
                    return True
                from src.terminal_config import save_terminal_ui_config
                try:
                    saved = save_terminal_ui_config(payload)
                except ValueError as e:
                    self._send_json(400, {
                        "status": "error",
                        "reason": "invalid_terminal_config",
                        "message": str(e),
                    })
                    return True
                self._send_json(200, {"status": "ok", "config": saved})
                return True
            if parsed_path in ("/api/terminal/layout", "/api/terminal/layout/"):
                body = self._read_json_body()
                layout = str(body.get("layout", "tiled")) if isinstance(body, dict) else "tiled"
                cols = int(body.get("cols", 0)) if isinstance(body, dict) and body.get("cols") else 0
                rows = int(body.get("rows", 0)) if isinstance(body, dict) and body.get("rows") else 0
                ws_id = str(body.get("workspace_id", "")).strip() if isinstance(body, dict) and body.get("workspace_id") else None
                if cols > 0 and rows > 0 and is_tmux_available() and tmux_has_session("herder-grid"):
                    subprocess.run(["tmux", "resize-window", "-t", "herder-grid", "-x", str(cols), "-y", str(rows)], capture_output=True, check=False)
                herdr_ok = False
                if is_herdr_available():
                    from src.herdr_client import HerdrClient
                    from src.herdr_layout import herdr_arrange_layout
                    client = HerdrClient()
                    if client.is_socket_available():
                        herdr_ok = herdr_arrange_layout(client, layout, workspace_id=ws_id)
                ok = herdr_ok or tmux_select_layout(layout)
                self._send_json(200, {"status": "ok" if ok else "warning", "layout": layout, "applied": ok, "workspace_id": ws_id})
                return True
            if parsed_path in ("/api/terminal/grid/sync", "/api/terminal/grid/sync/"):
                res = sync_herder_grid()
                self._send_json(200, res)
                return True
            if parsed_path in ("/api/terminal/pane/action", "/api/terminal/pane/action/"):
                body = self._read_json_body()
                act = str(body.get("action", "")) if isinstance(body, dict) else ""
                target = str(body.get("target", "")).strip() if isinstance(body, dict) else ""
                keys = str(body.get("keys", "")).strip() if isinstance(body, dict) else ""
                cmd = str(body.get("command", "")).strip() if isinstance(body, dict) else ""
                name = str(body.get("name", "")).strip() if isinstance(body, dict) else ""
                ws_id = str(body.get("workspace_id", "")).strip() if isinstance(body, dict) and body.get("workspace_id") else None
                ok = False
                if act in ("new_tab", "create_tab"):
                    repo_param = body.get("repo") or body.get("repository") if isinstance(body, dict) else None
                    res = create_terminal_tab(name=name or target, command=cmd if cmd else None, repo=repo_param, workspace_id=ws_id)
                    self._send_json(200, res)
                    return True
                elif act == "focus_workspace":
                    target_ws = ws_id or target
                    if target_ws and is_herdr_available():
                        from src.herdr_client import HerdrClient
                        client = HerdrClient()
                        if client.is_socket_available():
                            snap = client.get_snapshot() or {}
                            client.send_socket_request("workspace.focus", {"workspace_id": target_ws})
                            tabs = [t for t in snap.get("tabs", []) if isinstance(t, dict) and str(t.get("workspace_id")) == target_ws]
                            if tabs:
                                client.send_socket_request("tab.focus", {"tab_id": str(tabs[0].get("tab_id"))})
                            ok = True
                    self._send_json(200, {"status": "ok" if ok else "warning", "action": act, "applied": ok, "workspace_id": target_ws})
                    return True
                elif act in ("close_tab", "kill_worker") and target:
                    ok = close_terminal_tab(target)
                elif act == "split_h":
                    ok = tmux_split_window("h")
                elif act == "split_v":
                    ok = tmux_split_window("v")
                elif act == "kill":
                    ok = tmux_kill_current_pane()
                elif act == "next":
                    ok = tmux_select_next_pane()
                elif act == "copy_mode":
                    ok = tmux_enter_copy_mode()
                elif act == "focus" and target:
                    ok = tmux_select_pane(target)
                elif act == "send_keys" and keys:
                    enter_flag = bool(body.get("enter", True)) if isinstance(body, dict) else True
                    ok = tmux_send_keys(keys, target=target if target else None, enter=enter_flag)
                elif act in (
                    "swap_panes",
                    "resize_pane",
                    "clear_pane",
                    "reload_config",
                    "sync_worktrees",
                    "start_agent",
                    "supervisor_output",
                    "get_quick_actions",
                    "save_quick_actions",
                ):
                    if act == "save_quick_actions" and isinstance(body, dict) and "actions" in body:
                        direction = json.dumps(body.get("actions", []), ensure_ascii=False)
                    else:
                        direction = str(body.get("direction", "") or body.get("agent", "") or "right").strip() if isinstance(body, dict) else "right"
                    res = herdr_pane_extra_action(act, target=target, direction=direction)
                    self._send_json(200, res)
                    return True
                self._send_json(200, {"status": "ok" if ok else "warning", "action": act, "applied": ok, "target": target})
                return True
            if parsed_path in ("/api/herdr/questions/answer", "/api/herdr/questions/answer/"):
                body = self._read_json_body()
                if not isinstance(body, dict):
                    self._send_json(400, {"status": "error", "message": "Niepoprawne ciało JSON"})
                    return True
                ticket = str(body.get("ticket", "")).strip()
                q_id = str(body.get("question_id", "")).strip()
                answer = str(body.get("answer", "")).strip()
                if not ticket or not answer:
                    self._send_json(400, {"status": "error", "message": "Wymagane pola: ticket oraz answer"})
                    return True

                from src.question_buffer import get_question_buffer

                db_path = getattr(self, "db_path", None)
                buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
                if q_id:
                    buf.mark_resolved_by_human(q_id, answer)

                self._send_json(200, _deliver_human_answer(ticket, answer, buf, q_id))
                return True
        return False

    def _handle_daemon_status(self) -> None:
        """Obsługuje GET /api/daemon/status zwracający bieżący stan demona nadzorującego."""
        try:
            daemon_instance = getattr(self.server, "daemon", None)
            if daemon_instance is not None:
                status_data = daemon_instance.get_status()
            else:
                target_repos = [self._resolve_repo_path("default") or self.repo_root]
                status_data = get_daemon_status(target_repos, control_file=resolve_apcfg_path(self.repo_root, "daemon_control.json"))
            self._send_json(200, status_data)
        except Exception as e:
            logger.exception("Błąd pobierania statusu demona: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_daemon_control_get(self) -> None:
        """Obsługuje GET /api/daemon/control zwracający bieżący plik kontrolny daemon_control.json."""
        try:
            control_data = load_daemon_control(resolve_apcfg_path(self.repo_root, "daemon_control.json"))
            self._send_json(200, {"status": "ok", "control": control_data})
        except Exception as e:
            logger.exception("Błąd odczytu konfiguracji demona: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_daemon_control_post(self) -> None:
        """Obsługuje POST /api/daemon/control aktualizujący parametry daemon_control.json."""
        body = self._read_json_body()
        try:
            updated = save_daemon_control(body, resolve_apcfg_path(self.repo_root, "daemon_control.json"))
            daemon_instance = getattr(self.server, "daemon", None)
            if daemon_instance is not None:
                daemon_instance.reload_config()
            self._send_json(200, {
                "status": "ok",
                "message": "Konfiguracja demona została pomyślnie zaktualizowana.",
                "control": updated,
            })
        except Exception as e:
            logger.exception("Błąd aktualizacji parametrów demona: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def do_OPTIONS(self) -> None:
        """Bez CORS (D-19): 204 bez nagłówków `Access-Control-Allow-*` albo 403 `forbidden_host` ze straży."""
        if not self._refuse_request():
            self.send_response(STATUS_PREFLIGHT)
            self.end_headers()

    def _refuse_request(self) -> bool:
        """Straż D-19 przed obsługą żądania; True ⇒ odpowiedź (odmowa albo 204 na `OPTIONS`) już wysłana."""
        decision = check_request(self._guard_request(), self.server.guard_policy)
        if decision is None:
            return False
        self.close_connection = True
        if decision.status == STATUS_PREFLIGHT:
            self.send_response(STATUS_PREFLIGHT)
            self.end_headers()
            return True
        log_refusal(self, decision.status, decision.reason)
        self._send_json(decision.status, {"status": "error", "reason": decision.reason, "message": decision.message})
        return True

    def _guard_request(self) -> GuardRequest:
        """Nagłówki żądania i wynik sprawdzenia tokenu `Bearer` oraz cookie sesji dla straży D-19."""
        sid = session_id_from_cookie(self.headers.get("Cookie"))
        return GuardRequest(
            method=self.command,
            path=self.path.split("?", 1)[0],
            host=self.headers.get("Host"),
            origin=self.headers.get("Origin"),
            content_type=self.headers.get("Content-Type"),
            content_length=self.headers.get("Content-Length"),
            upgrade=self.headers.get("Upgrade"),
            bearer_valid=bearer_matches(self.headers.get("Authorization"), self.server.instance_token),
            session_valid=bool(sid) and self.server.session_store.is_valid(sid),
        )

    def _send_json(self, status_code: int, data: dict[str, Any]) -> None:
        """Wysyła odpowiedź JSON z kodem statusu (bez nagłówków CORS, D-19)."""
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        """Bezpiecznie wczytuje i parsuje ciało zapytania JSON."""
        try:
            content_length = int(self.headers.get("Content-Length", 0))
            if content_length > 0:
                raw_bytes = self.rfile.read(content_length)
                return json.loads(raw_bytes.decode("utf-8"))
        except Exception as e:
            logger.warning("Błąd odczytu payloadu JSON: %s", e)
        return {}

    def _resolve_repo_path(self, repo_id: str) -> Path | None:
        """Rozwiązuje identyfikator repozytorium do ścieżki; nazwa spoza `is_valid_repo_id` ⇒ `None` (R16, D-19)."""
        if not is_valid_repo_id(repo_id):
            return None
        # 1. Wyszukanie w bazie danych zarejestrowanych repozytoriów
        conn = None
        should_close = False
        try:
            if self.db_path:
                conn = open_db(self.db_path)
                should_close = True
            elif self.db_conn:
                conn = self.db_conn

            if conn:
                row = conn.execute("SELECT path FROM repositories WHERE name = ?;", (repo_id,)).fetchone()
                if row and Path(row["path"]).is_dir():
                    return Path(row["path"])
        except Exception:
            pass
        finally:
            if should_close and conn is not None:
                conn.close()

        # 2. Sprawdzenie katalogu bieżącego lub repo_root
        if repo_id in ("default", "self", self.repo_root.name, "AgentPulse"):
            return self.repo_root

        # Obsługa skrzynki Second Brain dla szkiców pomysłów (AGP-065)
        if repo_id.lower() in ("secound-brain", "second-brain", "second_brain", "sb"):
            try:
                sb_dir = resolve_second_brain_dir()
                if sb_dir and sb_dir.is_dir():
                    return sb_dir
            except Exception:
                pass

        # 3. Sprawdzenie podfolderu w repo_root (nazwa bez separatorów i `..` — sprawdzona na wejściu)
        sub = self.repo_root / repo_id
        if sub.is_dir():
            return sub

        return None

    def _handle_get_task(self, repo_id: str, ticket: str) -> None:
        """Obsługuje GET /api/tasks/{repo_id}/{ticket} zwracający szczegóły płotu zadania."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return

        tasks_dir = repo_path / "docs" / "tasks"
        task_file = tasks_dir / f"{ticket}.md"
        if not task_file.is_file():
            candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
            if candidates:
                task_file = candidates[0]
            else:
                # Sprawdzenie czy zadanie istnieje w docs/plans/backlog.md
                backlog_path = repo_path / "docs" / "plans" / "backlog.md"
                if backlog_path.is_file():
                    backlog_text = backlog_path.read_text(encoding="utf-8")
                    for line in backlog_text.splitlines():
                        if "|" in line and re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|", line):
                            parts = [p.strip() for p in line.split("|") if p.strip()]
                            title = parts[1].strip("`* ") if len(parts) > 1 else ticket
                            is_closed = is_closed_row(line)
                            cached_entry = next((t for t in scan_tasks(repo_path) if t["ticket"] == ticket), None)
                            status = cached_entry["status"] if cached_entry else compute_task_status(
                                is_closed=is_closed, has_fence=False, has_verifier=False,
                                commit_flags=None, is_in_branch_or_worktree=False,
                            )
                            self._send_json(200, {
                                "ticket": ticket,
                                "title": title,
                                "status": status,
                                "role": "architect-planner",
                                "primary_role": "architect-planner",
                                "verifier_role": None,
                                "verifier_kind": None,
                                "verification_round": 0,
                                "allowed_paths": [],
                                "receipt": {
                                    "zmieniono": "",
                                    "zmierzono": "",
                                    "nie_uruchomiono": "",
                                    "co_by_to_obaliło": "",
                                },
                                "content": line,
                                "repo": repo_path.name,
                                "file_path": "docs/plans/backlog.md",
                            })
                            return
                self._send_json(404, {"status": "error", "message": f"Nie znaleziono pliku zadania {ticket} w {repo_id}."})
                return

        try:
            task_data = parse_task_file(task_file, repo_path=repo_path)
            task_data["repo"] = repo_path.name
            # AGP-067: nakładka zależności między repozytoriami (AGP-137: repozytoria zarejestrowane w bazie)
            try:
                db_conn = open_db(self.db_path) if self.db_path else self.db_conn
                try:
                    repo_rows = list_repository_rows(db_conn) if db_conn is not None else []
                finally:
                    if self.db_path and db_conn is not None:
                        db_conn.close()
                monitored = [Path(row["path"]) for row in repo_rows]
                cross_tasks: dict[str, list[dict[str, Any]]] = {
                    r.name: scan_tasks(r) for r in monitored if r.is_dir()
                }
                repo_tasks = cross_tasks.setdefault(repo_path.name, [])
                if not any(t.get("ticket") == ticket for t in repo_tasks):
                    repo_tasks.append(task_data)
                overlay = resolve_cross_repo(cross_tasks)
                ov = overlay.get((repo_path.name, ticket))
                if ov:
                    task_data.update(ov)
            except Exception as exc:
                logger.warning("Nie udało się wyznaczyć nakładki cross-repo dla %s: %s", ticket, exc)
            # AGP-137: stan nadzoru QA według tej samej reguły co puls (tylko zadania z recenzentem)
            if task_data.get("verifier_role"):
                qa_supervisor = getattr(self.server, "qa_supervisor", None)
                task_data["qa_dispatch"] = qa_supervisor.snapshot(repo_path.name).get(ticket) if qa_supervisor is not None else None
            if "file_path" not in task_data:
                try:
                    task_data["file_path"] = str(task_file.relative_to(repo_path)).replace("\\", "/")
                except Exception:
                    task_data["file_path"] = f"docs/tasks/{task_file.name}"
            self._send_json(200, task_data)
        except Exception as e:
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_get_task_asset(self, repo_id: str) -> None:
        """Obsługuje GET /api/tasks/{repo_id}/assets?path=<sciezka_wzgledem_repo> (AGP-065)."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return

        query_part = self.path.split("?", 1)[1] if "?" in self.path else ""
        rel_path = ""
        for param in query_part.split("&"):
            if param.startswith("path="):
                rel_path = urllib.parse.unquote(param.split("=", 1)[1])
                break

        if not rel_path:
            self._send_json(400, {"status": "error", "message": "Wymagany parametr 'path'."})
            return

        try:
            data, headers = get_asset_bytes_and_headers(repo_path, rel_path)
            self.send_response(200)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except (AssetSecurityError, PermissionError) as e:
            self._send_json(403, {"status": "error", "message": str(e)})
        except (AssetMediaTypeError, ValueError) as e:
            self._send_json(415, {"status": "error", "message": str(e)})
        except (AssetNotFoundError, FileNotFoundError) as e:
            self._send_json(404, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd serwowania assetu %s dla %s: %s", rel_path, repo_id, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _rescan_repo_now(self, repo_path: Path) -> bool:
        """Synchronicznie odświeża stan repozytorium w SQLite, zanim handler odpowie (AGP-064).

        Następny `GET /api/pulse` widzi już status po akcji. Błąd skanu nie cofa akcji: jest logowany,
        a wynik `False` trafia do odpowiedzi jako `rescan_ok`.
        """
        if self.db_path:
            return rescan_repo_into_db(repo_path, self.db_path)
        invalidate_scan_cache(repo_path)
        if not self.db_conn:
            return False
        try:
            scan_and_save(repo_path, self.db_conn)
            return True
        except Exception as e_db:
            logger.warning("Błąd synchronicznego odświeżenia bazy SQLite dla %s: %s", repo_path.name, e_db)
            return False

    def _handle_get_signoff_progress(self, repo_id: str, ticket: str) -> None:
        """Obsługuje GET /api/tasks/{repo_id}/{ticket}/signoff-progress (AGP-089)."""
        tracker = get_signoff_progress_tracker()
        progress = tracker.get_progress(repo_id, ticket)
        if progress is None:
            repo_path = self._resolve_repo_path(repo_id)
            if repo_path:
                progress = tracker.get_progress(repo_path.name, ticket)
        if progress is None:
            self._send_json(
                404,
                {
                    "status": "error",
                    "message": f"Brak zarejestrowanego postępu odbioru dla {repo_id}/{ticket}.",
                },
            )
            return
        self._send_json(200, progress)

    def _handle_task_signoff(self, repo_id: str, ticket: str) -> None:
        """Obsługuje POST /api/tasks/{repo_id}/{ticket}/signoff (deterministyczny sign-off bez AI)."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return

        body = self._read_json_body()
        zmieniono = body.get("zmieniono", "")
        zmierzono = body.get("zmierzono", "")
        nie_uruchomiono = body.get("nie_uruchomiono", "")
        co_by_to_obaliło = body.get("co_by_to_obaliło", "") or body.get("co_by_to_obalilo", "")

        if not (zmieniono.strip() and zmierzono.strip() and nie_uruchomiono.strip() and co_by_to_obaliło.strip()):
            self._send_json(
                400,
                {
                    "status": "error",
                    "message": "Wszystkie 4 pola odbioru są wymagane: zmieniono, zmierzono, nie_uruchomiono, co_by_to_obaliło.",
                },
            )
            return

        try:
            result = signoff_task(
                repo_path=repo_path,
                ticket=ticket,
                zmieniono=zmieniono,
                zmierzono=zmierzono,
                nie_uruchomiono=nie_uruchomiono,
                co_by_to_obaliło=co_by_to_obaliło,
                terminal=ProcessCleaningTerminalPort(HerdrTaskTerminalPort()),
            )
            # AGP-089: Asynchroniczny ponowny skan po odbiorze w osobnym wątku tła po odesłaniu 200
            def _async_rescan() -> None:
                try:
                    self._rescan_repo_now(repo_path)
                except Exception as e_scan:
                    logger.warning("Błąd asynchronicznego skanowania po odbiorze %s: %s", ticket, e_scan)

            threading.Thread(target=_async_rescan, daemon=True, name=f"SignoffRescan-{ticket}").start()
            result["rescan_ok"] = True
            self._send_json(200, result)
        except WorktreePermissionError as e:
            logger.warning("Brak uprawnień do worktree podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
            self._send_json(
                403,
                {
                    "status": "error",
                    "is_conflict": False,
                    "reason": "worktree_permission_denied",
                    "ticket": ticket,
                    "message": str(e),
                },
            )
        except PermissionError as e:
            logger.warning("Błąd uprawnień PermissionError podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
            hint_path = str(getattr(e, "filename", None) or repo_path)
            msg = f"Brak uprawnień do zapisu ({e}). Napraw uprawnienia poleceniem: docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {hint_path}"
            self._send_json(
                403,
                {
                    "status": "error",
                    "is_conflict": False,
                    "reason": "worktree_permission_denied",
                    "ticket": ticket,
                    "message": msg,
                },
            )
        except RebaseConflictError as e:
            logger.warning("Konflikt merge/rebase podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
            self._send_json(
                409,
                {
                    "status": "conflict",
                    "is_conflict": True,
                    "ticket": ticket,
                    "conflicted_files": e.conflicted_files,
                    "message": str(e),
                },
            )
        except RuntimeError as e:
            if isinstance(e, SignoffError) and e.reason == "worktree_permission_denied":
                logger.warning("Brak uprawnień do worktree podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
                self._send_json(403, {"status": "error", "is_conflict": False, "reason": "worktree_permission_denied", "ticket": ticket, "message": str(e)})
                return
            # AGP-036: błąd inny niż konflikt rebase — `signoff_error_response` z przyczyną, bez `is_conflict`.
            reason = e.reason if isinstance(e, SignoffError) else SIGNOFF_GENERIC_REASON
            logger.warning("Odbiór zadania %s w %s nie powiódł się (%s): %s", ticket, repo_id, reason, e)
            self._send_json(409, {"status": "error", "is_conflict": False, "reason": reason, "ticket": ticket, "message": str(e)})
        except FileNotFoundError as e:
            logger.warning("Nie znaleziono pliku zadania %s w %s: %s", ticket, repo_id, e)
            self._send_json(404, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd podczas realizacji odbioru zadania %s w %s: %s", ticket, repo_id, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _launch_mode(self, body: dict[str, Any], ai_tool: str, cfg: dict[str, Any], ticket: str = "") -> str | None:
        """Tryb startu (D-19): z ciała tylko z listy trybów narzędzia i różny od `bypassPermissions`, brak ⇒ z pliku.

        Inny tryb z ciała ⇒ 400 `invalid_mode` (agent nie startuje) i wynik `None`.
        """
        requested = body.get("mode") or body.get("agent_mode")
        if requested is None or requested == "":
            return str(cfg.get("agent_mode") or "")
        allowed = [m["value"] for m in tool_capabilities(ai_tool)["modes"] if m["value"] != BYPASS_PERMISSIONS_MODE]
        if isinstance(requested, str) and requested in allowed:
            return requested
        log_refusal(self, 400, REASON_INVALID_MODE)
        error = {
            "status": "error", "reason": REASON_INVALID_MODE,
            "message": f"Tryb spoza listy dozwolonych dla {ai_tool} (dozwolone z GUI: {', '.join(allowed)}).",
        }
        self._send_json(400, {**error, "ticket": ticket} if ticket else error)
        return None

    def _handle_launch_planner(self, repo_id: str) -> None:
        """Obsługuje POST /api/tasks/{repo_id}/launch-planner (Planista claude w karcie Herdr planner, AGP-045)."""
        body = self._read_json_body()
        ticket = body.get("ticket", "")
        feature_description = body.get("feature_description", "")
        cfg = get_merged_config(resolve_apcfg_path(self.repo_root, "agentpulse.json"))
        ai_tool = "claude"
        mode = self._launch_mode(body, ai_tool, cfg)
        if mode is None:
            return
        claude_modes = {
            val for m in tool_capabilities(ai_tool)["modes"] for val in (m["value"], m["flag"])
        }
        if mode and mode not in claude_modes:
            mode = ""
        sandbox = bool(body.get("sandbox", cfg.get("sandbox", False)))
        skip_permissions = bool(cfg.get("skip_permissions", False))

        repo_path = self._resolve_repo_path(repo_id)
        repo_name = repo_path.name if repo_path else repo_id
        repo_key = ""
        if repo_path and (repo_path / "scripts" / "hooks" / "gates.conf").is_file():
            try:
                for line in (repo_path / "scripts" / "hooks" / "gates.conf").read_text(encoding="utf-8").splitlines():
                    if line.startswith("SET@@KEY@@"):
                        repo_key = line.split("@@")[2].strip()
                        break
            except Exception:
                pass

        try:
            result = launch_planner_cli(
                ticket=ticket,
                feature_description=feature_description,
                ai_tool=ai_tool,
                model="",
                mode=mode,
                effort="",
                interactive=True,
                sandbox=sandbox,
                skip_permissions=skip_permissions,
                repo_name=repo_name,
                repo_key=repo_key,
                target_repo_path=repo_path,
            )
            self._send_json(200, result)
        except PlannerBusyError as e:
            logger.warning("launch-planner dla %s -> 409 (%s): %s", repo_id, e.reason, e)
            self._send_json(409, {"status": "error", "reason": e.reason, "message": str(e), "saved_to": e.saved_to})
        except PlannerTerminalUnavailableError as e:
            logger.warning("launch-planner dla %s -> 503 (%s): %s", repo_id, e.reason, e)
            self._send_json(503, {"status": "error", "reason": e.reason, "message": str(e)})
        except RuntimeError as e:
            logger.warning("Błąd walidacji launch-planner dla %s: %s", repo_id, e)
            self._send_json(400, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd uruchamiania Planera CLI: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_launch_agent(self, repo_id: str, ticket: str) -> None:
        """Obsługuje POST /api/tasks/{repo_id}/{ticket}/launch-agent."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return

        body = self._read_json_body()
        role = body.get("role", "")
        cfg = get_merged_config(resolve_apcfg_path(self.repo_root, "agentpulse.json"))
        ai_tool = resolve_cli_tool(body.get("ai_tool", ""), cfg)
        use_worktree = bool(body.get("use_worktree", True))
        model = body.get("model") or cfg.get("default_model", "")
        mode = self._launch_mode(body, ai_tool, cfg, ticket=ticket)
        if mode is None:
            return
        effort = body.get("effort") or cfg.get("effort", "")
        interactive = bool(body.get("interactive", cfg.get("interactive", True)))
        sandbox = bool(body.get("sandbox", cfg.get("sandbox", False)))
        skip_permissions = bool(cfg.get("skip_permissions", False))

        block = self._ai_switch_service().launch_block_message()
        if block:
            logger.warning("launch-agent %s w %s -> 409 (%s): %s", ticket, repo_id, PENDING_REASON, block)
            self._send_json(409, {"status": "error", "message": block, "is_blocked": True, "reason": PENDING_REASON, "ticket": ticket})
            return

        try:
            result = launch_agent_cli(
                repo_path,
                ticket,
                role=role,
                ai_tool=ai_tool,
                model=model,
                mode=mode,
                effort=effort,
                interactive=interactive,
                sandbox=sandbox,
                skip_permissions=skip_permissions,
                use_worktree=use_worktree,
            )
            result["rescan_ok"] = self._rescan_repo_now(repo_path)
            self._send_json(200, result)
        except WorktreePermissionError as e:
            logger.warning("launch-agent %s w %s -> 403 (worktree_permission_denied): %s", ticket, repo_id, e)
            self._send_json(
                403,
                {
                    "status": "error",
                    "message": str(e),
                    "is_blocked": True,
                    "reason": "worktree_permission_denied",
                    "ticket": ticket,
                },
            )
        except PermissionError as e:
            logger.warning("launch-agent %s w %s -> 403 (PermissionError): %s", ticket, repo_id, e)
            hint_path = str(getattr(e, "filename", None) or repo_path)
            msg = f"Brak uprawnień do zapisu ({e}). Napraw uprawnienia poleceniem: docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {hint_path}"
            self._send_json(
                403,
                {
                    "status": "error",
                    "message": msg,
                    "is_blocked": True,
                    "reason": "worktree_permission_denied",
                    "ticket": ticket,
                },
            )
        except TaskBlockedError as e:
            logger.warning("launch-agent %s w %s -> 409 (%s): %s", ticket, repo_id, e.reason, e)
            self._send_json(409, {"status": "error", "message": str(e), "is_blocked": True, "reason": e.reason, "ticket": ticket})
        except TerminalUnavailableError as e:
            logger.warning("launch-agent %s w %s -> 503 (%s): %s", ticket, repo_id, e.reason, e)
            self._send_json(503, {"status": "error", "message": str(e), "reason": e.reason, "ticket": ticket, "rollback": e.rollback})
        except RuntimeError as e:
            err_msg = str(e)
            if "zablokowan" in err_msg.lower() or "cykl" in err_msg.lower() or "konflikt" in err_msg.lower():
                self._send_json(409, {"status": "error", "message": err_msg, "is_blocked": True})
            else:
                logger.warning("Błąd walidacji launch-agent dla %s w %s: %s", ticket, repo_id, e)
                self._send_json(400, {"status": "error", "message": err_msg})
        except FileNotFoundError as e:
            logger.warning("Nie znaleziono repozytorium lub zadania %s w %s: %s", ticket, repo_id, e)
            self._send_json(404, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd uruchamiania Agenta CLI: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_cleanup_worktree(self, repo_id: str, ticket: str) -> None:
        """Obsługuje POST /api/tasks/{repo_id}/{ticket}/cleanup-worktree."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return

        qa_supervisor = getattr(self.server, "qa_supervisor", None)
        if qa_supervisor is not None and qa_supervisor.is_active(repo_path.name, ticket):
            self._send_json(409, {
                "status": "error", "reason": "qa_in_progress",
                "message": f"Recenzja QA zadania {ticket} trwa — poczekaj na werdykt przed sprzątaniem worktree.",
            })
            return

        try:
            result = cleanup_task_worktree(repo_path, ticket, terminal=ProcessCleaningTerminalPort(HerdrTaskTerminalPort()))
            result["rescan_ok"] = self._rescan_repo_now(repo_path)
            self._send_json(200, result)
        except RuntimeError as e:
            logger.warning("Błąd czyszczenia worktree dla %s w %s: %s", ticket, repo_id, e)
            self._send_json(409, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd czyszczenia worktree: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_task_verify(self, repo_id: str, ticket: str) -> None:
        """Obsługuje POST /api/tasks/{repo_id}/{ticket}/verify: deleguje do `QASupervisor` (D-09, D-16, AGP-092)."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return
        qa_supervisor = getattr(self.server, "qa_supervisor", None)
        if qa_supervisor is None:
            self._send_json(503, {"status": "error", "message": "Nadzór QA jest niedostępny.", "ticket": ticket})
            return
        force = bool(self._read_json_body().get("force", False))
        try:
            res = qa_supervisor.request(repo_path, ticket, force=force)
        except Exception as e:
            logger.exception("Błąd żądania weryfikacji QA zadania %s w %s: %s", ticket, repo_id, e)
            self._send_json(500, {"status": "error", "message": str(e), "ticket": ticket})
            return
        if res.accepted:
            self._send_json(202, {"status": "accepted", "ticket": ticket, "state": res.state, "attempt": res.attempt})
        elif res.reason in ("not_found", "no_reviewer"):
            self._send_json(404 if res.reason == "not_found" else 400, {"status": "error", "message": res.message})
        else:
            self._send_json(409, {"status": "rejected", "ticket": ticket, "reason": res.reason, "state": res.state, "message": res.message})

    def _handle_conflicts_api(self, repo_id: str, ticket: str, action: str | None, method: str) -> None:
        """Obsługuje żądania REST do /api/tasks/{repo_id}/{ticket}/conflicts/* (AGP-085)."""
        repo_path = self._resolve_repo_path(repo_id)
        if not repo_path:
            self._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
            return
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        body = self._read_json_body() if method == "POST" else None
        try:
            status_code, data = handle_conflicts_api(
                repo_id=repo_id,
                ticket=ticket,
                action=action,
                method=method,
                query=query,
                body=body,
                main_repo=repo_path,
            )
            self._send_json(status_code, data)
        except Exception as e:
            logger.exception("Błąd w obsłudze konfliktów dla %s/%s (%s): %s", repo_id, ticket, action, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _resolve_project_or_repo(self, repo_id: str) -> tuple[Path | None, str | None]:
        """Rozwiązuje identyfikator projektu (produktu albo repozytorium) do ścieżki i nazwy (AGP-073)."""
        repo_path = self._resolve_repo_path(repo_id)
        if repo_path:
            return repo_path, repo_path.name
        from src.product_registry import product_for_label
        prod = product_for_label(repo_id)
        if prod:
            return None, prod.id
        return None, None

    def _handle_list_ideas(self, repo_id: str) -> None:
        """Obsługuje GET /api/ideas/{repo_id} (AGP-065, AGP-073)."""
        repo_path, proj_name = self._resolve_project_or_repo(repo_id)
        if not proj_name:
            self._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
            return
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(self.path).query))
        target_repo = query.get("target_repo") or query.get("repo")
        try:
            ideas = list_ideas(proj_name, repo_path=repo_path, target_repo=target_repo)
            self._send_json(200, {"status": "ok", "repo": proj_name, "project": proj_name, "ideas": ideas})
        except Exception as e:
            logger.exception("Błąd listowania pomysłów dla %s: %s", proj_name, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_save_idea(self, repo_id: str) -> None:
        """Obsługuje POST /api/ideas/{repo_id} (AGP-065, AGP-073)."""
        repo_path, proj_name = self._resolve_project_or_repo(repo_id)
        if not proj_name:
            self._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
            return
        body = self._read_json_body()
        title = body.get("title", "")
        content = body.get("content", "")
        idea_id = body.get("idea_id", None)
        status = body.get("status", None)
        tickets = body.get("tickets", None)
        target_repo = body.get("target_repo") or body.get("repo")

        if not (title.strip() and content.strip()):
            self._send_json(400, {"status": "error", "message": "Wymagany jest tytuł i treść pomysłu."})
            return

        try:
            saved = save_idea(
                proj_name, title=title, content=content, idea_id=idea_id, status=status,
                tickets=tickets, target_repo=target_repo, project_name=proj_name,
            )
            self._send_json(200, {"status": "ok", "repo": proj_name, "project": proj_name, "idea": saved})
        except ValueError as e:
            self._send_json(400, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd zapisu pomysłu dla %s: %s", proj_name, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_update_idea_status(self, repo_id: str, idea_id: str) -> None:
        """Obsługuje POST /api/ideas/{repo_id}/{idea_id}/status (AGP-065, AGP-073)."""
        repo_path, proj_name = self._resolve_project_or_repo(repo_id)
        if not proj_name:
            self._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
            return
        body = self._read_json_body()
        status = body.get("status", "")
        tickets = body.get("tickets", None)
        if not status:
            self._send_json(400, {"status": "error", "message": "Pole 'status' jest wymagane."})
            return
        try:
            updated = update_idea_status(proj_name, idea_id, status=status, tickets=tickets)
            self._send_json(200, {"status": "ok", "repo": proj_name, "project": proj_name, "idea": updated})
        except PermissionError as e:
            self._send_json(403, {"status": "error", "message": str(e)})
        except ValueError as e:
            self._send_json(400, {"status": "error", "message": str(e)})
        except FileNotFoundError as e:
            self._send_json(404, {"status": "error", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd aktualizacji statusu pomysłu %s dla %s: %s", idea_id, proj_name, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_delete_idea(self, repo_id: str, idea_id: str) -> None:
        """Obsługuje DELETE /api/ideas/{repo_id}/{idea_id} (AGP-065, AGP-073)."""
        repo_path, proj_name = self._resolve_project_or_repo(repo_id)
        if not proj_name:
            self._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
            return
        try:
            deleted = delete_idea(proj_name, idea_id)
            if deleted:
                self._send_json(200, {"status": "ok", "message": f"Pomysł '{idea_id}' został usunięty."})
            else:
                self._send_json(404, {"status": "error", "message": f"Nie znaleziono pomysłu '{idea_id}'."})
        except Exception as e:
            logger.exception("Błąd usuwania pomysłu %s dla %s: %s", idea_id, proj_name, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _reject_invalid_repo_id(self, repo_id: str) -> bool:
        """R16 (D-19): nazwa po `unquote` z separatorem albo `..` ⇒ 404 `invalid_repo_id`; True = odmowa wysłana."""
        if is_valid_repo_id(repo_id):
            return False
        log_refusal(self, 404, REASON_INVALID_REPO_ID)
        self._send_json(404, {
            "status": "error", "reason": REASON_INVALID_REPO_ID,
            "message": "Niepoprawny identyfikator repozytorium (dozwolone litery, cyfry, '.', '_', '-', bez '..').",
        })
        return True

    def _handle_repo_archive(self, repo_id: str) -> None:
        """Obsługuje POST /api/repos/{repo_id}/archive (AGP-077)."""
        if self._reject_invalid_repo_id(repo_id):
            return
        from urllib.parse import parse_qs, urlsplit
        from src.archive_api import archive_repository, ArchivePreconditionsError

        query = parse_qs(urlsplit(self.path).query)
        dry_run_str = query.get("dry_run", ["false"])[0].lower()
        dry_run = dry_run_str in ("true", "1", "yes")

        body = self._read_json_body()
        if "dry_run" in body:
            dry_run = bool(body["dry_run"])
        reason = body.get("reason") or query.get("reason", ["zarchiwizowany"])[0]

        ws_root = self.repo_root.parent if self.repo_root else None
        db_path = self.db_path or (getattr(self, "db_conn", None))
        try:
            result = archive_repository(
                repo_name=repo_id,
                workspace_root=ws_root,
                dry_run=dry_run,
                reason=reason,
                db=db_path,
            )
            self._send_json(200, result)
        except FileNotFoundError as e:
            self._send_json(404, {"status": "error", "reason": "repo_not_found", "message": str(e)})
        except ArchivePreconditionsError as e:
            self._send_json(409, {
                "status": "error",
                "reason": "archive_preconditions_failed",
                "message": "Nie spełniono warunków wstępnych archiwizacji repozytorium.",
                "blockers": e.blockers,
            })
        except FileExistsError as e:
            self._send_json(409, {"status": "error", "reason": "archive_destination_exists", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd archiwizacji repozytorium %s: %s", repo_id, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_repo_restore(self, repo_id: str) -> None:
        """Obsługuje POST /api/repos/{repo_id}/restore (AGP-077)."""
        if self._reject_invalid_repo_id(repo_id):
            return
        from src.archive_api import restore_repository

        ws_root = self.repo_root.parent if self.repo_root else None
        try:
            result = restore_repository(
                repo_name=repo_id,
                workspace_root=ws_root,
            )
            self._send_json(200, result)
        except FileNotFoundError as e:
            self._send_json(404, {"status": "error", "reason": "repo_not_found_in_archive", "message": str(e)})
        except FileExistsError as e:
            self._send_json(409, {"status": "error", "reason": "repo_already_exists", "message": str(e)})
        except Exception as e:
            logger.exception("Błąd przywracania repozytorium %s: %s", repo_id, e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_pulse(self) -> None:
        """Obsługuje endpoint GET /api/pulse zwracający status, timestamp, summary, repositories."""
        conn = None
        should_close = False
        try:
            if self.db_path:
                conn = open_db(self.db_path)
                should_close = True
            elif self.db_conn:
                conn = self.db_conn
            else:
                actual_db_path = self.repo_root / "agentpulse.db"
                conn = open_db(actual_db_path)
                should_close = True
                init_schema(conn)
                scan_and_save(self.repo_root, conn)

            # Generowanie danych odpowiedzi: status, timestamp, version, summary, repositories
            payload = build_pulse_payload(conn, version=__version__)
            drop_missing_repositories(payload)

            # AGP-074: tryb repozytorium z tej samej reguły co limit i blokada kolizji w launcherze
            control = load_control()
            # AGP-079: jedno zdjęcie kart Herdr na żądanie dla `agent_slots` (Herdr niedostępny ⇒ null)
            slot_workers = slot_workers_snapshot()
            # Wzbogacenie zadań o rolę agenta z pamięci skanu (odczyt pliku tylko przy zimnej pamięci)
            for r in payload.get("repositories", []):
                r["execution_mode"] = execution_mode_from_config(effective_repo_config(control, r.get("name", "")))
                r["agent_slots"] = agent_slots(r["path"], control, slot_workers)
                repo_dir = Path(r.get("path", ""))
                r["scan_warnings"] = peek_scan_warnings(repo_dir) if r.get("path") else []
                cached_tasks = peek_cached_tasks(repo_dir) if r.get("path") else None
                roles_by_ticket = {ct["ticket"]: ct["role"] for ct in cached_tasks if "role" in ct} if cached_tasks else {}
                pipeline_by_ticket = {ct["ticket"]: ct for ct in cached_tasks} if cached_tasks else {}
                qa_supervisor = getattr(self.server, "qa_supervisor", None)
                qa_dispatch = qa_supervisor.snapshot(repo_dir.name) if qa_supervisor is not None and r.get("path") else {}
                for t in r.get("tasks", []):
                    cached_task = pipeline_by_ticket.get(t["ticket"], {})
                    for key in PIPELINE_TASK_FIELDS:
                        if key in cached_task and key not in t:
                            t[key] = cached_task[key]
                    if t.get("verifier_role"):
                        t["qa_dispatch"] = qa_dispatch.get(t["ticket"])
                    if "role" not in t:
                        if t["ticket"] in roles_by_ticket:
                            t["role"] = roles_by_ticket[t["ticket"]]
                        else:
                            task_file = repo_dir / "docs" / "tasks" / f"{t['ticket']}.md"
                            if task_file.is_file():
                                t["role"] = extract_task_role(
                                    task_file.read_text(encoding="utf-8"), t.get("allowed_paths", [])
                                )
                            else:
                                t["role"] = "architect-planner"

            # AGP-067: nakładka zależności między repozytoriami (nadpisuje is_blocked, blocked_by, has_dependency_cycle, dependency_warnings i dokłada blocked_by_repo)
            tasks_by_repo = {r.get("name", ""): r.get("tasks", []) for r in payload.get("repositories", [])}
            apply_cross_repo_overlay(tasks_by_repo)
            for r in payload.get("repositories", []):
                for t in r.get("tasks", []):
                    t.setdefault("blocked_by_repo", {})

            all_tasks = [t for r in payload.get("repositories", []) for t in r.get("tasks", [])]
            if "summary" in payload:
                # Liczniki jak przed AGP-028: FENCED + praca agentów, bez czekających na odbiór (READY_FOR_REVIEW)
                working_statuses = {"FENCED"} | (ACTIVE_STATUSES - {"READY_FOR_REVIEW"})
                payload["summary"]["active_fences"] = sum(
                    1 for t in all_tasks if t.get("status") in working_statuses
                )
                payload["summary"]["open_tasks"] = sum(
                    1 for t in all_tasks
                    if t.get("status") in ("NEED_FENCE", "OPEN", "DRAFT") or t.get("status") in working_statuses
                )

            guard = getattr(self.server, "runtime_guard", None)
            payload["runtime_health"] = guard.snapshot() if guard is not None else None
            self._send_pulse_body(payload)
        except Exception as e:
            logger.exception("Błąd podczas generowania odpowiedzi GET /api/pulse")
            err_body = json.dumps(
                {
                    "status": "error",
                    "timestamp": "",
                    "summary": {},
                    "repositories": [],
                    "message": str(e),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err_body)))
            self.end_headers()
            self.wfile.write(err_body)
        finally:
            if should_close and conn is not None:
                conn.close()

    def _send_pulse_body(self, payload: dict[str, Any]) -> None:
        """200 z treścią i `ETag` albo `304` bez treści, gdy `If-None-Match` wskazuje bieżący stan (AGP-064)."""
        etag = compute_pulse_etag(payload)
        if etag_matches(self.headers.get("If-None-Match"), etag):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            return
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("ETag", etag)
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _handle_get_config(self) -> None:
        """Obsługuje GET /api/config."""
        config_file = resolve_apcfg_path(self.repo_root, "agentpulse.json")
        cfg = get_merged_config(config_file)
        # AGP-056: `git_identity` — bieżąca tożsamość gita procesu (tylko do odczytu, poza `config`, więc nie wraca w POST).
        self._send_json(200, {"status": "ok", "config": cfg, "git_identity": read_global_git_identity(self.repo_root)})

    def _reject_unknown_config_keys(self, body: Any) -> bool:
        """D-19: klucz spoza `CONFIG_WRITABLE_KEYS` ⇒ 400 `invalid_config_key` z nazwami kluczy, plik bez zmian."""
        unknown = sorted(str(key) for key in body if key not in CONFIG_WRITABLE_KEYS) if isinstance(body, dict) else []
        if not unknown:
            return False
        log_refusal(self, 400, REASON_INVALID_CONFIG_KEY)
        self._send_json(400, {
            "status": "error", "reason": REASON_INVALID_CONFIG_KEY,
            "message": f"Klucze spoza listy zapisywalnych ustawień: {', '.join(unknown)}.",
        })
        return True

    def _handle_save_config(self) -> None:
        """Obsługuje POST /api/config."""
        body = self._read_json_body()
        if self._reject_unknown_config_keys(body):
            return
        config_file = resolve_apcfg_path(self.repo_root, "agentpulse.json")
        try:
            previous = get_merged_config(config_file)
            # AGP-037: tryb i effort muszą być obsługiwane przez narzędzie, które będzie wybrane po zapisie.
            effective = {**previous, **body}
            invalid = validate_tool_settings(str(effective.get("default_ai_tool") or ""), effective.get("agent_mode"), effective.get("effort"))
            invalid = invalid or validate_git_identity(body) or validate_guard_config(body, previous)
            if invalid:
                self._send_json(400, {"status": "error", "message": invalid})
                return
            # AGP-056: tożsamość zapisywana bez skrajnych spacji niezależnie od klienta API.
            body = {k: (v.strip() if k in GIT_IDENTITY_KEYS and isinstance(v, str) else v) for k, v in body.items()}
            saved = save_config(body, config_path=config_file)
            # AGP-035: zmiana narzędzia/modelu ⇒ przełączenie całego systemu (od razu albo po zakończeniu workerów).
            switch = self._ai_switch_service().on_config_saved(previous, saved)
            # AGP-056 (C): tożsamość działa od razu (bez restartu kontenera); błąd gita nie cofa zapisu pliku.
            identity = apply_global_git_identity(self.repo_root, body)
            message = "Konfiguracja została pomyślnie zapisana."
            if switch.get("message"):
                message += f" {switch['message']}"
            if identity["warning"]:
                message += f" Ostrzeżenie: nie udało się ustawić tożsamości gita ({identity['warning']})."
            self._send_json(200, {
                "status": "ok", "config": saved, "ai_switch": switch, "message": message,
                "git_identity": identity["git_identity"], "git_identity_applied": identity["applied"],
                "git_identity_warning": identity["warning"],
            })
        except Exception as e:
            logger.exception("Błąd zapisu konfiguracji: %s", e)
            self._send_json(500, {"status": "error", "message": str(e)})

    def _handle_get_available_models(self) -> None:
        """Obsługuje GET /api/models/available oraz POST /api/models/available."""
        tool = ""
        if "?" in self.path:
            query_part = self.path.split("?", 1)[1]
            for param in query_part.split("&"):
                if param.startswith("tool="):
                    tool = param.split("=", 1)[1]
        if not tool and self.command == "POST":
            body = self._read_json_body()
            tool = body.get("tool") or body.get("ai_tool") or ""
        cfg = get_merged_config(resolve_apcfg_path(self.repo_root, "agentpulse.json"))
        if not tool:
            tool = cfg.get("default_ai_tool", "agy")

        try:
            tool = str(tool).strip().lower()
            if tool not in SUPPORTED_TOOLS:
                tool = str(cfg.get("default_ai_tool") or "agy").strip().lower()
            models, source = discover_available_models(tool, cfg.get("extra_models"))
            # AGP-037: możliwości narzędzia (tryby, effort, sandbox) — GUI buduje z nich pola Ustawień i Planera.
            self._send_json(200, {"status": "ok", "cli_tool": tool, "models": models, "source": source, "capabilities": tool_capabilities(tool)})
        except Exception as e:
            logger.exception("Błąd pobierania modeli dla %s: %s", tool, e)
            self._send_json(500, {"status": "error", "message": str(e)})


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: str | Path | None = None,
    db_conn: sqlite3.Connection | None = None,
    web_dir: str | Path | None = None,
    repo_root: Path | None = None,
    daemon: Any = None,
    ai_switch: AiSwitchService | None = None,
) -> HTTPServer:
    """Tworzy instancję serwera HTTP AgentPulse."""

    def handler_factory(*args: Any, **kwargs: Any) -> PulseRequestHandler:
        return PulseRequestHandler(
            *args,
            directory=web_dir,
            db_path=db_path,
            db_conn=db_conn,
            repo_root=repo_root,
            **kwargs,
        )

    server = ThreadingHTTPServer((host, port), handler_factory)
    server.daemon = daemon
    server.ai_switch = ai_switch
    # AGP-092: jeden nadzór QA na proces, tworzony tu (nie leniwie w wątkach HTTP); demon i serwer dzielą instancję.
    agentpulse_cfg = resolve_apcfg_path(repo_root, "agentpulse.json")
    server.qa_supervisor = getattr(daemon, "qa_supervisor", None) or QASupervisor(
        resolve_apcfg_path(repo_root, "qa_dispatch.json"), config_provider=lambda: atomic_read_json(agentpulse_cfg, default={}) or {}
    )
    # AGP-052: po werdykcie QA puls widzi nowy status od razu, bez czekania na BackgroundScanner (do 60 s).
    if db_path:
        server.qa_supervisor.set_verdict_listener(lambda p: rescan_repo_into_db(p, db_path))
    install_request_guard(server, repo_root, agentpulse_cfg)
    init_server_control_state(server)
    server.runtime_guard = RuntimeGuardService(server=server, repo_root=repo_root, db_path=db_path, config_path=agentpulse_cfg)
    return server


def install_request_guard(server: HTTPServer, repo_root: Path | None, config_file: Path) -> None:
    """D-19: sekret instancji, jeden `SessionStore` na serwer i polityka `Host`/`Origin` po związaniu gniazda.

    `public_origin` i `trusted_hosts` czytane raz z `agentpulse.json`; zmiana wymaga restartu serwera.
    """
    cfg = atomic_read_json(config_file, default={}) or {}
    cfg = cfg if isinstance(cfg, dict) else {}
    public_origin = normalize_origin(cfg.get("public_origin"))
    if cfg.get("public_origin") and public_origin is None:
        security_logger.warning("Pominięto niepoprawny public_origin w %s (oczekiwano http(s)://host[:port])", config_file)
    raw_hosts = cfg.get("trusted_hosts")
    trusted_hosts = tuple(h for h in raw_hosts if isinstance(h, str)) if isinstance(raw_hosts, list) else ()
    server.instance_token = load_or_create_token(resolve_apcfg_path(repo_root, INSTANCE_TOKEN_FILE))
    server.session_store = SessionStore()
    server.guard_policy = build_policy(server.server_address[1], public_origin, trusted_hosts)


def resolve_listen_address(host: str | None, port: int | None, config: dict[str, Any]) -> tuple[str, int, str]:
    """Adres nasłuchu: jawne `--host`/`--port` (CLI) > `agentpulse.json` > domyślne; zwraca (host, port, źródło) — AGP-036."""
    if host:
        actual_host, src_host = host, "cli"
    elif config.get("host"):
        actual_host, src_host = str(config["host"]), "config"
    else:
        actual_host, src_host = DEFAULT_HOST, "default"
    if port is not None:
        actual_port, src_port = int(port), "cli"
    elif config.get("port") is not None:
        actual_port, src_port = int(config["port"]), "config"
    else:
        actual_port, src_port = DEFAULT_PORT, "default"
    sources = [src_host] if src_host == src_port else [f"host={src_host}", f"port={src_port}"]
    return actual_host, actual_port, ", ".join(sources)


def run_server(
    host: str | None = None,
    port: int | None = None,
    db_path: Path | None = None,
    web_dir: Path | None = None,
    repos: list[str] | None = None,
    discover: list[str] | None = None,
    config_path: Path | None = None,
    scan_interval: float | None = None,
) -> int:
    """Uruchamia serwer HTTP z obsługą wielu repozytoriów i cyklicznego skanera."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    repo_root = Path.cwd()

    # 1. Wczytanie konfiguracji i ustalenie listy repozytoriów
    config = load_config(config_path)
    target_repos = resolve_target_repositories(
        repos=repos,
        discover=discover,
        config=config,
        default_root=repo_root,
    )

    def repos_provider() -> list[Path]:
        # AGP-066: lista liczona w każdym cyklu — nowe repozytorium widoczne bez restartu.
        return monitored_repos(repos=repos, discover=discover, config=config, default_root=repo_root)

    actual_db_path = db_path or resolve_apcfg_path(repo_root, "agentpulse.db")
    conn = open_db(actual_db_path)
    init_schema(conn)
    conn.close()

    # 2. Konfiguracja wątków tła i natychmiastowe otwarcie gniazda nasłuchu HTTP przed wstępnym skanem
    interval = scan_interval if scan_interval is not None else float(config.get("scan_interval_seconds", DEFAULT_INTERVAL_SECONDS))
    daemon_control_path = resolve_apcfg_path(repo_root, "daemon_control.json")
    ai_switch = AiSwitchService(repo_root)
    server_holder: list[Any] = [None]
    daemon_thread = TaskDaemon(
        target_repos=target_repos,
        repos_provider=repos_provider,
        control_file=daemon_control_path,
        config_file=config_path or resolve_apcfg_path(repo_root, "agentpulse.json"),
        ai_switch=ai_switch,
        reload_pending=lambda: bool(getattr(server_holder[0], "reload_pending", False)),
        activity_source=lambda: is_server_active(server_holder[0]),
    )
    scanner_thread = (
        BackgroundScanner(
            db_path=actual_db_path,
            target_repos=target_repos,
            interval_seconds=interval,
            repos_provider=repos_provider,
            activity_mode_provider=daemon_thread.current_activity_mode,
        )
        if interval > 0
        else None
    )

    actual_host, actual_port_cfg, address_source = resolve_listen_address(host, port, config)
    server = create_server(
        actual_host,
        actual_port_cfg,
        db_path=actual_db_path,
        web_dir=web_dir,
        repo_root=repo_root,
        daemon=daemon_thread,
        ai_switch=ai_switch,
    )
    server_holder[0] = server
    if not hasattr(server, "started_at"):
        init_server_control_state(server)
    server.scanner_thread = scanner_thread
    bound_port = server.server_address[1]
    logger.info(
        "Uruchomiono serwer AgentPulse na http://%s:%d (źródło adresu: %s; REST API: /api/pulse, Repozytoriów: %d)",
        actual_host,
        bound_port,
        address_source,
        len(target_repos),
    )

    def _run_initial_scan() -> None:
        logger.info("Rozpoczynanie wstępnego skanu %d repozytoriów w tle...", len(target_repos))
        scan_conn = None
        try:
            scan_conn = open_db(actual_db_path)
            scan_multiple_repositories(target_repos, scan_conn)
            prune_unmonitored_repositories(scan_conn, target_repos)
        except Exception as exc:
            logger.warning("Błąd podczas wstępnego skanu repozytoriów: %s", exc)
        finally:
            if scan_conn is not None:
                scan_conn.close()

    initial_scan_thread = threading.Thread(target=_run_initial_scan, daemon=True, name="InitialRepoScan")
    server.initial_scan_thread = initial_scan_thread
    initial_scan_thread.start()
    if scanner_thread:
        scanner_thread.start()
    daemon_thread.start()
    herdr_supervisor.start_herdr_runtime_in_background()
    guard = getattr(server, "runtime_guard", None)
    if guard is not None:
        guard.start()

    reload_requested = False
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Zamykanie serwera AgentPulse...")
    finally:
        reload_requested = bool(getattr(server, "reload_pending", False))
        if reload_requested:
            drain_before_reload(server)
        if guard is not None:
            guard.stop()
        if scanner_thread:
            scanner_thread.stop()
            if scanner_thread.is_alive():
                scanner_thread.join(timeout=2.0)
        if daemon_thread:
            daemon_thread.stop()
            if daemon_thread.is_alive():
                daemon_thread.join(timeout=2.0)
        if initial_scan_thread.is_alive():
            initial_scan_thread.join(timeout=0.5)
        server.server_close()
    return RELOAD_EXIT_CODE if reload_requested else 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Serwer HTTP REST i Dashboard AgentPulse")
    parser.add_argument("--host", default=None, help="Adres nasłuchu; wygrywa z agentpulse.json (domyślnie 127.0.0.1)")
    parser.add_argument("--port", type=int, default=None, help="Port serwera; wygrywa z agentpulse.json (domyślnie 8765)")
    parser.add_argument("--db", type=Path, default=None, help="Ścieżka do bazy SQLite")
    parser.add_argument("--web", type=Path, default=None, help="Katalog zasobów WWW")
    parser.add_argument("--repos", nargs="*", default=None, help="Lista ścieżek do repozytoriów Git")
    parser.add_argument("--discover", nargs="*", default=None, help="Katalogi do automatycznego wykrywania repozytoriów z .git")
    parser.add_argument("--config", type=Path, default=None, help="Ścieżka do pliku konfiguracyjnego agentpulse.json")
    parser.add_argument("--interval", type=float, default=None, help="Interwał cyklicznego skanowania w sekundach")
    args = parser.parse_args()

    sys.exit(
        run_server(
            host=args.host,
            port=args.port,
            db_path=args.db,
            web_dir=args.web,
            repos=args.repos,
            discover=args.discover,
            config_path=args.config,
            scan_interval=args.interval,
        )
    )
