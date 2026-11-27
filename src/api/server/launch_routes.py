"""Endpointy uruchamiania Planisty i agenta wykonawczego (`/api/tasks/{repo_id}/launch-planner`, `/launch-agent`)."""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from src.ai_switch import PENDING_REASON
from src.api.server.config_routes import get_merged_config, server_symbol
from src.api.session_api import log_refusal
from src.cli_tool import resolve_cli_tool, tool_capabilities
from src.io_utils import resolve_apcfg_path
from src.launcher import TerminalUnavailableError
from src.planner_launch import PlannerBusyError, PlannerTerminalUnavailableError
from src.task_manager import (
    TaskBlockedError,
    WorktreePermissionError,
    launch_agent_cli,
    launch_planner_cli,
)

logger = logging.getLogger("agentpulse.server")

# AGP-104 (D-19): tryb bez kontroli uprawnień nigdy z ciała żądania startu (tylko z pliku konfiguracji).
BYPASS_PERMISSIONS_MODE = "bypassPermissions"
REASON_INVALID_MODE = "invalid_mode"


def resolve_launch_mode(
    handler: Any,
    body: dict[str, Any],
    ai_tool: str,
    cfg: dict[str, Any],
    ticket: str = "",
) -> str | None:
    """Tryb startu (D-19): z ciała tylko z listy trybów narzędzia i różny od `bypassPermissions`, brak ⇒ z pliku.

    Inny tryb z ciała ⇒ 400 `invalid_mode` (agent nie startuje) i wynik `None`.
    """
    requested = body.get("mode") or body.get("agent_mode")
    if requested is None or requested == "":
        return str(cfg.get("agent_mode") or "")
    allowed = [m["value"] for m in tool_capabilities(ai_tool)["modes"] if m["value"] != BYPASS_PERMISSIONS_MODE]
    if isinstance(requested, str) and requested in allowed:
        return requested
    log_refusal(handler, 400, REASON_INVALID_MODE)
    error = {
        "status": "error",
        "reason": REASON_INVALID_MODE,
        "message": f"Tryb spoza listy dozwolonych dla {ai_tool} (dozwolone z GUI: {', '.join(allowed)}).",
    }
    handler._send_json(400, {**error, "ticket": ticket} if ticket else error)
    return None


def _filter_claude_mode(ai_tool: str, mode: str) -> str:
    claude_modes = {val for m in tool_capabilities(ai_tool)["modes"] for val in (m["value"], m["flag"])}
    return mode if (not mode or mode in claude_modes) else ""


def _read_repo_key(repo_path: Path | None) -> str:
    gates_conf = (repo_path / "scripts" / "hooks" / "gates.conf") if repo_path else None
    if gates_conf is None or not gates_conf.is_file():
        return ""
    try:
        for line in gates_conf.read_text(encoding="utf-8").splitlines():
            if line.startswith("SET@@KEY@@"):
                return line.split("@@")[2].strip()
    except Exception:
        return ""
    return ""


def handle_launch_planner(handler: Any, repo_id: str) -> None:
    """Obsługuje POST /api/tasks/{repo_id}/launch-planner (Planista claude w karcie Herdr planner, AGP-045)."""
    body = handler._read_json_body()
    cfg = get_merged_config(resolve_apcfg_path(handler.repo_root, "agentpulse.json"))
    ai_tool = "claude"
    mode = resolve_launch_mode(handler, body, ai_tool, cfg)
    if mode is None:
        return
    mode = _filter_claude_mode(ai_tool, mode)
    repo_path = handler._resolve_repo_path(repo_id)
    planner_fn = server_symbol("launch_planner_cli", launch_planner_cli)
    try:
        result = planner_fn(
            ticket=body.get("ticket", ""),
            feature_description=body.get("feature_description", ""),
            ai_tool=ai_tool,
            model="",
            mode=mode,
            effort="",
            interactive=True,
            sandbox=bool(body.get("sandbox", cfg.get("sandbox", False))),
            skip_permissions=bool(cfg.get("skip_permissions", False)),
            repo_name=repo_path.name if repo_path else repo_id,
            repo_key=_read_repo_key(repo_path),
            target_repo_path=repo_path,
        )
        handler._send_json(200, result)
    except PlannerBusyError as e:
        logger.warning("launch-planner dla %s -> 409 (%s): %s", repo_id, e.reason, e)
        handler._send_json(409, {"status": "error", "reason": e.reason, "message": str(e), "saved_to": e.saved_to})
    except PlannerTerminalUnavailableError as e:
        logger.warning("launch-planner dla %s -> 503 (%s): %s", repo_id, e.reason, e)
        handler._send_json(503, {"status": "error", "reason": e.reason, "message": str(e)})
    except RuntimeError as e:
        logger.warning("Błąd walidacji launch-planner dla %s: %s", repo_id, e)
        handler._send_json(400, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd uruchamiania Planera CLI: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def _build_launch_agent_kwargs(
    handler: Any,
    body: dict[str, Any],
    cfg: dict[str, Any],
    ticket: str,
) -> dict[str, Any] | None:
    """Buduje parametry `launch_agent_cli` z ciała żądania i konfiguracji z walidacją trybu D-19."""
    ai_tool = resolve_cli_tool(body.get("ai_tool", ""), cfg)
    mode = resolve_launch_mode(handler, body, ai_tool, cfg, ticket=ticket)
    if mode is None:
        return None
    return {
        "role": body.get("role", ""),
        "ai_tool": ai_tool,
        "model": body.get("model") or cfg.get("default_model", ""),
        "mode": mode,
        "effort": body.get("effort") or cfg.get("effort", ""),
        "interactive": bool(body.get("interactive", cfg.get("interactive", True))),
        "sandbox": bool(body.get("sandbox", cfg.get("sandbox", False))),
        "skip_permissions": bool(cfg.get("skip_permissions", False)),
        "use_worktree": bool(body.get("use_worktree", True)),
    }


def _send_launch_permission_error(handler: Any, ticket: str, message: str) -> None:
    handler._send_json(403, {
        "status": "error",
        "message": message,
        "is_blocked": True,
        "reason": "worktree_permission_denied",
        "ticket": ticket,
    })


def _send_launch_runtime_error(handler: Any, repo_id: str, ticket: str, exc: RuntimeError) -> None:
    err_msg = str(exc)
    lowered = err_msg.lower()
    if "zablokowan" in lowered or "cykl" in lowered or "konflikt" in lowered:
        handler._send_json(409, {"status": "error", "message": err_msg, "is_blocked": True})
        return
    logger.warning("Błąd walidacji launch-agent dla %s w %s: %s", ticket, repo_id, exc)
    handler._send_json(400, {"status": "error", "message": err_msg})


def _execute_launch_agent(
    handler: Any,
    repo_id: str,
    ticket: str,
    repo_path: Path,
    kwargs: dict[str, Any],
) -> None:
    """Wywołuje `launch_agent_cli`, odświeża stan SQLite i mapuje wyjątki na kody HTTP 403/409/503/400/404/500."""
    try:
        launch_fn = server_symbol("launch_agent_cli", launch_agent_cli)
        result = launch_fn(repo_path, ticket, **kwargs)
        result["rescan_ok"] = handler._rescan_repo_now(repo_path)
        handler._send_json(200, result)
    except WorktreePermissionError as e:
        logger.warning("launch-agent %s w %s -> 403 (worktree_permission_denied): %s", ticket, repo_id, e)
        _send_launch_permission_error(handler, ticket, str(e))
    except PermissionError as e:
        logger.warning("launch-agent %s w %s -> 403 (PermissionError): %s", ticket, repo_id, e)
        hint_path = str(getattr(e, "filename", None) or repo_path)
        msg = f"Brak uprawnień do zapisu ({e}). Napraw uprawnienia poleceniem: docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {hint_path}"
        _send_launch_permission_error(handler, ticket, msg)
    except TaskBlockedError as e:
        logger.warning("launch-agent %s w %s -> 409 (%s): %s", ticket, repo_id, e.reason, e)
        handler._send_json(409, {"status": "error", "message": str(e), "is_blocked": True, "reason": e.reason, "ticket": ticket})
    except TerminalUnavailableError as e:
        logger.warning("launch-agent %s w %s -> 503 (%s): %s", ticket, repo_id, e.reason, e)
        handler._send_json(503, {"status": "error", "message": str(e), "reason": e.reason, "ticket": ticket, "rollback": e.rollback})
    except RuntimeError as e:
        _send_launch_runtime_error(handler, repo_id, ticket, e)
    except FileNotFoundError as e:
        logger.warning("Nie znaleziono repozytorium lub zadania %s w %s: %s", ticket, repo_id, e)
        handler._send_json(404, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd uruchamiania Agenta CLI: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_launch_agent(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje POST /api/tasks/{repo_id}/{ticket}/launch-agent."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    body = handler._read_json_body()
    cfg = get_merged_config(resolve_apcfg_path(handler.repo_root, "agentpulse.json"))
    kwargs = _build_launch_agent_kwargs(handler, body, cfg, ticket)
    if kwargs is None:
        return
    block = handler._ai_switch_service().launch_block_message()
    if block:
        logger.warning("launch-agent %s w %s -> 409 (%s): %s", ticket, repo_id, PENDING_REASON, block)
        handler._send_json(409, {"status": "error", "message": block, "is_blocked": True, "reason": PENDING_REASON, "ticket": ticket})
        return
    _execute_launch_agent(handler, repo_id, ticket, repo_path, kwargs)


def handle_launch(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla operacji uruchamiania agenta i planera."""
    if method != "POST":
        return False
    if m := re.match(r"^/api/tasks/([^/]+)/launch-planner/?$", parsed_path):
        handle_launch_planner(handler, m.group(1))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/launch-agent/?$", parsed_path):
        handle_launch_agent(handler, m.group(1), m.group(2))
        return True
    return False
