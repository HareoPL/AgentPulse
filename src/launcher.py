"""Start Agenta Wykonawczego: blokada startu, rezerwacja limitu, git worktree i terminal agenta (AGP-025, AGP-039, AGP-071, AGP-074, AGP-079).

Fasada (AGP-040): reeksportuje `AgentCommandBuilder` (`src.agent_command`), katalog modeli (`src.model_catalog`),
`build_agent_prompt` (`src.prompts`) i `launch_planner_cli` (`src.planner_launch`) — dotychczasowe importy
`from src.launcher import …` działają bez zmian. Tu zostaje wyłącznie start agenta wykonawczego.
"""
from __future__ import annotations

import logging
import os
import shutil  # noqa: F401  reeksport fasady: testy łatają `src.launcher.shutil.which`
import subprocess
import threading
import urllib.request  # noqa: F401  reeksport fasady: testy łatają `src.launcher.urllib.request.urlopen`
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from src.agent_command import AgentCommandBuilder
from src.agent_limits import (
    LAUNCH_SLOTS, SEQUENTIAL_MODE, SlotReservation, agent_limit_message,
    get_repo_agent_limit, get_repo_execution_mode, list_repo_workers,
)
from src.ai_switch import PENDING_REASON, launch_block_message
from src.agent_trust import TrustResult, release_task_dir, trust_task_dir
from src.cli_tool import resolve_cli_tool
# Odstępstwo od pkt 3 kb_layer_packages.md przyjęte decyzją Właściciela w płocie docs/tasks/AGP-139.md (AGP-127).
from src.domain.launch_policy import FENCE_NOT_COMMITTED_REASON, decide_launch
from src.fence_parser import parse_task_file
from src.git_ops import detect_base_branch, find_task_branch, prepare_branch, prepare_worktree, rollback_task_workspace, snapshot_task_workspace
from src.git_runner import GIT_LOCKED_REASON, GitLockedError
from src.herdr_ops import get_workspace_root, is_herdr_available
from src.herdr_workers import herdr_close_task_tab, herdr_focus_task_tab, herdr_open_worker
from src.model_catalog import (  # noqa: F401  reeksport fasady (AGP-040)
    ANTHROPIC_API_VERSION, ANTHROPIC_MODELS_URL, CLAUDE_MODEL_ALIASES,
    DEFAULT_AGY_MODELS, DEFAULT_CLAUDE_MODELS, MODELS_API_TIMEOUT_S,
    _fetch_agy_cli_models, discover_available_models, fetch_anthropic_api_models,
    fetch_available_models, merge_models,
)
from src.planner_launch import launch_planner_cli  # noqa: F401  reeksport fasady (AGP-040)
from src.product_prompts import find_ticket_sprint_context
from src.prompts import build_agent_prompt
from src.scanner import extract_task_role
from src.second_brain_sync import resolve_second_brain_dir
from src.signoff_progress import SignoffProgressTrackerPort, get_launch_progress_tracker
from src.tmux_ops import is_tmux_available, tmux_has_session, tmux_open_worker_pane

logger = logging.getLogger("agentpulse.launcher")

ROLE_ALIASES: dict[str, str] = {
    "studio-backend-developer": "fw-core-developer", "backend-developer": "fw-core-developer",
    "studio-ui-developer": "studio-ui-developer", "frontend-developer": "ui-developer",
    "embedded-developer": "fw-core-developer", "bsp-developer": "fw-bsp-developer",
    "qa-engineer": "qa-hil-engineer", "hil-engineer": "qa-hil-engineer",
    "planner": "architect-planner", "reviewer": "contract-fence-reviewer",
}


PATH_CONFLICT_REASON = "path_conflict"


class TaskBlockedError(RuntimeError):
    """Zadanie nie może wystartować (HTTP 409): zależności DAG, cykl, limit agentów, kolizja ścieżek lub zmiana AI."""

    def __init__(self, message: str, reason: str = "dependency_blocked") -> None:
        super().__init__(message)
        self.reason = reason


def ensure_ai_switch_allows_launch(ai_runtime_root: Path | str | None = None) -> None:
    """AGP-035: w trakcie zmiany AI (pending / switching / failed) nowe starty agentów ⇒ HTTP 409."""
    message = launch_block_message(ai_runtime_root or get_workspace_root())
    if message:
        raise TaskBlockedError(message, reason=PENDING_REASON)


def ensure_no_sequential_path_conflict(repo: Path, ticket: str, conflicts: list[str]) -> None:
    """AGP-074: kolizja ścieżek z zadaniem w trakcie — `sequential` ⇒ HTTP 409, `worktree` ⇒ ostrzeżenie (AGP-025).

    Tryb z tej samej reguły co limit (`effective_repo_config`); wołane przed gałęzią, worktree i kartą Herdr.
    """
    if not conflicts:
        return
    joined = ", ".join(conflicts)
    if get_repo_execution_mode(repo) == SEQUENTIAL_MODE:
        raise TaskBlockedError(
            f"Tryb sekwencyjny: zadanie {ticket} zmienia te same pliki co {joined} (w trakcie). Start po zakończeniu {joined}.",
            reason=PATH_CONFLICT_REASON,
        )
    logger.warning("Zadanie %s współdzieli ścieżki z aktywnym zadaniem: %s. Izolacja worktree odblokowana.", ticket, joined)


LAUNCH_IN_PROGRESS_REASON = "launch_in_progress"


class LaunchGuard:
    """Blokada startu per (repo, ticket): worktree, limit i karta jako jedna operacja (AGP-039).

    Wspólna dla serwera i Demona (ten sam proces); drugie żądanie w trakcie nie czeka — od razu HTTP 409.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._active: set[tuple[str, str]] = set()

    def try_acquire(self, repo: Path, ticket: str) -> tuple[str, str] | None:
        key = (str(repo).lower(), ticket.strip().upper())
        with self._guard:
            if key in self._active:
                return None
            self._active.add(key)
            return key

    def release(self, key: tuple[str, str]) -> None:
        with self._guard:
            self._active.discard(key)

    def active(self) -> list[tuple[str, str]]:
        with self._guard:
            return sorted(self._active)


LAUNCH_GUARD = LaunchGuard()


class TerminalUnavailableError(RuntimeError):
    """Terminal agenta nie powstał (HTTP 503, AGP-034); `rollback` opisuje wycofanie miejsca pracy."""

    reason = "terminal_unavailable"

    def __init__(self, message: str, rollback: dict[str, bool] | None = None) -> None:
        super().__init__(message)
        self.rollback = rollback or {}


def resolve_agent_file(repo: Path, role: str, second_brain_dir: Path | str | None = None) -> tuple[str, str]:
    """Rozwiązuje nazwę roli do efektywnej roli oraz czytelnej ścieżki do profilu agenta."""
    clean_role = role.strip().strip("`* ") or "ui-developer"
    alias_role = ROLE_ALIASES.get(clean_role.lower(), clean_role)

    repo_dir = repo / ".claude" / "agents"
    sb_dir = resolve_second_brain_dir(second_brain_dir) / ".claude" / "agents"
    candidates = [(clean_role, repo_dir / f"{clean_role}.md"), (alias_role, repo_dir / f"{alias_role}.md"), (clean_role, sb_dir / f"{clean_role}.md"), (alias_role, sb_dir / f"{alias_role}.md")]
    if clean_role == "studio-ui-developer":
        candidates.extend([("ui-developer", repo_dir / "ui-developer.md"), ("ui-developer", sb_dir / "ui-developer.md")])

    for eff, p in candidates:
        if p.is_file():
            try:
                return eff, (p.relative_to(repo).as_posix() if repo in p.parents else f".claude/agents/{p.name}")
            except ValueError:
                return eff, p.as_posix()

    effective = alias_role or clean_role or "ui-developer"
    return effective, f".claude/agents/{effective}.md"


def _record_clean_check_step(
    tracker: SignoffProgressTrackerPort,
    repo_name: str,
    ticket: str,
    clean_check_ms: float | None,
) -> None:
    """Rejestruje krok `clean_check` (czas zmierzony przez demona albo `skipped`)."""
    if clean_check_ms is not None:
        tracker.record_step(repo_name, ticket, "clean_check", "done", clean_check_ms)
    else:
        tracker.skip_step(repo_name, ticket, "clean_check")


def _skip_remaining_launch_steps(tracker: SignoffProgressTrackerPort, repo_name: str, ticket: str) -> None:
    """Pomija kroki po `pre_check`, gdy działająca karta Herdr została tylko sfokusowana."""
    for step_id in ("slot", "workspace", "trust", "terminal"):
        tracker.skip_step(repo_name, ticket, step_id)


def _mark_launch_failed_if_running(
    tracker: SignoffProgressTrackerPort,
    repo_name: str,
    ticket: str,
    error: str,
) -> None:
    """Domyka wpis startu jako `failed`, jeśli wyjątek uciekł spoza aktywnego `tracker.step(...)`."""
    snap = tracker.get_progress(repo_name, ticket)
    if snap is not None and snap.get("status") == "running":
        tracker.finish_signoff(repo_name, ticket, status="failed", error=error)


def launch_agent_cli(
    repo_path: Path | str,
    ticket: str,
    role: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    second_brain_dir: Path | str | None = None,
    dry_run: bool = False,
    use_worktree: bool = True,
    use_tmux: bool | None = None,
    ai_runtime_root: Path | str | None = None,
    origin: str = "gui",
    clean_check_ms: float | None = None,
) -> dict[str, Any]:
    """Weryfikuje stan zadania, izoluje w git worktree lub gałęzi roboczej i uruchamia terminal agenta.

    `ai_runtime_root` — katalog z `.apcfg/ai_runtime.json` (domyślnie przestrzeń robocza, AGP-035).
    Równoległy start tego samego zadania ⇒ TaskBlockedError(`launch_in_progress`), bez żadnych zmian (AGP-039).
    """
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")
    key = LAUNCH_GUARD.try_acquire(repo, ticket) if not dry_run else None
    if key is None and not dry_run:
        raise TaskBlockedError(f"Start zadania {ticket} już trwa — poczekaj na jego wynik.", reason=LAUNCH_IN_PROGRESS_REASON)
    tracker = get_launch_progress_tracker()
    tracker.start_signoff(repo.name, ticket)
    _record_clean_check_step(tracker, repo.name, ticket, clean_check_ms)
    logger.debug("Start zadania %s w %s (źródło: %s)", ticket, repo.name, origin)
    try:
        result = _launch_agent_locked(
            repo, ticket, role, ai_tool, model, mode, effort, interactive, sandbox, skip_permissions,
            second_brain_dir, dry_run, use_worktree, use_tmux, ai_runtime_root,
        )
        tracker.finish_signoff(repo.name, ticket, status="done")
        return result
    except Exception as exc:
        _mark_launch_failed_if_running(tracker, repo.name, ticket, str(exc))
        raise
    finally:
        if key is not None:
            LAUNCH_GUARD.release(key)


def _apply_launcher_cross_repo_overlay(repo: Path, task_data: dict[str, Any]) -> None:
    """AGP-067: nakładka zależności między monitorowanymi repozytoriami przed decyzją o starcie."""
    from src.cross_repo_deps import resolve_cross_repo
    from src.scanner import scan_tasks
    from src.workspace_repos import monitored_repos, workspace_monitored_repos

    base = repo.resolve()
    monitored: set[Path] = {base}
    ws_root = get_workspace_root().resolve()
    candidates: list[Path] = [base.parent]
    if ws_root != base.parent:
        candidates.append(ws_root)
    # Dla układu zagnieżdżonego <ws>/<produkt>/<repo>: base.parent to produkt, base.parent.parent to ws
    if base.parent != ws_root and base.parent.parent != ws_root.parent and base.parent.parent != base.parent:
        candidates.append(base.parent.parent)

    for ws in candidates:
        if ws.is_dir() and ws != ws.parent:
            monitored.update(workspace_monitored_repos(ws))
    try:
        from src.apcfg import resolve_apcfg_path
        from src.server import get_merged_config
        monitored.update(monitored_repos(config=get_merged_config(resolve_apcfg_path(base, "agentpulse.json")), default_root=base))
    except Exception:
        pass
    tasks_by_repo = {r.name: scan_tasks(r) for r in sorted(monitored) if r.is_dir() and r != r.parent}
    repo_tasks = tasks_by_repo.setdefault(base.name, [])
    ticket = task_data.get("ticket", "")
    if not any(t.get("ticket") == ticket for t in repo_tasks):
        repo_tasks.append(task_data)
    ov = resolve_cross_repo(tasks_by_repo).get((base.name, ticket))
    if ov:
        task_data.update(ov)


def _launch_agent_locked(
    repo: Path, ticket: str, role: str, ai_tool: str, model: str, mode: str, effort: str, interactive: bool,
    sandbox: bool, skip_permissions: bool, second_brain_dir: Path | str | None, dry_run: bool,
    use_worktree: bool, use_tmux: bool | None, ai_runtime_root: Path | str | None,
) -> dict[str, Any]:
    """Właściwy start agenta pod blokadą `LAUNCH_GUARD`."""
    tracker = get_launch_progress_tracker()
    already_running = False
    with tracker.step(repo.name, ticket, "pre_check"):
        tasks_dir = repo / "docs" / "tasks"
        task_file = tasks_dir / f"{ticket}.md"
        if not task_file.is_file():
            candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
            if candidates:
                task_file = candidates[0]
            else:
                raise RuntimeError(f"Zadanie {ticket} nie posiada pliku płotu (stan: NEED_FENCE).")

        task_data = parse_task_file(task_file, repo_path=repo)
        status = str(task_data.get("status") or "")
        if status == "CLOSED":
            raise RuntimeError(f"Zadanie {ticket} posiada już status CLOSED. Nie można uruchomić agenta.")
        launch_decision = decide_launch(status)
        if not launch_decision.allowed:
            if launch_decision.reason == FENCE_NOT_COMMITTED_REASON:
                msg = (
                    f"Płot zadania {ticket} nie jest zacommitowany w gałęzi bazowej — "
                    "zacommituj płot (Planista) i spróbuj ponownie."
                )
            else:
                msg = f"Zadanie {ticket} jest w stanie {status} — start agenta wykonawczego niedozwolony."
            raise TaskBlockedError(msg, reason=launch_decision.reason or "task_not_launchable")
        _apply_launcher_cross_repo_overlay(repo, task_data)
        if task_data.get("has_dependency_cycle"):
            raise TaskBlockedError(f"Zadanie {ticket} posiada cykl w grafie zależności. Nie można uruchomić agenta.", reason="dependency_cycle")
        if task_data.get("is_blocked"):
            blocked_by = task_data.get("blocked_by", [])
            blocked_by_repo = task_data.get("blocked_by_repo", {})
            formatted_blockers = [
                f"{b} ({blocked_by_repo[b]})" if b in blocked_by_repo else b
                for b in blocked_by
            ]
            raise TaskBlockedError(f"Zadanie {ticket} jest zablokowane przez niezamknięte zadania: {', '.join(formatted_blockers) or 'poprzednicy'}.")
        ensure_ai_switch_allows_launch(ai_runtime_root)

        title = task_data.get("title", ticket)
        allowed_paths = task_data.get("allowed_paths", [])
        task_role = role or task_data.get("role") or extract_task_role(task_file.read_text(encoding="utf-8"), allowed_paths) or "ui-developer"
        effective_role, agent_file = resolve_agent_file(repo, task_role, second_brain_dir=second_brain_dir)
        base_branch = detect_base_branch(repo)
        verifier_role = task_data.get("verifier_role")

        should_use_herdr = is_herdr_available()
        if should_use_herdr and not dry_run and herdr_focus_task_tab(ticket, _expected_worktree(repo, ticket, use_worktree)):
            already_running = True
        else:
            # AGP-074: fokus działającej karty niczego nie tworzy, więc kolizję sprawdzamy dopiero przed limitem i worktree.
            ensure_no_sequential_path_conflict(repo, ticket, task_data.get("path_conflicts_with", []))

    if already_running:
        _skip_remaining_launch_steps(tracker, repo.name, ticket)
        return _already_running_result(repo, ticket, effective_role)

    reservation: SlotReservation | None = None
    max_agents: int | None = None
    if should_use_herdr and not dry_run:
        # AGP-034/AGP-059/AGP-079: limit repozytorium bazowego wobec kart i startów w toku, ZANIM powstanie gałąź i worktree.
        with tracker.step(repo.name, ticket, "slot"):
            max_agents = get_repo_agent_limit(repo)
            reservation = reserve_launch_slot(repo, ticket, max_agents)
    else:
        tracker.skip_step(repo.name, ticket, "slot")
    try:
        return _launch_reserved(
            repo, ticket, title, allowed_paths, effective_role, agent_file, base_branch, ai_tool, model, mode, effort,
            interactive, sandbox, skip_permissions, dry_run, use_worktree, use_tmux, should_use_herdr, max_agents,
            verifier_role=verifier_role,
        )
    finally:
        if reservation is not None:
            LAUNCH_SLOTS.release(reservation)


def reserve_launch_slot(repo: Path, ticket: str, max_agents: int | None = None) -> SlotReservation:
    """Zajmuje miejsce w limicie repozytorium/produktu albo rzuca 409 `agent_limit` (AGP-072/AGP-079)."""
    from src.agent_limits import can_start

    decision = can_start(repo, ticket=ticket, slots=LAUNCH_SLOTS)
    if not decision.allowed:
        raise TaskBlockedError(decision.message, reason=decision.reason or "agent_limit")
    limit = max_agents if max_agents is not None else (decision.repo_limit or 1)
    check = LAUNCH_SLOTS.try_reserve(repo, ticket, limit, lambda: list_repo_workers(repo, exclude_ticket=ticket))
    if check.reservation is None:
        raise TaskBlockedError(agent_limit_message(repo.name, check.cards, limit, check.starting, level="repozytorium"), reason="agent_limit")
    return check.reservation


def _prepare_workspace(
    repo: Path, ticket: str, title: str, base_branch: str, snapshot: dict[str, Any], use_worktree: bool, dry_run: bool
) -> tuple[Path, Path | None, str]:
    """Gałąź i worktree przez kolejkę git (AGP-079); `git_locked` ⇒ wycofanie i HTTP 409 bez częściowego stanu."""
    try:
        if use_worktree is not False:
            target_dir, target_branch = prepare_worktree(repo, ticket, title, base_branch, dry_run=dry_run)
            return target_dir, target_dir, target_branch
        return repo, None, prepare_branch(repo, ticket, title, base_branch, dry_run=dry_run)
    except GitLockedError as e:
        if snapshot:
            rollback_task_workspace(repo, ticket, snapshot, find_task_branch(repo, ticket) or "", base_branch)
        raise TaskBlockedError(str(e), reason=GIT_LOCKED_REASON) from e


def _launch_reserved(
    repo: Path, ticket: str, title: str, allowed_paths: list[str], effective_role: str, agent_file: str, base_branch: str,
    ai_tool: str, model: str, mode: str, effort: str, interactive: bool, sandbox: bool, skip_permissions: bool,
    dry_run: bool, use_worktree: bool, use_tmux: bool | None, should_use_herdr: bool, max_agents: int | None,
    verifier_role: str | None = None,
) -> dict[str, Any]:
    """Gałąź, worktree i terminal agenta po zajęciu miejsca w limicie (AGP-079)."""
    tracker = get_launch_progress_tracker()
    with tracker.step(repo.name, ticket, "workspace"):
        snapshot = snapshot_task_workspace(repo, ticket) if not dry_run else {}
        target_dir, worktree_path, target_branch = _prepare_workspace(
            repo, ticket, title, base_branch, snapshot, use_worktree, dry_run
        )

    req_tool = (ai_tool or "").strip().lower()
    cli_tool = resolve_cli_tool(req_tool)
    if dry_run:
        trust = TrustResult(tool=cli_tool)
        tracker.skip_step(repo.name, ticket, "trust")
    else:
        with tracker.step(repo.name, ticket, "trust"):
            trust = trust_task_dir(cli_tool, worktree_path, repo, ticket)

    with (nullcontext() if dry_run else tracker.step(repo.name, ticket, "terminal")):
        canon = "GEMINI.md" if (cli_tool == "agy" and (target_dir / "GEMINI.md").is_file()) else ("CLAUDE.md" if (target_dir / "CLAUDE.md").is_file() else "GEMINI.md")
        sprint_ctx = find_ticket_sprint_context(ticket, workspace=repo.parent if repo else None)
        prompt_text = build_agent_prompt(
            ticket, target_branch, effective_role, agent_file, canon, allowed_paths, sprint_context=sprint_ctx, verifier_role=verifier_role
        )
        builder = AgentCommandBuilder(cli_tool).with_model(model).with_effort(effort).with_mode(mode).with_sandbox(sandbox).with_skip_permissions(skip_permissions).with_interactive(interactive).with_prompt(prompt_text).with_work_dir(target_dir).with_settings_file(trust.settings_file)

        cmd = builder.build_terminal_command()
        should_use_tmux = use_tmux is True or (
            use_tmux is None
            and is_tmux_available()
            and (tmux_has_session("herder-grid") or os.environ.get("AGENTPULSE_HERDER_GRID") == "1")
        )
        opened_via = "dry_run"
        if dry_run:
            tracker.skip_step(repo.name, ticket, "terminal")
        else:
            try:
                opened_via = _open_agent_terminal(ticket, target_dir, cmd, builder.build_worker_cli_command(), should_use_herdr, should_use_tmux, max_agents)
            except TerminalUnavailableError as e:
                rollback = rollback_task_workspace(repo, ticket, snapshot, target_branch, base_branch)
                if rollback.get("worktree_removed") and worktree_path is not None:
                    _release_worker_traces(ticket, worktree_path, should_use_herdr)
                logger.warning("Terminal agenta %s nie powstał (%s); wycofanie miejsca pracy: %s", ticket, e, rollback)
                raise TerminalUnavailableError(f"{e} Zadanie zostaje w stanie „Ogrodzone”.", rollback=rollback) from e

    messages = {
        "herdr": f"Uruchomiono terminal w Herdr dla Agenta Wykonawczego ({effective_role}) dla zadania {ticket}.",
        "tmux": f"Otwarto kafelek tmux dla Agenta Wykonawczego ({effective_role}) dla zadania {ticket} w siatce herder-grid.",
    }
    msg = messages.get(opened_via, f"Uruchomiono terminal Agenta Wykonawczego ({effective_role}) dla zadania {ticket}.")

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "branch": target_branch,
        "role": effective_role,
        "agent_file": agent_file,
        "canon_file": canon,
        "cli_tool": cli_tool,
        "prompt": prompt_text,
        "command": cmd,
        "worktree_path": str(worktree_path.as_posix()) if worktree_path else None,
        "herdr_pane": opened_via == "herdr",
        "tmux_pane": opened_via == "tmux",
        "already_running": False,
        "message": msg,
        "trust_warning": trust.warning,
    }


def _expected_worktree(repo: Path, ticket: str, use_worktree: bool) -> Path | None:
    """Katalog worktree zadania wg konwencji `prepare_worktree` (bez jego tworzenia)."""
    return (repo.parent / ".worktrees" / f"{repo.name}-{ticket}") if use_worktree is not False else None


def _already_running_result(repo: Path, ticket: str, role: str) -> dict[str, Any]:
    """Odpowiedź dla działającej już karty zadania: fokus zamiast nowego startu (AGP-039)."""
    logger.info("Agent %s już działa w karcie Herdr — przełączono fokus.", ticket)
    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "role": role,
        "herdr_pane": True,
        "tmux_pane": False,
        "already_running": True,
        "message": f"Agent {ticket} już działa w karcie Herdr — przełączono na nią fokus.",
    }


def _release_worker_traces(ticket: str, worktree_path: Path, use_herdr: bool) -> None:
    """Wycofanie pustego worktree (AGP-034) zamyka kartę, jeśli powstała, i usuwa ślady zaufania (AGP-039, AGP-071)."""
    if use_herdr and not herdr_close_task_tab(ticket, worktree_path):
        logger.warning("Nie udało się zamknąć karty Herdr wycofanego zadania %s.", ticket)
    release_task_dir(worktree_path)


def _open_agent_terminal(
    ticket: str, target_dir: Path, cmd: list[str], worker_cmd: str, use_herdr: bool, use_tmux: bool, max_agents: int | None
) -> str:
    """Otwiera terminal agenta i zwraca kanał (herdr | tmux | terminal); TerminalUnavailableError, gdy nic nie powstało."""
    if use_herdr:
        if herdr_open_worker(ticket=ticket, work_dir=target_dir, command=worker_cmd, max_agents=max_agents):
            return "herdr"
        if use_tmux and tmux_open_worker_pane(ticket=ticket, work_dir=target_dir, command=worker_cmd):
            return "tmux"
        raise TerminalUnavailableError(f"Herdr nie utworzył karty terminala dla {ticket} (sprawdź `hc ls` i log serwera).")
    if use_tmux and tmux_open_worker_pane(ticket=ticket, work_dir=target_dir, command=worker_cmd):
        return "tmux"
    try:
        subprocess.Popen(cmd, cwd=str(target_dir))
    except Exception as e:
        raise TerminalUnavailableError(f"Nie udało się otworzyć terminala agenta dla {ticket}: {e}.") from e
    return "terminal"
