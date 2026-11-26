"""Obsługa endpointów sterowania serwerem: `POST /api/server/reload` i `GET /api/server/restarts` (AGP-135).

Moduł warstwy `api/` nie importuje `src.server`: dostaje handler HTTP i instancję serwera jako argumenty.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from src.adapters.server_restarts import (
    RESTARTS_ACK_FILENAME,
    RESTARTS_FILENAME,
    read_recent_restarts,
    read_restarts_ack,
    read_src_tree_hash,
    write_restarts_ack,
)
from src.domain import server_reload
from src.domain.activity_mode import (
    has_active_herdr_agent,
    has_activity_busy_item,
    is_ai_switch_active,
)
from src.domain.server_reload import (
    SERVER_RESTARTS_ACK_PATH,
    build_busy_list,
    build_busy_payload,
    build_invalid_ack_payload,
    build_reload_pending_payload,
    compute_src_changed,
    is_blocked_during_reload,
    normalize_ack_ts,
)
from src.herdr_client import HerdrClient
from src.herdr_ops import get_workspace_root
from src.launcher import LAUNCH_GUARD
from src.signoff_progress import get_signoff_progress_tracker

logger = logging.getLogger("agentpulse.server_control")
MAX_ACK_BODY_BYTES = 4096


class JsonResponder(Protocol):
    """Minimalny interfejs handlera HTTP używany przez warstwę sterowania serwerem."""

    def _send_json(self, status_code: int, data: dict[str, Any]) -> None: ...


class HerdrSnapshotClient(Protocol):
    """Minimalny port klienta Herdr odczytujący wyłącznie surowy snapshot sesji."""

    def get_snapshot(self) -> dict[str, Any] | None: ...


def utc_now_iso() -> str:
    """Znacznik czasu UTC w formacie ISO 8601 z sufiksem `Z`."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_workspace_root(server: Any) -> Path:
    """Wyznacza katalog przestrzeni roboczej z obiektu serwera albo `herdr_ops.get_workspace_root()`."""
    configured = getattr(server, "workspace_root", None)
    if configured is not None:
        return Path(configured)
    return get_workspace_root()


def init_server_control_state(
    server: Any,
    *,
    workspace_root: Path | None = None,
    started_at: str | None = None,
    src_tree_at_start: str | None = None,
    read_src_tree: bool = True,
) -> None:
    """Przypina do obiektu serwera stan przeładowania, czas startu i drzewo `HEAD:src`."""
    if not hasattr(server, "reload_lock"):
        server.reload_lock = threading.Lock()
    if not hasattr(server, "reload_pending"):
        server.reload_pending = False
    if not hasattr(server, "scanner_thread"):
        server.scanner_thread = None
    if not hasattr(server, "initial_scan_thread"):
        server.initial_scan_thread = None
    if workspace_root is not None:
        server.workspace_root = Path(workspace_root)
    server.started_at = started_at or utc_now_iso()
    if src_tree_at_start is not None:
        server.src_tree_at_start = src_tree_at_start
    elif read_src_tree:
        ws = resolve_workspace_root(server)
        server.src_tree_at_start = read_src_tree_hash(ws / "AgentPulse")
    elif not hasattr(server, "src_tree_at_start"):
        server.src_tree_at_start = None


def collect_busy_items(server: Any) -> list[dict[str, str]]:
    """Zbiera aktualną listę operacji blokujących przeładowanie (signoff, launch, qa, scan)."""
    tracker = getattr(server, "signoff_tracker", None) or get_signoff_progress_tracker()
    launch_guard = getattr(server, "launch_guard", None) or LAUNCH_GUARD
    qa_supervisor = getattr(server, "qa_supervisor", None)
    scanner_thread = getattr(server, "scanner_thread", None)
    initial_scan_thread = getattr(server, "initial_scan_thread", None)

    qa_busy = False if qa_supervisor is None else (not qa_supervisor.wait_idle(0))
    bg_scanning = bool(getattr(scanner_thread, "is_scanning", False))
    initial_scanning = bool(initial_scan_thread is not None and initial_scan_thread.is_alive())
    return build_busy_list(
        running_signoffs=tracker.running(),
        active_launches=launch_guard.active(),
        qa_busy=qa_busy,
        scan_busy=bg_scanning or initial_scanning,
    )


def reject_if_reload_pending(handler: JsonResponder, server: Any, method: str, path: str) -> bool:
    """Gdy przeładowanie jest zaplanowane i ścieżka nie jest wyłączona ⇒ wysyła 409 `reload_pending`."""
    if not getattr(server, "reload_pending", False):
        return False
    if not is_blocked_during_reload(method, path):
        return False
    handler._send_json(409, build_reload_pending_payload())
    return True


def handle_server_reload(handler: JsonResponder, server: Any) -> None:
    """Obsługuje `POST /api/server/reload`: 409 `server_busy` albo 202 i pojedyncze `server.shutdown()`."""
    lock = getattr(server, "reload_lock", None)
    if lock is None:
        lock = threading.Lock()
        server.reload_lock = lock

    need_shutdown = False
    busy: list[dict[str, str]] = []
    with lock:
        if getattr(server, "reload_pending", False):
            need_shutdown = False
        else:
            busy = collect_busy_items(server)
            if not busy:
                server.reload_pending = True
                need_shutdown = True

    if busy:
        handler._send_json(409, build_busy_payload(busy))
        return

    handler._send_json(202, {"status": "ok", "reload": "scheduled"})
    wfile = getattr(handler, "wfile", None)
    if wfile is not None and hasattr(wfile, "flush"):
        try:
            wfile.flush()
        except OSError:
            pass

    if need_shutdown:
        def _shutdown() -> None:
            logger.info("Zaplanowano przeładowanie serwera — wywołuję server.shutdown().")
            server.shutdown()

        threading.Thread(target=_shutdown, daemon=True, name="ServerReloadShutdown").start()


def handle_server_restarts(handler: JsonResponder, server: Any) -> None:
    """Obsługuje `GET /api/server/restarts`: czas startu, PID, 20 ostatnich restartów, `src_changed` i `acknowledged_ts`."""
    ws = resolve_workspace_root(server)
    restarts = read_recent_restarts(ws / ".apcfg" / RESTARTS_FILENAME)
    acknowledged_ts = read_restarts_ack(ws / ".apcfg" / RESTARTS_ACK_FILENAME)
    src_tree_at_start = getattr(server, "src_tree_at_start", None)
    src_tree_now = read_src_tree_hash(ws / "AgentPulse")
    started_at = getattr(server, "started_at", None) or utc_now_iso()
    handler._send_json(
        200,
        {
            "status": "ok",
            "started_at": started_at,
            "pid": os.getpid(),
            "restarts": restarts,
            "src_changed": compute_src_changed(src_tree_at_start, src_tree_now),
            "src_tree_at_start": src_tree_at_start,
            "src_tree_now": src_tree_now,
            "acknowledged_ts": acknowledged_ts,
        },
    )


def _read_ack_json_body(handler: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Odczytuje i waliduje surowe ciało JSON `POST /api/server/restarts/ack` bez połykania błędów składni."""
    headers = getattr(handler, "headers", None)
    raw_len = headers.get("Content-Length") if headers is not None else None
    if raw_len is None or not str(raw_len).strip():
        return {}, None
    try:
        length = int(str(raw_len).strip())
    except ValueError:
        return None, "Niepoprawny nagłówek Content-Length."
    if length == 0:
        return {}, None
    if length < 0 or length > MAX_ACK_BODY_BYTES:
        return None, f"Rozmiar ciała żądania poza zakresem 0..{MAX_ACK_BODY_BYTES} B."
    try:
        raw_bytes = handler.rfile.read(length)
        body = json.loads(raw_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None, "Uszkodzony JSON w ciele żądania."
    if not isinstance(body, dict):
        return None, "Ciało żądania musi być obiektem JSON."
    return body, None


def handle_server_restarts_ack(handler: Any, server: Any) -> None:
    """Obsługuje `POST /api/server/restarts/ack`: trwałe potwierdzenie banera w `.apcfg/server_restarts_ack.json`."""
    body, err = _read_ack_json_body(handler)
    if err is not None or body is None:
        handler._send_json(400, build_invalid_ack_payload(err or "Niepoprawne ciało żądania."))
        return

    ws = resolve_workspace_root(server)
    raw_ack = body.get("acknowledged_ts")
    if raw_ack is not None:
        ack_ts = normalize_ack_ts(raw_ack)
        if ack_ts is None:
            handler._send_json(400, build_invalid_ack_payload("Pole acknowledged_ts musi być niepustym napisem."))
            return
    else:
        restarts = read_recent_restarts(ws / ".apcfg" / RESTARTS_FILENAME, limit=1)
        ack_ts = restarts[0]["ts"] if restarts else (getattr(server, "started_at", None) or utc_now_iso())

    saved = write_restarts_ack(ws / ".apcfg" / RESTARTS_ACK_FILENAME, ack_ts)
    handler._send_json(200, {"status": "ok", "acknowledged_ts": saved})


def handle_server_control_post(handler: Any, server: Any, parsed_path: str) -> None:
    """Wspólny dyspozytor `POST` dla `/api/server/reload` i `/api/server/restarts/ack`."""
    if parsed_path.rstrip("/") == SERVER_RESTARTS_ACK_PATH:
        handle_server_restarts_ack(handler, server)
        return
    handle_server_reload(handler, server)


def drain_before_reload(
    server: Any,
    *,
    timeout_s: float | None = None,
    poll_interval_s: float = 0.05,
) -> list[dict[str, str]]:
    """Czeka po `serve_forever` do `RELOAD_DRAIN_S`, aż lista `busy` opustoszeje; po limicie loguje WARNING."""
    limit = float(server_reload.RELOAD_DRAIN_S) if timeout_s is None else float(timeout_s)
    deadline = time.monotonic() + max(0.0, limit)
    busy = collect_busy_items(server)
    while busy and time.monotonic() < deadline:
        remaining = deadline - time.monotonic()
        time.sleep(min(poll_interval_s, max(0.0, remaining)))
        busy = collect_busy_items(server)
    if busy:
        logger.warning(
            "Upłynął limit oczekiwania przeładowania (%.1f s) przy aktywnych operacjach: %s",
            limit,
            busy,
        )
    return busy


def _ai_switch_busy(server: Any) -> bool:
    """True, gdy przełącznik AI serwera jest w stanie innym niż `idle` (odczyt `status()`, bez `try_switch`)."""
    ai_switch = getattr(server, "ai_switch", None)
    if ai_switch is None:
        return False
    try:
        return is_ai_switch_active(ai_switch.status())
    except Exception as exc:
        logger.debug("Błąd odczytu stanu przełącznika AI dla aktywności: %s", exc)
        return False


def _herdr_agent_active(herdr_client: HerdrSnapshotClient | None = None) -> bool:
    """True, gdy w snapshotcie Herdr (`agents[]`) istnieje wpis `working` albo `blocked`."""
    client = herdr_client if herdr_client is not None else HerdrClient()
    try:
        snapshot = client.get_snapshot()
    except Exception as exc:
        logger.debug("Błąd odczytu snapshotu Herdr dla aktywności: %s", exc)
        return False
    return has_active_herdr_agent(snapshot)


def is_server_active(server: Any, *, herdr_client: HerdrSnapshotClient | None = None) -> bool:
    """Źródła aktywności (AGP-166): `reload_pending`, `signoff`/`launch`/`qa`, przełącznik AI != `idle`, Herdr `working`/`blocked`."""
    if server is not None:
        if getattr(server, "reload_pending", False):
            return True
        if has_activity_busy_item(collect_busy_items(server)):
            return True
        if _ai_switch_busy(server):
            return True
    return _herdr_agent_active(herdr_client)
