"""Lekki serwer HTTP REST AgentPulse wystawiający endpoint GET /api/pulse oraz zasoby statyczne.

Cienka fasada i kompozytor delegujący implementację tras oraz wątków tła do podpakietu `src/api/server/` (AGP-054),
zgodny z decyzją D-01 (zero zewnętrznych zależności, czysty Python) oraz kontraktem `contracts/pulse-api.json` (D-03).
"""
from __future__ import annotations

import argparse
import functools
import json
import logging
import sqlite3
import sys
from http.server import HTTPServer, SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

# Zapewnienie dostępności głównego katalogu repozytorium w sys.path przy bezpośrednim wywołaniu python src/server.py
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

# Bezpieczne kodowanie konsoli UTF-8 w środowisku Windows (np. cp1252)
for _stream in (sys.stdout, sys.stderr):
    if _stream and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from src import herdr_supervisor  # noqa: E402, F401
from src.__version__ import __version__  # noqa: E402
from src.adapters.instance_token import load_or_create_token  # noqa: E402
from src.ai_switch import AiSwitchService  # noqa: E402
from src.api.processes_api import handle_processes  # noqa: E402
from src.api.runtime_guard import GUARD_CLEANUP_ORPHANS_PATH, RuntimeGuardService, handle_cleanup_orphans  # noqa: E402
from src.api.server.background_scanner import (  # noqa: E402, F401
    BackgroundScanner, create_daemon, init_database_file, run_initial_scan, start_background_workers, stop_background_workers,
)
from src.api.server.config_routes import (  # noqa: E402, F401
    CONFIG_WRITABLE_KEYS, DEFAULT_CONFIG, DEFAULT_HOST, DEFAULT_INTERVAL_SECONDS, DEFAULT_PORT,
    INSTANCE_TOKEN_FILE, REASON_INVALID_CONFIG_KEY, get_merged_config, handle_config, handle_models,
    load_config, rescan_repo_into_db, resolve_listen_address, resolve_repo_path, resolve_target_repositories,
    save_config,
)
from src.api.server.daemon_ai_routes import (  # noqa: E402, F401
    SUPERVISOR_RESET_PATH, handle_ai_switch, handle_daemon, handle_supervisor_reset, handle_supervisor_reset_route,
)
from src.api.server.ideas_repos_routes import (  # noqa: E402, F401
    REASON_INVALID_REPO_ID, handle_ideas, handle_repo_archive, handle_repo_restore, handle_repos,
)
from src.api.server.launch_routes import BYPASS_PERMISSIONS_MODE, REASON_INVALID_MODE, handle_launch  # noqa: E402, F401
from src.api.server.pulse_routes import (  # noqa: E402, F401
    PIPELINE_TASK_FIELDS, PULSE_ETAG_VOLATILE_KEYS, compute_pulse_etag, drop_missing_repositories,
    etag_matches, handle_pulse, send_pulse_body,
)
from src.api.server.task_routes import SIGNOFF_GENERIC_REASON, handle_get_signoff_progress, handle_tasks  # noqa: E402, F401
from src.api.server.terminal_routes import _deliver_human_answer, handle_terminal  # noqa: E402, F401
from src.api.server_control import (  # noqa: E402
    handle_server_control_post, handle_server_restarts, init_server_control_state, reject_if_reload_pending,
)
from src.api.session_api import (  # noqa: E402
    bearer_matches, handle_login, handle_logout, log_refusal, session_id_from_cookie,
)
from src.api.merge_gate.routes import handle_merge_gate, install_merge_gate  # noqa: E402
from src.api.supervisor.review_events import install_review_events  # noqa: E402
from src.api.supervisor.routes import handle_supervisor  # noqa: E402
from src.daemon import TaskDaemon  # noqa: E402
from src.domain.request_guard import (  # noqa: E402
    SESSION_PATH, STATUS_PREFLIGHT, GuardRequest, build_policy, check_request, normalize_origin,
)
from src.domain.server_reload import (  # noqa: E402
    RELOAD_EXIT_CODE, SERVER_RELOAD_PATH, SERVER_RESTARTS_ACK_PATH, SERVER_RESTARTS_PATH,
)
from src.domain.sessions import SessionStore  # noqa: E402
from src.io_utils import atomic_read_json, resolve_apcfg_path  # noqa: E402, F401
from src.product_api import handle_products_api  # noqa: E402
from src.qa_supervisor import QASupervisor  # noqa: E402
from src.scan_cache import compute_repo_fingerprint, invalidate as invalidate_scan_cache  # noqa: E402, F401
from src.scanner import scan_and_save, scan_multiple_repositories  # noqa: E402, F401
from src.task_manager import launch_agent_cli, launch_planner_cli, signoff_task  # noqa: E402, F401
from src.terminal_bridge import (  # noqa: E402, F401
    create_terminal_tab, get_active_agents_list, handle_websocket, is_herdr_available,
)
from src.workspace_repos import monitored_repos, prune_unmonitored_repositories  # noqa: E402, F401

logger = logging.getLogger("agentpulse.server")
security_logger = logging.getLogger("agentpulse.security")

_GET_DISPATCHERS: tuple[Callable[[Any, str, str], bool], ...] = (
    handle_daemon, handle_ai_switch, handle_config, handle_models, handle_products_api, handle_tasks, handle_ideas,
    handle_supervisor, handle_merge_gate, handle_processes,
)
_POST_BEFORE_REPOS: tuple[Callable[[Any, str, str], bool], ...] = (
    handle_daemon, handle_ai_switch, handle_supervisor_reset_route, handle_config, handle_models, handle_tasks,
    handle_supervisor, handle_merge_gate, handle_processes,
)
_POST_AFTER_REPOS: tuple[Callable[[Any, str, str], bool], ...] = (handle_launch, handle_ideas)


class PulseRequestHandler(SimpleHTTPRequestHandler):
    """Handler zapytań HTTP dla serwera AgentPulse (cienki dyspozytor do `src/api/server/*`)."""

    server_version = f"AgentPulse/{__version__}"

    def __init__(
        self, *args: Any, directory: str | Path | None = None, db_path: str | Path | None = None,
        db_conn: sqlite3.Connection | None = None, repo_root: Path | None = None, **kwargs: Any,
    ) -> None:
        self.db_path = db_path
        self.db_conn = db_conn
        self.repo_root = repo_root or Path.cwd()
        web_dir = Path(directory) if directory else (self.repo_root / "web")
        if not web_dir.exists():
            web_dir.mkdir(parents=True, exist_ok=True)
        super().__init__(*args, directory=str(web_dir), **kwargs)

    _is_web_file_response = False

    def _serve_static_file(self, static_path: str | None = None) -> None:
        """Jedyna wysyłka plików `web/`; znacznik `no-cache` (AGP-190) tylko na czas tej odpowiedzi i tylko na `self`."""
        if static_path is not None:
            self.path = static_path
        self._is_web_file_response = True
        try:
            super().do_GET()
        finally:
            self._is_web_file_response = False

    def end_headers(self) -> None:
        """Pliki `web/` z `Cache-Control: no-cache` (RFC 9111 § 5.2.2.4): przeglądarka sprawdza je przy każdym wczytaniu."""
        if self._is_web_file_response:
            self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def _dispatch_get(self, parsed_path: str) -> bool:
        if self._handle_terminal("GET", parsed_path):
            return True
        return any(route(self, "GET", parsed_path) for route in _GET_DISPATCHERS)

    def do_GET(self) -> None:
        """Obsługuje zapytania GET do REST API oraz plików statycznych."""
        if self._refuse_request():
            return
        parsed_path = self.path.split("?")[0]
        if parsed_path in ("/api/pulse", "/api/pulse/"):
            handle_pulse(self)
            return
        if parsed_path.rstrip("/") == SERVER_RESTARTS_PATH:
            handle_server_restarts(self, self.server)
            return
        if self._dispatch_get(parsed_path):
            return
        self._serve_static_file()

    def _wake_daemon(self) -> None:
        """Budzi demona po przyjętym żądaniu `POST` (AGP-166); brak demona ⇒ brak wywołania."""
        wake = getattr(getattr(self.server, "daemon", None), "wake", None)
        if callable(wake):
            wake()

    def _dispatch_post_exact(self, parsed_path: str) -> bool:
        norm = parsed_path.rstrip("/")
        if norm == SESSION_PATH:
            handle_login(self, self.server.session_store, self.server.instance_token)
            return True
        if norm in (SERVER_RELOAD_PATH, SERVER_RESTARTS_ACK_PATH):
            handle_server_control_post(self, self.server, parsed_path)
            return True
        if norm == GUARD_CLEANUP_ORPHANS_PATH:
            handle_cleanup_orphans(self, self.server)
            return True
        return False

    def _dispatch_post_routes(self, parsed_path: str) -> bool:
        if self._handle_terminal("POST", parsed_path):
            return True
        if any(route(self, "POST", parsed_path) for route in _POST_BEFORE_REPOS):
            return True
        if self._handle_repos("POST", parsed_path):
            return True
        return any(route(self, "POST", parsed_path) for route in _POST_AFTER_REPOS)

    def do_POST(self) -> None:
        """Obsługuje zapytania POST do REST API (signoff, launcher, ideas, config, models, daemon, terminal)."""
        if self._refuse_request():
            return
        parsed_path = self.path.split("?")[0]
        if reject_if_reload_pending(self, self.server, "POST", parsed_path):
            return
        self._wake_daemon()
        if self._dispatch_post_exact(parsed_path) or self._dispatch_post_routes(parsed_path):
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
        if handle_ideas(self, "DELETE", parsed_path):
            return
        self._send_json(404, {"status": "error", "message": f"Nieznany endpoint DELETE: {parsed_path}"})

    def do_OPTIONS(self) -> None:
        """Bez CORS (D-19): 204 bez nagłówków CORS albo 403 `forbidden_host` ze straży."""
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
            method=self.command, path=self.path.split("?", 1)[0],
            host=self.headers.get("Host"), origin=self.headers.get("Origin"),
            content_type=self.headers.get("Content-Type"), content_length=self.headers.get("Content-Length"),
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
                return json.loads(self.rfile.read(content_length).decode("utf-8"))
        except Exception as e:
            logger.warning("Błąd odczytu payloadu JSON: %s", e)
        return {}

    def _resolve_repo_path(self, repo_id: str) -> Path | None:
        return resolve_repo_path(self, repo_id)

    def _ai_switch_service(self) -> AiSwitchService:
        """Przełącznik AI serwera (AGP-035); bez wstrzykniętego — usługa dla `.apcfg` w repo_root."""
        service = getattr(self.server, "ai_switch", None)
        return service if service is not None else AiSwitchService(self.repo_root)

    def _rescan_repo_now(self, repo_path: Path) -> bool:
        """Synchronicznie odświeża stan repozytorium w SQLite, zanim handler odpowie (AGP-064)."""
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

    def _handle_terminal(self, method: str, parsed_path: str) -> bool:
        return handle_terminal(self, method, parsed_path)

    def _handle_repos(self, method: str, parsed_path: str) -> bool:
        return handle_repos(self, method, parsed_path)

    def _handle_repo_archive(self, repo_id: str) -> None:
        handle_repo_archive(self, repo_id)

    def _handle_repo_restore(self, repo_id: str) -> None:
        handle_repo_restore(self, repo_id)

    def _handle_get_signoff_progress(self, repo_id: str, ticket: str) -> None:
        handle_get_signoff_progress(self, repo_id, ticket)

    def _handle_products(self, method: str, parsed_path: str) -> bool:
        return handle_products_api(self, method, parsed_path)


def create_server(
    host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, db_path: str | Path | None = None,
    db_conn: sqlite3.Connection | None = None, web_dir: str | Path | None = None,
    repo_root: Path | None = None, daemon: Any = None, ai_switch: AiSwitchService | None = None,
) -> HTTPServer:
    """Tworzy instancję serwera HTTP AgentPulse."""

    def handler_factory(*args: Any, **kwargs: Any) -> PulseRequestHandler:
        return PulseRequestHandler(*args, directory=web_dir, db_path=db_path, db_conn=db_conn, repo_root=repo_root, **kwargs)

    server = ThreadingHTTPServer((host, port), handler_factory)
    server.daemon = daemon
    server.ai_switch = ai_switch
    agentpulse_cfg = resolve_apcfg_path(repo_root, "agentpulse.json")
    server.qa_supervisor = getattr(daemon, "qa_supervisor", None) or QASupervisor(
        resolve_apcfg_path(repo_root, "qa_dispatch.json"),
        config_provider=lambda: atomic_read_json(agentpulse_cfg, default={}) or {},
    )
    if db_path:
        server.qa_supervisor.set_verdict_listener(lambda p: rescan_repo_into_db(p, db_path))
        install_review_events(server.qa_supervisor, db_path)
    install_request_guard(server, repo_root, agentpulse_cfg)
    init_server_control_state(server)
    install_merge_gate(server, repo_root, db_path, daemon)
    server.runtime_guard = RuntimeGuardService(server=server, repo_root=repo_root, db_path=db_path, config_path=agentpulse_cfg)
    return server


def install_request_guard(server: HTTPServer, repo_root: Path | None, config_file: Path) -> None:
    """D-19: sekret instancji, jeden `SessionStore` na serwer i polityka `Host`/`Origin` po związaniu gniazda."""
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


def run_server(
    host: str | None = None, port: int | None = None, db_path: Path | None = None, web_dir: Path | None = None,
    repos: list[str] | None = None, discover: list[str] | None = None, config_path: Path | None = None,
    scan_interval: float | None = None,
) -> int:
    """Uruchamia serwer HTTP z obsługą wielu repozytoriów i cyklicznego skanera."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    repo_root = Path.cwd()
    config = load_config(config_path)
    target_repos = resolve_target_repositories(repos=repos, discover=discover, config=config, default_root=repo_root)
    repos_provider = functools.partial(monitored_repos, repos=repos, discover=discover, config=config, default_root=repo_root)
    actual_db_path = db_path or resolve_apcfg_path(repo_root, "agentpulse.db")
    init_database_file(actual_db_path)

    interval = scan_interval if scan_interval is not None else float(config.get("scan_interval_seconds", DEFAULT_INTERVAL_SECONDS))
    ai_switch = AiSwitchService(repo_root)
    server_holder: list[Any] = [None]
    cfg_file = config_path or resolve_apcfg_path(repo_root, "agentpulse.json")
    daemon_thread = create_daemon(repo_root, target_repos, repos_provider, (cfg_file, ai_switch, server_holder), db_path=actual_db_path)
    scanner_thread = BackgroundScanner(actual_db_path, target_repos, interval, repos_provider, daemon_thread.current_activity_mode) if interval > 0 else None

    actual_host, actual_port_cfg, address_source = resolve_listen_address(host, port, config)
    server = create_server(
        actual_host, actual_port_cfg, db_path=actual_db_path, web_dir=web_dir,
        repo_root=repo_root, daemon=daemon_thread, ai_switch=ai_switch,
    )
    server_holder[0] = server
    if not hasattr(server, "started_at"):
        init_server_control_state(server)
    server.scanner_thread = scanner_thread
    logger.info("Uruchomiono serwer AgentPulse na http://%s:%d (źródło adresu: %s; REST API: /api/pulse, Repozytoriów: %d)", actual_host, server.server_address[1], address_source, len(target_repos))
    initial_scan_thread = start_background_workers(server, actual_db_path, target_repos, daemon_thread)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Zamykanie serwera AgentPulse...")
    finally:
        reload_requested = stop_background_workers(server, daemon_thread, initial_scan_thread)
    return RELOAD_EXIT_CODE if reload_requested else 0


if __name__ == "__main__":
    _cli = argparse.ArgumentParser(description="Serwer HTTP REST i Dashboard AgentPulse")
    _cli.add_argument("--host", default=None, help="Adres nasłuchu; wygrywa z agentpulse.json (domyślnie 127.0.0.1)")
    _cli.add_argument("--port", type=int, default=None, help="Port serwera; wygrywa z agentpulse.json (domyślnie 8765)")
    _cli.add_argument("--db", type=Path, default=None, help="Ścieżka do bazy SQLite")
    _cli.add_argument("--web", type=Path, default=None, help="Katalog zasobów WWW")
    _cli.add_argument("--repos", nargs="*", default=None, help="Lista ścieżek do repozytoriów Git")
    _cli.add_argument("--discover", nargs="*", default=None, help="Katalogi do automatycznego wykrywania repozytoriów z .git")
    _cli.add_argument("--config", type=Path, default=None, help="Ścieżka do pliku konfiguracyjnego agentpulse.json")
    _cli.add_argument("--interval", type=float, default=None, help="Interwał cyklicznego skanowania w sekundach")
    cli_args = _cli.parse_args()
    sys.exit(run_server(
        host=cli_args.host, port=cli_args.port, db_path=cli_args.db, web_dir=cli_args.web,
        repos=cli_args.repos, discover=cli_args.discover, config_path=cli_args.config, scan_interval=cli_args.interval,
    ))
