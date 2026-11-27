"""Endpointy skrzynki pomysłów (`/api/ideas/*`) oraz archiwizacji i przywracania repozytoriów (`/api/repos/*`)."""
from __future__ import annotations

import logging
import re
import urllib.parse
from pathlib import Path
from typing import Any

from src.api.session_api import log_refusal
from src.domain.request_guard import is_valid_repo_id
from src.task_manager import delete_idea, list_ideas, save_idea, update_idea_status

logger = logging.getLogger("agentpulse.server")

REASON_INVALID_REPO_ID = "invalid_repo_id"


def resolve_project_or_repo(handler: Any, repo_id: str) -> tuple[Path | None, str | None]:
    """Rozwiązuje identyfikator projektu (produktu albo repozytorium) do ścieżki i nazwy (AGP-073)."""
    repo_path = handler._resolve_repo_path(repo_id)
    if repo_path:
        return repo_path, repo_path.name
    from src.product_registry import product_for_label

    prod = product_for_label(repo_id)
    if prod:
        return None, prod.id
    return None, None


def reject_invalid_repo_id(handler: Any, repo_id: str) -> bool:
    """R16 (D-19): nazwa po `unquote` z separatorem albo `..` ⇒ 404 `invalid_repo_id`; True = odmowa wysłana."""
    if is_valid_repo_id(repo_id):
        return False
    log_refusal(handler, 404, REASON_INVALID_REPO_ID)
    handler._send_json(404, {
        "status": "error",
        "reason": REASON_INVALID_REPO_ID,
        "message": "Niepoprawny identyfikator repozytorium (dozwolone litery, cyfry, '.', '_', '-', bez '..').",
    })
    return True


def handle_list_ideas(handler: Any, repo_id: str) -> None:
    """Obsługuje GET /api/ideas/{repo_id} (AGP-065, AGP-073)."""
    repo_path, proj_name = resolve_project_or_repo(handler, repo_id)
    if not proj_name:
        handler._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
        return
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(handler.path).query))
    target_repo = query.get("target_repo") or query.get("repo")
    try:
        ideas = list_ideas(proj_name, repo_path=repo_path, target_repo=target_repo)
        handler._send_json(200, {"status": "ok", "repo": proj_name, "project": proj_name, "ideas": ideas})
    except Exception as e:
        logger.exception("Błąd listowania pomysłów dla %s: %s", proj_name, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_save_idea(handler: Any, repo_id: str) -> None:
    """Obsługuje POST /api/ideas/{repo_id} (AGP-065, AGP-073)."""
    _, proj_name = resolve_project_or_repo(handler, repo_id)
    if not proj_name:
        handler._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
        return
    body = handler._read_json_body()
    title = body.get("title", "")
    content = body.get("content", "")
    if not (title.strip() and content.strip()):
        handler._send_json(400, {"status": "error", "message": "Wymagany jest tytuł i treść pomysłu."})
        return
    try:
        saved = save_idea(
            proj_name,
            title=title,
            content=content,
            idea_id=body.get("idea_id", None),
            status=body.get("status", None),
            tickets=body.get("tickets", None),
            target_repo=body.get("target_repo") or body.get("repo"),
            project_name=proj_name,
        )
        handler._send_json(200, {"status": "ok", "repo": proj_name, "project": proj_name, "idea": saved})
    except ValueError as e:
        handler._send_json(400, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd zapisu pomysłu dla %s: %s", proj_name, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_update_idea_status(handler: Any, repo_id: str, idea_id: str) -> None:
    """Obsługuje POST /api/ideas/{repo_id}/{idea_id}/status (AGP-065, AGP-073)."""
    _, proj_name = resolve_project_or_repo(handler, repo_id)
    if not proj_name:
        handler._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
        return
    body = handler._read_json_body()
    status = body.get("status", "")
    if not status:
        handler._send_json(400, {"status": "error", "message": "Pole 'status' jest wymagane."})
        return
    try:
        updated = update_idea_status(proj_name, idea_id, status=status, tickets=body.get("tickets", None))
        handler._send_json(200, {"status": "ok", "repo": proj_name, "project": proj_name, "idea": updated})
    except PermissionError as e:
        handler._send_json(403, {"status": "error", "message": str(e)})
    except ValueError as e:
        handler._send_json(400, {"status": "error", "message": str(e)})
    except FileNotFoundError as e:
        handler._send_json(404, {"status": "error", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd aktualizacji statusu pomysłu %s dla %s: %s", idea_id, proj_name, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_delete_idea(handler: Any, repo_id: str, idea_id: str) -> None:
    """Obsługuje DELETE /api/ideas/{repo_id}/{idea_id} (AGP-065, AGP-073)."""
    _, proj_name = resolve_project_or_repo(handler, repo_id)
    if not proj_name:
        handler._send_json(404, {"status": "error", "message": f"Projekt lub repozytorium '{repo_id}' nie zostało znalezione."})
        return
    try:
        if delete_idea(proj_name, idea_id):
            handler._send_json(200, {"status": "ok", "message": f"Pomysł '{idea_id}' został usunięty."})
        else:
            handler._send_json(404, {"status": "error", "message": f"Nie znaleziono pomysłu '{idea_id}'."})
    except Exception as e:
        logger.exception("Błąd usuwania pomysłu %s dla %s: %s", idea_id, proj_name, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def _handle_ideas_post(handler: Any, parsed_path: str) -> bool:
    if m := re.match(r"^/api/ideas/([^/]+)/([^/]+)/status/?$", parsed_path):
        handle_update_idea_status(handler, m.group(1), m.group(2))
        return True
    if m := re.match(r"^/api/ideas/([^/]+)/?$", parsed_path):
        handle_save_idea(handler, m.group(1))
        return True
    if m := re.match(r"^/api/ideas/([^/]+)/([^/]+)/delete/?$", parsed_path):
        handle_delete_idea(handler, m.group(1), m.group(2))
        return True
    return False


def handle_ideas(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla skrzynki pomysłów (/api/ideas/...)."""
    if method == "GET":
        if m := re.match(r"^/api/ideas/([^/]+)/?$", parsed_path):
            handle_list_ideas(handler, m.group(1))
            return True
    elif method == "POST":
        return _handle_ideas_post(handler, parsed_path)
    elif method == "DELETE":
        if m := re.match(r"^/api/ideas/([^/]+)/([^/]+)/?$", parsed_path):
            handle_delete_idea(handler, m.group(1), m.group(2))
            return True
    return False


def _parse_archive_params(handler: Any) -> tuple[bool, str]:
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
    dry_run = query.get("dry_run", ["false"])[0].lower() in ("true", "1", "yes")
    body = handler._read_json_body()
    if "dry_run" in body:
        dry_run = bool(body["dry_run"])
    reason = body.get("reason") or query.get("reason", ["zarchiwizowany"])[0]
    return dry_run, str(reason)


def handle_repo_archive(handler: Any, repo_id: str) -> None:
    """Obsługuje POST /api/repos/{repo_id}/archive (AGP-077)."""
    if reject_invalid_repo_id(handler, repo_id):
        return
    from src.archive_api import ArchivePreconditionsError, archive_repository

    dry_run, reason = _parse_archive_params(handler)
    ws_root = handler.repo_root.parent if handler.repo_root else None
    db_path = handler.db_path or getattr(handler, "db_conn", None)
    try:
        result = archive_repository(
            repo_name=repo_id,
            workspace_root=ws_root,
            dry_run=dry_run,
            reason=reason,
            db=db_path,
        )
        handler._send_json(200, result)
    except FileNotFoundError as e:
        handler._send_json(404, {"status": "error", "reason": "repo_not_found", "message": str(e)})
    except ArchivePreconditionsError as e:
        handler._send_json(409, {
            "status": "error",
            "reason": "archive_preconditions_failed",
            "message": "Nie spełniono warunków wstępnych archiwizacji repozytorium.",
            "blockers": e.blockers,
        })
    except FileExistsError as e:
        handler._send_json(409, {"status": "error", "reason": "archive_destination_exists", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd archiwizacji repozytorium %s: %s", repo_id, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_repo_restore(handler: Any, repo_id: str) -> None:
    """Obsługuje POST /api/repos/{repo_id}/restore (AGP-077)."""
    if reject_invalid_repo_id(handler, repo_id):
        return
    from src.archive_api import restore_repository

    ws_root = handler.repo_root.parent if handler.repo_root else None
    try:
        result = restore_repository(repo_name=repo_id, workspace_root=ws_root)
        handler._send_json(200, result)
    except FileNotFoundError as e:
        handler._send_json(404, {"status": "error", "reason": "repo_not_found_in_archive", "message": str(e)})
    except FileExistsError as e:
        handler._send_json(409, {"status": "error", "reason": "repo_already_exists", "message": str(e)})
    except Exception as e:
        logger.exception("Błąd przywracania repozytorium %s: %s", repo_id, e)
        handler._send_json(500, {"status": "error", "message": str(e)})


def handle_repos(handler: Any, method: str, parsed_path: str) -> bool:
    """Dedykowany handler domenowy dla operacji na repozytoriach (/api/repos/...)."""
    if method != "POST":
        return False
    if m := re.match(r"^/api/repos/([^/]+)/archive/?$", parsed_path):
        handler._handle_repo_archive(urllib.parse.unquote(m.group(1)))
        return True
    if m := re.match(r"^/api/repos/([^/]+)/restore/?$", parsed_path):
        handler._handle_repo_restore(urllib.parse.unquote(m.group(1)))
        return True
    return False
