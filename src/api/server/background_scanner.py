"""Cykliczny skaner repozytoriów w tle oraz cykl życia wątków tła serwera AgentPulse."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

from src import herdr_supervisor
from src.api.server.config_routes import DEFAULT_INTERVAL_SECONDS, server_symbol
from src.api.server_control import drain_before_reload, is_server_active
from src.daemon import TaskDaemon
from src.db import init_schema, open_db
from src.domain.activity_mode import IDLE_FULL_SCAN_S, MODE_IDLE
from src.io_utils import resolve_apcfg_path
from src.scan_cache import compute_repo_fingerprint
from src.scanner import scan_multiple_repositories
from src.workspace_repos import prune_unmonitored_repositories

logger = logging.getLogger("agentpulse.server")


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
            fp_fn = server_symbol("compute_repo_fingerprint", compute_repo_fingerprint)
            return fp_fn(repo)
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
                scan_fn = server_symbol("scan_multiple_repositories", scan_multiple_repositories)
                scan_fn(to_scan, conn)
                for key, fp in fingerprints.items():
                    self._last_scan_state[key] = (fp, now)
            prune_fn = server_symbol("prune_unmonitored_repositories", prune_unmonitored_repositories)
            prune_fn(conn, repos)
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


def build_question_cycle(db_path: Path | None) -> Callable[[], int]:
    """Buduje krok wykrywania pytań workerów Herdr dla cyklu demona (AGP-163) ze skrzynką Zarządcy (AGP-048)."""
    from src.api.questions.stale_cycle import StaleQuestionCycle

    stale_cycle = StaleQuestionCycle()

    def _run_question_cycle() -> int:
        from src.api.supervisor.inbox_cycle import run_question_cycle
        from src.herdr_client import HerdrClient
        from src.question_buffer import get_question_buffer

        hc = HerdrClient()
        if not hc.is_socket_available():
            return 0
        buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
        started = run_question_cycle(hc, buf)
        stale_cycle.safe_step(hc, buf)
        return started

    return _run_question_cycle


def create_daemon(
    repo_root: Path,
    target_repos: list[Path],
    repos_provider: Callable[[], list[Path]],
    runtime_ctx: tuple[Path, Any, list[Any]],
    db_path: Path | None = None,
) -> TaskDaemon:
    """Tworzy wątek demona DAG powiązany ze stanem przeładowania i aktywności serwera."""
    config_file, ai_switch, server_holder = runtime_ctx
    daemon_cls = server_symbol("TaskDaemon", TaskDaemon)
    return daemon_cls(
        target_repos=target_repos,
        repos_provider=repos_provider,
        control_file=resolve_apcfg_path(repo_root, "daemon_control.json"),
        config_file=config_file,
        ai_switch=ai_switch,
        reload_pending=lambda: bool(getattr(server_holder[0], "reload_pending", False)),
        activity_source=lambda: is_server_active(server_holder[0]),
        question_cycle=build_question_cycle(db_path),
    )


def init_database_file(db_path: Path) -> None:
    """Otwiera bazę SQLite WAL, inicjalizuje schemat i zamyka połączenie startowe."""
    conn = open_db(db_path)
    try:
        init_schema(conn)
    finally:
        conn.close()


def run_initial_scan(actual_db_path: Path, target_repos: list[Path]) -> None:
    """Wykonuje wstępny skan zarejestrowanych repozytoriów w wątku tła po otwarciu gniazda HTTP."""
    logger.info("Rozpoczynanie wstępnego skanu %d repozytoriów w tle...", len(target_repos))
    scan_conn = None
    try:
        scan_conn = open_db(actual_db_path)
        scan_fn = server_symbol("scan_multiple_repositories", scan_multiple_repositories)
        prune_fn = server_symbol("prune_unmonitored_repositories", prune_unmonitored_repositories)
        scan_fn(target_repos, scan_conn)
        prune_fn(scan_conn, target_repos)
    except Exception as exc:
        logger.warning("Błąd podczas wstępnego skanu repozytoriów: %s", exc)
    finally:
        if scan_conn is not None:
            scan_conn.close()


def start_background_workers(
    server: Any,
    actual_db_path: Path,
    target_repos: list[Path],
    daemon_thread: Any,
) -> threading.Thread:
    """Uruchamia wstępny skan, cykliczny skaner, demona DAG, środowisko Herdr i strażnika zasobów."""
    initial_scan_thread = threading.Thread(
        target=run_initial_scan,
        args=(actual_db_path, target_repos),
        daemon=True,
        name="InitialRepoScan",
    )
    server.initial_scan_thread = initial_scan_thread
    initial_scan_thread.start()
    scanner_thread = getattr(server, "scanner_thread", None)
    if scanner_thread:
        scanner_thread.start()
    daemon_thread.start()
    supervisor_mod = server_symbol("herdr_supervisor", herdr_supervisor)
    supervisor_mod.start_herdr_runtime_in_background()
    guard = getattr(server, "runtime_guard", None)
    if guard is not None:
        guard.start()
    return initial_scan_thread


def _stop_and_join(worker: Any, timeout: float) -> None:
    """Zatrzymuje wątek tła (gdy istnieje) i czeka maksymalnie `timeout` sekund na jego zakończenie."""
    if not worker:
        return
    worker.stop()
    if worker.is_alive():
        worker.join(timeout=timeout)


def stop_background_workers(
    server: Any,
    daemon_thread: Any,
    initial_scan_thread: threading.Thread,
) -> bool:
    """Drenuje przeładowanie (gdy aktywne), zatrzymuje wątki tła i zamyka gniazdo serwera."""
    reload_requested = bool(getattr(server, "reload_pending", False))
    if reload_requested:
        drain_before_reload(server)
    guard = getattr(server, "runtime_guard", None)
    if guard is not None:
        guard.stop()
    merge_gate = getattr(server, "merge_gate", None)
    if merge_gate is not None:
        merge_gate.stop()
    _stop_and_join(getattr(server, "scanner_thread", None), timeout=2.0)
    _stop_and_join(daemon_thread, timeout=2.0)
    if initial_scan_thread.is_alive():
        initial_scan_thread.join(timeout=0.5)
    server.server_close()
    return reload_requested
