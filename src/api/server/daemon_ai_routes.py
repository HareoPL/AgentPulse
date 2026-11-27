"""Endpointy demona DAG (`/api/daemon/*`), przełącznika AI (`/api/ai-switch*`) oraz resetu Zarządcy."""
from __future__ import annotations

import logging
from typing import Any

from src.daemon import get_daemon_status, load_daemon_control, save_daemon_control
from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.server")

SUPERVISOR_RESET_PATH = "/api/herdr/supervisor/reset"  # AGP-055: ręczny reset sesji Zarządcy


def handle_daemon_status(handler: Any) -> None:
    """Obsługuje GET /api/daemon/status zwracający bieżący stan demona nadzorującego."""
    try:
        daemon_instance = getattr(handler.server, "daemon", None)
        if daemon_instance is not None:
            status_data = daemon_instance.get_status()
        else:
            target_repos = [handler._resolve_repo_path("default") or handler.repo_root]
            control_file = resolve_apcfg_path(handler.repo_root, "daemon_control.json")
            status_data = get_daemon_status(target_repos, control_file=control_file)
        handler._send_json(200, status_data)
    except Exception as e:
        logger.exception("Błąd pobierania statusu demona: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_daemon_control_get(handler: Any) -> None:
    """Obsługuje GET /api/daemon/control zwracający bieżący plik kontrolny daemon_control.json."""
    try:
        control_data = load_daemon_control(resolve_apcfg_path(handler.repo_root, "daemon_control.json"))
        handler._send_json(200, {"status": "ok", "control": control_data})
    except Exception as e:
        logger.exception("Błąd odczytu konfiguracji demona: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_daemon_control_post(handler: Any) -> None:
    """Obsługuje POST /api/daemon/control aktualizujący parametry daemon_control.json."""
    body = handler._read_json_body()
    try:
        updated = save_daemon_control(body, resolve_apcfg_path(handler.repo_root, "daemon_control.json"))
        daemon_instance = getattr(handler.server, "daemon", None)
        if daemon_instance is not None:
            daemon_instance.reload_config()
        handler._send_json(200, {
            "status": "ok",
            "message": "Konfiguracja demona została pomyślnie zaktualizowana.",
            "control": updated,
        })
    except Exception as e:
        logger.exception("Błąd aktualizacji parametrów demona: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_daemon(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla demona nadzorującego DAG (/api/daemon/...)."""
    if parsed_path in ("/api/daemon/status", "/api/daemon/status/"):
        if method == "GET":
            handle_daemon_status(handler)
            return True
    elif parsed_path in ("/api/daemon/control", "/api/daemon/control/"):
        if method == "GET":
            handle_daemon_control_get(handler)
            return True
        if method == "POST":
            handle_daemon_control_post(handler)
            return True
    return False


def handle_ai_switch(handler: Any, method: str, parsed_path: str) -> bool:
    """`GET /api/ai-switch` (stan przełączenia) i `POST /api/ai-switch/retry` (ponowienie po `failed`)."""
    path = parsed_path.rstrip("/")
    if path not in ("/api/ai-switch", "/api/ai-switch/retry"):
        return False
    if (method, path) not in (("GET", "/api/ai-switch"), ("POST", "/api/ai-switch/retry")):
        handler._send_json(405, {"status": "error", "message": f"Metoda {method} nie jest obsługiwana dla {path}."})
        return True
    try:
        service = handler._ai_switch_service()
        handler._send_json(200, service.status() if method == "GET" else service.retry())
    except Exception as e:
        logger.exception("Błąd przełącznika AI (%s %s): %s", method, path, e)
        handler._send_json(500, {"status": "error", "message": str(e)})
    return True


def handle_supervisor_reset(handler: Any) -> None:
    """`POST /api/herdr/supervisor/reset` (AGP-055): nowa sesja Zarządcy; karty workerów nietknięte, historia przepada."""
    try:
        ok, error = handler._ai_switch_service().reset_supervisor()
    except Exception as e:
        logger.exception("Błąd resetu sesji Agenta Zarządcy: %s", e)
        ok, error = False, str(e)
    if ok:
        handler._send_json(200, {
            "status": "ok",
            "message": "Sesja Agenta Zarządcy zresetowana — nowa rozmowa w karcie supervisor.",
        })
    else:
        handler._send_json(503, {
            "status": "error",
            "message": f"Nie udało się zresetować sesji Agenta Zarządcy: {error}",
        })


def handle_supervisor_reset_route(handler: Any, method: str, parsed_path: str) -> bool:
    """Dyspozytor trasy `POST /api/herdr/supervisor/reset`."""
    if method == "POST" and parsed_path.rstrip("/") == SUPERVISOR_RESET_PATH:
        handle_supervisor_reset(handler)
        return True
    return False
