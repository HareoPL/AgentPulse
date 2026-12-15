"""Automatyczny Demon Nadzorujący (DAG Auto-Dispatcher) dla Orkiestry Agentów AgentPulse.

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Wzorzec Service / Background Worker z odwróceniem zależności (DIP)
- Pomiary i stan zadań odczytywane za pośrednictwem src/scanner.py
- Atomowy zapis i odczyt konfiguracji daemon_control.json z hot-reloadem (src/io_utils.py)
- Tryb sekwencyjny (max_concurrent_agents: 1) z weryfikacją czystości drzewa (is_repo_clean)
- Tryb równoległy worktree (max_concurrent_agents > 1) z izolacją ścieżek
- Krok przełącznika AI w każdym cyklu, niezależnie od trybu manual/auto (AGP-035)
- Brak print(), logowanie wyłącznie przez moduł logging
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from src.ai_switch import PENDING_REASON
from src import agent_trust
from src.api.process_cleanup import remember_worker_panes, sweep_task_processes
from src.claude_trust import DEFAULT_SESSIONS_RETENTION_DAYS, purge_agent_sessions
from src.domain.activity_mode import (
    ActivitySettings,
    ActivityTracker,
    DEFAULT_IDLE_AFTER_SEC,
    DEFAULT_IDLE_POLL_INTERVAL_SEC,
    DEFAULT_POLL_INTERVAL_SEC,
    MODE_ACTIVE,
    normalize_activity_settings,
)
from src.fence_parser import ACTIVE_STATUSES
from src.git_ops import is_repo_clean
from src.io_utils import atomic_read_json, atomic_write_json
from src.launcher import TaskBlockedError, launch_agent_cli
from src.qa_supervisor import QASupervisor
from src.cross_repo_deps import apply_cross_repo_overlay
from src.scan_cache import invalidate as invalidate_scan_cache
from src.scanner import paths_overlap, scan_tasks
from src.terminal_bridge import sweep_orphan_worker_tabs

logger = logging.getLogger("agentpulse.daemon")


def _active_sprint_tickets_by_repo() -> dict[str, set[str]]:
    """Zwraca mapowanie repo -> tickety jedynego aktywnego Sprintu (AGP-068)."""
    try:
        from src.product_registry import load_all_products
        products = load_all_products()
    except Exception as exc:
        logger.warning("Demon: błąd odczytu produktów dla filtra Sprintu: %s", exc)
        return {}

    mapping: dict[str, set[str]] = {}
    for p in products:
        if not p.valid:
            continue
        act_sprint = p.active_sprint()
        if act_sprint is not None:
            s_tickets = {
                str(it.get("ticket"))
                for it in act_sprint.get("items", [])
                if it.get("ticket")
            }
            for r in p.repos:
                mapping[str(r.get("name"))] = s_tickets
    return mapping


class AiSwitchControl(Protocol):
    """Port przełącznika AI widziany przez Demona (implementacja: `src.ai_switch.AiSwitchService`)."""

    def try_switch(self) -> dict[str, Any]: ...

    def launch_block_message(self) -> str | None: ...

# AGP-039: zamiatanie sierot co N cykli, nie częściej niż raz na minutę.
SWEEP_EVERY_TICKS = 6
SWEEP_MIN_INTERVAL_S = 60.0
SESSIONS_RETENTION_KEY = "agent_sessions_retention_days"

OrphanSweep = Callable[[list[Path], set[str], int], dict[str, Any]]


def sweep_orphans(target_repos: list[Path], closed_tickets: set[str], retention_days: int) -> dict[str, Any]:
    """Zamyka karty workerów zadań CLOSED / bez worktree, sprząta ocalałe procesy, wpisy zaufania i stare sesje."""
    try:
        remember_worker_panes()
    except Exception as exc:
        logger.error("Demon: błąd zapamiętywania paneli przed zamiataniem: %s", exc, exc_info=True)
    closed_upper = {t.upper() for t in closed_tickets}
    tabs = sweep_orphan_worker_tabs(lambda ticket: ticket.upper() in closed_upper)
    try:
        terminated = sweep_task_processes(target_repos, closed_upper)
    except Exception as exc:
        logger.error("Demon: błąd sprzątania procesów zadań: %s", exc, exc_info=True)
        terminated = []
    swept = agent_trust.sweep_orphans()
    trust = swept["claude"] + swept["agy"]
    sessions: list[str] = []
    for root in sorted({r.parent / ".worktrees" for r in target_repos}):
        sessions.extend(purge_agent_sessions(root, retention_days))
    _sweep_empty_product_repo_spaces(target_repos)
    return {
        "tabs_closed": tabs,
        "processes_terminated": terminated,
        "trust_removed": trust,
        "sessions_removed": sessions,
    }


def _sweep_empty_product_repo_spaces(target_repos: Iterable[Path]) -> list[str]:
    """AGP-072: usuwa puste przestrzenie Herdr repozytoriów należących do produktu."""
    from src.herdr_ops import is_herdr_available, get_herdr_bin

    if not is_herdr_available() or get_herdr_bin() != "herdr":
        return []
    from src.herdr_client import HerdrClient
    from src.product_registry import product_for_repo
    from src.herdr_spaces import _dicts, ROOT_TAB_LABELS, SUPERVISOR_SPACE

    client = HerdrClient()
    if not client.is_socket_available():
        return []
    snap = client.get_snapshot() or {}
    workspaces = _dicts(snap, "workspaces")
    tabs = _dicts(snap, "tabs")
    panes = _dicts(snap, "panes")
    removed: list[str] = []

    for w in workspaces:
        lbl = str(w.get("label") or "").strip()
        ws_id = str(w.get("workspace_id") or "")
        if not lbl or lbl == SUPERVISOR_SPACE:
            continue
        prod = product_for_repo(lbl)
        if prod is None:
            continue
        w_tabs = [t for t in tabs if str(t.get("workspace_id") or "") == ws_id]
        if len(w_tabs) == 1:
            t0 = w_tabs[0]
            t_lbl = str(t0.get("label") or "").strip()
            if t_lbl in ROOT_TAB_LABELS:
                t_panes = [p for p in panes if str(p.get("tab_id")) == str(t0.get("tab_id"))]
                if len(t_panes) <= 1:
                    client.send_socket_request("tab.close", {"tab_id": str(t0["tab_id"])})
                    removed.append(lbl)
                    logger.info("Zamiatanie: zamknięto pustą przestrzeń repozytorium produktu %s (%s).", lbl, ws_id)
    return removed


DEFAULT_DAEMON_CONFIG: dict[str, Any] = {
    "mode": "manual",
    "global_pause": False,
    "auto_qa_handoff": True,
    "poll_interval_sec": DEFAULT_POLL_INTERVAL_SEC,
    "idle_poll_interval_sec": DEFAULT_IDLE_POLL_INTERVAL_SEC,
    "idle_after_sec": DEFAULT_IDLE_AFTER_SEC,
    "repositories": {},
    "products": {},
}

DEFAULT_REPO_CONFIG: dict[str, Any] = {
    "enabled": True,
    "execution_mode": "sequential",
    "max_concurrent_agents": 1,
}


def load_daemon_control(control_path: Path | str | None = None) -> dict[str, Any]:
    """Wczytuje parametry sterujące demona z pliku daemon_control.json."""
    target = Path(control_path).resolve() if control_path else (Path.cwd() / "daemon_control.json")
    example = target.with_name("daemon_control.example.json")

    data = atomic_read_json(target, default=None)
    if data is None and example.is_file():
        data = atomic_read_json(example, default=None)

    merged = dict(DEFAULT_DAEMON_CONFIG)
    if isinstance(data, dict):
        merged.update(data)
        # Normalizacja słownika repozytoriów
        repos = merged.get("repositories", {})
        if isinstance(repos, list):
            repo_map: dict[str, Any] = {}
            for item in repos:
                if isinstance(item, dict) and "name" in item:
                    repo_map[item["name"]] = item
            merged["repositories"] = repo_map
        prods = merged.get("products", {})
        if isinstance(prods, list):
            prod_map: dict[str, Any] = {}
            for item in prods:
                if isinstance(item, dict) and "name" in item:
                    prod_map[item["name"]] = item
            merged["products"] = prod_map
    return merged


def save_daemon_control(
    config_data: dict[str, Any],
    control_path: Path | str | None = None,
) -> dict[str, Any]:
    """Atomowo zapisuje i aktualizuje konfigurację w pliku daemon_control.json."""
    target = Path(control_path).resolve() if control_path else (Path.cwd() / "daemon_control.json")
    existing = load_daemon_control(target)

    for k, v in config_data.items():
        if k == "repositories" and isinstance(v, dict):
            existing_repos = dict(existing.get("repositories", {}))
            existing_repos.update(v)
            existing["repositories"] = existing_repos
        elif k == "repositories" and isinstance(v, list):
            existing_repos = dict(existing.get("repositories", {}))
            for item in v:
                if isinstance(item, dict) and "name" in item:
                    existing_repos[item["name"]] = item
            existing["repositories"] = existing_repos
        elif k == "products" and isinstance(v, dict):
            existing_prods = dict(existing.get("products", {}))
            existing_prods.update(v)
            existing["products"] = existing_prods
        elif k == "products" and isinstance(v, list):
            existing_prods = dict(existing.get("products", {}))
            for item in v:
                if isinstance(item, dict) and "name" in item:
                    existing_prods[item["name"]] = item
            existing["products"] = existing_prods
        else:
            existing[k] = v

    atomic_write_json(target, existing)
    return existing


def _dry_run_review(**_: Any) -> dict[str, Any]:
    """Tryb `dry_run`: recenzja syntetyczna bez dotykania Herdr (jak przed AGP-092)."""
    return {"status": "ok", "verdict": "PASS", "dry_run": True}


class TaskDaemon(threading.Thread):
    """Autonomiczny demon dysponujący zadania z grafu DAG dla agentów wykonawczych."""

    def __init__(
        self,
        target_repos: list[Path] | None = None,
        control_file: Path | str | None = None,
        config_file: Path | str | None = None,
        launcher_func: Callable[..., dict[str, Any]] | None = None,
        git_clean_checker: Callable[[Path], bool] | None = None,
        dry_run: bool = False,
        ai_switch: AiSwitchControl | None = None,
        orphan_sweep: OrphanSweep | None = None,
        clock: Callable[[], float] | None = None,
        repos_provider: Callable[[], list[Path]] | None = None,
        qa_reviewer_func: Callable[..., Any] | None = None,
        qa_supervisor: QASupervisor | None = None,
        reload_pending: Callable[[], bool] | None = None,
        activity_source: Callable[[], bool] | None = None,
        question_cycle: Callable[[], int] | None = None,
        merge_gate: Any = None,
    ) -> None:
        super().__init__(daemon=True, name="TaskDaemon")
        self.repos_provider = repos_provider
        self.reload_pending = reload_pending
        self.activity_source = activity_source
        self.question_cycle = question_cycle
        self.merge_gate = merge_gate
        self.target_repos = [Path(r).resolve() for r in target_repos] if target_repos else [Path.cwd().resolve()]
        self.control_file = Path(control_file).resolve() if control_file else (Path.cwd() / "daemon_control.json")
        self.config_file = Path(config_file).resolve() if config_file else (Path.cwd() / "agentpulse.json")
        self.launcher_func = launcher_func or launch_agent_cli
        self.qa_reviewer_func = qa_reviewer_func
        self.git_clean_checker = git_clean_checker or is_repo_clean
        self.dry_run = dry_run
        self.ai_switch = ai_switch
        self.stop_event = threading.Event()
        self._wake_event = threading.Event()
        self.lock = threading.Lock()
        self.last_tick: str | None = None
        self.last_cycle_started_at: str | None = None
        self.last_cycle_duration_ms: int | None = None
        self.dispatched_history: list[dict[str, Any]] = []
        self.last_status: dict[str, Any] = {}
        self._repo_clean_state: dict[str, bool] = {}
        self.orphan_sweep = orphan_sweep or sweep_orphans
        self.clock = clock or time.monotonic
        self.activity_tracker = ActivityTracker(clock=self.clock)
        self._ticks_since_sweep = 0
        self._last_sweep_at: float | None = None
        review_fn = qa_reviewer_func or (_dry_run_review if dry_run else None)
        self.qa_supervisor = qa_supervisor or QASupervisor(
            self.control_file.with_name("qa_dispatch.json"), config_provider=self._get_ai_config, review_fn=review_fn
        )

    def refresh_repos(self) -> list[Path]:
        """Lista repozytoriów cyklu od dostawcy (AGP-066); brak dostawcy albo jego błąd ⇒ ostatnia znana lista."""
        if self.repos_provider is not None:
            try:
                self.target_repos = [Path(r).resolve() for r in self.repos_provider()]
            except Exception as e:
                logger.warning("Demon: nie odświeżono listy repozytoriów (zostaje %d): %s", len(self.target_repos), e)
        return self.target_repos

    def wake(self) -> None:
        """Zapisuje bieżącą aktywność i natychmiast przerywa oczekiwanie pętli demona (AGP-166)."""
        self.activity_tracker.note_activity()
        self._wake_event.set()

    def current_activity_mode(self) -> str:
        """Zwraca bieżący tryb aktywności (`active` | `idle`) liczony na żywo (AGP-166)."""
        settings = normalize_activity_settings(self.reload_config())
        return self.activity_tracker.mode(settings)

    def stop(self) -> None:
        """Sygnalizuje zatrzymanie pętli demona."""
        self.stop_event.set()
        self._wake_event.set()
        self.qa_supervisor.shutdown()

    def reload_config(self) -> dict[str, Any]:
        """Przeładowuje parametry pliku kontrolnego."""
        return load_daemon_control(self.control_file)

    def _get_repo_config(self, control_config: dict[str, Any], repo_name: str) -> dict[str, Any]:
        """Zwraca efektywną konfigurację dla danego repozytorium."""
        repos = control_config.get("repositories", {})
        if isinstance(repos, dict):
            if repo_name in repos:
                cfg = dict(DEFAULT_REPO_CONFIG)
                cfg.update(repos[repo_name])
                return cfg
            if "default" in repos:
                cfg = dict(DEFAULT_REPO_CONFIG)
                cfg.update(repos["default"])
                return cfg
        return dict(DEFAULT_REPO_CONFIG)

    def _get_ai_config(self) -> dict[str, Any]:
        """Wczytuje domyślne parametry agenta i narzędzi z agentpulse.json."""
        if self.config_file and self.config_file.is_file():
            data = atomic_read_json(self.config_file, default={})
            if isinstance(data, dict):
                return data
        return {}

    def _dispatch_task(
        self, repo_path: Path, task: dict[str, Any],
        use_worktree: bool = True, clean_check_ms: float | None = None,
    ) -> dict[str, Any]:
        """Uruchamia agenta CLI dla wybranego zadania; drzewo robocze tworzy launcher po rezerwacji limitu (AGP-079)."""
        ticket = task["ticket"]
        block = self.ai_switch.launch_block_message() if self.ai_switch is not None else None
        if block:
            raise TaskBlockedError(block, reason=PENDING_REASON)
        role = task.get("role", "")
        logger.info("Demon [%s]: Uruchamianie agenta dla zadania %s (rola: %s, worktree: %s)...", repo_path.name, ticket, role, use_worktree)

        # AGP-079: gałąź i worktree tworzy launcher dopiero po rezerwacji miejsca w limicie (kolejność AGP-034);
        # `agent_limit` z launchera ⇒ `_try_dispatch` loguje INFO i zadanie czeka do następnego cyklu.
        ai_cfg = self._get_ai_config()
        launch_kwargs: dict[str, Any] = {
            "repo_path": repo_path, "ticket": ticket, "role": role,
            "ai_tool": ai_cfg.get("default_ai_tool", "agy"),
            "model": ai_cfg.get("default_model", ""),
            "mode": ai_cfg.get("agent_mode", "accept-edits"),
            "effort": ai_cfg.get("effort", "high"),
            "interactive": ai_cfg.get("interactive", True),
            "sandbox": ai_cfg.get("sandbox", False),
            "skip_permissions": ai_cfg.get("skip_permissions", False),
            "dry_run": self.dry_run, "use_worktree": use_worktree, "origin": "daemon",
        }
        if clean_check_ms is not None:
            launch_kwargs["clean_check_ms"] = clean_check_ms
        launch_res = self.launcher_func(**launch_kwargs)
        invalidate_scan_cache(repo_path)

        entry = {
            "ticket": ticket, "repo": repo_path.name, "use_worktree": use_worktree,
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "launch_result": launch_res,
        }
        with self.lock:
            self.dispatched_history.append(entry)
        return entry

    def _is_reload_pending(self) -> bool:
        """Czy serwer zaplanował przeładowanie (AGP-135): blokuje nowe starty i próby QA."""
        return bool(self.reload_pending()) if self.reload_pending is not None else False

    def _try_dispatch(
        self, repo_path: Path, task: dict[str, Any], use_worktree: bool, clean_check_ms: float | None = None,
    ) -> dict[str, Any] | None:
        """Dysponuje zadanie; None, gdy start jest zablokowany (np. `reload_pending`, `ai_switch_pending`, limit agentów)."""
        if self._is_reload_pending():
            logger.info("Demon [%s]: start %s wstrzymany (reload_pending).", repo_path.name, task.get("ticket"))
            return None
        try:
            return self._dispatch_task(repo_path, task, use_worktree=use_worktree, clean_check_ms=clean_check_ms)
        except TaskBlockedError as e:
            logger.info("Demon [%s]: start %s wstrzymany (%s): %s", repo_path.name, task.get("ticket"), e.reason, e)
            return None

    def _retention_days(self) -> int:
        try:
            return max(0, int(self._get_ai_config().get(SESSIONS_RETENTION_KEY, DEFAULT_SESSIONS_RETENTION_DAYS)))
        except (TypeError, ValueError):
            return DEFAULT_SESSIONS_RETENTION_DAYS

    def _maybe_sweep_orphans(self, closed_tickets: set[str]) -> dict[str, Any] | None:
        """AGP-039: zamiatanie co `SWEEP_EVERY_TICKS` cykli i nie częściej niż co `SWEEP_MIN_INTERVAL_S`."""
        self._ticks_since_sweep += 1
        now = self.clock()
        if self._ticks_since_sweep < SWEEP_EVERY_TICKS:
            return None
        if self._last_sweep_at is not None and now - self._last_sweep_at < SWEEP_MIN_INTERVAL_S:
            return None
        self._ticks_since_sweep = 0
        self._last_sweep_at = now
        try:
            return self.orphan_sweep(self.target_repos, closed_tickets, self._retention_days())
        except Exception as e:
            logger.error("Demon: błąd zamiatania sierot: %s", e, exc_info=True)
            return None

    def _step_ai_switch(self) -> dict[str, Any] | None:
        """AGP-035: jeden krok przełącznika AI w każdym cyklu (manual i auto)."""
        if self.ai_switch is None:
            return None
        try:
            return self.ai_switch.try_switch()
        except Exception as e:
            logger.error("Demon: błąd kroku przełącznika AI: %s", e, exc_info=True)
            return None

    def _step_questions(self, global_pause: bool) -> int | None:
        """AGP-163: wykrywanie pytań workerów w każdym cyklu (manual i auto; pomijane przy global_pause)."""
        if self.question_cycle is None or global_pause:
            return None
        try:
            started = int(self.question_cycle())
        except Exception as exc:
            logger.warning("Demon: błąd kroku pytań workerów: %s", exc)
            return None
        if started > 0:
            logger.info("Demon: przekazano %d pytań workerów do konsultacji Planisty.", started)
        return started

    @staticmethod
    def _find_sequential_candidate(
        tasks: list[dict[str, Any]],
        sprint_tickets: set[str] | None,
    ) -> dict[str, Any] | None:
        """Pierwszy kandydat do startu sekwencyjnego (`FENCED`, niezablokowany, bez cyklu, w Sprincie)."""
        for t in tasks:
            if t.get("status") != "FENCED" or t.get("is_blocked") or t.get("has_dependency_cycle"):
                continue
            if sprint_tickets is not None and t.get("ticket") not in sprint_tickets:
                continue
            return t
        return None

    def _dispatch_sequential(
        self,
        repo_path: Path,
        tasks: list[dict[str, Any]],
        sprint_tickets: set[str] | None,
        exec_mode: str,
    ) -> tuple[bool | None, dict[str, Any] | None]:
        """Gałąź sekwencyjna: woła `git_clean_checker` wyłącznie przy kandydacie; zwraca `(clean, dispatched)`."""
        candidate = self._find_sequential_candidate(tasks, sprint_tickets)
        if candidate is None:
            return None, None
        clean_t0 = time.perf_counter()
        clean = bool(self.git_clean_checker(repo_path))
        clean_check_ms = round((time.perf_counter() - clean_t0) * 1000.0, 1)
        self._repo_clean_state[repo_path.name] = clean
        if not clean:
            logger.debug("Demon [%s]: repozytorium nie jest czyste, wstrzymano sekwencyjny start.", repo_path.name)
            return clean, None
        from src.agent_limits import can_start

        dec = can_start(repo_path, ticket=candidate["ticket"])
        if not dec.allowed:
            logger.info("Demon [%s]: wstrzymano start %s: %s", repo_path.name, candidate["ticket"], dec.message)
            return clean, None
        return clean, self._try_dispatch(
            repo_path, candidate, use_worktree=(exec_mode == "worktree"), clean_check_ms=clean_check_ms,
        )

    def tick(self) -> dict[str, Any]:
        """Wykonuje jeden deterministyczny cykl sprawdzania stanu zadań i dysponowania agentów."""
        cycle_t0 = self.clock()
        started_at_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        ai_switch_status = self._step_ai_switch()
        cfg = self.reload_config()
        mode = cfg.get("mode", "manual")
        global_pause = bool(cfg.get("global_pause", False))
        self._step_questions(global_pause)
        settings = normalize_activity_settings(cfg)

        repo_statuses: dict[str, Any] = {}
        dispatched_in_tick: list[dict[str, Any]] = []
        total_active_agents = 0
        total_max_concurrent = 0
        closed_tickets: set[str] = set()

        repos = self.refresh_repos()
        tasks_by_repo: dict[str, list[dict[str, Any]]] = {}
        for repo_path in repos:
            tasks_by_repo[repo_path.name] = scan_tasks(repo_path)

        apply_cross_repo_overlay(tasks_by_repo)
        active_sprint_by_repo = _active_sprint_tickets_by_repo()

        for repo_path in repos:
            repo_name = repo_path.name
            sprint_tickets = active_sprint_by_repo.get(repo_name)
            repo_cfg = self._get_repo_config(cfg, repo_name)
            is_enabled = bool(repo_cfg.get("enabled", True))
            exec_mode = repo_cfg.get("execution_mode", "sequential")
            max_concurrent = max(1, int(repo_cfg.get("max_concurrent_agents", 1)))

            total_max_concurrent += max_concurrent

            tasks = tasks_by_repo.get(repo_name, [])
            closed_tickets.update(str(t["ticket"]) for t in tasks if t.get("status") == "CLOSED" and t.get("ticket"))
            active_tasks = [t for t in tasks if t.get("status") in ACTIVE_STATUSES]
            num_active = len(active_tasks)
            total_active_agents += num_active

            outside_sprint_skipped: list[str] = []
            if sprint_tickets is not None:
                outside_sprint_skipped = [
                    str(t["ticket"])
                    for t in tasks
                    if t.get("status") == "FENCED" and t.get("ticket") not in sprint_tickets
                ]

            repo_statuses[repo_name] = {
                "enabled": is_enabled,
                "execution_mode": exec_mode,
                "max_concurrent_agents": max_concurrent,
                "active_tasks_count": num_active,
                "active_tasks": [t["ticket"] for t in active_tasks],
                "is_clean": self._repo_clean_state.get(repo_name),
                "outside_sprint_skipped": outside_sprint_skipped,
            }

            allow_qa = (
                not global_pause
                and is_enabled
                and bool(cfg.get("auto_qa_handoff", True))
                and not self._is_reload_pending()
            )
            qa_entries = self.qa_supervisor.poll(repo_path, tasks, allow_auto=allow_qa)
            with self.lock:
                self.dispatched_history.extend(qa_entries)
            if self.merge_gate is not None:
                allow_gate = not global_pause and is_enabled and not self._is_reload_pending()
                try:
                    self.merge_gate.poll(repo_path, tasks, allow_auto=allow_gate)
                except Exception as exc:
                    logger.warning("Demon [%s]: błąd cyklu bramki scalenia: %s", repo_name, exc)

            if global_pause or mode != "auto" or not is_enabled:
                continue

            # TRYB SEKWENCYJNY (max_concurrent_agents: 1 lub sequential)
            if exec_mode == "sequential" or max_concurrent <= 1:
                if num_active > 0:
                    logger.debug("Demon [%s]: %d zadań w toku, oczekiwanie na odbiór.", repo_name, num_active)
                    continue
                checked_clean, disp = self._dispatch_sequential(repo_path, tasks, sprint_tickets, exec_mode)
                if checked_clean is not None:
                    repo_statuses[repo_name]["is_clean"] = checked_clean
                if disp is not None:
                    dispatched_in_tick.append(disp)

            # TRYB RÓWNOLEGŁY WORKTREE (max_concurrent_agents > 1)
            else:
                slots = max_concurrent - num_active

                if slots <= 0:
                    continue

                busy_paths: list[list[str]] = [t.get("allowed_paths", []) for t in active_tasks]

                for t in tasks:
                    if slots <= 0:
                        break
                    if t.get("status") != "FENCED" or t.get("is_blocked") or t.get("has_dependency_cycle"):
                        continue
                    if sprint_tickets is not None and t.get("ticket") not in sprint_tickets:
                        continue
                    if t.get("path_conflicts_with"):
                        continue

                    cand_paths = t.get("allowed_paths", [])
                    has_overlap = any(paths_overlap(cand_paths, bp) for bp in busy_paths)
                    if has_overlap:
                        continue

                    from src.agent_limits import can_start

                    dec = can_start(repo_path, ticket=t["ticket"])
                    if not dec.allowed:
                        logger.info("Demon [%s]: wstrzymano start %s: %s", repo_name, t["ticket"], dec.message)
                        break

                    disp = self._try_dispatch(repo_path, t, use_worktree=True)
                    if disp is None:
                        break
                    dispatched_in_tick.append(disp)
                    busy_paths.append(cand_paths)
                    slots -= 1

        self._maybe_sweep_orphans(closed_tickets)
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        duration_ms = int(round(max(0.0, self.clock() - cycle_t0) * 1000))
        self.last_tick = now_str
        self.last_cycle_started_at = started_at_str
        self.last_cycle_duration_ms = duration_ms
        is_running = self.is_alive() if hasattr(self, "is_alive") else True
        activity_mode, last_activity_at = self.activity_tracker.snapshot(settings)
        status_payload = {
            "status": "ok",
            "mode": mode,
            "global_pause": global_pause,
            "auto_qa_handoff": bool(cfg.get("auto_qa_handoff", True)),
            "poll_interval_sec": settings.poll_interval_sec,
            "idle_poll_interval_sec": settings.idle_poll_interval_sec,
            "idle_after_sec": settings.idle_after_sec,
            "activity_mode": activity_mode,
            "last_activity_at": last_activity_at,
            "running": is_running,
            "active_agents_count": total_active_agents,
            "max_concurrent_agents": total_max_concurrent,
            "repositories": repo_statuses,
            "products": {
                p_name: {
                    "enabled": bool(p_cfg.get("enabled", True)),
                    "max_concurrent_agents": max(1, int(p_cfg["max_concurrent_agents"])) if p_cfg.get("max_concurrent_agents") is not None else None,
                }
                for p_name, p_cfg in (cfg.get("products") or {}).items()
                if isinstance(p_cfg, dict)
            },
            "last_tick": now_str,
            "last_cycle_started_at": started_at_str,
            "last_cycle_duration_ms": duration_ms,
            "dispatched_tasks": list(self.dispatched_history[-20:]),
            "ai_switch": ai_switch_status,
        }
        with self.lock:
            self.last_status = status_payload
        return status_payload

    def get_status(self) -> dict[str, Any]:
        """Zwraca aktualny stan demona bez wykonywania skanu i bez wywoływania tick() w wątku HTTP."""
        cfg = self.reload_config()
        mode = cfg.get("mode", "manual")
        global_pause = bool(cfg.get("global_pause", False))
        settings = normalize_activity_settings(cfg)
        activity_mode, last_activity_at = self.activity_tracker.snapshot(settings)
        is_running = self.is_alive() if hasattr(self, "is_alive") else False

        with self.lock:
            if self.last_status:
                snapshot = dict(self.last_status)
                snapshot["mode"] = mode
                snapshot["global_pause"] = global_pause
                snapshot["auto_qa_handoff"] = bool(cfg.get("auto_qa_handoff", True))
                snapshot["poll_interval_sec"] = settings.poll_interval_sec
                snapshot["idle_poll_interval_sec"] = settings.idle_poll_interval_sec
                snapshot["idle_after_sec"] = settings.idle_after_sec
                snapshot["activity_mode"] = activity_mode
                snapshot["last_activity_at"] = last_activity_at
                snapshot["running"] = is_running
                return snapshot
            dispatched = list(self.dispatched_history[-20:])

        repo_statuses: dict[str, Any] = {}
        total_max_concurrent = 0
        for repo_path in self.target_repos:
            repo_name = repo_path.name
            repo_cfg = self._get_repo_config(cfg, repo_name)
            max_concurrent = max(1, int(repo_cfg.get("max_concurrent_agents", 1)))
            total_max_concurrent += max_concurrent
            repo_statuses[repo_name] = {
                "enabled": bool(repo_cfg.get("enabled", True)),
                "execution_mode": repo_cfg.get("execution_mode", "sequential"),
                "max_concurrent_agents": max_concurrent,
                "active_tasks_count": 0,
                "active_tasks": [],
                "is_clean": self._repo_clean_state.get(repo_name),
            }

        return {
            "status": "ok",
            "mode": mode,
            "global_pause": global_pause,
            "auto_qa_handoff": bool(cfg.get("auto_qa_handoff", True)),
            "poll_interval_sec": settings.poll_interval_sec,
            "idle_poll_interval_sec": settings.idle_poll_interval_sec,
            "idle_after_sec": settings.idle_after_sec,
            "activity_mode": activity_mode,
            "last_activity_at": last_activity_at,
            "running": is_running,
            "active_agents_count": 0,
            "max_concurrent_agents": total_max_concurrent,
            "repositories": repo_statuses,
            "products": {
                p_name: {
                    "enabled": bool(p_cfg.get("enabled", True)),
                    "max_concurrent_agents": max(1, int(p_cfg["max_concurrent_agents"])) if p_cfg.get("max_concurrent_agents") is not None else None,
                }
                for p_name, p_cfg in (cfg.get("products") or {}).items()
                if isinstance(p_cfg, dict)
            },
            "last_tick": None,
            "last_cycle_started_at": None,
            "last_cycle_duration_ms": None,
            "dispatched_tasks": dispatched,
            "ai_switch": None,
        }

    def _sample_activity(self) -> bool:
        """Odczytuje źródła aktywności (pkt 2); True zapisuje bieżącą chwilę aktywności."""
        if self.activity_source is None:
            return False
        try:
            active = bool(self.activity_source())
        except Exception as exc:
            logger.debug("Demon: błąd odczytu źródła aktywności: %s", exc)
            return False
        if active:
            self.activity_tracker.note_activity()
        return active

    def _wait_interruptible(self, timeout: float) -> bool:
        """Czeka do `timeout` s; przerwane natychmiast przez `wake()` albo `stop()`."""
        if self.stop_event.is_set():
            return True
        return self._wake_event.wait(max(0.0, float(timeout)))

    def _wait_in_idle(self, cycle_start: float, settings: ActivitySettings) -> None:
        """W trybie `idle`: pełny cykl co `idle_poll_interval_sec` od startu, między nimi sondy aktywności co `poll_interval_sec`."""
        while not self.stop_event.is_set():
            now = self.clock()
            remaining = (cycle_start + float(settings.idle_poll_interval_sec)) - now
            if remaining <= 0.0:
                return
            step = min(float(settings.poll_interval_sec), remaining)
            if self._wait_interruptible(step) or self.stop_event.is_set():
                return
            settings = normalize_activity_settings(load_daemon_control(self.control_file))
            now_after = self.clock()
            if now_after >= cycle_start + float(settings.idle_poll_interval_sec):
                return
            if self._sample_activity() or self.activity_tracker.mode(settings, now=now_after) == MODE_ACTIVE:
                return

    def _wait_after_cycle(self, cycle_start: float) -> None:
        """Oczekiwanie po pełnym cyklu: rytm `poll_interval_sec` w `active` albo `idle_poll_interval_sec` z sondami w `idle`."""
        self._sample_activity()
        now = self.clock()
        elapsed = max(0.0, now - cycle_start)
        settings = normalize_activity_settings(load_daemon_control(self.control_file))
        if self.activity_tracker.mode(settings, now=now) == MODE_ACTIVE:
            interval = settings.poll_interval_sec
            if elapsed > float(interval):
                logger.warning(
                    "Cykl TaskDaemon trwał %.2f s i przekroczył interwał %d s — kolejny cykl bez zwłoki.",
                    elapsed,
                    interval,
                )
                wait_sec = 0.0
            else:
                wait_sec = max(0.0, float(interval) - elapsed)
            self._wait_interruptible(wait_sec)
            return
        self._wait_in_idle(cycle_start, settings)

    def run(self) -> None:
        """Główna pętla wątku demona nadzorującego z trybem `active` i `idle` (AGP-166)."""
        logger.info("Uruchomiono pętlę TaskDaemon (kontrola: %s)", self.control_file)
        while not self.stop_event.is_set():
            self._wake_event.clear()
            if self.stop_event.is_set():
                break
            cycle_start = self.clock()
            try:
                self.tick()
            except Exception as e:
                logger.error("Błąd w pętli TaskDaemon: %s", e, exc_info=True)
            if self.stop_event.is_set():
                break
            self._wait_after_cycle(cycle_start)
        logger.info("Pętla TaskDaemon zakończyła działanie.")


def get_daemon_status(
    target_repos: list[Path] | None = None,
    control_file: Path | str | None = None,
) -> dict[str, Any]:
    """Helper tworzący tymczasową inspekcję stanu demona bez uruchamiania trwałego wątku."""
    daemon = TaskDaemon(target_repos=target_repos, control_file=control_file)
    return daemon.get_status()
