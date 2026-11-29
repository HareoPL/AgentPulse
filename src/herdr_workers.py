"""Karty workerów w Herdr: limit, otwieranie i zamykanie, zamiatanie sierot, porty dla `task_manager` i `ai_switch`
oraz karty Terminala Gita i lista aktywnych agentów (AGP-034, AGP-039, AGP-040).
"""
from __future__ import annotations

import logging
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from src import herdr_layout, herdr_ops, herdr_spaces, herdr_supervisor, tmux_ops
from src.agent_command import in_task_dir
from src.domain.agent_panes import pane_agent

logger = logging.getLogger("agentpulse.terminal_bridge")  # nazwa sprzed AGP-040: te same logi


def get_max_concurrent_agents_limit(repo_path: Path | str | None = None) -> int:
    """Limit „Max agentów” repozytorium bazowego z daemon_control.json (AGP-059)."""
    from src.agent_limits import get_repo_agent_limit
    return get_repo_agent_limit(repo_path or herdr_ops.get_workspace_root())


def _live_herdr_client() -> Any | None:
    """Klient Herdr z aktywnym gniazdem albo None (brak Herdr / tryb CLI)."""
    if not herdr_ops.is_herdr_available() or herdr_ops.get_herdr_bin() != "herdr":
        return None
    from src.herdr_client import HerdrClient
    client = HerdrClient()
    return client if client.is_socket_available() else None


def list_active_herdr_workers(exclude_ticket: str | None = None) -> list[str]:
    """Nazwy otwartych kart workerów w Herdr wg `is_worker_tab` (AGP-035, AGP-039)."""
    excl = (exclude_ticket or "").strip().lower()
    client = _live_herdr_client()
    snap = client.get_snapshot() if client is not None else None
    if snap and isinstance(snap.get("tabs"), list):
        herdr_layout.repair_herdr_tab_labels(client)
        snap = client.get_snapshot() or snap
        return [w["label"] for w in herdr_layout.worker_tabs_from_snapshot(snap) if not excl or w["label"].lower() != excl]
    names: list[str] = []
    for t in herdr_layout.herdr_list_terminals():
        lbl = str(t.get("name") or t.get("id") or "").strip()
        if lbl and (not excl or lbl.lower() != excl) and herdr_layout.is_worker_tab(lbl, [{"cwd": t.get("cwd", "")}]):
            names.append(lbl)
    return names


def count_active_herdr_workers(exclude_ticket: str | None = None) -> int:
    """Liczba otwartych kart workerów w Herdr (to samo kryterium co `list_active_herdr_workers`)."""
    return len(list_active_herdr_workers(exclude_ticket))


def herdr_focus_task_tab(ticket: str, worktree_path: Path | str | None = None) -> bool:
    """Przełącza fokus na kartę zadania z działającym agentem; True ⇒ already_running (AGP-039, AGP-080)."""
    client = _live_herdr_client()
    if client is None:
        return False
    snap = client.get_snapshot()
    tab_id = herdr_layout.find_worker_tab(snap, ticket, worktree_path)
    if not tab_id or herdr_supervisor.idle_shell_pane(client, snap, tab_id):
        return False
    client.send_socket_request("tab.focus", {"tab_id": tab_id})
    return True


def herdr_close_task_tab(ticket: str, worktree_path: Path | str | None = None) -> bool:
    """Zamyka kartę zadania (`tab.close`, kończy proces agenta); True także, gdy karty już nie ma."""
    if not herdr_ops.is_herdr_available():
        return True
    client = _live_herdr_client()
    if client is None:
        return herdr_close_worker(ticket)
    snap = client.get_snapshot()
    if not snap:
        return False
    tab_id = herdr_layout.find_worker_tab(snap, ticket, worktree_path)
    if not tab_id:
        return True
    res = client.send_socket_request("tab.close", {"tab_id": tab_id})
    return bool(res and "result" in res and "error" not in res)


class HerdrTaskTerminalPort:
    """Implementacja `task_manager.TerminalPort`: karta Herdr zadania + kafel starej siatki tmux."""

    def close_task_terminal(self, ticket: str, worktree_path: Path | str | None) -> bool:
        try:
            closed = herdr_close_task_tab(ticket, worktree_path)
        except Exception as e:
            logger.warning("Błąd zamykania karty Herdr zadania %s: %s", ticket, e)
            closed = False
        try:
            tmux_ops.tmux_close_worker_pane(ticket)
        except Exception as e:
            logger.debug("Brak kafelka tmux do zamknięcia dla %s: %s", ticket, e)
        return closed


def sweep_orphan_worker_tabs(is_ticket_closed: Callable[[str], bool], client: Any | None = None) -> list[str]:
    """Zamyka karty workerów zadań `CLOSED` albo bez katalogu worktree; nigdy kart systemowych ani `git-NNNN`."""
    client = client or _live_herdr_client()
    snap = client.get_snapshot() if client is not None else None
    if not snap:
        return []
    closed: list[str] = []
    for w in herdr_layout.worker_tabs_from_snapshot(snap):
        if (bool(w["worktree"]) and not Path(w["worktree"]).is_dir()) or (w["ticket"] and is_ticket_closed(w["ticket"])):
            res = client.send_socket_request("tab.close", {"tab_id": w["tab_id"]})
            if res and "result" in res:
                closed.append(w["label"])
                logger.info("Zamiatanie: zamknięto osieroconą kartę workera %s.", w["label"])
    return closed


class HerdrSupervisorPort:
    """Adapter `src.ai_switch.SupervisorPort` na Herdr (karty workerów + restart Zarządcy) — AGP-035."""

    def __init__(self, workspace: Path | str | None = None) -> None:
        self.workspace = Path(workspace).resolve() if workspace else herdr_ops.get_workspace_root()

    def ensure_ready(self) -> bool:
        return herdr_supervisor.ensure_herdr_server(workspace=self.workspace)

    def list_workers(self) -> list[str]:
        return list_active_herdr_workers()

    def restart_supervisor(self) -> tuple[bool, str]:
        return herdr_supervisor.restart_herdr_supervisor(self.workspace)


def herdr_open_worker(ticket: str, work_dir: Path | str, command: str | None = None, max_agents: int | None = None) -> bool:
    """Tworzy nową kartę workera w Herdr (tab.create) z kontrolą duplikatów i limitu max_concurrent_agents (AGP-034)."""
    if not herdr_ops.is_herdr_available():
        return False
    wpath = str(Path(work_dir).resolve())
    wpath_norm = wpath.replace("\\", "/").lower()
    if ("pytest-of-" in wpath_norm or "/tmp/pytest" in wpath_norm) and "PYTEST_CURRENT_TEST" not in os.environ:
        logger.warning("Zablokowano herdr_open_worker dla katalogu testowego pytest: %s (%s)", ticket, wpath)
        return False

    hc = herdr_ops.get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        # AGP-080: synchronizacja kart (pierwsza w procesie) nie otwiera Terminala Gita dla startowanego worktree.
        with herdr_supervisor.worktree_starting(work_dir):
            herdr_supervisor.ensure_herdr_supervisor(work_dir)
            client = HerdrClient()
            if client.is_socket_available():
                with _HERDR_OPEN_LOCK:
                    return _herdr_open_worker_locked(client, ticket, work_dir, wpath, command, max_agents)

    cmd_args = [hc, "run", "--bg", "--name", ticket, "--cwd", wpath]
    cmd_args.extend(shlex.split(command) if command else ["bash"])
    try:
        return subprocess.run(cmd_args, capture_output=True, check=False, timeout=5.0).returncode == 0
    except Exception as e:
        logger.warning("Błąd uruchamiania workera %s w Herdr: %s", ticket, e)
        return False


_HERDR_OPEN_LOCK = threading.Lock()


def _herdr_open_worker_locked(
    client: Any, ticket: str, work_dir: Path | str, wpath: str, command: str | None, max_agents: int | None
) -> bool:
    """Sprawdzenie istniejącej karty, limitu i `tab.create` jako jedna sekcja krytyczna (AGP-039)."""
    herdr_supervisor.cleanup_orphaned_herdr_panes(client)
    # 1. Karta zadania już istnieje: bez duplikatu; bezczynna powłoka dostaje polecenie agenta (AGP-080), inaczej tylko fokus
    snap = client.get_snapshot()
    existing_tab_id = herdr_layout.find_worker_tab(snap, ticket, wpath) or client.resolve_tab_id(ticket)
    if existing_tab_id:
        idle_pane = herdr_supervisor.idle_shell_pane(client, snap, existing_tab_id) if command else None
        if idle_pane:
            client.send_terminal_input(idle_pane, in_task_dir(command, wpath))
            logger.info("Agent %s uruchomiony w istniejącej karcie (panel %s z bezczynną powłoką).", ticket, idle_pane)
        client.send_socket_request("tab.focus", {"tab_id": existing_tab_id})
        return True
    # 2. Limit „Max agentów” i licznik kart (AGP-059/AGP-072: can_start)
    from src.agent_limits import can_start

    decision = can_start(work_dir, ticket=ticket, client=client, max_agents=max_agents)
    if not decision.allowed:
        logger.warning("Zablokowano powołanie workera %s w Herdr: %s", ticket, decision.message)
        return False
    # 3. AGP-061: karta w przestrzeni repozytorium bazowego worktree (nigdy w `Supervisor`)
    result = herdr_spaces.open_tab_in_space(client, ticket, wpath, herdr_spaces.space_label_for_repo(work_dir), focus=True)
    if result is None:
        return False
    pane_id = herdr_spaces.root_pane_id(result)
    if command and pane_id:
        client.send_terminal_input(pane_id, in_task_dir(command, wpath))
    return True


def herdr_close_worker(ticket: str) -> bool:
    """Zamyka kartę lub kafel workera w Herdr (tab.close / pane.close lub hc kill && hc rm)."""
    if not herdr_ops.is_herdr_available():
        return False
    hc = herdr_ops.get_herdr_bin()
    if hc == "herdr":
        from src.herdr_client import HerdrClient
        client = HerdrClient()
        if client.is_socket_available():
            tid = client.resolve_tab_id(ticket)
            if tid:
                return bool((client.send_socket_request("tab.close", {"tab_id": tid}) or {}).get("result"))
            pid = client.resolve_pane_id(ticket)
            if pid:
                return bool((client.send_socket_request("pane.close", {"pane_id": pid}) or {}).get("result"))
            return False
    try:
        subprocess.run([hc, "kill", ticket], capture_output=True, check=False, timeout=3.0)
        subprocess.run([hc, "rm", ticket], capture_output=True, check=False, timeout=3.0)
        return True
    except Exception as e:
        logger.warning("Błąd zamykania workera %s w Herdr: %s", ticket, e)
        return False


def _submit_command(client: Any, pane_id: str, command: str) -> None:
    """Wpisuje polecenie do panelu Herdr i zatwierdza Enterem (AGP-128: Herdr 0.9.5 ignoruje `submit`)."""
    client.send_socket_request("pane.send_input", {"pane_id": pane_id, "text": command})
    client.send_socket_request("pane.send_keys", {"pane_id": pane_id, "keys": ["enter"]})


def create_terminal_tab(
    name: str | None = None, command: str | None = None, session_name: str = "herder-grid", repo: Path | str | None = None, workspace_id: str | None = None
) -> dict[str, Any]:
    """Tworzy nowy Terminal Gita / kartę w Herdr (tab.create) lub w siatce tmux (AGP-087)."""
    ws = herdr_ops.get_workspace_root()
    if repo:
        from src.workspace_repos import find_repo
        found = find_repo(str(repo), ws) if isinstance(repo, str) and not Path(repo).is_dir() else Path(repo).resolve()
        git_cwd = found if (found and (found / ".git").exists()) else ws
    else:
        git_cwd = next((ws / cand for cand in ("AgentPulse", "secound-brain") if (ws / cand / ".git").exists()), ws) if not (ws / ".git").exists() else ws
    from src.git_ops import resolve_base_repo
    repo_name = resolve_base_repo(git_cwd).name
    tab_name = name.strip() if name and name.strip() else f"git·{repo_name}"

    if herdr_ops.is_herdr_available():
        if herdr_ops.get_herdr_bin() == "herdr":
            from src.herdr_client import HerdrClient
            herdr_supervisor.ensure_herdr_supervisor(ws)
            client = HerdrClient()
            if client.is_socket_available():
                snap = client.get_snapshot() or {}
                if workspace_id:
                    ws_label = herdr_spaces.space_label(snap, workspace_id)
                    target_repo = herdr_spaces.repo_for_space(snap, workspace_id, ws) or git_cwd
                    space = ws_label or herdr_spaces.space_label_for_repo(target_repo)
                    cwd = target_repo
                    raw = client.send_socket_request("tab.create", {"label": tab_name, "cwd": str(cwd), "focus": True, "workspace_id": workspace_id})
                    raw_data = (raw or {}).get("result") if "error" not in (raw or {}) else None
                    if raw_data:
                        tab_id = str((raw_data.get("tab") or {}).get("tab_id") or raw_data.get("tab_id") or tab_name)
                        pane_id = herdr_spaces.root_pane_id(raw_data) or tab_id
                        if command and pane_id:
                            _submit_command(client, pane_id, command)
                        return {"status": "ok", "id": tab_id, "pane_id": pane_id, "name": tab_name, "mode": "herdr", "workspace_id": workspace_id}
                space = herdr_spaces.space_label_for_repo(git_cwd)
                result = herdr_spaces.open_tab_in_space(client, tab_name, git_cwd, space, focus=True)
                if result is not None:
                    tab_id = str((result.get("tab") or {}).get("tab_id") or result.get("tab_id") or tab_name)
                    pane_id = herdr_spaces.root_pane_id(result) or tab_id
                    if command and pane_id:
                        _submit_command(client, pane_id, command)
                    return {"status": "ok", "id": tab_id, "pane_id": pane_id, "name": tab_name, "mode": "herdr"}
        ok = herdr_open_worker(ticket=tab_name, work_dir=git_cwd, command=command)
        return {"status": "ok" if ok else "warning", "id": tab_name, "name": tab_name, "mode": "herdr"}

    if tmux_ops.is_tmux_available():
        ok = tmux_ops.tmux_open_worker_pane(ticket=tab_name, work_dir=ws, command=command, session_name=session_name)
        if not ok:
            ok = tmux_ops.tmux_split_window("h", session_name=session_name)
        return {"status": "ok" if ok else "warning", "id": tab_name, "name": tab_name, "mode": "tmux"}

    return {"status": "ok", "id": tab_name, "name": tab_name, "mode": "fallback"}


def close_terminal_tab(target: str, session_name: str = "herder-grid") -> bool:
    """Zamyka wskazany terminal / kartę (Herdr lub tmux)."""
    if herdr_ops.is_herdr_available():
        herdr_close_worker(target)
    if tmux_ops.is_tmux_available() and tmux_ops.tmux_has_session(session_name):
        if target.startswith("%"):
            subprocess.run(["tmux", "kill-pane", "-t", target], capture_output=True, check=False)
            tmux_ops.tmux_select_layout("tiled", session_name)
            return True
        return tmux_ops.tmux_close_worker_pane(target, session_name)
    return True


def _idle_worker_tab_ids() -> set[str]:
    """Karty workerów z samą bezczynną powłoką: nie są agentami na `/api/terminal/agents` (AGP-080)."""
    client = _live_herdr_client()
    snap = client.get_snapshot() if client is not None else None
    if not snap:
        return set()
    return {w["tab_id"] for w in herdr_layout.worker_tabs_from_snapshot(snap) if herdr_supervisor.idle_shell_pane(client, snap, w["tab_id"])}


def get_workspaces_summary(agents: list[dict[str, Any]] | None = None, client: Any | None = None) -> tuple[list[dict[str, Any]], str | None]:
    """Zwraca podsumowanie przestrzeni roboczych oraz id aktywnej przestrzeni (AGP-087)."""
    c = client if client is not None else _live_herdr_client()
    snap = c.get_snapshot() if c is not None else None
    if snap and isinstance(snap.get("panes"), list):
        f_tab = next((t for t in snap.get("tabs", []) if t.get("focused")), None)
        active_ws = str(snap.get("focused_workspace_id") or (f_tab or {}).get("workspace_id") or "")
        ws_items = snap.get("workspaces") or []
        if not ws_items:
            active_ws = active_ws or "w1"
            return [{"workspace_id": active_ws, "label": herdr_spaces.SUPERVISOR_SPACE, "active": True, "is_split": any((a.get("pane_count") or 1) > 1 for a in (agents or [])), "pane_count": len(snap.get("panes", [])) or 1, "agent_count": len(agents or [])}], active_ws
        active_ws = active_ws or str(ws_items[0].get("workspace_id") or "w1")
        res: list[dict[str, Any]] = []
        for w in ws_items:
            wid = str(w.get("workspace_id") or "")
            panes = herdr_spaces.panes_in_space(snap, wid)
            t_counts: dict[str, int] = {}
            for p in panes:
                tid = str(p.get("tab_id") or "")
                t_counts[tid] = t_counts.get(tid, 0) + 1
            res.append({
                "workspace_id": wid, "label": str(w.get("label") or wid), "active": wid == active_ws,
                "is_split": any(c > 1 for c in t_counts.values()), "pane_count": len(panes) or 1,
                "agent_count": len([a for a in (agents or []) if str(a.get("workspace_id")) == wid]),
            })
        return res, active_ws
    p_cnt = sum(a.get("pane_count", 1) for a in (agents or [])) or len(agents or []) or 1
    return [{"workspace_id": "default", "label": "Główna", "active": True, "is_split": any((a.get("pane_count") or 1) > 1 for a in (agents or [])), "pane_count": p_cnt, "agent_count": len(agents or [])}], "default"


def get_active_agents_list(session_name: str = "herder-grid") -> list[dict[str, Any]]:
    """Zwraca ujednoliconą listę aktywnych agentów i terminali (Herdr/tmux) ze statusami."""
    from src.question_buffer import get_question_buffer
    agents: list[dict[str, Any]] = []
    pending_human = get_question_buffer().get_grouped_summary().get("pending_human", {})

    if herdr_ops.is_herdr_available():
        client = _live_herdr_client()
        snap = client.get_snapshot() if client is not None else None
        terminals = herdr_layout.herdr_list_terminals()
        idle_tabs = _idle_worker_tab_ids()
        has_supervisor = False
        for t in terminals:
            t_name = str(t.get("name") or t.get("id") or "worker")
            if str(t.get("tab_id") or t.get("id") or "") in idle_tabs:
                continue
            if t_name == "supervisor":
                has_supervisor = True
            is_blocked = t_name in pending_human or t.get("state") == "blocked"
            ws_id = str(t.get("workspace_id") or "")
            if not ws_id and snap:
                tab_id = str(t.get("tab_id") or t.get("id") or "")
                ws_id = herdr_spaces.space_of_tab(snap, tab_id) or ""
            if not ws_id and t_name == "supervisor" and snap:
                ws_id = herdr_spaces.find_space(snap, herdr_spaces.SUPERVISOR_SPACE) or "w1"
            space_lbl = str(t.get("space") or (herdr_spaces.space_label(snap, ws_id) if snap else "") or (herdr_spaces.SUPERVISOR_SPACE if t_name == "supervisor" else ""))
            agents.append({
                "id": str(t.get("id") or t_name), "name": t_name, "title": f"Nadzorca (Herder)" if t_name == "supervisor" else f"Worker {t_name}",
                "role": "supervisor" if t_name == "supervisor" else "worker", "status": "blocked" if is_blocked else (t.get("state") or "working"),
                "active": bool(t.get("active", False)), "has_pending_question": t_name in pending_human, "pending_questions_count": len(pending_human.get(t_name, [])),
                "pane_count": int(t.get("pane_count", 1)), "workspace_id": ws_id, "space": space_lbl, "agent": pane_agent(snap, t.get("pane_id")),
            })
        if not has_supervisor:
            sup_ws = (herdr_spaces.find_space(snap, herdr_spaces.SUPERVISOR_SPACE) if snap else None) or "w1"
            agents.insert(0, {
                "id": "supervisor", "name": "supervisor", "title": "Nadzorca (Herder)", "role": "supervisor", "status": "working", "active": True,
                "has_pending_question": False, "pending_questions_count": 0, "pane_count": 1, "workspace_id": sup_ws, "space": herdr_spaces.SUPERVISOR_SPACE, "agent": None,
            })
        else:
            agents.sort(key=lambda a: 0 if a.get("role") == "supervisor" else 1)
        return agents

    # Fallback tmux
    panes = tmux_ops.tmux_list_panes(session_name)
    if not panes:
        return [{
            "id": "supervisor", "name": "supervisor", "title": "Nadzorca (Herder)", "role": "supervisor",
            "status": "working", "active": True, "has_pending_question": False, "pending_questions_count": 0,
            "pane_count": 1, "workspace_id": "default", "space": "Główna",
        }]

    for idx, p in enumerate(panes):
        title = p.get("title") or ("supervisor" if idx == 0 else f"worker-{idx}")
        is_sup = idx == 0 or "supervisor" in title.lower() or "herder" in title.lower()
        t_name = "supervisor" if is_sup else title
        is_blocked = t_name in pending_human
        agents.append({
            "id": p.get("pane_id") or f"%{idx}", "name": t_name,
            "title": "Nadzorca (Herder)" if is_sup else f"Worker {t_name}",
            "role": "supervisor" if is_sup else "worker",
            "status": "blocked" if is_blocked else "working",
            "active": bool(p.get("active", False)), "has_pending_question": is_blocked,
            "pending_questions_count": len(pending_human.get(t_name, [])),
            "pane_count": 1, "workspace_id": "default", "space": "Główna",
        })
    return agents
