"""Fasada mostka terminala (AGP-027 → AGP-040): reeksport nazw z modułów o jednej odpowiedzialności.

Kod żyje w: `src.herdr_ops` (dostępność i konfiguracja Herdr), `src.herdr_layout` (tożsamość i etykiety kart,
układ siatki), `src.tmux_ops` (tmux), `src.herdr_supervisor` (Agent Zarządca), `src.herdr_workers` (karty workerów),
`src.herder_tui` (pulpit Herder i Szybkie Akcje), `src.pty_ws` (WebSocket PTY). Dotychczasowe importy
`from src.terminal_bridge import …` działają bez zmian; łatki testów celują w moduł, który nazwy używa.
Wejście `python -m src.terminal_bridge --herder` (polecenie startowe kart Herdr i tmux) zostaje tutaj.
"""
from __future__ import annotations

import subprocess  # noqa: F401  reeksport fasady: strażnik terminala (tests/conftest.py) i testy AGP-033
import sys
import time  # noqa: F401  reeksport fasady: testy łatają `src.terminal_bridge.time.sleep`

from src.herdr_ops import (  # noqa: F401
    _ensure_git_bash_environment,
    _ensure_herdr_config_file,
    _GIT_BASH_RC_CONTENT,
    build_herdr_start_command,
    get_herdr_bin,
    get_workspace_root,
    herdr_has_terminal,
    is_herdr_available,
)
from src.herdr_layout import (  # noqa: F401
    _extract_worktree_ticket,
    _infer_pane_label,
    _PANE_TAB_LABELS,
    _pane_worktree_dirs,
    DELETED_SUFFIX,
    find_worker_tab,
    herdr_arrange_layout,
    herdr_list_terminals,
    is_worker_tab,
    repair_herdr_tab_labels,
    strip_deleted_suffix,
    SYSTEM_TABS,
    WORKER_LABEL_RE,
    worker_tabs_from_snapshot,
)
from src.tmux_ops import (  # noqa: F401
    build_tmux_start_command,
    is_tmux_available,
    sync_herder_grid,
    tmux_close_worker_pane,
    tmux_enter_copy_mode,
    tmux_has_session,
    tmux_kill_current_pane,
    tmux_list_panes,
    tmux_open_worker_pane,
    tmux_select_layout,
    tmux_select_next_pane,
    tmux_select_pane,
    tmux_send_keys,
    tmux_split_window,
)
from src.herdr_supervisor import (  # noqa: F401
    _AGENT_TOOL_RE,
    _expected_supervisor_tool,
    _pane_foreground,
    _replace_supervisor_pane,
    _resolve_supervisor_agent_cmd,
    _SUPERVISOR_BOOTSTRAPPED_PANES,
    cleanup_orphaned_herdr_panes,
    detect_agent_tool,
    ensure_herdr_supervisor,
    repair_worktree_gitdir_paths,
    restart_herdr_supervisor,
    sync_active_worktrees_to_herdr,
)
from src.herdr_workers import (  # noqa: F401
    _HERDR_OPEN_LOCK,
    _herdr_open_worker_locked,
    _live_herdr_client,
    close_terminal_tab,
    count_active_herdr_workers,
    create_terminal_tab,
    get_active_agents_list,
    get_max_concurrent_agents_limit,
    herdr_close_task_tab,
    herdr_close_worker,
    herdr_focus_task_tab,
    herdr_open_worker,
    HerdrSupervisorPort,
    HerdrTaskTerminalPort,
    list_active_herdr_workers,
    sweep_orphan_worker_tabs,
)
from src.herder_tui import (  # noqa: F401
    _get_quick_actions_file,
    _herder_api_call,
    DEFAULT_QUICK_ACTIONS,
    get_quick_actions,
    herdr_pane_extra_action,
    render_herder_dashboard,
    run_herder_tui,
    save_quick_actions,
)
from src.pty_ws import (  # noqa: F401
    bridge_manager,
    compute_accept_key,
    fcntl,
    get_default_shell,
    get_terminal_status,
    handle_websocket,
    is_pty_available,
    pty,
    PTY_AVAILABLE,
    read_websocket_frame,
    recv_exact,
    send_websocket_frame,
    TerminalBridgeManager,
    TerminalSession,
    termios,
    WS_GUID,
)


if __name__ == "__main__":
    if "--herder" in sys.argv:
        run_herder_tui()
