"""Endpointy obsługi zadań (`/api/tasks/{repo_id}/assets`, szczegóły, odbiór signoff, sprzątanie, QA verify, konflikty)."""
from __future__ import annotations

import logging
import re
import threading
import urllib.parse
from pathlib import Path
from typing import Any

from src.api.process_cleanup import ProcessCleaningTerminalPort
from src.api.server.config_routes import server_symbol
from src.api.signoff.draft import handle_get_signoff_draft
from src.conflict_api import handle_conflicts_api
from src.cross_repo_deps import resolve_cross_repo
from src.db import list_repository_rows, open_db
from src.domain.backlog_row import is_closed_row
from src.fence_parser import compute_task_status
from src.scanner import scan_tasks
from src.signoff_progress import get_launch_progress_tracker, get_signoff_progress_tracker
from src.task_assets import AssetMediaTypeError, AssetNotFoundError, AssetSecurityError, get_asset_bytes_and_headers
from src.task_manager import (
    RebaseConflictError, SignoffError, WorktreePermissionError, cleanup_task_worktree, parse_task_file, signoff_task,
)
from src.terminal_bridge import HerdrTaskTerminalPort

logger = logging.getLogger("agentpulse.server")

# AGP-036: przyczyna dla błędów odbioru spoza `SignoffError` (np. odrzucenie commita przez bramkę gita).
SIGNOFF_GENERIC_REASON = "signoff_failed"


def _resolve_task_file(repo_path: Path, ticket: str) -> Path | None:
    tasks_dir = repo_path / "docs" / "tasks"
    exact = tasks_dir / f"{ticket}.md"
    if exact.is_file():
        return exact
    if not tasks_dir.is_dir():
        return None
    candidates = list(tasks_dir.glob(f"*{ticket}*.md"))
    return candidates[0] if candidates else None


def _build_backlog_task_payload(repo_path: Path, ticket: str, line: str) -> dict[str, Any]:
    parts = [p.strip() for p in line.split("|") if p.strip()]
    title = parts[1].strip("`* ") if len(parts) > 1 else ticket
    cached_entry = next((t for t in scan_tasks(repo_path) if t["ticket"] == ticket), None)
    status = cached_entry["status"] if cached_entry else compute_task_status(
        is_closed=is_closed_row(line), has_fence=False, has_verifier=False,
        commit_flags=None, is_in_branch_or_worktree=False,
    )
    return {
        "ticket": ticket, "title": title, "status": status,
        "role": "architect-planner", "primary_role": "architect-planner",
        "verifier_role": None, "verifier_kind": None, "verification_round": 0, "allowed_paths": [],
        "receipt": {"zmieniono": "", "zmierzono": "", "nie_uruchomiono": "", "co_by_to_obaliło": ""},
        "content": line, "repo": repo_path.name, "file_path": "docs/plans/backlog.md",
    }


def _find_backlog_task(repo_path: Path, ticket: str) -> dict[str, Any] | None:
    backlog_path = repo_path / "docs" / "plans" / "backlog.md"
    if not backlog_path.is_file():
        return None
    pattern = rf"\|\s*`?{re.escape(ticket)}`?\s*\|"
    for line in backlog_path.read_text(encoding="utf-8").splitlines():
        if "|" in line and re.search(pattern, line):
            return _build_backlog_task_payload(repo_path, ticket, line)
    return None


def _load_monitored_repo_paths(handler: Any) -> list[Path]:
    db_conn = open_db(handler.db_path) if handler.db_path else handler.db_conn
    try:
        rows = list_repository_rows(db_conn) if db_conn is not None else []
    finally:
        if handler.db_path and db_conn is not None:
            db_conn.close()
    return [Path(row["path"]) for row in rows]


def _apply_task_cross_repo_overlay(handler: Any, repo_path: Path, ticket: str, task_data: dict[str, Any]) -> None:
    """Nakłada zależności cross-repo (AGP-067, AGP-137) na szczegóły pojedynczego zadania."""
    try:
        monitored = _load_monitored_repo_paths(handler)
        cross_tasks: dict[str, list[dict[str, Any]]] = {r.name: scan_tasks(r) for r in monitored if r.is_dir()}
        repo_tasks = cross_tasks.setdefault(repo_path.name, [])
        if not any(t.get("ticket") == ticket for t in repo_tasks):
            repo_tasks.append(task_data)
        ov = resolve_cross_repo(cross_tasks).get((repo_path.name, ticket))
        if ov:
            task_data.update(ov)
    except Exception as exc:
        logger.warning("Nie udało się wyznaczyć nakładki cross-repo dla %s: %s", ticket, exc)


def _format_task_file_path(task_file: Path, repo_path: Path) -> str:
    try:
        return str(task_file.relative_to(repo_path)).replace("\\", "/")
    except Exception:
        return f"docs/tasks/{task_file.name}"


def handle_get_task(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje GET /api/tasks/{repo_id}/{ticket} zwracający szczegóły płotu zadania."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    task_file = _resolve_task_file(repo_path, ticket)
    if task_file is None:
        fallback = _find_backlog_task(repo_path, ticket)
        if fallback is not None:
            handler._send_json(200, fallback)
            return
        handler._send_json(404, {"status": "error", "message": f"Nie znaleziono pliku zadania {ticket} w {repo_id}."})
        return
    try:
        task_data = parse_task_file(task_file, repo_path=repo_path)
        task_data["repo"] = repo_path.name
        _apply_task_cross_repo_overlay(handler, repo_path, ticket, task_data)
        if task_data.get("verifier_role"):
            qa_supervisor = getattr(handler.server, "qa_supervisor", None)
            task_data["qa_dispatch"] = qa_supervisor.snapshot(repo_path.name).get(ticket) if qa_supervisor is not None else None
        task_data.setdefault("file_path", _format_task_file_path(task_file, repo_path))
        handler._send_json(200, task_data)
    except Exception as e:
        handler._send_json(500, {"status": "error", "message": str(e)})


def _extract_asset_rel_path(raw_path: str) -> str:
    query_part = raw_path.split("?", 1)[1] if "?" in raw_path else ""
    for param in query_part.split("&"):
        if param.startswith("path="):
            return urllib.parse.unquote(param.split("=", 1)[1])
    return ""


def _write_asset_response(handler: Any, data: bytes, headers: dict[str, str]) -> None:
    handler.send_response(200)
    for k, v in headers.items():
        handler.send_header(k, v)
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def handle_get_task_asset(handler: Any, repo_id: str) -> None:
    """Obsługuje GET /api/tasks/{repo_id}/assets?path=<sciezka_wzgledem_repo> (AGP-065)."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    rel_path = _extract_asset_rel_path(handler.path)
    if not rel_path:
        handler._send_json(400, {"status": "error", "message": "Wymagany parametr 'path'."})
        return
    try:
        data, headers = get_asset_bytes_and_headers(repo_path, rel_path)
        _write_asset_response(handler, data, headers)
    except (AssetSecurityError, PermissionError) as e:
        handler._send_json(403, {"status": "error", "message": str(e)})
    except (AssetMediaTypeError, ValueError) as e:
        handler._send_json(415, {"status": "error", "message": str(e)})
    except (AssetNotFoundError, FileNotFoundError) as e:
        handler._send_json(404, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd serwowania assetu %s dla %s: %s", rel_path, repo_id, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_get_signoff_progress(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje GET /api/tasks/{repo_id}/{ticket}/signoff-progress (AGP-089)."""
    tracker = get_signoff_progress_tracker()
    progress = tracker.get_progress(repo_id, ticket)
    if progress is None:
        repo_path = handler._resolve_repo_path(repo_id)
        if repo_path:
            progress = tracker.get_progress(repo_path.name, ticket)
    if progress is None:
        handler._send_json(404, {"status": "error", "message": f"Brak zarejestrowanego postępu odbioru dla {repo_id}/{ticket}."})
        return
    handler._send_json(200, progress)


def handle_get_launch_progress(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje GET /api/tasks/{repo_id}/{ticket}/launch-progress (AGP-167)."""
    tracker = get_launch_progress_tracker()
    progress = tracker.get_progress(repo_id, ticket)
    if progress is None:
        repo_path = handler._resolve_repo_path(repo_id)
        if repo_path:
            progress = tracker.get_progress(repo_path.name, ticket)
    if progress is None:
        handler._send_json(404, {"status": "error", "message": f"Brak zarejestrowanego postępu startu dla {repo_id}/{ticket}."})
        return
    handler._send_json(200, progress)


def _extract_signoff_fields(body: dict[str, Any]) -> tuple[str, str, str, str] | None:
    zmieniono = body.get("zmieniono", "")
    zmierzono = body.get("zmierzono", "")
    nie_uruchomiono = body.get("nie_uruchomiono", "")
    co_by_to_obalilo = body.get("co_by_to_obaliło", "") or body.get("co_by_to_obalilo", "")
    if not (zmieniono.strip() and zmierzono.strip() and nie_uruchomiono.strip() and co_by_to_obalilo.strip()):
        return None
    return zmieniono, zmierzono, nie_uruchomiono, co_by_to_obalilo


def _start_async_signoff_rescan(handler: Any, repo_path: Path, ticket: str) -> None:
    def _async_rescan() -> None:
        try:
            handler._rescan_repo_now(repo_path)
        except Exception as e_scan:
            logger.warning("Błąd asynchronicznego skanowania po odbiorze %s: %s", ticket, e_scan)

    threading.Thread(target=_async_rescan, daemon=True, name=f"SignoffRescan-{ticket}").start()


def _send_signoff_permission_error(handler: Any, ticket: str, message: str) -> None:
    handler._send_json(403, {"status": "error", "is_conflict": False, "reason": "worktree_permission_denied", "ticket": ticket, "message": message})


def _send_signoff_runtime_error(handler: Any, repo_id: str, ticket: str, exc: RuntimeError) -> None:
    if isinstance(exc, SignoffError) and exc.reason == "worktree_permission_denied":
        logger.warning("Brak uprawnień do worktree podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, exc)
        _send_signoff_permission_error(handler, ticket, str(exc))
        return
    reason = exc.reason if isinstance(exc, SignoffError) else SIGNOFF_GENERIC_REASON
    logger.warning("Odbiór zadania %s w %s nie powiódł się (%s): %s", ticket, repo_id, reason, exc)
    handler._send_json(409, {"status": "error", "is_conflict": False, "reason": reason, "ticket": ticket, "message": str(exc)})


def _execute_task_signoff(
    handler: Any, repo_id: str, ticket: str, repo_path: Path, fields: tuple[str, str, str, str],
) -> None:
    zmieniono, zmierzono, nie_uruchomiono, co_by_to_obalilo = fields
    try:
        signoff_fn = server_symbol("signoff_task", signoff_task)
        result = signoff_fn(
            repo_path=repo_path, ticket=ticket, zmieniono=zmieniono, zmierzono=zmierzono,
            nie_uruchomiono=nie_uruchomiono, co_by_to_obaliło=co_by_to_obalilo,
            terminal=ProcessCleaningTerminalPort(HerdrTaskTerminalPort()),
        )
        _start_async_signoff_rescan(handler, repo_path, ticket)
        result["rescan_ok"] = True
        handler._send_json(200, result)
    except WorktreePermissionError as e:
        logger.warning("Brak uprawnień do worktree podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
        _send_signoff_permission_error(handler, ticket, str(e))
    except PermissionError as e:
        logger.warning("Błąd uprawnień PermissionError podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
        hint_path = str(getattr(e, "filename", None) or repo_path)
        msg = f"Brak uprawnień do zapisu ({e}). Napraw uprawnienia poleceniem: docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent {hint_path}"
        _send_signoff_permission_error(handler, ticket, msg)
    except RebaseConflictError as e:
        logger.warning("Konflikt merge/rebase podczas odbioru dla zadania %s w %s: %s", ticket, repo_id, e)
        handler._send_json(409, {"status": "conflict", "is_conflict": True, "ticket": ticket, "conflicted_files": e.conflicted_files, "message": str(e)})
    except RuntimeError as e:
        _send_signoff_runtime_error(handler, repo_id, ticket, e)
    except FileNotFoundError as e:
        logger.warning("Nie znaleziono pliku zadania %s w %s: %s", ticket, repo_id, e)
        handler._send_json(404, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd podczas realizacji odbioru zadania %s w %s: %s", ticket, repo_id, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_task_signoff(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje POST /api/tasks/{repo_id}/{ticket}/signoff (deterministyczny sign-off bez AI)."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    fields = _extract_signoff_fields(handler._read_json_body())
    if fields is None:
        handler._send_json(400, {"status": "error", "message": "Wszystkie 4 pola odbioru są wymagane: zmieniono, zmierzono, nie_uruchomiono, co_by_to_obaliło."})
        return
    _execute_task_signoff(handler, repo_id, ticket, repo_path, fields)


def handle_cleanup_worktree(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje POST /api/tasks/{repo_id}/{ticket}/cleanup-worktree."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    qa_supervisor = getattr(handler.server, "qa_supervisor", None)
    if qa_supervisor is not None and qa_supervisor.is_active(repo_path.name, ticket):
        handler._send_json(409, {
            "status": "error", "reason": "qa_in_progress",
            "message": f"Recenzja QA zadania {ticket} trwa — poczekaj na werdykt przed sprzątaniem worktree.",
        })
        return
    try:
        result = cleanup_task_worktree(repo_path, ticket, terminal=ProcessCleaningTerminalPort(HerdrTaskTerminalPort()))
        result["rescan_ok"] = handler._rescan_repo_now(repo_path)
        handler._send_json(200, result)
    except RuntimeError as e:
        logger.warning("Błąd czyszczenia worktree dla %s w %s: %s", ticket, repo_id, e)
        handler._send_json(409, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd czyszczenia worktree: %s", e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_task_verify(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje POST /api/tasks/{repo_id}/{ticket}/verify: deleguje do `QASupervisor` (D-09, D-16, AGP-092)."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    qa_supervisor = getattr(handler.server, "qa_supervisor", None)
    if qa_supervisor is None:
        handler._send_json(503, {"status": "error", "message": "Nadzór QA jest niedostępny.", "ticket": ticket})
        return
    force = bool(handler._read_json_body().get("force", False))
    try:
        res = qa_supervisor.request(repo_path, ticket, force=force)
    except Exception as e:
        logger.exception("Błąd żądania weryfikacji QA zadania %s w %s: %s", ticket, repo_id, e)
        handler._send_json(500, {"status": "error", "message": str(e), "ticket": ticket})
        return
    if res.accepted:
        handler._send_json(202, {"status": "accepted", "ticket": ticket, "state": res.state, "attempt": res.attempt})
    elif res.reason in ("not_found", "no_reviewer"):
        handler._send_json(404 if res.reason == "not_found" else 400, {"status": "error", "message": res.message})
    else:
        handler._send_json(409, {"status": "rejected", "ticket": ticket, "reason": res.reason, "state": res.state, "message": res.message})


def handle_conflicts_route(handler: Any, repo_id: str, ticket: str, action: str | None, method: str) -> None:
    """Obsługuje żądania REST do /api/tasks/{repo_id}/{ticket}/conflicts/* (AGP-085)."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(handler.path).query))
    body = handler._read_json_body() if method == "POST" else None
    try:
        status_code, data = handle_conflicts_api(
            repo_id=repo_id, ticket=ticket, action=action, method=method, query=query, body=body, main_repo=repo_path,
        )
        handler._send_json(status_code, data)
    except Exception as e:
        logger.exception("Błąd w obsłudze konfliktów dla %s/%s (%s): %s", repo_id, ticket, action, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def _handle_tasks_get(handler: Any, parsed_path: str) -> bool:
    if m := re.match(r"^/api/tasks/([^/]+)/assets/?$", parsed_path):
        handle_get_task_asset(handler, m.group(1))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/signoff-progress/?$", parsed_path):
        handler._handle_get_signoff_progress(m.group(1), m.group(2))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/launch-progress/?$", parsed_path):
        handle_get_launch_progress(handler, m.group(1), m.group(2))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/conflicts(?:/([^/]+))?/?$", parsed_path):
        handle_conflicts_route(handler, m.group(1), m.group(2), m.group(3), method="GET")
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/signoff-draft/?$", parsed_path):
        handle_get_signoff_draft(handler, m.group(1), m.group(2))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/?$", parsed_path):
        handle_get_task(handler, m.group(1), m.group(2))
        return True
    return False


def _handle_tasks_post(handler: Any, parsed_path: str) -> bool:
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/conflicts(?:/([^/]+))?/?$", parsed_path):
        handle_conflicts_route(handler, m.group(1), m.group(2), m.group(3), method="POST")
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/signoff/?$", parsed_path):
        handle_task_signoff(handler, m.group(1), m.group(2))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/cleanup-worktree/?$", parsed_path):
        handle_cleanup_worktree(handler, m.group(1), m.group(2))
        return True
    if m := re.match(r"^/api/tasks/([^/]+)/([^/]+)/verify/?$", parsed_path):
        handle_task_verify(handler, m.group(1), m.group(2))
        return True
    return False


def handle_tasks(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla endpointów zadań (/api/tasks/...)."""
    if method == "GET":
        return _handle_tasks_get(handler, parsed_path)
    if method == "POST":
        return _handle_tasks_post(handler, parsed_path)
    return False
