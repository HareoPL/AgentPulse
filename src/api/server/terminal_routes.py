"""Endpointy Web Terminala PTY, siatki Herdr/tmux oraz bufora pytań workerów (`/terminal`, `/ws/terminal`, `/api/terminal/*`, `/api/herdr/questions*`)."""
from __future__ import annotations

import json
import logging
import subprocess
import urllib.parse
from typing import Any, Callable

from src.api.server.config_routes import server_symbol
from src.domain.agent_panes import is_agent_pane
from src.terminal_bridge import (
    close_terminal_tab,
    create_terminal_tab,
    get_active_agents_list,
    get_terminal_status,
    handle_websocket,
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

_SIMPLE_PANE_ACTIONS: dict[str, Callable[[], bool]] = {
    "split_h": lambda: tmux_split_window("h"),
    "split_v": lambda: tmux_split_window("v"),
    "kill": tmux_kill_current_pane,
    "next": tmux_select_next_pane,
    "copy_mode": tmux_enter_copy_mode,
}

_EXTRA_PANE_ACTIONS: frozenset[str] = frozenset({
    "swap_panes",
    "resize_pane",
    "clear_pane",
    "reload_config",
    "sync_worktrees",
    "start_agent",
    "supervisor_output",
    "get_quick_actions",
    "save_quick_actions",
})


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
        msg = f"Worker {ticket}: {res.error} — nic nie wpisano." if res.error else f"Okno zgody na narzędzie workera {ticket} przyjmuje tylko jednocyfrowy numer opcji — nic nie wpisano."
    else:
        msg = f"Odpowiedź zapisana w buforze, ale terminal {ticket} nie przyjął wejścia."
    if not sent and q_id:
        buf.mark_escalated_to_human(q_id, reason=msg)
    return {"status": "ok" if sent else "warning", "ticket": ticket, "question_id": q_id, "sent_to_terminal": sent, "message": msg}


def _handle_terminal_page(handler: Any) -> None:
    handler._serve_static_file("/terminal.html")


def _handle_terminal_status(handler: Any) -> None:
    handler._send_json(200, get_terminal_status())


def _handle_terminal_config_get(handler: Any) -> None:
    from src.terminal_config import get_terminal_ui_config

    cfg = get_terminal_ui_config()
    handler._send_json(200, {"status": "ok", "config": cfg})


def _handle_terminal_agents(handler: Any) -> None:
    from src.herdr_workers import get_workspaces_summary

    agents_fn = server_symbol("get_active_agents_list", get_active_agents_list)
    agents = agents_fn()
    workspaces, active_ws_id = get_workspaces_summary(agents)
    handler._send_json(200, {
        "status": "ok",
        "agents_count": len(agents),
        "agents": agents,
        "workspaces": workspaces,
        "active_workspace_id": active_ws_id,
    })


def _handle_terminal_grid(handler: Any) -> None:
    panes = tmux_list_panes()
    herdr_avail = server_symbol("is_herdr_available", is_herdr_available)()
    terminals = herdr_list_terminals() if herdr_avail else []
    handler._send_json(200, {
        "status": "ok",
        "tmux_available": is_tmux_available(),
        "herdr_available": herdr_avail,
        "panes": panes,
        "terminals": terminals,
    })


def _handle_herdr_questions_get(handler: Any) -> None:
    from src.question_buffer import get_question_buffer

    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    summary = buf.get_grouped_summary()
    summary["status"] = "ok"
    summary["herdr_available"] = server_symbol("is_herdr_available", is_herdr_available)()
    handler._send_json(200, summary)


def _parse_ws_params(raw_path: str) -> tuple[str, int, int]:
    """Odczytuje opcjonalne parametry `terminal`, `cols` i `rows` z query stringa WebSocket."""
    terminal_name, cols, rows = "supervisor", 100, 30
    if "?" not in raw_path:
        return terminal_name, cols, rows
    try:
        q = urllib.parse.parse_qs(raw_path.split("?", 1)[1])
        if q.get("terminal") and q["terminal"][0]:
            terminal_name = q["terminal"][0].strip()
        if q.get("cols") and q["cols"][0].isdigit():
            cols = int(q["cols"][0])
        if q.get("rows") and q["rows"][0].isdigit():
            rows = int(q["rows"][0])
    except Exception:
        pass
    return terminal_name, cols, rows


def _handle_terminal_ws(handler: Any) -> None:
    upgrade = handler.headers.get("Upgrade", "").strip().lower()
    if upgrade != "websocket":
        handler.send_error(400, "Wymagany protokół WebSocket (nagłówek Upgrade: websocket)")
        return
    key = handler.headers.get("Sec-WebSocket-Key", "").strip()
    if not key:
        handler.send_error(400, "Brak nagłówka Sec-WebSocket-Key")
        return
    handler.close_connection = True
    terminal_name, cols, rows = _parse_ws_params(handler.path)
    ws_fn = server_symbol("handle_websocket", handle_websocket)
    ws_fn(handler.connection, key, cols=cols, rows=rows, terminal_name=terminal_name)


def _send_invalid_terminal_config(handler: Any, message: str) -> None:
    handler._send_json(400, {
        "status": "error",
        "reason": "invalid_terminal_config",
        "message": message,
    })


def _parse_terminal_config_body(handler: Any) -> dict[str, Any] | None:
    """Waliduje i dekoduje ciało JSON `POST /api/terminal/config`; przy błędzie wysyła 400."""
    content_len_header = handler.headers.get("Content-Length", "").strip()
    try:
        content_len = int(content_len_header) if content_len_header else 0
    except ValueError:
        content_len = 0
    if content_len <= 0:
        _send_invalid_terminal_config(handler, "Missing or empty request body")
        return None
    raw_body = handler.rfile.read(content_len)
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except Exception as e:
        _send_invalid_terminal_config(handler, f"Malformed JSON: {e}")
        return None
    if not isinstance(payload, dict):
        _send_invalid_terminal_config(handler, "JSON body must be an object")
        return None
    return payload


def _handle_terminal_config_post(handler: Any) -> None:
    payload = _parse_terminal_config_body(handler)
    if payload is None:
        return
    from src.terminal_config import save_terminal_ui_config

    try:
        saved = save_terminal_ui_config(payload)
    except ValueError as e:
        _send_invalid_terminal_config(handler, str(e))
        return
    handler._send_json(200, {"status": "ok", "config": saved})


def _apply_herdr_layout(layout: str, ws_id: str | None) -> bool:
    if not server_symbol("is_herdr_available", is_herdr_available)():
        return False
    from src.herdr_client import HerdrClient
    from src.herdr_layout import herdr_arrange_layout

    client = HerdrClient()
    return herdr_arrange_layout(client, layout, workspace_id=ws_id) if client.is_socket_available() else False


def _maybe_resize_tmux_grid(cols: int, rows: int) -> None:
    if cols > 0 and rows > 0 and is_tmux_available() and tmux_has_session("herder-grid"):
        subprocess.run(
            ["tmux", "resize-window", "-t", "herder-grid", "-x", str(cols), "-y", str(rows)],
            capture_output=True,
            check=False,
        )


def _handle_terminal_layout(handler: Any) -> None:
    raw = handler._read_json_body()
    body = raw if isinstance(raw, dict) else {}
    layout = str(body.get("layout", "tiled"))
    cols = int(body["cols"]) if body.get("cols") else 0
    rows = int(body["rows"]) if body.get("rows") else 0
    ws_id = str(body["workspace_id"]).strip() if body.get("workspace_id") else None
    _maybe_resize_tmux_grid(cols, rows)
    ok = _apply_herdr_layout(layout, ws_id) or tmux_select_layout(layout)
    handler._send_json(200, {"status": "ok" if ok else "warning", "layout": layout, "applied": ok, "workspace_id": ws_id})


def _handle_terminal_grid_sync(handler: Any) -> None:
    handler._send_json(200, sync_herder_grid())


def _focus_herdr_workspace(target_ws: str) -> bool:
    """Przełącza aktywną przestrzeń roboczą Herdr i ustawia fokus na pierwszą jej kartę."""
    if not target_ws or not server_symbol("is_herdr_available", is_herdr_available)():
        return False
    from src.herdr_client import HerdrClient

    client = HerdrClient()
    if not client.is_socket_available():
        return False
    snap = client.get_snapshot() or {}
    client.send_socket_request("workspace.focus", {"workspace_id": target_ws})
    tabs = [t for t in snap.get("tabs", []) if isinstance(t, dict) and str(t.get("workspace_id")) == target_ws]
    if tabs:
        client.send_socket_request("tab.focus", {"tab_id": str(tabs[0].get("tab_id"))})
    return True


def _run_extra_pane_action(act: str, target: str, body: dict[str, Any]) -> dict[str, Any]:
    if act == "save_quick_actions" and "actions" in body:
        direction = json.dumps(body.get("actions", []), ensure_ascii=False)
    else:
        direction = str(body.get("direction", "") or body.get("agent", "") or "right").strip()
    return herdr_pane_extra_action(act, target=target, direction=direction)


def _run_standard_pane_action(act: str, target: str, keys: str, body: dict[str, Any]) -> bool:
    """Obsługuje proste akcje tmux oraz `close_tab`/`kill_worker`, `focus` i `send_keys`."""
    simple_fn = _SIMPLE_PANE_ACTIONS.get(act)
    if simple_fn is not None:
        return simple_fn()
    if act in ("close_tab", "kill_worker") and target:
        return close_terminal_tab(target)
    if act == "focus" and target:
        return tmux_select_pane(target)
    if act == "send_keys" and keys:
        return tmux_send_keys(keys, target=target or None, enter=bool(body.get("enter", True)))
    return False


def _is_quoted_question_send(act: str, body: dict[str, Any]) -> bool:
    """AGP-196: wyłącznie JSON `true` (nie napis `"true"`) włącza sprawdzenie karty celu przed `send_keys`."""
    return act == "send_keys" and body.get("quoted_question") is True


def _verified_agent_pane_id(target: str) -> str | None:
    """`pane_id` karty celu z działającym agentem CLI na żywej migawce Herdr; inaczej `None` (powłoka, brak Herdr)."""
    if not target or not server_symbol("is_herdr_available", is_herdr_available)():
        return None
    from src.herdr_client import HerdrClient

    client = HerdrClient()
    if not client.is_socket_available():
        return None
    pane_id = client.resolve_pane_id(target)
    return pane_id if pane_id and is_agent_pane(client.get_snapshot(), pane_id) else None


def _send_quoted_question(handler: Any, target: str, keys: str, body: dict[str, Any]) -> None:
    """Cytat pytania workera (tekst agenta AI) trafia tylko do sprawdzonego panelu z agentem, nigdy do powłoki."""
    pane_id = _verified_agent_pane_id(target)
    if pane_id is None:
        logger.warning("AGP-196: odrzucono send_keys z cytatem pytania do karty bez agenta: %r", target)
        message = f"Karta {target or '(brak celu)'} nie ma uruchomionego agenta CLI — tekst z cytatem pytania workera nie trafi do powłoki, nic nie wysłano."
        handler._send_json(409, {"status": "error", "reason": "target_not_agent", "message": message})
        return
    ok = bool(keys) and tmux_send_keys(keys, target=pane_id, enter=bool(body.get("enter", True)))
    handler._send_json(200, {"status": "ok" if ok else "warning", "action": "send_keys", "applied": ok, "target": target})


def _handle_create_tab_action(handler: Any, body: dict[str, Any], target: str, ws_id: str | None) -> None:
    name = str(body.get("name", "")).strip()
    cmd = str(body.get("command", "")).strip()
    repo_param = body.get("repo") or body.get("repository")
    create_fn = server_symbol("create_terminal_tab", create_terminal_tab)
    res = create_fn(name=name or target, command=cmd or None, repo=repo_param, workspace_id=ws_id)
    handler._send_json(200, res)


def _handle_terminal_pane_action(handler: Any) -> None:
    raw = handler._read_json_body()
    body = raw if isinstance(raw, dict) else {}
    act = str(body.get("action", ""))
    target = str(body.get("target", "")).strip()
    ws_id = str(body["workspace_id"]).strip() if body.get("workspace_id") else None

    if act in ("new_tab", "create_tab"):
        _handle_create_tab_action(handler, body, target, ws_id)
        return
    if act == "focus_workspace":
        target_ws = ws_id or target
        ok = _focus_herdr_workspace(target_ws)
        handler._send_json(200, {"status": "ok" if ok else "warning", "action": act, "applied": ok, "workspace_id": target_ws})
        return
    if act in _EXTRA_PANE_ACTIONS:
        handler._send_json(200, _run_extra_pane_action(act, target, body))
        return
    keys = str(body.get("keys", "")).strip()
    if _is_quoted_question_send(act, body):
        _send_quoted_question(handler, target, keys, body)
        return
    ok = _run_standard_pane_action(act, target, keys, body)
    handler._send_json(200, {"status": "ok" if ok else "warning", "action": act, "applied": ok, "target": target})


def _handle_herdr_questions_answer(handler: Any) -> None:
    body = handler._read_json_body()
    if not isinstance(body, dict):
        handler._send_json(400, {"status": "error", "message": "Niepoprawne ciało JSON"})
        return
    ticket = str(body.get("ticket", "")).strip()
    q_id = str(body.get("question_id", "")).strip()
    answer = str(body.get("answer", "")).strip()
    if not ticket or not answer:
        handler._send_json(400, {"status": "error", "message": "Wymagane pola: ticket oraz answer"})
        return
    from src.question_buffer import get_question_buffer

    db_path = getattr(handler, "db_path", None)
    buf = get_question_buffer(db_path=db_path) if db_path else get_question_buffer()
    if q_id:
        buf.mark_resolved_by_human(q_id, answer)
    handler._send_json(200, _deliver_human_answer(ticket, answer, buf, q_id))


_GET_TERMINAL_ROUTES: dict[str, Callable[[Any], None]] = {
    "/terminal": _handle_terminal_page,
    "/api/terminal/status": _handle_terminal_status,
    "/api/terminal/config": _handle_terminal_config_get,
    "/api/terminal/agents": _handle_terminal_agents,
    "/api/terminal/grid": _handle_terminal_grid,
    "/api/herdr/questions": _handle_herdr_questions_get,
    "/ws/terminal": _handle_terminal_ws,
}

_POST_TERMINAL_ROUTES: dict[str, Callable[[Any], None]] = {
    "/api/terminal/config": _handle_terminal_config_post,
    "/api/terminal/layout": _handle_terminal_layout,
    "/api/terminal/grid/sync": _handle_terminal_grid_sync,
    "/api/terminal/pane/action": _handle_terminal_pane_action,
    "/api/herdr/questions/answer": _handle_herdr_questions_answer,
}


def handle_terminal(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla Web Terminala PTY (`/terminal`, `/ws/terminal`, `/api/terminal/*`, `/api/herdr/questions*`)."""
    norm = parsed_path[:-1] if parsed_path.endswith("/") and len(parsed_path) > 1 else parsed_path
    routes = _GET_TERMINAL_ROUTES if method == "GET" else _POST_TERMINAL_ROUTES if method == "POST" else None
    route_fn = routes.get(norm) if routes is not None else None
    if route_fn is None:
        return False
    route_fn(handler)
    return True
