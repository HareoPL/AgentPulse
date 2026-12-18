"""Endpointy REST `/api/merge-gate/*` i instalacja serwisu bramki scalenia w `create_server` (AGP-111, D-20).

Dyspozytor `handle_merge_gate` rejestrowany w krotkach `_GET_DISPATCHERS` i `_POST_BEFORE_REPOS`
w `src/server.py` (bez importu `src.server`). Obejście (`confirm`) i zmiana trybu (`mode`)
wymagają ważnej sesji przeglądarki (`ap_session`), nigdy samego `Bearer` (D5). Odczyt trybu
(`GET …/mode`, AGP-239 D1) jest tylko odczytem, więc wystarcza mu także `Bearer`.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from src.adapters.git.repo_state import find_task_branch
from src.adapters.git.worktree_registry import resolve_task_worktree
from src.adapters.merge_gate_store import (
    DB_FILENAME,
    MergeGateStore,
    MergeGateStoreError,
    read_repo_mode,
    write_repo_mode,
)
from src.api.merge_gate.service import MergeGateService, set_merge_gate_service
from src.api.session_api import log_refusal, session_id_from_cookie
from src.domain.merge_gate import (
    REASON_HUMAN_SESSION_REQUIRED,
    REASON_INVALID_MODE,
    REASON_UNAVAILABLE,
    VALID_MODES,
)
from src.io_utils import resolve_apcfg_path

logger = logging.getLogger("agentpulse.merge_gate.routes")

MERGE_GATE_PREFIX = "/api/merge-gate/"
# Odczyt trybu sprawdzany przed `_GET_STATUS_RE`, który inaczej wziąłby „mode” za numer zadania (AGP-239 D1).
_GET_MODE_RE = re.compile(r"^/api/merge-gate/([^/]+)/mode/?$")
_GET_STATUS_RE = re.compile(r"^/api/merge-gate/([^/]+)/([^/]+)/?$")
_POST_ACTION_RE = re.compile(r"^/api/merge-gate/([^/]+)/([^/]+)/(run|confirm)/?$")
_POST_MODE_RE = re.compile(r"^/api/merge-gate/([^/]+)/mode/?$")


def install_merge_gate(
    server: Any,
    repo_root: Path | None,
    db_path: str | Path | None,
    daemon: Any = None,
) -> MergeGateService:
    """Tworzy `MergeGateService`, podpina pod serwer i demona oraz rejestruje dla `gate_guard`."""
    store_path = db_path if db_path is not None else resolve_apcfg_path(repo_root, DB_FILENAME)
    service = MergeGateService(store=MergeGateStore(store_path), repo_root=repo_root)
    server.merge_gate = service
    if daemon is not None:
        daemon.merge_gate = service
    set_merge_gate_service(service)
    return service


def _task_exists(repo_path: Path, ticket: str) -> bool:
    for root in (repo_path, resolve_task_worktree(repo_path, ticket, repair=False)):
        if root is None or not root.is_dir():
            continue
        tasks_dir = root / "docs" / "tasks"
        if (tasks_dir / f"{ticket}.md").is_file():
            return True
        if tasks_dir.is_dir() and any(tasks_dir.glob(f"*{ticket}*.md")):
            return True
    backlog = repo_path / "docs" / "plans" / "backlog.md"
    if backlog.is_file():
        pat = rf"\|\s*`?{re.escape(ticket)}`?\s*\|"
        if re.search(pat, backlog.read_text(encoding="utf-8", errors="ignore")):
            return True
    return find_task_branch(repo_path, ticket) is not None


def _send_error(handler: Any, code: int, reason: str, message: str) -> None:
    handler._send_json(code, {"status": "error", "reason": reason, "message": message})


def _require_human_session(handler: Any) -> str | None:
    sid = session_id_from_cookie(handler.headers.get("Cookie"))
    store = getattr(handler.server, "session_store", None)
    if not sid or store is None or not store.is_valid(sid):
        log_refusal(handler, 403, REASON_HUMAN_SESSION_REQUIRED)
        _send_error(
            handler, 403, REASON_HUMAN_SESSION_REQUIRED,
            "Ta operacja wymaga zalogowanej sesji przeglądarki (cookie ap_session); token Bearer nie wystarcza.",
        )
        return None
    return sid


def _resolve_repo_and_task(handler: Any, repo_id: str, ticket: str) -> Path | None:
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        _send_error(handler, 404, "not_found", f"Repozytorium '{repo_id}' nie zostało znalezione.")
        return None
    if not _task_exists(repo_path, ticket):
        _send_error(handler, 404, "not_found", f"Nie znaleziono zadania '{ticket}' w repozytorium '{repo_id}'.")
        return None
    return repo_path


def _service_or_503(handler: Any) -> MergeGateService | None:
    service = getattr(handler.server, "merge_gate", None)
    if service is None:
        _send_error(handler, 503, REASON_UNAVAILABLE, "Serwis bramki scalenia jest niedostępny.")
        return None
    return service


def _handle_get_status(handler: Any, repo_id: str, ticket: str) -> None:
    repo_path = _resolve_repo_and_task(handler, repo_id, ticket)
    if repo_path is None:
        return
    service = _service_or_503(handler)
    if service is None:
        return
    try:
        handler._send_json(200, service.get_status(repo_path, ticket))
    except MergeGateStoreError as exc:
        logger.warning("Bramka scalenia GET %s/%s: błąd bazy: %s", repo_id, ticket, exc)
        _send_error(handler, 503, REASON_UNAVAILABLE, "Błąd odczytu bazy bramki scalenia.")


def _handle_post_run(handler: Any, repo_id: str, ticket: str) -> None:
    repo_path = _resolve_repo_and_task(handler, repo_id, ticket)
    if repo_path is None:
        return
    service = _service_or_503(handler)
    if service is None:
        return
    try:
        code, payload = service.request_run(repo_path, ticket)
        handler._send_json(code, payload)
    except MergeGateStoreError as exc:
        logger.warning("Bramka scalenia POST run %s/%s: błąd bazy: %s", repo_id, ticket, exc)
        _send_error(handler, 503, REASON_UNAVAILABLE, "Błąd odczytu lub zapisu bazy bramki scalenia.")


def _handle_post_confirm(handler: Any, repo_id: str, ticket: str) -> None:
    sid = _require_human_session(handler)
    if sid is None:
        return
    repo_path = _resolve_repo_and_task(handler, repo_id, ticket)
    if repo_path is None:
        return
    service = _service_or_503(handler)
    if service is None:
        return
    body = handler._read_json_body()
    head = str(body.get("head") or "") if isinstance(body, dict) else ""
    reason = str(body.get("reason") or "") if isinstance(body, dict) else ""
    try:
        code, payload = service.confirm(repo_path, ticket, head=head, reason=reason, session_id=sid)
        handler._send_json(code, payload)
    except MergeGateStoreError as exc:
        logger.warning("Bramka scalenia POST confirm %s/%s: błąd bazy: %s", repo_id, ticket, exc)
        _send_error(handler, 503, REASON_UNAVAILABLE, "Błąd odczytu lub zapisu bazy bramki scalenia.")


def _mode_root(handler: Any) -> Path | None:
    """Korzeń `.apcfg` pliku trybów: ten sam, którego używa serwis bramki (a bez serwisu — serwer)."""
    service = getattr(handler.server, "merge_gate", None)
    return service.repo_root if service is not None else handler.repo_root


def _handle_get_mode(handler: Any, repo_id: str) -> None:
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        _send_error(handler, 404, "not_found", f"Repozytorium '{repo_id}' nie zostało znalezione.")
        return
    mode = read_repo_mode(repo_path.name, _mode_root(handler))
    handler._send_json(200, {"status": "ok", "repo": repo_path.name, "mode": mode})


def _handle_post_mode(handler: Any, repo_id: str) -> None:
    if _require_human_session(handler) is None:
        return
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        _send_error(handler, 404, "not_found", f"Repozytorium '{repo_id}' nie zostało znalezione.")
        return
    body = handler._read_json_body()
    mode = body.get("mode") if isinstance(body, dict) else None
    if not isinstance(mode, str) or mode not in VALID_MODES:
        _send_error(
            handler, 400, REASON_INVALID_MODE,
            f"Nieprawidłowy tryb bramki scalenia: {mode!r}. Dozwolone: {', '.join(VALID_MODES)}.",
        )
        return
    write_repo_mode(repo_path.name, mode, _mode_root(handler))
    handler._send_json(200, {"status": "ok", "repo": repo_path.name, "mode": mode})


def handle_merge_gate(handler: Any, method: str, parsed_path: str) -> bool:
    """Dyspozytor tras `/api/merge-gate/*`; niepasująca ścieżka albo metoda ⇒ `False`."""
    if not parsed_path.startswith(MERGE_GATE_PREFIX):
        return False
    if method == "GET":
        m_mode = _GET_MODE_RE.match(parsed_path)
        if m_mode is not None:
            _handle_get_mode(handler, m_mode.group(1))
            return True
        m = _GET_STATUS_RE.match(parsed_path)
        if m is None:
            return False
        _handle_get_status(handler, m.group(1), m.group(2))
        return True
    if method == "POST":
        m_mode = _POST_MODE_RE.match(parsed_path)
        if m_mode is not None:
            _handle_post_mode(handler, m_mode.group(1))
            return True
        m_act = _POST_ACTION_RE.match(parsed_path)
        if m_act is not None:
            if m_act.group(3) == "run":
                _handle_post_run(handler, m_act.group(1), m_act.group(2))
            else:
                _handle_post_confirm(handler, m_act.group(1), m_act.group(2))
            return True
    return False
