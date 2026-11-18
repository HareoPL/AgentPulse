"""Testy endpointów REST API produktów (AGP-068, Wyrocznia: h–k)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from src.product_api import (
    build_product_detail_response,
    build_product_planning_prompt_response,
    build_products_list_response,
    compute_json_etag,
    is_etag_matched,
    map_status_to_column,
)
from src.workspace_repos import clear_cache


def _create_task_fence(repo_path: Path, ticket: str, title: str, status: str, requires: str = "brak") -> Path:
    """Tworzy minimalny plik płotu zadania."""
    task_dir = repo_path / "docs" / "tasks"
    task_dir.mkdir(parents=True, exist_ok=True)
    task_file = task_dir / f"{ticket}.md"

    status_section = ""
    if status == "CLOSED":
        status_section = (
            "## Odbiór (po zmianie, pisze człowiek)\n"
            "- zmieniono: zaimplementowano funkcjonalność zadania\n"
            "- zmierzono: testy jednostkowe 100% zielone\n"
            "- nie uruchomiono: nic\n"
            "- co by to obaliło: brak\n"
        )
    elif status == "IN_PROGRESS":
        status_section = ""  # brak sekcji odbioru

    content = (
        f"# {ticket} — {title}\n\n"
        f"> **Rola:** python-backend-developer\n"
        f"> **Wymaga:** {requires}\n\n"
        "## Cel\nCel zadania.\n\n"
        "## Dozwolone ścieżki\n- `src/.*`\n\n"
        f"{status_section}"
    )
    task_file.write_text(content, encoding="utf-8")
    return task_file


def _init_git_repo(path: Path, gates_key: str | None = None) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(path), check=True)
    if gates_key is not None:
        gates_conf = path / "scripts" / "hooks" / "gates.conf"
        gates_conf.parent.mkdir(parents=True, exist_ok=True)
        gates_conf.write_text(f"SET@@KEY@@{gates_key}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(path), check=True)
        subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(path), check=True, capture_output=True)
    else:
        subprocess.run(["git", "commit", "--allow-empty", "-m", "chore: init"], cwd=str(path), check=True, capture_output=True)


def test_map_status_to_column() -> None:
    assert map_status_to_column("NEED_FENCE") == "BACKLOG"
    assert map_status_to_column("FENCED") == "READY"
    assert map_status_to_column("IN_PROGRESS") == "IN_PROGRESS"
    assert map_status_to_column("IN_VERIFICATION") == "IN_PROGRESS"
    assert map_status_to_column("QA_FAILED") == "IN_PROGRESS"
    assert map_status_to_column("READY_FOR_REVIEW") == "REVIEW"
    assert map_status_to_column("CLOSED") == "DONE"
    assert map_status_to_column("UNKNOWN") == "BACKLOG"


def test_product_api_live_sprint_progress_and_column(tmp_path: Path) -> None:
    """(h) Postęp Sprintu i column z żywych statusów: zamknięcie zadania zwiększa done bez zmiany manifestu."""
    clear_cache()
    ws = tmp_path / "workspace"
    repo = ws / "MyRepo"
    _init_git_repo(repo, gates_key="MYR")

    # Zadanie 1 i 2 ogrodzone (FENCED)
    _create_task_fence(repo, "MYR-001", "Zadanie 1", status="FENCED")
    _create_task_fence(repo, "MYR-002", "Zadanie 2", status="FENCED")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): MYR-001, MYR-002"], cwd=str(repo), check=True, capture_output=True)

    sb_dir = tmp_path / "secound-brain"
    proj_dir = sb_dir / "01_Projects" / "moj_produkt"
    proj_dir.mkdir(parents=True)

    manifest_data = {
        "schema_version": "1.0.0",
        "product": "moj_produkt",
        "title": "Mój Produkt",
        "layout": "flat",
        "root": None,
        "repos": [{"name": "MyRepo", "key": "MYR", "domain": "SRV"}],
        "contracts": [],
        "epics": [{"id": "EPIC-1", "title": "E1", "kind": "product"}],
        "sprints": [
            {
                "id": "SPRINT-1",
                "goal": "Cel 1",
                "state": "active",
                "start": "2026-11-01",
                "end": "2026-11-15",
                "items": [
                    {"ticket": "MYR-001", "epic": "EPIC-1"},
                    {"ticket": "MYR-002", "epic": "EPIC-1"},
                ],
            }
        ],
    }
    manifest_file = proj_dir / "product.json"
    manifest_file.write_text(json.dumps(manifest_data), encoding="utf-8")

    # Początkowo 0/2 zamkniętych, kolumny READY
    detail = build_product_detail_response("moj_produkt", second_brain_dir=sb_dir, workspace=ws)
    assert detail is not None
    prod = detail["product"]
    sprint = prod["sprints"][0]
    assert sprint["done"] == 0
    assert sprint["total"] == 2
    assert sprint["items"][0]["status"] == "FENCED"
    assert sprint["items"][0]["column"] == "READY"
    assert sprint["items"][1]["column"] == "READY"

    # Zamknięcie zadania MYR-001 w repozytorium (bez dotykania manifestu!)
    _create_task_fence(repo, "MYR-001", "Zadanie 1", status="CLOSED")

    detail_after = build_product_detail_response("moj_produkt", second_brain_dir=sb_dir, workspace=ws)
    assert detail_after is not None
    sprint_after = detail_after["product"]["sprints"][0]
    assert sprint_after["done"] == 1
    assert sprint_after["total"] == 2
    assert sprint_after["items"][0]["status"] == "CLOSED"
    assert sprint_after["items"][0]["column"] == "DONE"
    assert sprint_after["items"][1]["column"] == "READY"

    # Postęp epika również wzrósł
    epic_after = detail_after["product"]["epics"][0]
    assert epic_after["done"] == 1
    assert epic_after["total"] == 2

    # Sprawdzenie w GET /api/products
    list_res = build_products_list_response(second_brain_dir=sb_dir, workspace=ws)
    p_summary = list_res["products"][0]
    assert p_summary["active_sprint"]["done"] == 1
    assert p_summary["active_sprint"]["total"] == 2


def test_product_api_cross_repo_blocking_in_sprint_items(tmp_path: Path) -> None:
    """(i) Blokada z innego repozytorium widoczna w pozycji Sprintu (nakładka AGP-067)."""
    clear_cache()
    ws = tmp_path / "workspace"
    repo_a = ws / "RepoA"
    repo_b = ws / "RepoB"
    _init_git_repo(repo_a, gates_key="RA")
    _init_git_repo(repo_b, gates_key="RB")

    # RA-001 w toku (FENCED)
    _create_task_fence(repo_a, "RA-001", "Zadanie A", status="FENCED")
    # RB-001 wymaga RA-001
    _create_task_fence(repo_b, "RB-001", "Zadanie B", status="FENCED", requires="RA-001")

    sb_dir = tmp_path / "secound-brain"
    proj_dir = sb_dir / "01_Projects" / "cross_prod"
    proj_dir.mkdir(parents=True)

    manifest_data = {
        "schema_version": "1.0.0",
        "product": "cross_prod",
        "title": "Cross Product",
        "layout": "flat",
        "root": None,
        "repos": [
            {"name": "RepoA", "key": "RA", "domain": "SRV"},
            {"name": "RepoB", "key": "RB", "domain": "UI"},
        ],
        "contracts": [],
        "epics": [{"id": "EPIC-1", "title": "E1", "kind": "product"}],
        "sprints": [
            {
                "id": "SPRINT-1",
                "goal": "Cross",
                "state": "active",
                "start": "2026-11-01",
                "end": "2026-11-15",
                "items": [
                    {"ticket": "RA-001", "epic": "EPIC-1"},
                    {"ticket": "RB-001", "epic": "EPIC-1"},
                ],
            }
        ],
    }
    (proj_dir / "product.json").write_text(json.dumps(manifest_data), encoding="utf-8")

    detail = build_product_detail_response("cross_prod", second_brain_dir=sb_dir, workspace=ws)
    assert detail is not None
    items = detail["product"]["sprints"][0]["items"]
    rb_item = next(it for it in items if it["ticket"] == "RB-001")

    # Weryfikacja nakładki AGP-067
    assert rb_item["is_blocked"] is True
    assert "RA-001" in rb_item["blocked_by"]
    assert rb_item["blocked_by_repo"].get("RA-001") == "RepoA"


def test_product_api_unknown_product_returns_none(tmp_path: Path) -> None:
    """(j) 404 dla nieznanego produktu (build_product_detail_response zwraca None)."""
    sb_dir = tmp_path / "secound-brain"
    (sb_dir / "01_Projects").mkdir(parents=True)
    res = build_product_detail_response("nieznany", second_brain_dir=sb_dir, workspace=tmp_path)
    assert res is None


def test_product_api_etag_and_304(tmp_path: Path) -> None:
    """(k) ETag / 304."""
    payload = {"status": "ok", "products": []}
    etag = compute_json_etag(payload)
    assert etag.startswith('"') and etag.endswith('"')

    assert is_etag_matched(etag, etag) is True
    assert is_etag_matched(f"W/{etag}", etag) is True
    assert is_etag_matched("*", etag) is True
    assert is_etag_matched('"different"', etag) is False
    assert is_etag_matched(None, etag) is False


def test_product_api_planning_prompt_200_and_404(tmp_path: Path) -> None:
    """(e) planning-prompt zwraca 200 dla znanego produktu i 404 dla nieznanego (AGP-070)."""
    sb_dir = tmp_path / "secound-brain"
    proj_dir = sb_dir / "01_Projects" / "znany_prod"
    proj_dir.mkdir(parents=True)
    manifest_data = {
        "schema_version": "1.0.0",
        "product": "znany_prod",
        "title": "Znany Produkt",
        "layout": "flat",
        "root": None,
        "repos": [{"name": "MyRepo", "key": "MYR", "domain": "SRV"}],
        "contracts": [],
        "epics": [{"id": "EPIC-1", "title": "E1", "kind": "product"}],
        "sprints": [{"id": "SPRINT-1", "goal": "Cel Sprintu", "state": "active", "start": "2026-11-01", "end": "2026-11-15", "items": []}],
    }
    (proj_dir / "product.json").write_text(json.dumps(manifest_data), encoding="utf-8")

    res = build_product_planning_prompt_response("znany_prod", second_brain_dir=sb_dir, workspace=tmp_path)
    assert res is not None
    assert res["status"] == "ok"
    assert "Znany Produkt" in res["prompt"]
    assert "Cel Sprintu" in res["prompt"]

    assert build_product_planning_prompt_response("nieznany", second_brain_dir=sb_dir, workspace=tmp_path) is None


def test_agp139_draft_maps_to_backlog() -> None:
    """AGP-139: stan `DRAFT` jest jawnie mapowany na kolumnę `BACKLOG`."""
    from src.product_api import STATUS_TO_COLUMN

    assert "DRAFT" in STATUS_TO_COLUMN
    assert STATUS_TO_COLUMN["DRAFT"] == "BACKLOG"
    assert map_status_to_column("DRAFT") == "BACKLOG"
