"""Testy jednostkowe archiwizacji i przywracania repozytoriów (AGP-077).

Wyrocznia:
(a) test_archive_preconditions_validation_fails_on_dirty_tree_or_open_tasks
(b) test_archive_dry_run_returns_plan_without_moving_files
(c) test_archive_executes_move_and_updates_second_brain_and_sqlite
(d) test_restore_recovers_repo_and_restores_active_status
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from src import archive_api, workspace_repos
from src.db import init_schema, open_db, save_repository_scan
from src.server import create_server


def _create_git_repo(repo_path: Path, ticket: str = "T-001", status: str = "CLOSED") -> Path:
    """Tworzy czyste repozytorium testowe Git z plikiem zadania i wpisem w backlogu."""
    repo_path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo_path, check=True)
    subprocess.run(["git", "config", "user.email", "tester@example.com"], cwd=repo_path, check=True)

    (repo_path / "README.md").write_text(f"# {repo_path.name}\n", encoding="utf-8")
    tasks_dir = repo_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / f"{ticket}.md").write_text(
        f"# {ticket} — Zadanie\n\n> **Rola:** python-backend-developer\n\n## Cel\nOpis\n\n## Dozwolone ścieżki\n- `docs/`\n",
        encoding="utf-8",
    )

    plans_dir = repo_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    backlog_status = "**ZAMKNIĘTY**" if status == "CLOSED" else "DO REALIZACJI"
    (plans_dir / "backlog.md").write_text(
        f"# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `{ticket}` | Zadanie | zakres | {backlog_status} |\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "add", "."], cwd=repo_path, check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=repo_path, check=True, capture_output=True)
    return repo_path


def _setup_second_brain(sb_path: Path, repo_name: str) -> Path:
    """Tworzy testowe notatki Second Brain dla projektu."""
    proj_dir = sb_path / "01_Projects" / repo_name
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / "README.md").write_text(
        f"# Projekt: {repo_name}\n\n> **Status:** aktywny\n\n## Opis\nProjekt testowy\n",
        encoding="utf-8",
    )

    work_dir = sb_path / "work" / repo_name
    work_dir.mkdir(parents=True, exist_ok=True)
    (work_dir / "notes.md").write_text("# Notatki robocze\n", encoding="utf-8")

    arch_dir = sb_path / "04_Archive"
    arch_dir.mkdir(parents=True, exist_ok=True)
    (arch_dir / "README.md").write_text(
        "# 04_Archive — Archiwum\n\n| Projekt | Data | Powód | Ostatni SHA |\n|---|---|---|---|\n",
        encoding="utf-8",
    )
    return sb_path


@pytest.fixture
def test_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Środowisko testowe: workspace, repozytorium, second-brain i baza SQLite."""
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    server_repo = _create_git_repo(ws / "AgentPulse", ticket="AGP-001", status="CLOSED")
    repo = _create_git_repo(ws / "demo_repo", ticket="DEMO-01", status="CLOSED")

    sb = _setup_second_brain(tmp_path / "secound-brain", "demo_repo")

    db_path = tmp_path / "agentpulse.db"
    conn = open_db(db_path)
    init_schema(conn)
    save_repository_scan(conn, {
        "name": "demo_repo",
        "path": repo.as_posix(),
        "branch": "main",
        "clean": True,
        "last_sync": "2026-11-10T12:00:00Z",
        "tasks": [{"ticket": "DEMO-01", "title": "Zadanie", "status": "CLOSED", "allowed_paths": []}],
    })
    conn.close()

    # Izolacja kart Herdr od zewnętrznego środowiska kontenera
    monkeypatch.setattr(archive_api, "list_repo_workers", lambda _: [])

    server = create_server(host="127.0.0.1", port=0, db_path=db_path, repo_root=server_repo)
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    base_url = f"http://127.0.0.1:{server.server_port}"

    yield {
        "ws": ws,
        "repo": repo,
        "sb": sb,
        "db_path": db_path,
        "base_url": base_url,
    }
    server.shutdown()
    server.server_close()


def _request(url: str, method: str = "POST", data: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(url, method=method)
    if data is not None:
        payload = json.dumps(data).encode("utf-8")
        req.add_header("Content-Type", "application/json")
        req.data = payload
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# (a) test_archive_preconditions_validation_fails_on_dirty_tree_or_open_tasks
def test_archive_preconditions_validation_fails_on_dirty_tree_or_open_tasks(test_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    repo = test_env["repo"]
    base_url = test_env["base_url"]
    monkeypatch.setattr(archive_api, "resolve_second_brain_dir", lambda _: test_env["sb"])

    # 1. Sprawdzenie brudnego drzewa roboczego
    (repo / "uncommitted.txt").write_text("zmiana robocza", encoding="utf-8")
    status_code, body = _request(f"{base_url}/api/repos/demo_repo/archive")
    assert status_code == 409
    assert body["status"] == "error"
    assert body["reason"] == "archive_preconditions_failed"
    assert any("czyste" in b.lower() for b in body["blockers"])

    # Czyszczenie drzewa roboczego
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "fix: clean"], cwd=repo, check=True, capture_output=True)

    # 2. Sprawdzenie otwartych zadań (status != CLOSED)
    (repo / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `DEMO-01` | Zadanie | zakres | DO REALIZACJI |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "chore: reopen task"], cwd=repo, check=True, capture_output=True)
    workspace_repos.clear_cache()

    status_code, body = _request(f"{base_url}/api/repos/demo_repo/archive")
    assert status_code == 409
    assert body["status"] == "error"
    assert body["reason"] == "archive_preconditions_failed"
    assert any("otwarte zadania" in b.lower() for b in body["blockers"])


# (b) test_archive_dry_run_returns_plan_without_moving_files
def test_archive_dry_run_returns_plan_without_moving_files(test_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    repo = test_env["repo"]
    ws = test_env["ws"]
    base_url = test_env["base_url"]
    monkeypatch.setattr(archive_api, "resolve_second_brain_dir", lambda _: test_env["sb"])

    status_code, body = _request(f"{base_url}/api/repos/demo_repo/archive?dry_run=true")
    assert status_code == 200
    assert body["status"] == "ok"
    assert body["dry_run"] is True
    assert body["repo"] == "demo_repo"
    assert body["preconditions"]["passed"] is True
    assert isinstance(body["plan"], list)
    assert len(body["plan"]) == 7

    # Potwierdzenie, że pliki nie zostały przeniesione
    assert repo.is_dir()
    assert (repo / ".git").exists()
    assert not (ws / ".archive" / "demo_repo").exists()


# (c) test_archive_executes_move_and_updates_second_brain_and_sqlite
def test_archive_executes_move_and_updates_second_brain_and_sqlite(test_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    repo = test_env["repo"]
    ws = test_env["ws"]
    sb = test_env["sb"]
    db_path = test_env["db_path"]
    base_url = test_env["base_url"]
    monkeypatch.setattr(archive_api, "resolve_second_brain_dir", lambda _: sb)

    # Dodanie manifestu produktu ze składowym repozytorium demo_repo
    prod_dir = sb / "01_Projects" / "DemoProduct"
    prod_dir.mkdir(parents=True, exist_ok=True)
    manifest_data = {
        "title": "Demo Product",
        "repos": [{"name": "demo_repo", "key": "DEMO", "domain": "core"}],
    }
    (prod_dir / "product.json").write_text(json.dumps(manifest_data), encoding="utf-8")

    status_code, body = _request(f"{base_url}/api/repos/demo_repo/archive", data={"reason": "projekt zakończony sukcesem"})
    assert status_code == 200
    assert body["status"] == "ok"
    assert body["archived"] is True
    assert body["repo"] == "demo_repo"
    assert "last_sha" in body

    # 1. Fizyczne przeniesienie na dysku do .archive
    assert not repo.exists()
    archive_repo_path = ws / ".archive" / "demo_repo"
    assert archive_repo_path.is_dir()
    assert (archive_repo_path / ".git").exists()

    # 2. Usunięcie z bazy SQLite
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("SELECT name FROM repositories WHERE name = 'demo_repo';")
    assert cur.fetchone() is None
    conn.close()

    # 3. Aktualizacja w Second Brain
    assert not (sb / "01_Projects" / "demo_repo").exists()
    assert not (sb / "work" / "demo_repo").exists()
    arch_sb = sb / "04_Archive" / "demo_repo"
    assert arch_sb.is_dir()
    assert (arch_sb / "work" / "notes.md").is_file()

    # Sprawdzenie linii statusu w README.md
    readme_content = (arch_sb / "README.md").read_text(encoding="utf-8")
    assert "> **Status:** zarchiwizowany" in readme_content
    assert "projekt zakończony sukcesem" in readme_content

    # Sprawdzenie wpisu w rejestrze 04_Archive/README.md
    reg_content = (sb / "04_Archive" / "README.md").read_text(encoding="utf-8")
    assert "| demo_repo |" in reg_content
    assert "projekt zakończony sukcesem" in reg_content

    # Sprawdzenie usunięcia z manifestu produktu
    updated_manifest = json.loads((prod_dir / "product.json").read_text(encoding="utf-8"))
    assert not any(r["name"] == "demo_repo" for r in updated_manifest["repos"])


# (d) test_restore_recovers_repo_and_restores_active_status
def test_restore_recovers_repo_and_restores_active_status(test_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    ws = test_env["ws"]
    sb = test_env["sb"]
    base_url = test_env["base_url"]
    monkeypatch.setattr(archive_api, "resolve_second_brain_dir", lambda _: sb)

    # Najpierw archiwizacja
    status_code, _ = _request(f"{base_url}/api/repos/demo_repo/archive")
    assert status_code == 200

    # Następnie przywrócenie
    status_code, body = _request(f"{base_url}/api/repos/demo_repo/restore")
    assert status_code == 200
    assert body["status"] == "ok"
    assert body["restored"] is True
    assert body["repo"] == "demo_repo"

    # 1. Repozytorium przeniesione z powrotem do workspace
    assert not (ws / ".archive" / "demo_repo").exists()
    restored_repo = ws / "demo_repo"
    assert restored_repo.is_dir()
    assert (restored_repo / ".git").exists()

    # 2. Przywrócenie notatek w Second Brain ze statusem aktywny
    assert not (sb / "04_Archive" / "demo_repo").exists()
    assert (sb / "01_Projects" / "demo_repo" / "README.md").is_file()
    assert (sb / "work" / "demo_repo" / "notes.md").is_file()

    readme_content = (sb / "01_Projects" / "demo_repo" / "README.md").read_text(encoding="utf-8")
    assert "> **Status:** aktywny" in readme_content

    # 3. Usunięcie wiersza z 04_Archive/README.md
    reg_content = (sb / "04_Archive" / "README.md").read_text(encoding="utf-8")
    assert "| demo_repo |" not in reg_content

    # 4. Wykrycie przez skaner
    assert workspace_repos.find_repo("demo_repo", ws) == restored_repo


def test_restore_errors(test_env: dict[str, Any]) -> None:
    """Weryfikuje błędy 404 (brak w archiwum) oraz 409 (katalog docelowy już istnieje)."""
    base_url = test_env["base_url"]

    # 404 — próba przywrócenia nieistniejącego repozytorium
    status_code, body = _request(f"{base_url}/api/repos/nieistniejace/restore")
    assert status_code == 404
    assert body["reason"] == "repo_not_found_in_archive"

    # 409 — próba przywrócenia gdy katalog już istnieje w workspace
    status_code, _ = _request(f"{base_url}/api/repos/demo_repo/archive")
    assert status_code == 200

    # Tworzymy kolidujący folder w workspace
    (test_env["ws"] / "demo_repo").mkdir()
    status_code, body = _request(f"{base_url}/api/repos/demo_repo/restore")
    assert status_code == 409
    assert body["reason"] == "repo_already_exists"


def test_archive_fails_on_active_herdr_cards_and_worktrees(test_env: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Weryfikuje blokadę 409 przy aktywnych kartach Herdr oraz podłączonych worktree."""
    repo = test_env["repo"]
    base_url = test_env["base_url"]

    # 1. Aktywne karty Herdr
    monkeypatch.setattr(archive_api, "list_repo_workers", lambda _: ["card-AGP-077", "worker-1"])
    status_code, body = _request(f"{base_url}/api/repos/demo_repo/archive")
    assert status_code == 409
    assert body["reason"] == "archive_preconditions_failed"
    assert any("karty" in b.lower() for b in body["blockers"])

    # 2. Aktywne worktree
    monkeypatch.setattr(archive_api, "list_repo_workers", lambda _: [])
    monkeypatch.setattr(archive_api, "get_repo_worktrees", lambda _: [repo.parent / ".worktrees" / "demo_repo-DEMO-02"])
    status_code, body = _request(f"{base_url}/api/repos/demo_repo/archive")
    assert status_code == 409
    assert body["reason"] == "archive_preconditions_failed"
    assert any("worktree" in b.lower() for b in body["blockers"])

    # 3. 404 dla nieznanego repozytorium
    status_code, body = _request(f"{base_url}/api/repos/nieznane_repo/archive")
    assert status_code == 404
    assert body["reason"] == "repo_not_found"
