"""Endpoint `GET /api/pulse`, obsługa `ETag`/304 oraz wzbogacanie odpowiedzi o role, potok QA i nakładkę cross-repo."""
from __future__ import annotations

import hashlib
import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from src.__version__ import __version__
from src.agent_limits import agent_slots, effective_repo_config, execution_mode_from_config, load_control, slot_workers_snapshot
from src.api.server.config_routes import server_symbol
from src.cross_repo_deps import apply_cross_repo_overlay
from src.db import build_pulse_payload, init_schema, open_db
from src.fence_parser import ACTIVE_STATUSES
from src.scan_cache import peek_cached_tasks
from src.scanner import extract_task_role, peek_scan_warnings, scan_and_save
from src.workspace_repos import is_git_repository

logger = logging.getLogger("agentpulse.server")

# Pola potoku ról (AGP-028) i ostrzeżenia pola Wymaga (AGP-063) dokładane do zadań `/api/pulse` z pamięci skanu —
# baza SQLite ich nie przechowuje
PIPELINE_TASK_FIELDS = ("primary_role", "verifier_role", "verifier_kind", "verification_round", "dependency_warnings")

# AGP-064: pole odpowiedzi `/api/pulse` z czasem wygenerowania — zmienia się co sekundę, więc nie wchodzi do ETag.
PULSE_ETAG_VOLATILE_KEYS = ("timestamp",)


def compute_pulse_etag(payload: dict[str, Any]) -> str:
    """Silny ETag `/api/pulse`: SHA-256 treści bez pól zależnych wyłącznie od chwili odpowiedzi (AGP-064)."""
    stable = {key: value for key, value in payload.items() if key not in PULSE_ETAG_VOLATILE_KEYS}
    digest = hashlib.sha256(json.dumps(stable, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return f'"{digest}"'


def etag_matches(if_none_match: str | None, etag: str) -> bool:
    """Porównanie słabe z RFC 9110 §13.1.2: lista ETagów po przecinku, `*` i prefiks `W/` (AGP-064)."""
    if not if_none_match:
        return False
    candidates = [part.strip() for part in if_none_match.split(",")]
    return any(c == "*" or c.removeprefix("W/") == etag for c in candidates)


def _sum_missing_oracles(kept: list[dict[str, Any]]) -> int:
    return sum(int((repo.get("trailers_summary") or {}).get("missing_trailers") or 0) for repo in kept)


def _sum_open_deviations(kept: list[dict[str, Any]]) -> int:
    return sum(int(contract.get("deviations_count") or 0) for repo in kept for contract in repo.get("contracts", []))


def _recompute_summary_after_drop(payload: dict[str, Any], kept: list[dict[str, Any]]) -> None:
    """Przelicza liczniki `summary` i `status` po odfiltrowaniu brakujących repozytoriów."""
    summary = payload.get("summary")
    if not isinstance(summary, dict):
        return
    summary["total_repositories"] = len(kept)
    summary["clean_repositories"] = sum(1 for repo in kept if repo.get("clean"))
    summary["missing_oracles"] = _sum_missing_oracles(kept)
    summary["open_deviations"] = _sum_open_deviations(kept)
    if payload.get("status") in ("ok", "warning"):
        has_issues = summary["missing_oracles"] > 0 or summary["open_deviations"] > 0
        payload["status"] = "warning" if has_issues else "ok"


def drop_missing_repositories(payload: dict[str, Any]) -> list[str]:
    """Usuwa z odpowiedzi `/api/pulse` repozytoria, których `path` nie jest już repozytorium Git (AGP-066, AGP-076).

    Brak katalogu albo brak `.git` ukrywa repozytorium od razu; wiersz w SQLite usuwa dopiero cykl skanu
    (`prune_unmonitored_repositories`, D-14). Nieustalony stan ścieżki ⇒ repozytorium zostaje. `summary` liczone z bazy
    jest przeliczane z pozostałych repozytoriów, żeby liczniki i `status` nie obejmowały usuniętego katalogu.
    """
    repos = payload.get("repositories", [])
    kept = [r for r in repos if r.get("path") and is_git_repository(r["path"]) is not False]
    dropped = [str(r.get("name", "")) for r in repos if r not in kept]
    if not dropped:
        return []
    payload["repositories"] = kept
    _recompute_summary_after_drop(payload, kept)
    logger.debug("Pominięto w /api/pulse repozytoria bez katalogu lub .git: %s", ", ".join(dropped))
    return dropped


def _open_pulse_db(handler: Any) -> tuple[sqlite3.Connection, bool]:
    """Otwiera połączenie SQLite dla `GET /api/pulse` (lub korzysta ze współdzielonego `db_conn`)."""
    if handler.db_path:
        return open_db(handler.db_path), True
    if handler.db_conn:
        return handler.db_conn, False
    actual_db_path = handler.repo_root / "agentpulse.db"
    conn = open_db(actual_db_path)
    init_schema(conn)
    scan_fn = server_symbol("scan_and_save", scan_and_save)
    scan_fn(handler.repo_root, conn)
    return conn, True


def _resolve_task_role(repo_dir: Path, task: dict[str, Any], roles_by_ticket: dict[str, str]) -> str:
    """Wyznacza rolę zadania z pamięci skanu albo (przy zimnej pamięci) z pliku płotu."""
    ticket = task["ticket"]
    if ticket in roles_by_ticket:
        return roles_by_ticket[ticket]
    task_file = repo_dir / "docs" / "tasks" / f"{ticket}.md"
    if task_file.is_file():
        return extract_task_role(task_file.read_text(encoding="utf-8"), task.get("allowed_paths", []))
    return "architect-planner"


def _apply_task_enrichment(
    repo_dir: Path,
    task: dict[str, Any],
    cached_task: dict[str, Any],
    roles_by_ticket: dict[str, str],
    qa_dispatch: dict[str, Any],
) -> None:
    """Dokłada pola potoku ról, stan nadzoru QA i rolę agenta do pojedynczego zadania."""
    for key in PIPELINE_TASK_FIELDS:
        if key in cached_task and key not in task:
            task[key] = cached_task[key]
    if task.get("verifier_role"):
        task["qa_dispatch"] = qa_dispatch.get(task["ticket"])
    if "role" not in task:
        task["role"] = _resolve_task_role(repo_dir, task, roles_by_ticket)


def _cached_task_maps(repo_dir: Path, has_path: bool) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    """Buduje mapy ról i pełnych wpisów zadań z pamięci skanu (bez I/O dyskowego)."""
    cached_tasks = peek_cached_tasks(repo_dir) if has_path else None
    if not cached_tasks:
        return {}, {}
    roles = {ct["ticket"]: ct["role"] for ct in cached_tasks if "role" in ct}
    pipeline = {ct["ticket"]: ct for ct in cached_tasks}
    return roles, pipeline


def _enrich_repository(
    r: dict[str, Any],
    control: dict[str, Any],
    slot_workers: Any,
    qa_supervisor: Any,
) -> None:
    """Wzbogaca wpis jednego repozytorium w `/api/pulse` o tryb, sloty, ostrzeżenia skanu i zadania."""
    r["execution_mode"] = execution_mode_from_config(effective_repo_config(control, r.get("name", "")))
    r["agent_slots"] = agent_slots(r["path"], control, slot_workers)
    has_path = bool(r.get("path"))
    repo_dir = Path(r.get("path", ""))
    r["scan_warnings"] = peek_scan_warnings(repo_dir) if has_path else []
    roles_by_ticket, pipeline_by_ticket = _cached_task_maps(repo_dir, has_path)
    qa_dispatch = qa_supervisor.snapshot(repo_dir.name) if qa_supervisor is not None and has_path else {}
    for task in r.get("tasks", []):
        cached_task = pipeline_by_ticket.get(task["ticket"], {})
        _apply_task_enrichment(repo_dir, task, cached_task, roles_by_ticket, qa_dispatch)


def _apply_cross_repo_and_summary(payload: dict[str, Any]) -> None:
    """Aplikuje nakładkę zależności między repozytoriami (AGP-067) i przelicza liczniki `summary`."""
    repos = payload.get("repositories", [])
    tasks_by_repo = {r.get("name", ""): r.get("tasks", []) for r in repos}
    apply_cross_repo_overlay(tasks_by_repo)
    all_tasks = [t for r in repos for t in r.get("tasks", [])]
    for task in all_tasks:
        task.setdefault("blocked_by_repo", {})
    if "summary" not in payload:
        return
    # Liczniki jak przed AGP-028: FENCED + praca agentów, bez czekających na odbiór (READY_FOR_REVIEW)
    working_statuses = {"FENCED"} | (ACTIVE_STATUSES - {"READY_FOR_REVIEW"})
    open_statuses = {"NEED_FENCE", "OPEN", "DRAFT"} | working_statuses
    payload["summary"]["active_fences"] = sum(1 for t in all_tasks if t.get("status") in working_statuses)
    payload["summary"]["open_tasks"] = sum(1 for t in all_tasks if t.get("status") in open_statuses)


def send_pulse_body(handler: Any, payload: dict[str, Any]) -> None:
    """200 z treścią i `ETag` albo `304` bez treści, gdy `If-None-Match` wskazuje bieżący stan (AGP-064)."""
    etag = compute_pulse_etag(payload)
    if etag_matches(handler.headers.get("If-None-Match"), etag):
        handler.send_response(304)
        handler.send_header("ETag", etag)
        handler.send_header("Cache-Control", "no-cache")
        handler.end_headers()
        return
    body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(body)))
    handler.send_header("ETag", etag)
    handler.send_header("Cache-Control", "no-cache")
    handler.end_headers()
    handler.wfile.write(body)


def _send_pulse_error(handler: Any, exc: Exception) -> None:
    """Wysyła odpowiedź HTTP 500 o strukturze zgodnej z `/api/pulse` przy błędzie generowania."""
    err_body = json.dumps(
        {
            "status": "error",
            "timestamp": "",
            "summary": {},
            "repositories": [],
            "message": str(exc),
        },
        ensure_ascii=False,
    ).encode("utf-8")
    handler.send_response(500)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(err_body)))
    handler.end_headers()
    handler.wfile.write(err_body)


def handle_pulse(handler: Any) -> None:
    """Obsługuje endpoint GET /api/pulse zwracający status, timestamp, summary, repositories."""
    conn: sqlite3.Connection | None = None
    should_close = False
    try:
        conn, should_close = _open_pulse_db(handler)
        payload = build_pulse_payload(conn, version=__version__)
        drop_missing_repositories(payload)
        control = load_control()
        slot_workers = slot_workers_snapshot()
        qa_supervisor = getattr(handler.server, "qa_supervisor", None)
        for r in payload.get("repositories", []):
            _enrich_repository(r, control, slot_workers, qa_supervisor)
        _apply_cross_repo_and_summary(payload)
        guard = getattr(handler.server, "runtime_guard", None)
        payload["runtime_health"] = guard.snapshot() if guard is not None else None
        send_pulse_body(handler, payload)
    except Exception as exc:
        logger.exception("Błąd podczas generowania odpowiedzi GET /api/pulse")
        _send_pulse_error(handler, exc)
    finally:
        if should_close and conn is not None:
            conn.close()
