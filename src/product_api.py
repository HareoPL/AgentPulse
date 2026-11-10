"""Handlery REST API dla modułu produktów i Sprintów (AGP-068, D-11).

Wystawia endpointy:
- `GET /api/products`: lista produktów ze stanem aktywnego Sprintu i repozytoriów;
- `GET /api/products/{id}`: szczegóły produktu, parzystość kontraktów, Epiki, pozycje
  Sprintów z żywymi statusami i kolumnami tablicy oraz zadania spoza aktywnego Sprintu.
Obsługuje nagłówki `ETag` i odpowiedzi `304 Not Modified`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

from src.contract_parity import check_product_contracts
from src.cross_repo_deps import apply_cross_repo_overlay
from src.herdr_ops import get_workspace_root
from src.product_registry import Product, get_product, load_all_products
from src.scanner import scan_tasks

logger = logging.getLogger(__name__)

STATUS_TO_COLUMN: dict[str, str] = {
    "NEED_FENCE": "BACKLOG",
    "FENCED": "READY",
    "IN_PROGRESS": "IN_PROGRESS",
    "IN_VERIFICATION": "IN_PROGRESS",
    "QA_FAILED": "IN_PROGRESS",
    "READY_FOR_REVIEW": "REVIEW",
    "CLOSED": "DONE",
}


def map_status_to_column(status: str) -> str:
    """Mapuje stan zadania na kolumnę tablicy Agile Scrum (jedno źródło prawdy dla GUI)."""
    return STATUS_TO_COLUMN.get(status, "BACKLOG")


def compute_json_etag(payload: dict[str, Any]) -> str:
    """Oblicza silny ETag SHA-256 dla odpowiedzi JSON."""
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return f'"{hashlib.sha256(raw).hexdigest()}"'


def is_etag_matched(if_none_match: str | None, etag: str) -> bool:
    """Weryfikuje nagłówek If-None-Match wg RFC 9110."""
    if not if_none_match:
        return False
    candidates = [p.strip() for p in if_none_match.split(",")]
    return any(c == "*" or c.removeprefix("W/") == etag for c in candidates)


def _collect_live_tasks(product: Product, workspace: Path) -> dict[str, list[dict[str, Any]]]:
    """Skanuje zadania repozytoriów produktu i aplikuje nakładkę cross-repo (AGP-067)."""
    tasks_by_repo: dict[str, list[dict[str, Any]]] = {}
    for r in product.repos:
        repo_name = str(r.get("name", ""))
        repo_path: Path | None = r.get("path")
        if r.get("present") and repo_path is not None and repo_path.is_dir():
            tasks_by_repo[repo_name] = scan_tasks(repo_path)
        else:
            tasks_by_repo[repo_name] = []

    apply_cross_repo_overlay(tasks_by_repo)

    for r_tasks in tasks_by_repo.values():
        for t in r_tasks:
            t.setdefault("role", "architect-planner")
            t.setdefault("blocked_by_repo", {})
            t.setdefault("dependency_warnings", [])

    return tasks_by_repo


def build_products_list_response(
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> dict[str, Any]:
    """Generuje strukturę odpowiedzi dla GET /api/products."""
    ws = Path(workspace).resolve() if workspace else get_workspace_root()
    products = load_all_products(second_brain_dir=second_brain_dir, workspace=ws)

    product_items: list[dict[str, Any]] = []
    for p in products:
        repos_summary = [
            {
                "name": r["name"],
                "key": r["key"],
                "domain": r["domain"],
                "present": r["present"],
            }
            for r in p.repos
        ]

        active_sprint_data: dict[str, Any] | None = None
        act_sprint = p.active_sprint()
        if act_sprint is not None:
            tasks_by_repo = _collect_live_tasks(p, ws)
            all_tasks = {t["ticket"]: t for r_tasks in tasks_by_repo.values() for t in r_tasks if t.get("ticket")}
            s_items = act_sprint.get("items", [])
            total = len(s_items)
            done = 0
            for item in s_items:
                t_key = item.get("ticket")
                t_obj = all_tasks.get(t_key)
                if t_obj and t_obj.get("status") == "CLOSED":
                    done += 1

            active_sprint_data = {
                "id": act_sprint["id"],
                "goal": act_sprint["goal"],
                "start": act_sprint["start"],
                "end": act_sprint["end"],
                "done": done,
                "total": total,
            }

        product_items.append(
            {
                "id": p.id,
                "title": p.title,
                "layout": p.layout,
                "valid": p.valid,
                "repos": repos_summary,
                "active_sprint": active_sprint_data,
                "warnings": p.warnings,
            }
        )

    return {"status": "ok", "products": product_items}


def build_product_detail_response(
    product_id: str,
    second_brain_dir: Path | str | None = None,
    workspace: Path | str | None = None,
) -> dict[str, Any] | None:
    """Generuje strukturę odpowiedzi dla GET /api/products/{id} lub None, gdy brak produktu."""
    ws = Path(workspace).resolve() if workspace else get_workspace_root()
    p = get_product(product_id, second_brain_dir=second_brain_dir, workspace=ws)
    if p is None:
        return None

    repos_summary = [
        {
            "name": r["name"],
            "key": r["key"],
            "domain": r["domain"],
            "present": r.get("present", False),
        }
        for r in p.repos
    ]

    if not p.valid:
        return {
            "status": "ok",
            "product": {
                "id": p.id,
                "title": p.title,
                "layout": p.layout,
                "root": p.root,
                "valid": False,
                "repos": repos_summary,
                "contracts": [],
                "epics": [],
                "sprints": [],
                "outside_sprint": [],
                "warnings": p.warnings,
            },
        }

    repo_paths: dict[str, Path] = {
        r["name"]: r["path"]
        for r in p.repos
        if r.get("present") and r.get("path") is not None
    }
    checked_contracts = check_product_contracts(p.contracts, repo_paths)

    tasks_by_repo = _collect_live_tasks(p, ws)
    tasks_by_ticket: dict[str, tuple[str, dict[str, Any]]] = {}
    for r_name, r_tasks in tasks_by_repo.items():
        for t in r_tasks:
            tick = t.get("ticket")
            if tick:
                tasks_by_ticket[tick] = (r_name, t)

    sprints_data: list[dict[str, Any]] = []
    sprint_tickets: set[str] = set()

    for s in p.sprints:
        s_items_raw = s.get("items", [])
        enriched_items: list[dict[str, Any]] = []
        s_done = 0

        for it in s_items_raw:
            ticket = str(it.get("ticket", ""))
            epic_id = str(it.get("epic", ""))
            sprint_tickets.add(ticket)

            repo_name = ""
            task_data: dict[str, Any] = {}
            if ticket in tasks_by_ticket:
                repo_name, task_data = tasks_by_ticket[ticket]
            else:
                for r in p.repos:
                    if ticket.startswith(f"{r.get('key', '')}-"):
                        repo_name = r.get("name", "")
                        break

            status = str(task_data.get("status", "NEED_FENCE"))
            column = map_status_to_column(status)
            if status == "CLOSED":
                s_done += 1

            enriched_items.append(
                {
                    "ticket": ticket,
                    "epic": epic_id,
                    "repo": repo_name,
                    "title": str(task_data.get("title", "")),
                    "role": str(task_data.get("role", "")),
                    "status": status,
                    "column": column,
                    "is_blocked": bool(task_data.get("is_blocked", False)),
                    "blocked_by": list(task_data.get("blocked_by", [])),
                    "blocked_by_repo": dict(task_data.get("blocked_by_repo", {})),
                    "dependency_warnings": list(task_data.get("dependency_warnings", [])),
                }
            )

        sprints_data.append(
            {
                "id": s.get("id", ""),
                "goal": s.get("goal", ""),
                "state": s.get("state", "planned"),
                "start": s.get("start", ""),
                "end": s.get("end", ""),
                "done": s_done,
                "total": len(enriched_items),
                "items": enriched_items,
            }
        )

    epics_data: list[dict[str, Any]] = []
    for ep in p.epics:
        ep_id = str(ep.get("id", ""))
        matching_items = [
            it for s in sprints_data for it in s["items"] if it.get("epic") == ep_id
        ]
        ep_total = len(matching_items)
        ep_done = sum(1 for it in matching_items if it.get("status") == "CLOSED")
        epics_data.append(
            {
                "id": ep_id,
                "title": ep.get("title", ""),
                "kind": ep.get("kind", "product"),
                "done": ep_done,
                "total": ep_total,
            }
        )

    outside_sprint: list[dict[str, Any]] = []
    for r_name, r_tasks in tasks_by_repo.items():
        for t in r_tasks:
            ticket = str(t.get("ticket", ""))
            status = str(t.get("status", "NEED_FENCE"))
            if ticket not in sprint_tickets and status != "CLOSED":
                outside_sprint.append(
                    {
                        "ticket": ticket,
                        "repo": r_name,
                        "title": str(t.get("title", "")),
                        "role": str(t.get("role", "")),
                        "status": status,
                        "column": map_status_to_column(status),
                        "is_blocked": bool(t.get("is_blocked", False)),
                        "blocked_by": list(t.get("blocked_by", [])),
                        "blocked_by_repo": dict(t.get("blocked_by_repo", {})),
                        "dependency_warnings": list(t.get("dependency_warnings", [])),
                    }
                )

    outside_sprint.sort(key=lambda x: x["ticket"])

    return {
        "status": "ok",
        "product": {
            "id": p.id,
            "title": p.title,
            "layout": p.layout,
            "root": p.root,
            "valid": True,
            "repos": repos_summary,
            "contracts": checked_contracts,
            "epics": epics_data,
            "sprints": sprints_data,
            "outside_sprint": outside_sprint,
            "warnings": p.warnings,
        },
    }


def send_json_response_with_etag(
    handler: BaseHTTPRequestHandler,
    payload: dict[str, Any],
) -> None:
    """Wysyła odpowiedź JSON z obsługą ETag i 304 Not Modified."""
    etag = compute_json_etag(payload)
    if is_etag_matched(handler.headers.get("If-None-Match"), etag):
        handler.send_response(304)
        handler.send_header("ETag", etag)
        handler.send_header("Cache-Control", "no-cache")
        if hasattr(handler, "_send_cors_headers"):
            handler._send_cors_headers()
        handler.end_headers()
        return

    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("ETag", etag)
    handler.send_header("Cache-Control", "no-cache")
    if hasattr(handler, "_send_cors_headers"):
        handler._send_cors_headers()
    handler.end_headers()
    handler.wfile.write(body)


def handle_products_api(
    handler: BaseHTTPRequestHandler,
    method: str,
    parsed_path: str,
) -> bool:
    """Obsługuje żądania do REST API produktów (/api/products i /api/products/{id})."""
    path = parsed_path.rstrip("/")
    if path == "/api/products":
        if method != "GET":
            if hasattr(handler, "_send_json"):
                handler._send_json(405, {"status": "error", "message": "Metoda niedozwolona."})
            return True
        payload = build_products_list_response()
        send_json_response_with_etag(handler, payload)
        return True

    m = re.match(r"^/api/products/([^/]+)$", path)
    if m:
        if method != "GET":
            if hasattr(handler, "_send_json"):
                handler._send_json(405, {"status": "error", "message": "Metoda niedozwolona."})
            return True
        prod_id = m.group(1)
        payload = build_product_detail_response(prod_id)
        if payload is None:
            if hasattr(handler, "_send_json"):
                handler._send_json(404, {"status": "error", "message": f"Produkt '{prod_id}' nie istnieje"})
            else:
                err_body = json.dumps({"status": "error", "message": f"Produkt '{prod_id}' nie istnieje"}).encode("utf-8")
                handler.send_response(404)
                handler.send_header("Content-Type", "application/json; charset=utf-8")
                handler.send_header("Content-Length", str(len(err_body)))
                handler.end_headers()
                handler.wfile.write(err_body)
            return True

        send_json_response_with_etag(handler, payload)
        return True

    return False
