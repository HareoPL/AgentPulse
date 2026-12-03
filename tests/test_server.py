"""Testy jednostkowe i integracyjne serwera HTTP REST (src/server.py).

Weryfikuje:
- Dostępność i poprawność endpointu GET /api/pulse,
- Zgodność zwracanego payloadu JSON ze schematem kontraktu (contracts/pulse-api.schema.json),
- Poprawność nagłówków Content-Type oraz brak nagłówków CORS (D-19, AGP-104),
- Serwowanie plików statycznych z katalogu web/ oraz obsługę błędów 404.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from src.__version__ import __version__
from src.db import build_pulse_payload, init_schema, open_db, save_repository_scan
from src.server import (
    BackgroundScanner,
    create_server,
    load_config,
    resolve_target_repositories,
)
from tests.contract.test_pulse_contract import validate_pulse_response
from web_sources import asset_group_source, script_group_source


@pytest.fixture
def test_server(tmp_path: Path):
    """Fixture uruchamiający instancję serwera HTTP na dynamicznym wolnym porcie w tle."""
    # Przygotowanie testowej bazy danych na dysku w trybie WAL
    db_file = tmp_path / "test_server.db"
    conn = open_db(db_file)
    init_schema(conn)

    sample_repo = {
        "name": "AgentPulse",
        "path": tmp_path.as_posix(),
        "branch": "main",
        "clean": True,
        "last_sync": "2026-10-29T12:00:00Z",
        "trailers_summary": {
            "oracle_count": 3,
            "mutation_count": 2,
            "bench_count": 0,
            "missing_trailers": 0,
        },
        "tasks": [
            {
                "ticket": "AGP-001",
                "title": "Inicjalizacja",
                "status": "CLOSED",
                "allowed_paths": ["docs/"],
            }
        ],
        "contracts": [
            {
                "name": "pulse-api",
                "path": "contracts/pulse-api.json",
                "version": "1.0.0",
                "status": "CLEAN",
                "deviations_count": 0,
            }
        ],
    }
    save_repository_scan(conn, sample_repo)
    conn.close()

    # Inicjalizacja repozytorium Git i plików zadań
    import subprocess
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-001.md").write_text("# AGP-001 — Inicjalizacja\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `docs/`\n", encoding="utf-8")

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "backlog.md").write_text("# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `AGP-001` | Inicjalizacja | start | Kryterium |\n", encoding="utf-8")

    web_dir = tmp_path / "web"
    web_dir.mkdir(parents=True, exist_ok=True)
    (web_dir / "index.html").write_text("<h1>AgentPulse Test</h1>", encoding="utf-8")
    (tmp_path / ".gitignore").write_text("*.db*\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(tmp_path), check=True)

    server = create_server(
        host="127.0.0.1",
        port=0,
        db_path=db_file,
        web_dir=web_dir,
        repo_root=tmp_path,
    )
    port = server.server_address[1]

    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    yield {"url": base_url, "web_dir": web_dir, "repo_path": tmp_path}

    server.shutdown()
    server.server_close()


def test_server_get_pulse_status_code_and_headers(test_server):
    """Weryfikuje kod 200, Content-Type application/json oraz brak nagłówków CORS (D-19, AGP-104)."""
    url = f"{test_server['url']}/api/pulse"
    req = urllib.request.Request(url)

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        content_type = resp.headers.get("Content-Type", "")
        assert "application/json" in content_type
        assert resp.headers.get("Access-Control-Allow-Origin") is None


def test_server_get_pulse_payload_schema_conformance(test_server):
    """Weryfikuje zgodność odpowiedzi GET /api/pulse ze schematem kontraktu maszynowego."""
    url = f"{test_server['url']}/api/pulse"
    req = urllib.request.Request(url)

    with urllib.request.urlopen(req) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    # Walidacja automatyczna przez JSON Schema kontraktu
    validate_pulse_response(data)

    assert data["status"] in ("ok", "warning")
    assert data["version"] == __version__
    assert "timestamp" in data
    assert "summary" in data
    assert "repositories" in data

    assert len(data["repositories"]) == 1
    repo = data["repositories"][0]
    assert repo["name"] == "AgentPulse"
    assert repo["clean"] is True
    assert "scan_warnings" in repo
    assert isinstance(repo["scan_warnings"], list)


def test_server_pulse_scan_warnings_agp082(test_server):
    """AGP-082 (g): /api/pulse z scan_warnings zgodny z kontraktem, pole obecne także gdy puste i niepuste."""
    from src.scanner import _scan_warnings

    url = f"{test_server['url']}/api/pulse"
    with urllib.request.urlopen(url) as resp:
        data = json.loads(resp.read().decode("utf-8"))

    validate_pulse_response(data)
    repo = data["repositories"][0]
    assert "scan_warnings" in repo
    assert repo["scan_warnings"] == []

    # Symulacja ostrzeżeń w pamięci skanera dla monitorowanego repo
    repo_path = Path(repo["path"]).resolve()
    _scan_warnings[repo_path] = ["płot bez wiersza w backlogu: AGP-999"]
    try:
        with urllib.request.urlopen(url) as resp2:
            data2 = json.loads(resp2.read().decode("utf-8"))
        validate_pulse_response(data2)
        repo2 = data2["repositories"][0]
        assert repo2["scan_warnings"] == ["płot bez wiersza w backlogu: AGP-999"]
    finally:
        _scan_warnings.pop(repo_path, None)


def test_server_get_pulse_trailing_slash(test_server):
    """Weryfikuje obsługę ścieżki z końcowym ukośnikiem /api/pulse/."""
    url = f"{test_server['url']}/api/pulse/"
    req = urllib.request.Request(url)

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert "status" in data
        assert "summary" in data


def test_server_options_cors_preflight(test_server):
    """AGP-104 (D-19): OPTIONS ⇒ 204 bez nagłówków `Access-Control-Allow-*` — brak CORS dla obcych originów."""
    url = f"{test_server['url']}/api/pulse"
    req = urllib.request.Request(url, method="OPTIONS", headers={"Origin": "http://evil.example"})

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 204
        assert not [h for h in resp.headers.keys() if h.lower().startswith("access-control-")]


def test_server_serves_static_file(test_server):
    """Weryfikuje serwowanie plików statycznych z katalogu web/."""
    url = f"{test_server['url']}/index.html"
    req = urllib.request.Request(url)

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        content = resp.read().decode("utf-8")
        assert "<h1>AgentPulse Test</h1>" in content


def test_server_404_on_missing_resource(test_server):
    """Weryfikuje kod 404 dla nieistniejących zasobów."""
    url = f"{test_server['url']}/missing.html"
    req = urllib.request.Request(url)

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 404


def test_load_config_cases(tmp_path: Path):
    """Weryfikuje wczytywanie konfiguracji z pliku oraz odporność na błędy."""
    # 1. Brak pliku
    assert load_config(tmp_path / "missing.json") == {}

    # 2. Poprawny JSON
    cfg_file = tmp_path / "valid.json"
    cfg_file.write_text(json.dumps({"port": 9000, "repositories": ["../other"]}), encoding="utf-8")
    loaded = load_config(cfg_file)
    assert loaded["port"] == 9000
    assert loaded["repositories"] == ["../other"]

    # 3. Uszkodzony JSON
    corrupted_file = tmp_path / "corrupted.json"
    corrupted_file.write_text("NOT_JSON{", encoding="utf-8")
    assert load_config(corrupted_file) == {}


def test_resolve_target_repositories_sources(tmp_path: Path):
    """Weryfikuje scalanie i deduplikację repozytoriów z CLI i konfiguracji."""
    repo1 = tmp_path / "r1"
    repo1.mkdir()
    (repo1 / ".git").mkdir()

    repo2 = tmp_path / "r2"
    repo2.mkdir()
    (repo2 / ".git").mkdir()

    # Repozytorium w podfolderze do auto-discovery
    parent_dir = tmp_path / "all_repos"
    parent_dir.mkdir()
    discovered_repo = parent_dir / "r3"
    discovered_repo.mkdir()
    (discovered_repo / ".git").mkdir()

    config = {
        "repositories": [str(repo2)],
        "discover_directories": [str(parent_dir)],
    }

    targets = resolve_target_repositories(
        repos=[str(repo1), str(repo2)],  # powtórzenie repo2
        discover=[],
        config=config,
        default_root=tmp_path,
    )

    assert repo1.resolve() in targets
    assert repo2.resolve() in targets
    assert discovered_repo.resolve() in targets
    assert len(targets) == 3


def test_resolve_target_repositories_fallback(tmp_path: Path):
    """Weryfikuje fallback do domyślnego folderu (tylko repozytorium Git — AGP-036), gdy żadne repozytoria nie zostały podane."""
    assert resolve_target_repositories(repos=None, discover=None, config=None, default_root=tmp_path) == []
    (tmp_path / ".git").mkdir()
    targets = resolve_target_repositories(
        repos=None,
        discover=None,
        config=None,
        default_root=tmp_path,
    )
    assert targets == [tmp_path.resolve()]


# (i) AGP-036: jawny wpis repositories bez .git (np. "." = /workspace w kontenerze) nie trafia na listę
def test_i_explicit_repositories_entry_requires_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    workspace = tmp_path / "workspace"
    real_repo = workspace / "AgentPulse"
    (real_repo / ".git").mkdir(parents=True)
    worktree = workspace / ".worktrees" / "AgentPulse-AGP-901"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text("gitdir: x\n", encoding="utf-8")
    monkeypatch.chdir(workspace)

    targets = resolve_target_repositories(
        repos=None,
        discover=[str(workspace)],
        config={"repositories": [".", str(worktree)], "discover_directories": []},
        default_root=workspace,
    )

    assert workspace.resolve() not in targets
    assert real_repo.resolve() in targets and worktree.resolve() in targets


def test_background_scanner_lifecycle(tmp_path: Path):
    """Weryfikuje działanie i poprawne zatrzymanie wątku BackgroundScanner."""
    import time

    db_file = tmp_path / "bg_test.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()

    mock_repo = tmp_path / "mock_repo"
    mock_repo.mkdir()
    (mock_repo / ".git").mkdir()

    scanner = BackgroundScanner(
        db_path=db_file,
        target_repos=[mock_repo],
        interval_seconds=0.05,
    )
    scanner.start()
    time.sleep(0.12)  # Pozwolenie na przynajmniej jedno wykonanie pętli

    scanner.stop()
    scanner.join(timeout=2.0)
    assert not scanner.is_alive()

    # Weryfikacja czy w bazie pojawił się rekord
    conn = open_db(db_file)
    payload = build_pulse_payload(conn)
    conn.close()

    assert any(r["name"] == "mock_repo" for r in payload["repositories"])


def test_server_get_task_endpoint(test_server):
    """Weryfikuje endpoint GET /api/tasks/{repo_id}/{ticket}."""
    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001"
    req = urllib.request.Request(url)

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))

    assert data["ticket"] == "AGP-001"
    assert "Inicjalizacja" in data["title"]
    assert data["allowed_paths"] == ["docs/"]
    assert "receipt" in data
    assert "content" in data
    assert "file_path" in data
    assert data["file_path"] == "docs/tasks/AGP-001.md"


def test_server_task_signoff_endpoint(test_server):
    """Weryfikuje endpoint POST /api/tasks/{repo_id}/{ticket}/signoff."""
    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/signoff"
    payload = {
        "zmieniono": "Zmiany w kodzie",
        "zmierzono": "Wynik testu: OK",
        "nie_uruchomiono": "Testów HIL",
        "co_by_to_obaliło": "Brak asercji",
    }
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        result = json.loads(resp.read().decode("utf-8"))

    assert result["status"] == "ok"
    assert result["ticket"] == "AGP-001"
    assert "commit_sha" in result
    assert result["backlog_updated"] is True


def test_server_task_signoff_validation_failure(test_server):
    """Weryfikuje walidację 4 wymaganych pól w POST signoff (zwraca 400)."""
    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/signoff"
    payload = {"zmieniono": "Tylko jedno pole"}
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 400
    err_body = json.loads(exc_info.value.read().decode("utf-8"))
    assert err_body["status"] == "error"
    assert "Wszystkie 4 pola odbioru są wymagane" in err_body["message"]


def _fake_planner_herdr_client():
    """Minimalna atrapa klienta Herdr z przestrzenią Supervisor dla testów launch-planner (AGP-045)."""

    class _FakeClient:
        def __init__(self) -> None:
            self.inputs: list[tuple[str, str]] = []

        def get_snapshot(self) -> dict[str, Any]:
            return {"workspaces": [{"workspace_id": "ws-sup", "label": "Supervisor"}], "tabs": [], "panes": []}

        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
            if method == "tab.create":
                return {"result": {"tab": {"tab_id": "t-pl", "label": "planner"}, "root_pane": {"pane_id": "p-pl"}}}
            return {"result": {}}

        def send_terminal_input(self, name: str, text: str) -> bool:
            self.inputs.append((name, text))
            return True

    return _FakeClient()


def test_server_launch_planner_endpoint(test_server, monkeypatch):
    """Weryfikuje endpoint POST /api/tasks/{repo_id}/launch-planner."""
    import shutil
    import src.planner_launch as planner_launch

    fake_client = _fake_planner_herdr_client()
    monkeypatch.setattr(planner_launch, "_live_client", lambda: fake_client)
    monkeypatch.setattr(planner_launch, "_RECENT_LAUNCHES", {})
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/local/bin/{cmd}" if cmd in ("claude", "agy") else None)

    url = f"{test_server['url']}/api/tasks/AgentPulse/launch-planner"
    payload = {"ticket": "AGP-001"}
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        result = json.loads(resp.read().decode("utf-8"))

    assert result["status"] == "ok"
    assert result["tab"] == "planner"
    assert "command" in result
    assert "AGP-001" in result["message"]


def test_server_launch_planner_with_feature_description(test_server, monkeypatch):
    """Weryfikuje AGP-010/AGP-045: endpoint launch-planner z opisem feature'a (zawsze claude w karcie planner)."""
    import shutil
    import src.planner_launch as planner_launch

    fake_client = _fake_planner_herdr_client()
    monkeypatch.setattr(planner_launch, "_live_client", lambda: fake_client)
    monkeypatch.setattr(planner_launch, "_RECENT_LAUNCHES", {})
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/local/bin/{cmd}" if cmd in ("claude", "agy") else None)

    url = f"{test_server['url']}/api/tasks/AgentPulse/launch-planner"
    payload = {
        "feature_description": "Interaktywny formularz planowania w UI",
        "ai_tool": "agy",
    }
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        result = json.loads(resp.read().decode("utf-8"))

    assert result["status"] == "ok"
    assert result["tab"] == "planner"
    assert "command" in result
    cmd_str = " ".join(result["command"])
    assert "CLAUDE.md" in cmd_str
    assert "Interaktywny formularz planowania w UI" in cmd_str
    assert "WZORZEC HUB-AND-SPOKE" in cmd_str
    assert "(Zalecane)" in cmd_str

    # Weryfikacja obecności modala planera w web/index.html
    html_path = Path("web/index.html")
    assert html_path.is_file()
    index_html = html_path.read_text(encoding="utf-8")
    assert 'id="planner-modal"' in index_html
    assert 'id="planner-repo-select"' in index_html
    assert 'id="planner-feature-desc"' in index_html
    assert 'id="planner-tool-select"' in index_html
    assert 'id="btn-submit-planner"' in index_html


def test_server_direct_script_execution():
    """Weryfikuje, że skrypt src/server.py może być uruchamiany bezpośrednio (python src/server.py --help)."""
    import sys
    res = subprocess.run(
        [sys.executable, "src/server.py", "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0
    assert "AgentPulse" in res.stdout


def test_agp008_ui_ux_signoff_refactor():
    """Weryfikuje wytyczne zadania AGP-008 w plikach web/ (ergonomia, layout, launcher w nagłówku)."""
    import re

    root = Path(__file__).resolve().parents[1]
    index_html = (root / "web" / "index.html").read_text(encoding="utf-8")
    styles_css = asset_group_source("index.html", "styles", ".css")
    app_js = script_group_source("index.html", "app")

    # 1. Launcher w nagłówku głównym obok #app-version
    assert 'id="btn-header-planner"' in index_html
    assert 'launchPlannerFromHeader()' in index_html
    assert 'btn-planner-header' in index_html

    # 2. Usunięcie launchera z modala zadania
    assert 'id="btn-launch-planner"' not in index_html

    # 3. Ergonomia textarea w modalu: rows="4"
    for field_id in (
        "signoff-zmieniono",
        "signoff-zmierzono",
        "signoff-nie-uruchomiono",
        "signoff-co-by-to-obalilo",
    ):
        pattern = rf'id="{field_id}"[^>]*rows="4"'
        assert re.search(pattern, index_html), f"Pole {field_id} nie posiada atrybutu rows='4'"

    # 4. Style: .btn-planner-header, max-width modala 760px, textarea min-height 105px
    assert ".btn-planner-header" in styles_css
    assert "#7c3aed" in styles_css
    assert "760px" in styles_css
    assert "min-height: 105px" in styles_css

    # 5. Logika JS: obecność funkcji launchPlannerFromHeader oraz auto-zamykanie modala po commit_sha
    assert "async function launchPlannerFromHeader" in app_js
    assert "data.commit_sha" in app_js
    assert "closeTaskModal()" in app_js


def test_server_launch_agent_endpoint(test_server, monkeypatch):
    """Weryfikuje endpoint POST /api/tasks/{repo_id}/{ticket}/launch-agent."""
    orig_popen = subprocess.Popen
    popen_called = []

    def mock_popen(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] != "git":
            popen_called.append((cmd, kwargs.get("cwd")))

            class MockProc:
                pid = 4321

            return MockProc()
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", mock_popen)

    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent"
    payload = {"role": "ui-developer", "ai_tool": "agy"}
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        result = json.loads(resp.read().decode("utf-8"))

    assert result["status"] == "ok"
    assert result["ticket"] == "AGP-001"
    assert result["role"] == "ui-developer"
    assert "feat/AGP-001-" in result["branch"]
    assert result["cli_tool"] == "agy"
    assert "agent_file" in result
    assert "canon_file" in result
    assert "BEZWZGLĘDNE ZAKAZY DLA AGENTA WYKONAWCZEGO" in result["prompt"]


def test_server_launch_agent_dirty_tree(test_server, _no_real_terminal_spawn):
    """Weryfikuje AGP-023: endpoint POST launch-agent izoluje w worktree lub blokuje przy use_worktree=False."""
    dirty_file = test_server["repo_path"] / "dirty_uncommitted.txt"
    dirty_file.write_text("niezacommitowane zmiany", encoding="utf-8")

    try:
        url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent"
        # 1. Domyślnie na brudnym drzewie następuje automatyczna bezpieczna izolacja w worktree (HTTP 200)
        req_default = urllib.request.Request(
            url,
            data=b"{}",
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        res_default = urllib.request.urlopen(req_default)
        assert res_default.status == 200
        body_default = json.loads(res_default.read().decode("utf-8"))
        assert body_default["status"] == "ok"
        assert body_default["worktree_path"] is not None
        assert _no_real_terminal_spawn, "launcher musi trafić w atrapę Popen zamiast otworzyć prawdziwe okno"

        # 2. Przy jawnym use_worktree=False następuje twarda blokada (HTTP 400)
        req_explicit_false = urllib.request.Request(
            url,
            data=json.dumps({"use_worktree": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req_explicit_false)

        assert exc_info.value.code == 400
        err_body = json.loads(exc_info.value.read().decode("utf-8"))
        assert err_body["status"] == "error"
        assert "nie jest czyste" in err_body["message"]
    finally:
        if dirty_file.exists():
            dirty_file.unlink()


def test_server_launch_agent_404(test_server):
    """Weryfikuje, że POST launch-agent dla nieistniejącego repozytorium zwraca 404."""
    url = f"{test_server['url']}/api/tasks/nonexistent_repo/AGP-001/launch-agent"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 404


def test_agp009_ui_ux_launch_agent_and_4_states():
    """Weryfikuje wytyczne zadania AGP-009 w plikach web/ (rola, 4 stany cyklu życia, launchery)."""
    root = Path(__file__).resolve().parents[1]
    index_html = (root / "web" / "index.html").read_text(encoding="utf-8")
    styles_css = asset_group_source("index.html", "styles", ".css")
    app_js = script_group_source("index.html", "app")
    qa_pipeline_js = (root / "web" / "qa_pipeline.js").read_text(encoding="utf-8")

    # 1. Kolumna roli w tabeli oraz pole w modalu
    assert "<th>Rola agenta</th>" in index_html
    assert 'id="modal-task-role"' in index_html
    assert 'id="btn-modal-launch-agent"' in index_html
    assert 'id="btn-modal-launch-planner"' in index_html

    # 2. Style CSS dla 4 stanów i roli
    assert ".pill-role" in styles_css
    assert ".pill-fenced" in styles_css
    assert ".pill-need-fence" in styles_css
    assert ".btn-action-launch" in styles_css
    assert ".btn-action-plan" in styles_css

    # 3. Logika JS w app.js dla akcji i 4 stanów
    assert "async function launchAgentForTask" in app_js
    assert "async function launchPlannerForTask" in app_js
    assert "function launchAgentFromModal" in app_js
    assert "function launchPlannerFromModal" in app_js
    # AGP-052: etykiety stanów definiuje wyłącznie web/qa_pipeline.js
    assert "🛡️ ZAPŁOTOWANE" in qa_pipeline_js
    assert "⏳ DO ZAPLANOWANIA" in qa_pipeline_js
    assert "🟡 DO ODBIORU" in qa_pipeline_js
    assert "✓ ZAMKNIĘTE" in qa_pipeline_js


def test_server_task_signoff_already_closed_returns_409(test_server):
    """Weryfikuje AGP-013: signoff dla zamkniętego zadania zwraca kod błędu HTTP 409."""
    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/signoff"
    payload = {
        "zmieniono": "Zmiany w kodzie",
        "zmierzono": "Wynik testu: OK",
        "nie_uruchomiono": "Testów HIL",
        "co_by_to_obaliło": "Brak asercji",
    }
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    # Pierwszy odbiór zamyka zadanie
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200

    # Drugi odbiór tego samego zadania musi zostać odrzucony z kodem 409 Conflict
    req2 = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req2)

    assert exc_info.value.code == 409
    err = json.loads(exc_info.value.read().decode("utf-8"))
    assert err["status"] == "error"
    assert "CLOSED" in err["message"]


def test_server_task_signoff_dirty_tree_returns_409(test_server):
    """Weryfikuje AGP-013: signoff przy brudnej aktywnej gałęzi zwraca HTTP 409."""
    repo = test_server["repo_path"]

    # Tworzymy osobną gałąź zadaniową
    subprocess.run(["git", "checkout", "-b", "feat/AGP-002-feature"], cwd=str(repo), check=True)
    tasks_dir = repo / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-002.md").write_text("# AGP-002\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-002"], cwd=str(repo), check=True)

    # Wracamy na main i brudzimy drzewo robocze
    subprocess.run(["git", "checkout", "main"], cwd=str(repo), check=True)
    dirty_file = repo / "dirty_signoff.txt"
    dirty_file.write_text("brudny plik", encoding="utf-8")

    try:
        url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-002/signoff"
        payload = {
            "zmieniono": "Zmiany w kodzie",
            "zmierzono": "Wynik testu: OK",
            "nie_uruchomiono": "Testów HIL",
            "co_by_to_obaliło": "Brak asercji",
        }
        data_bytes = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(req)

        assert exc_info.value.code == 409
        err = json.loads(exc_info.value.read().decode("utf-8"))
        assert "zawiera niezacommitowane zmiany" in err["message"]
    finally:
        if dirty_file.exists():
            dirty_file.unlink()


def test_server_launch_agent_need_fence_returns_400(test_server):
    """Weryfikuje AGP-013: launch-agent dla zadania bez płotu (NEED_FENCE) zwraca HTTP 400."""
    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-999/launch-agent"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 400
    err = json.loads(exc_info.value.read().decode("utf-8"))
    assert err["status"] == "error"
    assert "NEED_FENCE" in err["message"]


def test_server_launch_agent_closed_returns_400(test_server):
    """Weryfikuje AGP-013: launch-agent dla zadania o statusie CLOSED zwraca HTTP 400."""
    repo = test_server["repo_path"]
    tasks_dir = repo / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-004.md").write_text(
        "# AGP-004 — Zamknięte\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono: Zrealizowano moduł\n- zmierzono: 10/10 testów OK\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-004 CLOSED"], cwd=str(repo), check=True)

    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-004/launch-agent"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 400
    err = json.loads(exc_info.value.read().decode("utf-8"))
    assert err["status"] == "error"
    assert "CLOSED" in err["message"]


def test_server_ideas_crud_lifecycle(test_server, monkeypatch, tmp_path: Path):
    """Weryfikuje AGP-021: pełny cykl życia pomysłów przez REST API (GET, POST create, POST update, DELETE)."""
    # Używamy izolowanego katalogu second-brain dla testów
    fake_sb = tmp_path / "mock-second-brain"
    fake_sb.mkdir()
    # AGP-030: izolacja przez centralny resolver; podmiana stałej w task_manager nie działała
    # (ideas.py jej nie używał) i test zapisywał do prawdziwego Second Brain.
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(fake_sb))

    expected_repo_name = test_server["repo_path"].name

    # 1. GET /api/ideas/AgentPulse początkowo zwraca pustą listę
    url = f"{test_server['url']}/api/ideas/AgentPulse"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert data["repo"] == expected_repo_name
        assert data["ideas"] == []

    # 2. POST /api/ideas/AgentPulse tworzy nowy pomysł
    post_payload = json.dumps({
        "title": "Nowy Pomysł Testowy",
        "content": "Opis architektury i założeń wstępnych.",
    }).encode("utf-8")
    req_post = urllib.request.Request(
        url,
        data=post_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_post) as resp:
        assert resp.status == 200
        created = json.loads(resp.read().decode("utf-8"))
        assert created["status"] == "ok"
        assert created["idea"]["title"] == "Nowy Pomysł Testowy"
        assert created["idea"]["content"] == "Opis architektury i założeń wstępnych."
        assert f"work/{expected_repo_name}/inbox" in created["idea"]["prompt"]
        idea_id = created["idea"]["id"]

    # 3. GET /api/ideas/AgentPulse zawiera utworzony pomysł
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data_after = json.loads(resp.read().decode("utf-8"))
        assert len(data_after["ideas"]) == 1
        assert data_after["ideas"][0]["id"] == idea_id

    # 4. POST /api/ideas/AgentPulse z podanym idea_id i statusem aktualizuje pomysł
    update_payload = json.dumps({
        "idea_id": idea_id,
        "title": "Nowy Pomysł Testowy - Po Edycji",
        "content": "Zaktualizowany opis architektury.",
        "status": "ZAPLANOWANY (AGP-024)",
    }).encode("utf-8")
    req_update = urllib.request.Request(
        url,
        data=update_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_update) as resp:
        assert resp.status == 200
        updated = json.loads(resp.read().decode("utf-8"))
        assert updated["idea"]["id"] == idea_id
        assert updated["idea"]["title"] == "Nowy Pomysł Testowy - Po Edycji"
        assert updated["idea"]["content"] == "Zaktualizowany opis architektury."
        assert updated["idea"]["status"] == "ZAPLANOWANY (AGP-024)"

    # 4b. Edycja bez pola status zachowuje dotychczasowy status ZAPLANOWANY (AGP-024)
    update_payload_keep = json.dumps({
        "idea_id": idea_id,
        "title": "Nowy Pomysł Testowy - Po Edycji 2",
        "content": "Opis v2.",
    }).encode("utf-8")
    req_update_keep = urllib.request.Request(
        url,
        data=update_payload_keep,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_update_keep) as resp:
        assert resp.status == 200
        updated_keep = json.loads(resp.read().decode("utf-8"))
        assert updated_keep["idea"]["status"] == "ZAPLANOWANY (AGP-024)"

    # 5. DELETE /api/ideas/AgentPulse/{idea_id} usuwa pomysł
    del_url = f"{test_server['url']}/api/ideas/AgentPulse/{idea_id}"
    req_del = urllib.request.Request(del_url, method="DELETE")
    with urllib.request.urlopen(req_del) as resp:
        assert resp.status == 200
        del_resp = json.loads(resp.read().decode("utf-8"))
        assert del_resp["status"] == "ok"

    # 6. Ponowny DELETE zwraca 404
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req_del)
    assert exc_info.value.code == 404


def test_server_ideas_errors(test_server):
    """Weryfikuje AGP-021: obsługę błędów walidacji i nieistniejących repozytoriów."""
    # 1. Pusty tytuł i treść przy POST zwraca 400
    url = f"{test_server['url']}/api/ideas/AgentPulse"
    req_invalid = urllib.request.Request(
        url,
        data=b'{"title": "", "content": ""}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req_invalid)
    assert exc_info.value.code == 400

    # 2. Nieistniejące repozytorium przy GET zwraca 404
    req_not_found = urllib.request.Request(f"{test_server['url']}/api/ideas/NieistniejacyProjekt", method="GET")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req_not_found)
    assert exc_info.value.code == 404

    # 3. Nieistniejące repozytorium przy POST zwraca 404
    req_post_nf = urllib.request.Request(
        f"{test_server['url']}/api/ideas/NieistniejacyProjekt",
        data=b'{"title": "Test", "content": "Test"}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req_post_nf)
    assert exc_info.value.code == 404

    # 4. Nieistniejące repozytorium przy DELETE zwraca 404
    req_del_nf = urllib.request.Request(f"{test_server['url']}/api/ideas/NieistniejacyProjekt/test.md", method="DELETE")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req_del_nf)
    assert exc_info.value.code == 404


def test_server_ideas_agp073_target_repo(test_server):
    """AGP-073: POST i GET /api/ideas/{repo_id} obsługują pole target_repo i zwracają metadane projektu."""
    expected_repo_name = test_server["repo_path"].name
    url = f"{test_server['url']}/api/ideas/AgentPulse"
    post_payload = json.dumps({
        "title": "Pomysł z docelowym repo",
        "content": "Opis architektury target_repo.",
        "target_repo": expected_repo_name,
    }).encode("utf-8")
    req_post = urllib.request.Request(
        url,
        data=post_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_post) as resp:
        assert resp.status == 200
        created = json.loads(resp.read().decode("utf-8"))
        assert created["status"] == "ok"
        assert created["idea"]["repo"] == expected_repo_name
        assert "project" in created["idea"]
        idea_id = created["idea"]["id"]

    # GET z filtrem target_repo
    req_get = urllib.request.Request(f"{url}?target_repo={expected_repo_name}", method="GET")
    with urllib.request.urlopen(req_get) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert any(i["id"] == idea_id for i in data["ideas"])

    # Sprzątanie
    del_url = f"{url}/{idea_id}"
    req_del = urllib.request.Request(del_url, method="DELETE")
    with urllib.request.urlopen(req_del) as resp:
        assert resp.status == 200



def test_server_launch_agent_blocked_returns_409(test_server):
    """Weryfikuje AGP-014: POST launch-agent dla zablokowanego zadania zwraca kod błędu HTTP 409 Conflict."""
    repo = test_server["repo_path"]
    tasks_dir = repo / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # Zadanie nadrzędne nieodebrane (FENCED)
    (tasks_dir / "AGP-030.md").write_text(
        "# AGP-030 — Wymagany poprzednik\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    # Zadanie zależne
    (tasks_dir / "AGP-031.md").write_text(
        "# AGP-031 — Następnik zablokowany\n\n> **Wymaga:** AGP-030\n\n## Dozwolone ścieżki\n- `web/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup dag tasks"], cwd=str(repo), check=True)

    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-031/launch-agent"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 409
    err = json.loads(exc_info.value.read().decode("utf-8"))
    assert err["status"] == "error"
    assert "AGP-030" in err["message"]
    assert "zablokowane" in err["message"].lower() or "poprzednik" in err["message"].lower()


def test_server_pulse_includes_dag_fields(test_server):
    """Weryfikuje AGP-014: endpoint GET /api/pulse zwraca atrybuty DAG w zadaniach."""
    url = f"{test_server['url']}/api/pulse"
    with urllib.request.urlopen(url) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))

    repos = data.get("repositories", [])
    assert len(repos) > 0
    tasks = repos[0].get("tasks", [])
    assert len(tasks) > 0

    for t in tasks:
        assert "depends_on" in t, f"Zadanie {t.get('ticket')} nie zawiera pola depends_on"
        assert "is_blocked" in t, f"Zadanie {t.get('ticket')} nie zawiera pola is_blocked"
        assert "blocked_by" in t, f"Zadanie {t.get('ticket')} nie zawiera pola blocked_by"
        assert "path_conflicts_with" in t, f"Zadanie {t.get('ticket')} nie zawiera pola path_conflicts_with"
        assert isinstance(t["depends_on"], list)
        assert isinstance(t["is_blocked"], bool)
        assert isinstance(t["blocked_by"], list)
        assert isinstance(t["path_conflicts_with"], list)


def test_agp014_ui_ux_elements():
    """Weryfikuje elementy UI dla zadania AGP-014 (badge zależności, blokada disabled)."""
    root = Path(__file__).resolve().parents[1]
    index_html = (root / "web" / "index.html").read_text(encoding="utf-8")
    styles_css = asset_group_source("index.html", "styles", ".css")
    app_js = script_group_source("index.html", "app")

    # 1. Pole wymagań w modalu
    assert 'id="modal-task-deps"' in index_html

    # 2. Style CSS dla blokad i zależności
    assert ".pill-blocked" in styles_css
    assert ".pill-dep" in styles_css
    assert ".pill-conflict" in styles_css
    assert ".task-deps-badge" in styles_css
    assert ".btn-action-launch:disabled" in styles_css

    # 3. Logika JS w app.js dla flagi is_blocked i blokady przycisku
    assert "pill-blocked" in app_js
    assert "is_blocked" in app_js
    assert "blocked_by" in app_js
    assert "depends_on" in app_js
    assert "disabled" in app_js


def test_server_launch_agent_worktree(test_server, monkeypatch):
    """Weryfikuje AGP-015: endpoint launch-agent z parametrem use_worktree."""
    orig_popen = subprocess.Popen
    popen_called = []

    def mock_popen(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] != "git":
            popen_called.append((cmd, kwargs.get("cwd")))

            class MockProc:
                pid = 4321

            return MockProc()
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", mock_popen)

    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent"
    payload = {"role": "ui-developer", "use_worktree": True}
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    repo_path = test_server["repo_path"]
    wt_path = repo_path.parent / ".worktrees" / f"{repo_path.name}-AGP-001"
    try:
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            result = json.loads(resp.read().decode("utf-8"))

        assert result["status"] == "ok"
        assert result["ticket"] == "AGP-001"
        assert result["worktree_path"] is not None
        assert ".worktrees" in result["worktree_path"]
    finally:
        if wt_path.exists():
            subprocess.run(["git", "-C", str(repo_path), "worktree", "remove", "--force", str(wt_path)], capture_output=True)


def test_server_pulse_includes_worktree_field(test_server):
    """Weryfikuje AGP-015: endpoint GET /api/pulse zwraca pole worktree_path w zadaniach."""
    url = f"{test_server['url']}/api/pulse"
    with urllib.request.urlopen(url) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))

    repos = data.get("repositories", [])
    assert len(repos) > 0
    tasks = repos[0].get("tasks", [])
    assert len(tasks) > 0

    for t in tasks:
        assert "worktree_path" in t, f"Zadanie {t.get('ticket')} nie zawiera pola worktree_path"


def test_server_cleanup_worktree_endpoint(test_server):
    """Weryfikuje AGP-023: endpoint POST /api/tasks/{repo_id}/{ticket}/cleanup-worktree."""
    repo_path = test_server["repo_path"]
    wt_path = repo_path.parent / ".worktrees" / f"{repo_path.name}-AGP-001"
    wt_path.parent.mkdir(parents=True, exist_ok=True)

    # Tworzymy tymczasowe worktree
    subprocess.run(["git", "worktree", "add", "-b", "feat/AGP-001-cleanup-test", str(wt_path), "main"], cwd=str(repo_path), check=True)
    assert wt_path.is_dir()

    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/cleanup-worktree"
    req = urllib.request.Request(
        url,
        data=b"{}",
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        result = json.loads(resp.read().decode("utf-8"))

    assert result["status"] == "ok"
    assert not wt_path.exists()
    # AGP-039: gałąź bez commitów ponad main jest scalona ⇒ karta zamykana; bez Herdr nie ma czego zamykać.
    assert result["terminal_closed"] is True


def test_server_signoff_and_cleanup_inject_terminal_port():
    """AGP-039: serwer wstrzykuje `HerdrTaskTerminalPort` do odbioru i sprzątania (bez importu terminal_bridge w task_manager i api/signoff)."""
    root = Path(__file__).resolve().parent.parent
    server_src = (root / "src" / "api" / "server" / "task_routes.py").read_text(encoding="utf-8")
    assert server_src.count("terminal=ProcessCleaningTerminalPort(HerdrTaskTerminalPort())") == 2
    signoff_files = [root / "src" / "task_manager.py", *sorted((root / "src" / "api" / "signoff").glob("*.py"))]
    for path in signoff_files:
        assert "from src.terminal_bridge" not in path.read_text(encoding="utf-8"), path.name


def test_server_config_get_and_post(test_server):
    """Weryfikuje AGP-018: endpointy GET i POST /api/config dla globalnego panelu ustawień."""
    url = f"{test_server['url']}/api/config"

    # 1. GET /api/config zwraca wartości domyślne
    with urllib.request.urlopen(url) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        cfg = data["config"]
        assert cfg["default_ai_tool"] in ("agy", "claude")
        assert "default_model" in cfg
        assert "agent_mode" in cfg
        assert "effort" in cfg
        assert "interactive" in cfg

    # 2. POST /api/config zapisuje zaktualizowane parametry
    update_payload = {
        "default_ai_tool": "claude",
        "default_model": "claude-opus-5-5",
        "agent_mode": "auto",
        "effort": "max",
        "interactive": False,
        "sandbox": True,
        "skip_permissions": True,
        "scan_interval_seconds": 120,
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(update_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        saved = data["config"]
        assert saved["default_ai_tool"] == "claude"
        assert saved["default_model"] == "claude-opus-5-5"
        assert saved["agent_mode"] == "auto"
        assert saved["effort"] == "max"
        assert saved["interactive"] is False
        assert saved["sandbox"] is True
        assert saved["skip_permissions"] is True
        assert saved["scan_interval_seconds"] == 120

    # 3. GET /api/config ponownie weryfikuje trwałość zapisu w pliku
    with urllib.request.urlopen(url) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        cfg = data["config"]
        assert cfg["default_ai_tool"] == "claude"
        assert cfg["default_model"] == "claude-opus-5-5"
        assert cfg["agent_mode"] == "auto"


def test_server_models_available_endpoint(test_server, monkeypatch):
    """Weryfikuje AGP-018/AGP-031: pobieranie modeli przez GET i POST /api/models/available wraz z polem source."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    # 1. Narzędzie claude
    url_claude = f"{test_server['url']}/api/models/available?tool=claude"
    with urllib.request.urlopen(url_claude) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert data["cli_tool"] == "claude"
        assert len(data["models"]) >= 2
        model_ids = [m["id"] for m in data["models"]]
        assert "claude-opus-5-5" in model_ids
        assert "sonnet" in model_ids
        assert "claude-3-7-sonnet" not in model_ids
        assert data["source"] == "static"

    # 2. Narzędzie agy (GET)
    url_agy = f"{test_server['url']}/api/models/available?tool=agy"
    with urllib.request.urlopen(url_agy) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert data["cli_tool"] == "agy"
        assert len(data["models"]) >= 1

    # 3. POST /api/models/available
    req_post = urllib.request.Request(
        f"{test_server['url']}/api/models/available",
        data=b'{"tool": "claude"}',
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_post) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["cli_tool"] == "claude"


def test_server_launch_agent_and_planner_with_model_params(test_server, monkeypatch):
    """Weryfikuje AGP-018: przekazywanie parametrów model, mode, effort do launcherów."""
    from unittest.mock import MagicMock
    import src.server as srv

    mock_launch_agent = MagicMock(return_value={"status": "ok", "mocked": True})
    mock_launch_planner = MagicMock(return_value={"status": "ok", "mocked": True})

    monkeypatch.setattr(srv, "launch_agent_cli", mock_launch_agent)
    monkeypatch.setattr(srv, "launch_planner_cli", mock_launch_planner)

    # 1. POST launch-agent
    url_agent = f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent"
    payload_agent = {
        "model": "gemini-4-argon-medium",
        "mode": "auto",
        "effort": "high",
        "interactive": True,
        "sandbox": True,
        "skip_permissions": True,
    }
    req_a = urllib.request.Request(
        url_agent,
        data=json.dumps(payload_agent).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_a) as resp:
        assert resp.status == 200

    assert mock_launch_agent.called
    _, kwargs_a = mock_launch_agent.call_args
    assert kwargs_a["model"] == "gemini-4-argon-medium"
    assert kwargs_a["mode"] == "auto"
    assert kwargs_a["effort"] == "high"
    assert kwargs_a["interactive"] is True
    assert kwargs_a["sandbox"] is True
    # AGP-104 (D-19): `skip_permissions` wyłącznie z konfiguracji (domyślnie False), nie z ciała żądania
    assert kwargs_a["skip_permissions"] is False

    # 2. POST launch-planner
    url_planner = f"{test_server['url']}/api/tasks/AgentPulse/launch-planner"
    payload_planner = {
        "ticket": "AGP-018",
        "model": "claude-opus-5-5",
        "mode": "plan",
        "effort": "max",
    }
    req_p = urllib.request.Request(
        url_planner,
        data=json.dumps(payload_planner).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_p) as resp:
        assert resp.status == 200

    assert mock_launch_planner.called
    _, kwargs_p = mock_launch_planner.call_args
    assert kwargs_p["ai_tool"] == "claude"
    assert kwargs_p["model"] == ""
    assert kwargs_p["mode"] == "plan"
    assert kwargs_p["effort"] == ""
    assert kwargs_p["interactive"] is True


def test_ui_tooltips_and_dom_ids_parity():
    """Weryfikuje AGP-018: obecność atrybutów dymków pomocy (tooltips) oraz parzystość DOM ID."""
    import re
    root = Path(__file__).resolve().parents[1]
    html_file = root / "web" / "index.html"

    html_content = html_file.read_text(encoding="utf-8")
    css_content = asset_group_source("index.html", "styles", ".css")
    js_content = script_group_source("index.html", "app")

    # Weryfikacja stylów dymków
    assert "[data-tooltip]" in css_content
    assert ".tooltip-icon" in css_content
    assert ".btn-settings-header" in css_content
    assert 'id="settings-modal"' in html_content

    # Weryfikacja obecności atrybutów dymków w formularzu ustawień
    assert "data-tooltip=" in html_content
    assert "btn-header-settings" in html_content
    assert "global-model-select" in html_content
    assert "global-mode-select" in html_content
    assert "global-effort-select" in html_content

    # Weryfikacja parzystości DOM IDs między JS a HTML (Reguła A.2 profilu ui-developer)
    js_ids = set(re.findall(r"getElementById\(['\"]([^'\"]+)['\"]\)", js_content))
    html_ids = set(re.findall(r"id=['\"]([^'\"]+)['\"]", html_content))
    missing_ids = js_ids - html_ids
    assert not missing_ids, f"Brakujące identyfikatory DOM w HTML: {missing_ids}"


def test_ui_agp_024_components_and_dom_ids():
    """Weryfikuje AGP-024: komponenty akordeonu zadań, globalne filtry, modal podglądu płotu oraz filtry i statusy pomysłów."""
    root = Path(__file__).resolve().parents[1]
    html_file = root / "web" / "index.html"

    html_content = html_file.read_text(encoding="utf-8")
    css_content = asset_group_source("index.html", "styles", ".css")
    js_content = script_group_source("index.html", "app")

    # 1. Pasek filtrów zadań i akordeon projektów w HTML
    assert 'id="tasks-filter-bar"' in html_content
    assert 'id="tasks-accordion-container"' in html_content
    for filter_key in ("ALL", "FENCED", "IN_PROGRESS", "READY_FOR_SIGNOFF", "CLOSED", "NEED_FENCE"):
        assert f'data-filter="{filter_key}"' in html_content

    # 2. Pełnoekranowy modal podglądu pliku zadania w HTML
    assert 'id="task-preview-modal"' in html_content
    assert 'id="task-preview-ticket-badge"' in html_content
    assert 'id="task-preview-modal-title"' in html_content
    assert 'id="task-preview-repo-badge"' in html_content
    assert 'id="task-preview-file-path"' in html_content
    assert 'id="task-preview-content"' in html_content

    # 3. Pasek filtrów statusowych pomysłów w Quick Capture
    assert 'id="ideas-filter-bar"' in html_content
    for idea_filter in ("ACTIVE", "NEW", "PLANNED", "DONE"):
        assert f'data-idea-filter="{idea_filter}"' in html_content

    # 4. Style CSS dla AGP-024
    assert ".ticket-badge-btn" in css_content
    assert ".modal-card-fullscreen" in css_content
    assert ".tasks-filter-bar" in css_content
    assert ".tasks-accordion-container" in css_content
    assert ".accordion-item" in css_content
    assert ".accordion-header" in css_content
    assert ".accordion-task-count" in css_content
    assert ".idea-status-badge" in css_content
    assert ".ideas-filter-bar" in css_content

    # 5. Funkcje i logika w JS
    assert "openTaskPreviewModal" in js_content
    assert "closeTaskPreviewModal" in js_content
    assert "renderTasksAccordion" in js_content
    assert "toggleRepoAccordion" in js_content
    assert "matchesTaskStatusFilter" in js_content
    assert "setTaskStatusFilter" in js_content
    assert "setIdeaStatusFilter" in js_content
    assert "matchesIdeaFilter" in js_content
    assert "renderIdeasList" in js_content


def test_server_task_signoff_rebase_conflict_returns_409(test_server, monkeypatch):
    """Weryfikuje AGP-017: serwer zwraca kod HTTP 409 i strukturę konfliktu przy RebaseConflictError."""
    import src.server
    from src.git_ops import RebaseConflictError

    def mock_signoff(*args, **kwargs):
        raise RebaseConflictError(
            "Zadanie AGP-017 ukończone, konflikt w plikach (src/calc.py) do zatwierdzenia przez człowieka.",
            conflicted_files=["src/calc.py"],
            ticket="AGP-017",
        )

    monkeypatch.setattr(src.server, "signoff_task", mock_signoff)

    url = f"{test_server['url']}/api/tasks/AgentPulse/AGP-017/signoff"
    payload = {
        "zmieniono": "Implementacja kalkulatora",
        "zmierzono": "Pytest 10/10",
        "nie_uruchomiono": "Brak",
        "co_by_to_obaliło": "Brak",
    }
    data_bytes = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data_bytes,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req)

    assert exc_info.value.code == 409
    body = json.loads(exc_info.value.read().decode("utf-8"))
    assert body["status"] == "conflict"
    assert body["is_conflict"] is True
    assert body["ticket"] == "AGP-017"
    assert body["conflicted_files"] == ["src/calc.py"]
    assert "src/calc.py" in body["message"]


def test_agp017_ui_conflict_elements_and_styles():
    """Weryfikuje AGP-017: obecność kontenera ostrzeżenia o konflikcie, stylów CSS i obsługi w JS."""
    web_dir = Path(__file__).resolve().parents[1] / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    css = asset_group_source("index.html", "styles", ".css")
    js = script_group_source("index.html", "app")

    # 1. HTML
    assert 'id="signoff-conflict-box"' in html
    assert 'id="signoff-conflict-message"' in html
    assert 'id="signoff-conflict-list"' in html

    # 2. CSS
    assert ".alert-conflict" in css
    assert ".conflict-title" in css
    assert ".conflict-files-list" in css
    assert ".conflict-file-item" in css
    assert ".conflict-guide" in css

    # 3. JS
    assert "signoff-conflict-box" in js
    assert "conflicted_files" in js


def test_daemon_status_and_control_endpoints(test_server: dict):
    """Weryfikuje AGP-016: działanie endpointów GET /api/daemon/status oraz POST /api/daemon/control."""
    base_url = test_server["url"]
    schema_path = Path(__file__).resolve().parents[1] / "contracts" / "pulse-api.schema.json"
    import jsonschema
    schema_data = json.loads(schema_path.read_text(encoding="utf-8"))
    status_schema = schema_data["$defs"]["daemon_status_response"]

    # 1. GET /api/daemon/status
    req_status = urllib.request.Request(f"{base_url}/api/daemon/status")
    with urllib.request.urlopen(req_status) as resp:
        assert resp.status == 200
        assert "application/json" in resp.headers["Content-Type"]
        data = json.loads(resp.read().decode("utf-8"))

    jsonschema.validate(instance=data, schema=status_schema)
    assert data["status"] == "ok"
    assert data["mode"] in ("manual", "auto")
    assert isinstance(data["global_pause"], bool)
    assert isinstance(data["poll_interval_sec"], int)

    # 2. POST /api/daemon/control
    ctrl_payload = {
        "mode": "auto",
        "global_pause": True,
        "poll_interval_sec": 7,
        "repositories": {
            "AgentPulse": {
                "enabled": True,
                "execution_mode": "worktree",
                "max_concurrent_agents": 2,
            }
        },
    }
    req_ctrl = urllib.request.Request(
        f"{base_url}/api/daemon/control",
        data=json.dumps(ctrl_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req_ctrl) as resp:
        assert resp.status == 200
        ctrl_resp = json.loads(resp.read().decode("utf-8"))

    assert ctrl_resp["status"] == "ok"
    assert ctrl_resp["control"]["mode"] == "auto"
    assert ctrl_resp["control"]["global_pause"] is True
    assert ctrl_resp["control"]["poll_interval_sec"] == 7
    assert ctrl_resp["control"]["repositories"]["AgentPulse"]["max_concurrent_agents"] == 2

    # 3. Ponowny GET /api/daemon/status odzwierciedla zaktualizowane wartości
    with urllib.request.urlopen(req_status) as resp:
        updated_status = json.loads(resp.read().decode("utf-8"))
    assert updated_status["mode"] == "auto"
    assert updated_status["global_pause"] is True
    assert updated_status["poll_interval_sec"] == 7


def test_agp072_j_daemon_control_preserves_repositories(test_server: dict[str, Any]) -> None:
    """AGP-072 Wyrocznia (j): POST /api/daemon/control z sekcją products zachowuje istniejące repositories."""
    base_url = test_server["url"]
    # 1. Konfiguracja początkowa z sekcją repositories
    init_payload = {
        "repositories": {
            "AgentPulse": {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 3}
        }
    }
    req1 = urllib.request.Request(
        f"{base_url}/api/daemon/control",
        data=json.dumps(init_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req1) as resp:
        assert resp.status == 200

    # 2. Aktualizacja tylko sekcji products (bez repositories)
    prod_payload = {
        "products": {
            "ekosystem": {"enabled": True, "max_concurrent_agents": 4}
        }
    }
    req2 = urllib.request.Request(
        f"{base_url}/api/daemon/control",
        data=json.dumps(prod_payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req2) as resp:
        assert resp.status == 200
        data2 = json.loads(resp.read().decode("utf-8"))

    # Weryfikacja: repositories zachowane, products dodane
    assert data2["control"]["repositories"]["AgentPulse"]["max_concurrent_agents"] == 3
    assert data2["control"]["products"]["ekosystem"]["max_concurrent_agents"] == 4


def test_daemon_ui_elements_and_styles():
    """Weryfikuje AGP-016: obecność wskaźnika nagłówka, nowej zakładki Demon w modalu ustawień i stylów CSS."""
    web_dir = Path(__file__).resolve().parents[1] / "web"
    html = (web_dir / "index.html").read_text(encoding="utf-8")
    css = asset_group_source("index.html", "styles", ".css")
    js = script_group_source("index.html", "app")

    # 1. HTML
    assert 'id="daemon-status-badge"' in html
    assert 'id="tab-btn-daemon"' in html
    assert 'id="settings-tab-pane-daemon"' in html
    assert 'id="daemon-settings-form"' in html
    assert 'id="daemon-mode-manual"' in html
    assert 'id="daemon-mode-auto"' in html
    assert 'id="daemon-global-pause"' in html
    assert 'id="daemon-poll-interval"' in html
    assert 'id="daemon-repos-config-list"' in html

    # 2. CSS
    assert ".daemon-badge" in css
    assert ".daemon-badge-auto" in css
    assert ".daemon-badge-manual" in css
    assert ".daemon-badge-paused" in css
    assert ".settings-tabs-header" in css
    assert ".settings-tab-btn" in css

    # 3. JS
    assert "fetchDaemonStatus" in js
    assert "saveDaemonSettings" in js
    assert "updateDaemonBadge" in js
    assert "switchSettingsTab" in js


# (g) AGP-036: jawne --host/--port z CLI wygrywają z agentpulse.json; bez CLI obowiązuje plik
def test_g_cli_listen_address_wins_over_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.server as srv

    cfg = {"host": "127.0.0.1", "port": 9999}
    assert srv.resolve_listen_address("0.0.0.0", 8765, cfg) == ("0.0.0.0", 8765, "cli")
    assert srv.resolve_listen_address(None, None, cfg) == ("127.0.0.1", 9999, "config")
    assert srv.resolve_listen_address(None, None, {}) == (srv.DEFAULT_HOST, srv.DEFAULT_PORT, "default")
    assert srv.resolve_listen_address("0.0.0.0", None, cfg) == ("0.0.0.0", 9999, "host=cli, port=config")

    repo = tmp_path / "AgentPulse"
    (repo / ".git").mkdir(parents=True)
    config_file = tmp_path / "agentpulse.json"
    config_file.write_text(json.dumps({"host": "127.0.0.1", "repositories": [str(repo)], "discover_directories": []}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    bound: dict[str, object] = {}

    class FakeServer:
        server_address = ("0.0.0.0", 8765)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            bound["closed"] = True

    def fake_create_server(host, port, **kwargs):
        bound.update(host=host, port=port)
        return FakeServer()

    monkeypatch.setattr(srv, "create_server", fake_create_server)
    rc = srv.run_server(host="0.0.0.0", port=8765, db_path=tmp_path / "t.db", config_path=config_file, scan_interval=0)

    assert rc == 0
    assert bound == {"host": "0.0.0.0", "port": 8765, "closed": True}


# (h) AGP-036: POST /api/config zapisuje wyłącznie jawne klucze (bez DEFAULT_CONFIG)
def test_h_save_config_persists_only_explicit_keys(test_server):
    config_file = test_server["repo_path"] / "agentpulse.json"
    config_file.write_text(json.dumps({"scan_interval_seconds": 30}), encoding="utf-8")

    def post(body: dict) -> dict:
        req = urllib.request.Request(f"{test_server['url']}/api/config", data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req) as resp:
            assert resp.status == 200
            return json.loads(resp.read().decode("utf-8"))

    data = post({"default_ai_tool": "claude"})

    stored = json.loads(config_file.read_text(encoding="utf-8"))
    assert stored == {"scan_interval_seconds": 30, "default_ai_tool": "claude"}
    for key in ("host", "port", "repositories", "discover_directories"):
        assert key not in stored
    assert data["config"]["host"] == "127.0.0.1" and data["config"]["default_ai_tool"] == "claude"

    # AGP-104 (D-19): klucz spoza listy GUI ⇒ 400 invalid_config_key, plik bez zmian
    before = config_file.read_text(encoding="utf-8")
    req = urllib.request.Request(f"{test_server['url']}/api/config", data=json.dumps({"host": "0.0.0.0"}).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with pytest.raises(urllib.error.HTTPError) as excinfo:
        urllib.request.urlopen(req)
    assert excinfo.value.code == 400
    error = json.loads(excinfo.value.read().decode("utf-8"))
    assert error["reason"] == "invalid_config_key" and "host" in error["message"]
    assert config_file.read_text(encoding="utf-8") == before


# (h) AGP-057: przy wstępnym skanie zablokowanym na threading.Event GET /api/pulse zwraca 200
def test_h_run_server_serves_pulse_while_initial_scan_blocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.server as srv
    from src.db import save_repository_scan

    repo = tmp_path / "AgentPulse"
    (repo / ".git").mkdir(parents=True)
    db_file = tmp_path / "startup.db"
    conn = open_db(db_file)
    init_schema(conn)
    save_repository_scan(
        conn,
        {
            "name": "AgentPulse",
            "path": repo.as_posix(),
            "branch": "main",
            "clean": True,
            "last_sync": "2026-11-07T10:00:00Z",
            "trailers_summary": {"oracle_count": 1, "mutation_count": 1, "bench_count": 0, "missing_trailers": 0},
            "tasks": [],
            "contracts": [],
        },
    )
    conn.close()

    config_file = tmp_path / "agentpulse.json"
    config_file.write_text(
        json.dumps({"repositories": [str(repo)], "discover_directories": []}),
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)

    scan_entered = threading.Event()
    allow_scan_finish = threading.Event()
    scan_finished = threading.Event()
    server_created = threading.Event()
    captured: dict[str, Any] = {}

    def blocked_initial_scan(repo_paths: Any, scan_conn: Any) -> list[dict[str, Any]]:
        scan_entered.set()
        allow_scan_finish.wait(timeout=5.0)
        scan_finished.set()
        return []

    orig_create_server = srv.create_server

    def spy_create_server(host: str, port: int, **kwargs: Any) -> Any:
        inst = orig_create_server(host, port, **kwargs)
        inst.runtime_guard._tmp_dir = tmp_path / "tmp-iso"
        captured["server"] = inst
        server_created.set()
        return inst

    monkeypatch.setattr(srv, "scan_multiple_repositories", blocked_initial_scan)
    monkeypatch.setattr(srv, "create_server", spy_create_server)
    monkeypatch.setattr(srv.TaskDaemon, "start", lambda self: None)

    t = threading.Thread(
        target=srv.run_server,
        kwargs={"host": "127.0.0.1", "port": 0, "db_path": db_file, "config_path": config_file, "scan_interval": 0},
        daemon=True,
    )
    t.start()
    try:
        assert server_created.wait(timeout=2.0), "Serwer musi otworzyć gniazdo przed zakończeniem wstępnego skanu"
        assert scan_entered.wait(timeout=2.0), "Wstępny skan powinien wystartować w wątku tła"
        bound_port = captured["server"].server_address[1]

        with urllib.request.urlopen(f"http://127.0.0.1:{bound_port}/api/pulse", timeout=2.0) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert not scan_finished.is_set(), "Odpowiedź /api/pulse musi nadejść przed zakończeniem wstępnego skanu"
        assert any(r["name"] == "AgentPulse" for r in data["repositories"])
    finally:
        allow_scan_finish.set()
        if "server" in captured:
            captured["server"].shutdown()
        t.join(timeout=3.0)


def _init_fenced_repo(tmp_path: Path, name: str, ticket: str) -> tuple[Path, Path]:
    """Repozytorium git z jednym płotem `ticket` (status FENCED) i bazą SQLite po pierwszym skanie."""
    import src.server as srv

    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Zadanie testowe\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `docs/`\n",
        encoding="utf-8",
    )
    (repo / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n"
        f"| `{ticket}` | Zadanie | docs/ | Kryterium |\n",
        encoding="utf-8",
    )
    (repo / ".gitignore").write_text("*.db*\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(repo), check=True, capture_output=True)

    db_file = tmp_path / f"{name}.db"
    conn = open_db(db_file)
    init_schema(conn)
    srv.scan_and_save(repo, conn)
    conn.close()
    return repo, db_file


@pytest.fixture
def fenced_repo_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Serwer nad repozytorium z płotem AGP-001 w stanie FENCED (AGP-064)."""
    fake_sb = tmp_path / "sb"
    fake_sb.mkdir()
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(fake_sb))
    repo, db_file = _init_fenced_repo(tmp_path, "PulseRepo", "AGP-001")
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, repo_root=repo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"url": f"http://127.0.0.1:{server.server_address[1]}", "repo": repo, "db": db_file}
    finally:
        server.shutdown()
        server.server_close()
        wt_path = repo.parent / ".worktrees" / f"{repo.name}-AGP-001"
        if wt_path.exists():
            subprocess.run(["git", "-C", str(repo), "worktree", "remove", "--force", str(wt_path)], capture_output=True)


def _post_json(url: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=10.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def _pulse_task_status(base_url: str, ticket: str) -> str:
    with urllib.request.urlopen(f"{base_url}/api/pulse", timeout=3.0) as resp:
        pulse = json.loads(resp.read().decode("utf-8"))
    tasks = [t for r in pulse["repositories"] for t in r["tasks"]]
    return next(t for t in tasks if t["ticket"] == ticket)["status"]


# (i) AGP-089: Weryfikacja, że odpowiedź signoff 200 jest zwracana natychmiast bez czekania na asynchroniczny skan
def test_signoff_triggers_background_rescan(
    fenced_repo_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.server as srv

    rescan_started = threading.Event()
    allow_finish = threading.Event()
    orig_rescan = srv.PulseRequestHandler._rescan_repo_now

    def delayed_rescan(self_handler: Any, r_path: Any) -> bool:
        rescan_started.set()
        allow_finish.wait(timeout=5.0)
        return orig_rescan(self_handler, r_path)

    monkeypatch.setattr(srv.PulseRequestHandler, "_rescan_repo_now", delayed_rescan)
    base_url = fenced_repo_server["url"]
    repo = fenced_repo_server["repo"]

    status, body = _post_json(
        f"{base_url}/api/tasks/{repo.name}/AGP-001/signoff",
        {
            "zmieniono": "Zrealizowano zmianę",
            "zmierzono": "Testy zielone",
            "nie_uruchomiono": "Brak HIL",
            "co_by_to_obaliło": "Czerwony test",
        },
    )
    # Odpowiedź dotarła, podczas gdy rescan w tle dopiero trwa lub się zaczął
    assert status == 200, body
    assert body["rescan_ok"] is True
    assert rescan_started.is_set(), "Wątek asynchronicznego skanowania w tle nie został uruchomiony"
    allow_finish.set()


def test_get_signoff_progress_endpoint(test_server: dict[str, Any]) -> None:
    """AGP-089: weryfikacja odpowiedzi HTTP 200 z poprawną strukturą kroków dla trwającego zadania oraz 404 dla nieznanego ticketu."""
    from src.signoff_progress import get_signoff_progress_tracker

    base_url = test_server["url"]
    tracker = get_signoff_progress_tracker()
    tracker.start_signoff("AgentPulse", "AGP-089")
    tracker.start_step("AgentPulse", "AGP-089", "pre_check")

    url = f"{base_url}/api/tasks/AgentPulse/AGP-089/signoff-progress"
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))

    assert data["status"] == "running"
    assert data["repo"] == "AgentPulse"
    assert data["ticket"] == "AGP-089"
    assert data["current_step"] == "pre_check"
    assert isinstance(data["steps"], list)
    assert len(data["steps"]) == 6
    pre_step = next(s for s in data["steps"] if s["id"] == "pre_check")
    assert pre_step["status"] == "running"

    # 404 dla nieznanego ticketu
    url_404 = f"{base_url}/api/tasks/AgentPulse/AGP-UNKNOWN/signoff-progress"
    req_404 = urllib.request.Request(url_404, method="GET")
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req_404)
    assert exc_info.value.code == 404
    err_data = json.loads(exc_info.value.read().decode("utf-8"))
    assert err_data["status"] == "error"


# (k) AGP-064: ETag i If-None-Match dla /api/pulse — 304 bez treści przy braku zmian, 200 po zmianie statusu
def test_k_pulse_etag_304_when_unchanged_and_200_after_status_change(test_server: dict[str, Any]) -> None:
    url = f"{test_server['url']}/api/pulse"
    with urllib.request.urlopen(url, timeout=3.0) as resp:
        etag = resp.headers.get("ETag")
        first = json.loads(resp.read().decode("utf-8"))
    assert etag and etag.startswith('"') and etag.endswith('"')
    assert resp.headers.get("Cache-Control") == "no-cache"

    req = urllib.request.Request(url, headers={"If-None-Match": etag})
    with pytest.raises(urllib.error.HTTPError) as exc_info:
        urllib.request.urlopen(req, timeout=3.0)
    assert exc_info.value.code == 304
    assert exc_info.value.read() == b""
    assert exc_info.value.headers.get("ETag") == etag

    db_file = Path(test_server["repo_path"]) / "test_server.db"
    conn = open_db(db_file)
    repo = first["repositories"][0]
    repo["tasks"][0]["status"] = "READY_FOR_REVIEW"
    save_repository_scan(conn, repo)
    conn.close()

    with urllib.request.urlopen(urllib.request.Request(url, headers={"If-None-Match": etag}), timeout=3.0) as resp:
        assert resp.status == 200
        new_etag = resp.headers.get("ETag")
        changed = json.loads(resp.read().decode("utf-8"))
    assert new_etag != etag
    assert changed["repositories"][0]["tasks"][0]["status"] == "READY_FOR_REVIEW"
    validate_pulse_response(changed)


def test_k_etag_ignores_timestamp_and_matches_rfc_forms() -> None:
    from src.server import compute_pulse_etag, etag_matches

    payload = {"status": "ok", "timestamp": "2026-11-08T10:00:00Z", "repositories": []}
    later = {**payload, "timestamp": "2026-11-08T10:00:05Z"}
    etag = compute_pulse_etag(payload)
    assert compute_pulse_etag(later) == etag
    assert compute_pulse_etag({**payload, "status": "warning"}) != etag
    assert etag_matches(etag, etag)
    assert etag_matches(f'"inny", W/{etag}', etag)
    assert etag_matches("*", etag)
    assert not etag_matches(None, etag)
    assert not etag_matches('"inny"', etag)


# (l) AGP-064: GET /api/pulse zaraz po udanym launch-agent (worktree zadania) nie pokazuje już FENCED
def test_l_launch_agent_rescans_before_response_pulse_not_fenced(fenced_repo_server: dict[str, Any]) -> None:
    base_url = fenced_repo_server["url"]
    repo = fenced_repo_server["repo"]
    assert _pulse_task_status(base_url, "AGP-001") == "FENCED"

    status, body = _post_json(f"{base_url}/api/tasks/{repo.name}/AGP-001/launch-agent", {"use_worktree": True})
    assert status == 200, body
    assert body["rescan_ok"] is True
    assert body["worktree_path"]
    assert _pulse_task_status(base_url, "AGP-001") != "FENCED"


def test_l_launch_agent_scan_error_keeps_200_with_rescan_ok_false(
    fenced_repo_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.server as srv

    monkeypatch.setattr(
        srv, "launch_agent_cli", lambda *a, **k: {"status": "ok", "ticket": "AGP-001", "already_running": True, "message": "ok"}
    )

    def broken_scan(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(srv, "scan_and_save", broken_scan)
    repo = fenced_repo_server["repo"]
    status, body = _post_json(f"{fenced_repo_server['url']}/api/tasks/{repo.name}/AGP-001/launch-agent", {})
    assert status == 200, body
    assert body["status"] == "ok"
    assert body["rescan_ok"] is False


@pytest.mark.parametrize(
    ("error_factory", "expected_code"),
    [
        (lambda: __import__("src.launcher", fromlist=["TaskBlockedError"]).TaskBlockedError("limit", "agent_limit"), 409),
        (lambda: __import__("src.launcher", fromlist=["TerminalUnavailableError"]).TerminalUnavailableError("brak"), 503),
    ],
)
def test_l_launch_agent_error_paths_do_not_scan(
    fenced_repo_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch, error_factory: Any, expected_code: int
) -> None:
    import src.server as srv

    def failing_launch(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise error_factory()

    scans: list[Any] = []
    monkeypatch.setattr(srv, "launch_agent_cli", failing_launch)
    monkeypatch.setattr(srv, "scan_and_save", lambda *a, **k: scans.append(a))
    repo = fenced_repo_server["repo"]
    status, body = _post_json(f"{fenced_repo_server['url']}/api/tasks/{repo.name}/AGP-001/launch-agent", {})
    assert status == expected_code, body
    assert "rescan_ok" not in body
    assert scans == []


# (j) AGP-057: /api/pulse przy ciepłej pamięci nie czyta plików docs/tasks/*.md
def test_j_pulse_with_warm_cache_does_not_read_fence_files(
    test_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.scan_cache import invalidate
    from src.scanner import scan_tasks

    repo = test_server["repo_path"]
    scan_tasks(repo)

    orig_read_text = Path.read_text
    fence_reads: list[str] = []

    def spy_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        posix = self.as_posix()
        if "/docs/tasks/" in posix and posix.endswith(".md"):
            fence_reads.append(posix)
        return orig_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", spy_read_text)
    with urllib.request.urlopen(f"{test_server['url']}/api/pulse", timeout=2.0) as resp:
        assert resp.status == 200
        warm_payload = json.loads(resp.read().decode("utf-8"))

    assert fence_reads == [], f"Przy ciepłej pamięci /api/pulse nie może czytać płotów, odczytano: {fence_reads}"
    warm_role = warm_payload["repositories"][0]["tasks"][0]["role"]
    assert warm_role

    # Fallback: przy zimnej pamięci rola nadal jest odtwarzana z pliku płotu
    invalidate(repo)
    with urllib.request.urlopen(f"{test_server['url']}/api/pulse", timeout=2.0) as resp:
        cold_payload = json.loads(resp.read().decode("utf-8"))
    assert len(fence_reads) >= 1
    assert cold_payload["repositories"][0]["tasks"][0]["role"] == warm_role


def test_server_task_assets_endpoint_security_and_headers(test_server):
    """Weryfikuje AGP-065: endpoint GET /api/tasks/{repo_id}/assets?path=... (200, 403, 404, 415) oraz nagłówki CSP i nosniff."""
    repo = test_server["repo_path"]
    images_dir = repo / "docs" / "tasks" / "img"
    images_dir.mkdir(parents=True, exist_ok=True)
    png_path = images_dir / "diagram.png"
    png_path.write_bytes(b"\x89PNG\r\n\x1a\nfake-png-data")
    svg_path = images_dir / "arch.svg"
    svg_path.write_text("<svg><circle r='10'/></svg>", encoding="utf-8")

    # 1. Poprawne pobranie .png
    png_url = f"{test_server['url']}/api/tasks/AgentPulse/assets?path=docs/tasks/img/diagram.png"
    req_png = urllib.request.Request(png_url, method="GET")
    with urllib.request.urlopen(req_png) as resp:
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/png"
        assert "default-src 'none'" in resp.headers.get("Content-Security-Policy", "")
        assert resp.headers.get("X-Content-Type-Options") == "nosniff"
        data = resp.read()
        assert data.startswith(b"\x89PNG")

    # 2. Poprawne pobranie .svg
    svg_url = f"{test_server['url']}/api/tasks/AgentPulse/assets?path=docs/tasks/img/arch.svg"
    with urllib.request.urlopen(urllib.request.Request(svg_url, method="GET")) as resp:
        assert resp.status == 200
        assert resp.headers.get("Content-Type") == "image/svg+xml"
        assert "<svg>" in resp.read().decode("utf-8")

    # 3. Odrzucenie path traversal (403)
    bad_traversal = f"{test_server['url']}/api/tasks/AgentPulse/assets?path=../../etc/passwd"
    with pytest.raises(urllib.error.HTTPError) as exc_403:
        urllib.request.urlopen(urllib.request.Request(bad_traversal, method="GET"))
    assert exc_403.value.code == 403

    # 4. Odrzucenie niedozwolonego rozszerzenia (415)
    py_file = repo / "docs" / "tasks" / "hack.py"
    py_file.write_text("print(1)", encoding="utf-8")
    bad_ext = f"{test_server['url']}/api/tasks/AgentPulse/assets?path=docs/tasks/hack.py"
    with pytest.raises(urllib.error.HTTPError) as exc_415:
        urllib.request.urlopen(urllib.request.Request(bad_ext, method="GET"))
    assert exc_415.value.code == 415

    # 5. Brakujący plik (404)
    missing = f"{test_server['url']}/api/tasks/AgentPulse/assets?path=docs/tasks/img/brak.png"
    with pytest.raises(urllib.error.HTTPError) as exc_404:
        urllib.request.urlopen(urllib.request.Request(missing, method="GET"))
    assert exc_404.value.code == 404


def test_server_update_idea_status_endpoint(test_server, tmp_path, monkeypatch):
    """Weryfikuje AGP-065: endpoint POST /api/ideas/{repo_id}/{idea_id}/status."""
    fake_sb = tmp_path / "second-brain"
    fake_sb.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(fake_sb))

    # 1. Zapis nowego pomysłu
    save_url = f"{test_server['url']}/api/ideas/AgentPulse"
    payload = json.dumps({"title": "Pomysł ze statusem", "content": "Opis pomysłu"}).encode("utf-8")
    req_save = urllib.request.Request(save_url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req_save) as resp:
        created = json.loads(resp.read().decode("utf-8"))
        idea_id = created["idea"]["id"]

    # 2. Aktualizacja statusu przez dedykowany endpoint
    status_url = f"{test_server['url']}/api/ideas/AgentPulse/{idea_id}/status"
    update_payload = json.dumps({"status": "ZREALIZOWANY", "tickets": ["AGP-065"]}).encode("utf-8")
    req_status = urllib.request.Request(status_url, data=update_payload, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req_status) as resp:
        assert resp.status == 200
        res = json.loads(resp.read().decode("utf-8"))
        assert res["status"] == "ok"
        assert res["idea"]["status"] == "ZREALIZOWANY (AGP-065)"
        assert res["idea"]["status_category"] == "DONE"
        assert res["idea"]["linked_tickets"] == ["AGP-065"]

    # 3. Path traversal na nazwie pliku pomysłu zwraca 403 lub 400
    bad_status_url = f"{test_server['url']}/api/ideas/AgentPulse/..%2fbad.md/status"
    with pytest.raises(urllib.error.HTTPError) as exc_trav:
        urllib.request.urlopen(urllib.request.Request(bad_status_url, data=update_payload, headers={"Content-Type": "application/json"}, method="POST"))
    assert exc_trav.value.code in (400, 403)



# --- AGP-074: kolizja ścieżek w trybie sequential -> 409 path_conflict; execution_mode w /api/pulse ----------

@pytest.fixture
def control_ws(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Przestrzeń robocza z pustym `.apcfg/` — źródło `daemon_control.json` dla launchera i `/api/pulse`."""
    ws = tmp_path_factory.mktemp("control_ws")
    (ws / ".apcfg").mkdir()
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws))
    return ws


# (d) POST launch-agent przy kolizji w trybie sequential (brak wpisu) -> 409 path_conflict z listą zadań
def test_agp074_launch_agent_sequential_path_conflict_returns_409(test_server, control_ws: Path):
    repo = test_server["repo_path"]
    for ticket in ("AGP-002", "AGP-003"):
        (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
            f"# {ticket} — Kolizja\n\n> **Rola:** python-backend-developer\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n",
            encoding="utf-8",
        )
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): kolizja"], cwd=str(repo), check=True, capture_output=True)
    worktree = repo.parent / ".worktrees" / f"{repo.name}-AGP-003"
    subprocess.run(["git", "worktree", "add", "-b", "feat/AGP-003-x", str(worktree), "main"], cwd=str(repo), check=True, capture_output=True)

    code, body = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-002/launch-agent", {})

    assert code == 409, body
    assert body["reason"] == "path_conflict" and body["is_blocked"] is True and body["ticket"] == "AGP-002"
    assert "AGP-003" in body["message"]
    branches = subprocess.run(["git", "branch", "--list", "*AGP-002*"], cwd=str(repo), check=True, capture_output=True, text=True).stdout
    assert branches.strip() == ""
    assert not (repo.parent / ".worktrees" / f"{repo.name}-AGP-002").exists()


# (e) /api/pulse: execution_mode dla każdego repozytorium; brak wpisu -> sequential, wpis -> wartość wpisu
def test_agp074_pulse_has_execution_mode_per_repository(test_server, control_ws: Path):
    etags: list[str] = []

    def pulse() -> dict[str, Any]:
        with urllib.request.urlopen(f"{test_server['url']}/api/pulse") as resp:
            etags.append(resp.headers["ETag"])
            return json.loads(resp.read().decode("utf-8"))

    data = pulse()
    validate_pulse_response(data)
    assert [r["execution_mode"] for r in data["repositories"]] == ["sequential"]

    (control_ws / ".apcfg" / "daemon_control.json").write_text(
        json.dumps({"repositories": {"AgentPulse": {"execution_mode": "worktree", "max_concurrent_agents": 2}}}), encoding="utf-8"
    )
    data = pulse()
    validate_pulse_response(data)
    assert [r["execution_mode"] for r in data["repositories"]] == ["worktree"]
    assert etags[0] != etags[1], "zmiana trybu musi zmienić ETag liczony z treści (AGP-064)"


# --- AGP-079: agent_slots w /api/pulse (karty Herdr + starty w toku); Herdr niedostępny ⇒ null --------------
def test_agp079_g_pulse_agent_slots_match_contract(test_server, control_ws: Path, monkeypatch: pytest.MonkeyPatch):
    import src.agent_limits as limits_mod

    repo = test_server["repo_path"]
    # Limit z nazwy katalogu repozytorium bazowego — ta sama reguła co `get_repo_agent_limit` w launcherze.
    (control_ws / ".apcfg" / "daemon_control.json").write_text(
        json.dumps({"repositories": {repo.name: {"execution_mode": "worktree", "max_concurrent_agents": 2}}}), encoding="utf-8"
    )
    snapshots: list[int] = []

    def one_snapshot() -> list[dict[str, Any]]:
        snapshots.append(1)
        return [{"label": "AGP-090", "ticket": "AGP-090", "space": repo.name, "worktree": ""}]

    monkeypatch.setattr(limits_mod.herdr_ops, "is_herdr_available", lambda: True)
    monkeypatch.setattr(limits_mod, "snapshot_workers", one_snapshot)
    monkeypatch.setattr(limits_mod, "LAUNCH_SLOTS", limits_mod.LaunchSlots())
    reservation = limits_mod.LAUNCH_SLOTS.try_reserve(repo, "AGP-091", 2, lambda: []).reservation
    assert reservation is not None

    def pulse() -> dict[str, Any]:
        with urllib.request.urlopen(f"{test_server['url']}/api/pulse") as resp:
            return json.loads(resp.read().decode("utf-8"))

    try:
        data = pulse()
    finally:
        limits_mod.LAUNCH_SLOTS.release(reservation)
    validate_pulse_response(data)
    assert [r["agent_slots"] for r in data["repositories"]] == [{"limit": 2, "used": 1, "starting": 1}]
    assert snapshots == [1], "jedno zdjęcie Herdr na żądanie"

    monkeypatch.setattr(limits_mod.herdr_ops, "is_herdr_available", lambda: False)
    data = pulse()
    validate_pulse_response(data)
    assert [r["agent_slots"] for r in data["repositories"]] == [None]
    assert snapshots == [1]

    bad = json.loads(json.dumps(data))
    bad["repositories"][0]["agent_slots"] = {"limit": 0, "used": 1, "starting": 0}
    with pytest.raises(Exception):
        validate_pulse_response(bad)


# --- AGP-056: tożsamość gita w Ustawieniach i uczciwe powody błędów odbioru ---

def _post_json(url: str, body: dict) -> tuple[int, dict]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


def _schema_defs_validator(name: str) -> dict:
    schema = json.loads((Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
    return {"$defs": schema["$defs"], "$ref": f"#/$defs/{name}"}


# (i) git_user_name / git_user_email zapisane i zwrócone przez /api/config; git_identity tylko do odczytu
def test_i_config_persists_git_identity_and_reports_current(test_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import jsonschema

    home = tmp_path / "home-agp056"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    subprocess.run(["git", "config", "--global", "user.name", "Jan Testowy"], check=True)
    config_file = test_server["repo_path"] / "agentpulse.json"
    config_file.write_text(json.dumps({"scan_interval_seconds": 30}), encoding="utf-8")

    status, data = _post_json(f"{test_server['url']}/api/config", {"git_user_name": "  Anna Fikcyjna ", "git_user_email": "anna.fikcyjna@example.com"})
    assert status == 200
    stored = json.loads(config_file.read_text(encoding="utf-8"))
    assert stored["git_user_name"] == "Anna Fikcyjna" and stored["git_user_email"] == "anna.fikcyjna@example.com"

    with urllib.request.urlopen(f"{test_server['url']}/api/config") as resp:
        got = json.loads(resp.read().decode("utf-8"))
    assert got["config"]["git_user_name"] == "Anna Fikcyjna"
    assert got["config"]["git_user_email"] == "anna.fikcyjna@example.com"
    # Bieżący git config --global procesu — od AGP-056 (C) ustawiany od razu przy zapisie
    assert got["git_identity"] == {"git_user_name": "Anna Fikcyjna", "git_user_email": "anna.fikcyjna@example.com"}
    jsonschema.validate(instance=got["git_identity"], schema=_schema_defs_validator("git_identity"))
    jsonschema.validate(instance=got["config"], schema=_schema_defs_validator("config_object"))

    status, data = _post_json(f"{test_server['url']}/api/config", {"git_user_email": "bez-malpy"})
    assert status == 400 and "git_user_email" in data["message"]
    assert json.loads(config_file.read_text(encoding="utf-8"))["git_user_email"] == "anna.fikcyjna@example.com"


# (k) odbiór: git_locked i rebase_failed jako signoff_error_response (is_conflict false), nie konflikt
@pytest.mark.parametrize("reason", ["git_locked", "rebase_failed"])
def test_k_signoff_git_errors_map_to_signoff_error_response(test_server, monkeypatch: pytest.MonkeyPatch, reason: str):
    import jsonschema

    import src.server as srv
    from src.git_runner import GitLockedError, SignoffError

    def failing_signoff(**_kwargs):
        if reason == "git_locked":
            raise GitLockedError("Repozytorium zajęte: fatal: Unable to create '/r/.git/index.lock': File exists.", git_text="index.lock")
        raise SignoffError("Rebase nie powiódł się: Committer identity unknown", reason="rebase_failed")

    monkeypatch.setattr(srv, "signoff_task", failing_signoff)
    body = {"zmieniono": "z", "zmierzono": "m", "nie_uruchomiono": "n", "co_by_to_obaliło": "o"}
    status, data = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/signoff", body)

    assert status == 409
    assert data["is_conflict"] is False and data["reason"] == reason
    assert "conflicted_files" not in data
    jsonschema.validate(instance=data, schema=_schema_defs_validator("signoff_error_response"))


def test_signoff_permission_denied_returns_403(test_server, monkeypatch: pytest.MonkeyPatch):
    """(d) Błąd uprawnień zwraca kod HTTP 403 z polem reason: 'worktree_permission_denied' (AGP-086)."""
    import jsonschema

    import src.server as srv
    from src.git_ops import WorktreePermissionError

    # 1. Symulacja rzucenia WorktreePermissionError przez signoff_task
    def failing_signoff_wt(**_kwargs):
        raise WorktreePermissionError(
            "Brak uprawnień do zapisu w katalogu worktree '/workspace/.worktrees/AgentPulse-AGP-086'. "
            "Napraw uprawnienia poleceniem:\ndocker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent /workspace/.worktrees/AgentPulse-AGP-086"
        )

    monkeypatch.setattr(srv, "signoff_task", failing_signoff_wt)
    body = {"zmieniono": "z", "zmierzono": "m", "nie_uruchomiono": "n", "co_by_to_obaliło": "o"}
    status, data = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/signoff", body)

    assert status == 403
    assert data["status"] == "error"
    assert data["is_conflict"] is False
    assert data["reason"] == "worktree_permission_denied"
    assert "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent" in data["message"]
    jsonschema.validate(instance=data, schema=_schema_defs_validator("signoff_error_response"))

    # 2. Symulacja rzucenia surowego PermissionError podczas signoff
    def failing_signoff_perm(**_kwargs):
        raise PermissionError(13, "Permission denied", "/workspace/.worktrees/AgentPulse-AGP-086/docs/tasks/AGP-086.md")

    monkeypatch.setattr(srv, "signoff_task", failing_signoff_perm)
    status2, data2 = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/signoff", body)

    assert status2 == 403
    assert data2["status"] == "error"
    assert data2["is_conflict"] is False
    assert data2["reason"] == "worktree_permission_denied"
    assert "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent" in data2["message"]
    jsonschema.validate(instance=data2, schema=_schema_defs_validator("signoff_error_response"))



def _isolated_global_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str | None = None) -> Path:
    home = tmp_path / "home-agp056-c"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    if name:
        subprocess.run(["git", "config", "--global", "user.name", name], check=True)
    return home


def _global_git(key: str) -> str | None:
    res = subprocess.run(["git", "config", "--global", "--get", key], capture_output=True, text=True, check=False)
    return res.stdout.strip() if res.returncode == 0 else None


# (l) POST /api/config ustawia git config --global od razu (prawdziwy git, HOME na tmp_path) — bez restartu kontenera
def test_l_save_config_applies_git_identity_immediately(test_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import jsonschema

    _isolated_global_git(tmp_path, monkeypatch, name="Stara Nazwa")
    status, data = _post_json(f"{test_server['url']}/api/config", {"git_user_name": "Jan Kowalski", "git_user_email": "jan.kowalski@example.com"})

    assert status == 200
    assert _global_git("user.name") == "Jan Kowalski" and _global_git("user.email") == "jan.kowalski@example.com"
    assert data["git_identity_applied"] is True and data["git_identity_warning"] is None
    assert data["git_identity"] == {"git_user_name": "Jan Kowalski", "git_user_email": "jan.kowalski@example.com"}
    jsonschema.validate(instance=data["git_identity"], schema=_schema_defs_validator("git_identity"))


# (m) pusta wartość nie zmienia działającej tożsamości (bez --unset); plik zapisany
def test_m_empty_identity_value_keeps_active_git_identity(test_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _isolated_global_git(tmp_path, monkeypatch, name="Jan Kowalski")
    subprocess.run(["git", "config", "--global", "user.email", "jan.kowalski@example.com"], check=True)
    status, data = _post_json(f"{test_server['url']}/api/config", {"git_user_name": "", "git_user_email": "  "})

    assert status == 200 and data["git_identity_applied"] is True
    assert _global_git("user.name") == "Jan Kowalski" and _global_git("user.email") == "jan.kowalski@example.com"
    stored = json.loads((test_server["repo_path"] / "agentpulse.json").read_text(encoding="utf-8"))
    assert stored["git_user_name"] == "" and stored["git_user_email"] == ""


# (C) błąd git config nie cofa zapisu pliku — ostrzeżenie z treścią gita
def test_c_git_config_failure_keeps_saved_file_and_warns(test_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    home = _isolated_global_git(tmp_path, monkeypatch)
    (home / ".gitconfig").mkdir()  # katalog zamiast pliku ⇒ git config --global nie może zapisać
    status, data = _post_json(f"{test_server['url']}/api/config", {"git_user_name": "Jan Kowalski"})

    assert status == 200
    assert data["git_identity_applied"] is False and data["git_identity_warning"]
    assert "user.name" in data["git_identity_warning"]
    stored = json.loads((test_server["repo_path"] / "agentpulse.json").read_text(encoding="utf-8"))
    assert stored["git_user_name"] == "Jan Kowalski"


# AGP-066 (h): skaner w tle pobiera listę od dostawcy w każdym cyklu — nowe repozytorium w /api/pulse bez restartu
def test_agp066_background_scanner_scans_repository_added_between_cycles(tmp_path: Path) -> None:
    from src import workspace_repos

    db_file = tmp_path / "cycle.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    ws = tmp_path / "ws"
    (ws / "AgentPulse" / ".git").mkdir(parents=True)

    def names() -> set[str]:
        c = open_db(db_file)
        try:
            return {r["name"] for r in build_pulse_payload(c)["repositories"]}
        finally:
            c.close()

    scanner = BackgroundScanner(
        db_path=db_file,
        target_repos=[ws / "AgentPulse"],
        repos_provider=lambda: workspace_repos.monitored_repos(discover=[str(ws)], default_root=ws, max_age_s=0),
    )
    scanner.scan_once()
    assert names() == {"AgentPulse"}

    (ws / "prod" / "prod_fw" / ".git").mkdir(parents=True)
    scanner.scan_once()
    assert names() == {"AgentPulse", "prod_fw"}
    assert scanner.target_repos == [(ws / "AgentPulse").resolve(), (ws / "prod" / "prod_fw").resolve()]


def test_agp066_resolve_target_repositories_sees_nested_repositories_without_cache(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "prod" / "prod_fw" / ".git").mkdir(parents=True)
    assert resolve_target_repositories(discover=[str(ws)], default_root=ws) == [(ws / "prod" / "prod_fw").resolve()]
    (ws / "prod" / "prod_ui" / ".git").mkdir(parents=True)
    assert resolve_target_repositories(discover=[str(ws)], default_root=ws)[-1] == (ws / "prod" / "prod_ui").resolve()


# AGP-066 (pkt 4): repozytorium zeskanowane, a potem usunięte z dysku znika z /api/pulse (wiersz SQLite zostaje)
def test_agp066_pulse_skips_repository_whose_directory_was_removed(test_server, tmp_path: Path) -> None:
    import shutil

    from src.scanner import scan_and_save

    nested = tmp_path / "ws" / "prod" / "prod_fw"
    (nested / ".git").mkdir(parents=True)
    conn = open_db(tmp_path / "test_server.db")
    scan_and_save(nested, conn)
    conn.close()

    def pulse() -> dict[str, Any]:
        with urllib.request.urlopen(f"{test_server['url']}/api/pulse") as resp:
            return json.loads(resp.read().decode("utf-8"))

    before = pulse()
    assert {r["name"] for r in before["repositories"]} == {"AgentPulse", "prod_fw"}
    assert before["summary"]["total_repositories"] == 2

    shutil.rmtree(tmp_path / "ws")
    after = pulse()

    validate_pulse_response(after)
    assert [r["name"] for r in after["repositories"]] == ["AgentPulse"]
    assert after["summary"]["total_repositories"] == 1
    assert after["summary"]["clean_repositories"] == sum(1 for r in after["repositories"] if r["clean"])
    conn = open_db(tmp_path / "test_server.db")
    assert conn.execute("SELECT COUNT(*) FROM repositories WHERE name = 'prod_fw';").fetchone()[0] == 1
    conn.close()


# AGP-076 (b, c, f): cykl scan_once usuwa wiersz niemonitorowany bez .git; przywrócony katalog wraca z zadaniami
def test_agp076_scan_once_prunes_unmonitored_rows_and_restored_repo_returns(tmp_path: Path) -> None:
    from src import workspace_repos

    db_file = tmp_path / "prune.db"
    ws = tmp_path / "ws"
    (ws / "AgentPulse" / ".git").mkdir(parents=True)
    fw = ws / "prod" / "prod_fw"
    (fw / ".git").mkdir(parents=True)
    (fw / "docs" / "tasks").mkdir(parents=True)
    (fw / "docs" / "tasks" / "PFW-001.md").write_text("# PFW-001 — Start\n\n## Dozwolone ścieżki\n- `src/`\n", encoding="utf-8")
    conn = open_db(db_file)
    init_schema(conn)
    save_repository_scan(conn, {"name": "workspace", "path": ws.as_posix(), "branch": "main", "clean": True,
                                "last_sync": "2026-11-06T13:17:40Z"})
    conn.close()

    def rows() -> dict[str, int]:
        c = open_db(db_file)
        try:
            return {r["name"]: len(r["tasks"]) for r in build_pulse_payload(c)["repositories"]}
        finally:
            c.close()

    scanner = BackgroundScanner(
        db_path=db_file,
        target_repos=[],
        repos_provider=lambda: workspace_repos.monitored_repos(discover=[str(ws)], default_root=ws, max_age_s=0),
    )
    scanner.scan_once()
    assert rows() == {"AgentPulse": 0, "prod_fw": 1}

    hidden = tmp_path / "poza"
    fw.rename(hidden)
    scanner.scan_once()
    assert rows() == {"AgentPulse": 0}

    hidden.rename(fw)
    scanner.scan_once()
    assert rows() == {"AgentPulse": 0, "prod_fw": 1}


# AGP-076 (g): /api/pulse ukrywa repozytorium z katalogiem bez .git jeszcze przed cyklem czyszczenia
def test_agp076_pulse_hides_directory_without_git_before_prune(test_server, tmp_path: Path) -> None:
    plain = tmp_path / "ws_bez_git"
    plain.mkdir()
    conn = open_db(tmp_path / "test_server.db")
    save_repository_scan(conn, {"name": "workspace", "path": plain.as_posix(), "branch": "main", "clean": False,
                                "last_sync": "2026-11-06T13:17:40Z"})
    conn.close()

    with urllib.request.urlopen(f"{test_server['url']}/api/pulse") as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    validate_pulse_response(payload)
    assert [r["name"] for r in payload["repositories"]] == ["AgentPulse"]
    assert payload["summary"]["total_repositories"] == 1
    conn = open_db(tmp_path / "test_server.db")
    assert conn.execute("SELECT COUNT(*) FROM repositories WHERE name = 'workspace';").fetchone()[0] == 1
    conn.close()


def test_server_herdr_questions_rest_persistence(test_server: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Weryfikuje trwałość pytań i odpowiedzi REST w bazie SQLite WAL serwera (AGP-043, D-02, D-15)."""
    from src.question_buffer import get_question_buffer, reset_global_question_buffer

    class DeliverableHerdrClient:
        def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
            return "w1:p1"

        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
            if method == "agent.get":
                return {"result": {"agent": {"pane_id": "w1:p1", "agent_status": "idle"}}}
            return {"result": {"type": "agent_prompted"}}

    monkeypatch.setattr("src.herdr_client.HerdrClient", DeliverableHerdrClient)

    db_file = tmp_path / "test_server.db"
    buf = get_question_buffer(db_path=db_file)
    q = buf.add_or_update(
        ticket="AGP-043",
        worker_name="Worker-Rest",
        question="Czy REST API zapisuje pytania w SQLite WAL?",
        initial_state="PENDING_HUMAN",
    )

    # 1. GET /api/herdr/questions odczytuje pytanie
    req_get = urllib.request.Request(f"{test_server['url']}/api/herdr/questions")
    with urllib.request.urlopen(req_get, timeout=3.0) as resp:
        assert resp.status == 200
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert "AGP-043" in data["pending_human"]
        assert data["pending_human"]["AGP-043"][0]["id"] == q.id
        assert data["pending_human"]["AGP-043"][0]["question"] == "Czy REST API zapisuje pytania w SQLite WAL?"

    # 2. POST /api/herdr/questions/answer udziela odpowiedzi człowieka
    ans_body = json.dumps({
        "ticket": "AGP-043",
        "question_id": q.id,
        "answer": "Tak, QuestionStore utrwala pytania w agentpulse.db",
    }).encode("utf-8")
    req_post = urllib.request.Request(
        f"{test_server['url']}/api/herdr/questions/answer",
        data=ans_body,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req_post, timeout=3.0) as resp_post:
        assert resp_post.status == 200
        post_data = json.loads(resp_post.read().decode("utf-8"))
        assert post_data["ticket"] == "AGP-043"
        assert post_data["question_id"] == q.id

    # 3. Weryfikacja bezpośrednio w bazie SQLite na dysku
    conn = open_db(db_file)
    row = conn.execute("SELECT state, human_answer FROM questions WHERE id = ?;", (q.id,)).fetchone()
    conn.close()
    assert row is not None
    assert row["state"] == "RESOLVED_BY_HUMAN"
    assert row["human_answer"] == "Tak, QuestionStore utrwala pytania w agentpulse.db"

    # 4. Reset bufora w pamięci i ponowny odczyt przez serwer potwierdza retencję po restarcie
    reset_global_question_buffer()
    with urllib.request.urlopen(req_get, timeout=3.0) as resp_after:
        assert resp_after.status == 200
        data_after = json.loads(resp_after.read().decode("utf-8"))
        # Pytanie zostało rozwiązane, więc nie ma go już w pending_human
        assert "AGP-043" not in data_after.get("pending_human", {})
        assert data_after["total_pending_human_count"] == 0


def test_server_products_endpoints_http_lifecycle(test_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AGP-068: Weryfikacja endpointów GET /api/products oraz GET /api/products/{id} przez serwer HTTP."""
    sb_dir = tmp_path / "test_sb"
    proj_dir = sb_dir / "01_Projects" / "http_prod"
    proj_dir.mkdir(parents=True)
    (proj_dir / "product.json").write_text(
        json.dumps({
            "schema_version": "1.0.0",
            "product": "http_prod",
            "title": "Produkt HTTP",
            "layout": "flat",
            "root": None,
            "repos": [{"name": "AgentPulse", "key": "AGP", "domain": "SRV"}],
            "contracts": [],
            "epics": [],
            "sprints": [],
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(sb_dir))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))

    # 1. GET /api/products
    req = urllib.request.Request(f"{test_server['url']}/api/products")
    with urllib.request.urlopen(req, timeout=3.0) as resp:
        assert resp.status == 200
        etag = resp.headers.get("ETag")
        assert etag is not None
        data = json.loads(resp.read().decode("utf-8"))
        assert data["status"] == "ok"
        assert any(p["id"] == "http_prod" for p in data["products"])

    # 2. ETag 304 dla /api/products
    req_304 = urllib.request.Request(f"{test_server['url']}/api/products", headers={"If-None-Match": etag})
    try:
        urllib.request.urlopen(req_304, timeout=3.0)
    except urllib.error.HTTPError as exc:
        assert exc.code == 304

    # 3. GET /api/products/http_prod
    req_detail = urllib.request.Request(f"{test_server['url']}/api/products/http_prod")
    with urllib.request.urlopen(req_detail, timeout=10.0) as resp_det:
        assert resp_det.status == 200
        detail_data = json.loads(resp_det.read().decode("utf-8"))
        assert detail_data["status"] == "ok"
        assert detail_data["product"]["id"] == "http_prod"

    # 4. GET /api/products/nonexistent -> 404
    req_404 = urllib.request.Request(f"{test_server['url']}/api/products/nonexistent")
    try:
        urllib.request.urlopen(req_404, timeout=10.0)
        assert False, "Oczekiwano HTTP 404"
    except urllib.error.HTTPError as exc:
        assert exc.code == 404

    # 5. GET /api/products/http_prod/planning-prompt -> 200 (AGP-070)
    req_prompt = urllib.request.Request(f"{test_server['url']}/api/products/http_prod/planning-prompt")
    with urllib.request.urlopen(req_prompt, timeout=10.0) as resp_prompt:
        assert resp_prompt.status == 200
        prompt_data = json.loads(resp_prompt.read().decode("utf-8"))
        assert prompt_data["status"] == "ok"
        assert "Produkt HTTP" in prompt_data["prompt"]
        assert "http_prod" in prompt_data["prompt"]

    # 6. GET /api/products/nonexistent/planning-prompt -> 404 (AGP-070)
    req_prompt_404 = urllib.request.Request(f"{test_server['url']}/api/products/nonexistent/planning-prompt")
    try:
        urllib.request.urlopen(req_prompt_404, timeout=10.0)
        assert False, "Oczekiwano HTTP 404"
    except urllib.error.HTTPError as exc:
        assert exc.code == 404


# ---------------------------------------------------------------- AGP-092: nadzór QA w serwerze

@pytest.fixture
def qa_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Serwer nad repozytorium z zadaniem A ➔ recenzent w IN_VERIFICATION i wstrzykniętym `QASupervisor`."""
    import src.server as srv
    from src.qa_supervisor import QASupervisor
    from tests.test_qa_handoff import build_repo

    fake_sb = tmp_path / "sb"
    fake_sb.mkdir()
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(fake_sb))
    repo = build_repo(tmp_path / "QARepo")
    db_file = tmp_path / "qa.db"
    conn = open_db(db_file)
    init_schema(conn)
    srv.scan_and_save(repo, conn)
    conn.close()
    release = threading.Event()
    calls: list[Any] = []

    def review(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        assert release.wait(10.0)
        return {"status": "ok", "verdict": "PASS"}

    server = create_server(host="127.0.0.1", port=0, db_path=db_file, repo_root=repo)
    server.qa_supervisor = QASupervisor(tmp_path / "qa_dispatch.json", review_fn=review)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {"url": f"http://127.0.0.1:{server.server_address[1]}", "repo": repo, "sup": server.qa_supervisor, "release": release, "calls": calls}
    finally:
        release.set()
        server.qa_supervisor.wait_idle(5.0)
        server.shutdown()
        server.server_close()


def _pulse(url: str) -> tuple[dict[str, Any], str | None]:
    with urllib.request.urlopen(f"{url}/api/pulse", timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8")), resp.headers.get("ETag")


def test_agp092_verify_accepts_then_rejects_duplicate_while_running(qa_server: dict[str, Any]) -> None:
    url = f"{qa_server['url']}/api/tasks/QARepo/AGP-201/verify"
    status, body = _post_json(url, {})
    assert status == 202 and body["status"] == "accepted" and body["ticket"] == "AGP-201" and body["attempt"] == 1
    status2, body2 = _post_json(url, {})
    assert status2 == 409 and body2["status"] == "rejected" and body2["reason"] == "already_running"
    assert body2["ticket"] == "AGP-201" and body2["message"]
    qa_server["release"].set()
    assert qa_server["sup"].wait_idle(10.0) and len(qa_server["calls"]) == 1


def test_agp092_verify_error_statuses(qa_server: dict[str, Any]) -> None:
    base = qa_server["url"]
    assert _post_json(f"{base}/api/tasks/QARepo/AGP-999/verify", {})[0] == 404
    assert _post_json(f"{base}/api/tasks/Nieznane/AGP-201/verify", {})[0] == 404


def test_agp092_pulse_exposes_qa_dispatch_with_stable_etag_and_cleanup_conflict(qa_server: dict[str, Any]) -> None:
    from tests.test_qa_handoff import SCHEMA_PATH
    import jsonschema

    pulse, etag1 = _pulse(qa_server["url"])
    task = next(t for r in pulse["repositories"] for t in r["tasks"] if t["ticket"] == "AGP-201")
    assert "qa_dispatch" in task and task["qa_dispatch"] is None, "zadanie z recenzentem: pole jest, bez wpisu null"
    assert all("qa_dispatch" not in t for r in pulse["repositories"] for t in r["tasks"] if not t.get("verifier_role"))

    qa_server["sup"].store.update("QARepo", "AGP-201", round=1, state="running", attempts=1, reviewer_status="working", started_at="2026-11-13T12:00:00Z")
    pulse2, etag2 = _pulse(qa_server["url"])
    dispatch = next(t for r in pulse2["repositories"] for t in r["tasks"] if t["ticket"] == "AGP-201")["qa_dispatch"]
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator({"$ref": "#/$defs/qa_dispatch", "$defs": schema["$defs"]}).validate(dispatch)
    assert dispatch["state"] == "running" and dispatch["max_attempts"] == 3 and etag2 != etag1
    validate_pulse_response(pulse2)

    _pulse3, etag3 = _pulse(qa_server["url"])
    assert etag3 == etag2, "(o3) kolejne odczyty bez zmiany stanu ⇒ ten sam ETag"

    status, body = _post_json(f"{qa_server['url']}/api/tasks/QARepo/AGP-201/cleanup-worktree", {})
    assert status == 409 and body["reason"] == "qa_in_progress"


def test_agp092_daemon_control_get_exposes_auto_qa_handoff(qa_server: dict[str, Any]) -> None:
    with urllib.request.urlopen(f"{qa_server['url']}/api/daemon/control", timeout=5.0) as resp:
        control = json.loads(resp.read().decode("utf-8"))["control"]
    assert control["auto_qa_handoff"] is True
    status, body = _post_json(f"{qa_server['url']}/api/daemon/control", {"auto_qa_handoff": False})
    assert status == 200 and body["control"]["auto_qa_handoff"] is False


def test_agp092_create_server_shares_daemon_supervisor(tmp_path: Path) -> None:
    from src.qa_supervisor import QASupervisor

    sup = QASupervisor(tmp_path / "qa_dispatch.json")
    daemon = type("D", (), {"qa_supervisor": sup})()
    server = create_server(host="127.0.0.1", port=0, repo_root=tmp_path, daemon=daemon)
    try:
        assert server.qa_supervisor is sup
    finally:
        server.server_close()
    alone = create_server(host="127.0.0.1", port=0, repo_root=tmp_path)
    try:
        assert isinstance(alone.qa_supervisor, QASupervisor)
    finally:
        alone.server_close()


# --- AGP-104 (D-19): ustawienia startu z konfiguracji (c) i identyfikator repozytorium bez ścieżek (d) ----------


def _launch_mocks(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any]:
    from unittest.mock import MagicMock

    import src.server as srv

    agent, planner = MagicMock(return_value={"status": "ok"}), MagicMock(return_value={"status": "ok"})
    monkeypatch.setattr(srv, "launch_agent_cli", agent)
    monkeypatch.setattr(srv, "launch_planner_cli", planner)
    return agent, planner


def test_agp104_c_skip_permissions_only_from_config(test_server, monkeypatch: pytest.MonkeyPatch) -> None:
    agent, planner = _launch_mocks(monkeypatch)
    (test_server["repo_path"] / "agentpulse.json").write_text(json.dumps({"skip_permissions": False}), encoding="utf-8")
    body = {"skip_permissions": True, "mode": "auto"}

    assert _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent", body)[0] == 200
    assert _post_json(f"{test_server['url']}/api/tasks/AgentPulse/launch-planner", body)[0] == 200
    assert agent.call_args.kwargs["skip_permissions"] is False
    assert planner.call_args.kwargs["skip_permissions"] is False

    (test_server["repo_path"] / "agentpulse.json").write_text(json.dumps({"skip_permissions": True}), encoding="utf-8")
    assert _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent", {"skip_permissions": False})[0] == 200
    assert agent.call_args.kwargs["skip_permissions"] is True


@pytest.mark.parametrize("mode_key", ["mode", "agent_mode"])
@pytest.mark.parametrize("bad_mode", ["bypassPermissions", "nieznany", 5])
def test_agp104_c_mode_outside_tool_list_is_invalid_mode(
    test_server, monkeypatch: pytest.MonkeyPatch, mode_key: str, bad_mode: Any
) -> None:
    import jsonschema

    agent, planner = _launch_mocks(monkeypatch)
    body = {"ai_tool": "claude", mode_key: bad_mode}
    status, data = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent", body)
    assert status == 400 and data["reason"] == "invalid_mode" and data["ticket"] == "AGP-001"
    jsonschema.validate(data, _schema_defs_validator("launch_agent_error_response"))
    status, data = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/launch-planner", body)
    assert status == 400 and data["reason"] == "invalid_mode"
    assert not agent.called and not planner.called


def test_agp104_c_mode_from_tool_list_reaches_launcher_and_missing_mode_uses_config(
    test_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, planner = _launch_mocks(monkeypatch)
    (test_server["repo_path"] / "agentpulse.json").write_text(json.dumps({"agent_mode": "plan"}), encoding="utf-8")

    assert _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent", {"ai_tool": "claude", "mode": "dontAsk"})[0] == 200
    assert agent.call_args.kwargs["mode"] == "dontAsk" and agent.call_args.kwargs["ai_tool"] == "claude"
    assert _post_json(f"{test_server['url']}/api/tasks/AgentPulse/launch-planner", {"ai_tool": "agy", "agent_mode": "auto"})[0] == 200
    assert planner.call_args.kwargs["mode"] == "auto"
    assert _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent", {"ai_tool": "agy"})[0] == 200
    assert agent.call_args.kwargs["mode"] == "plan"
    # agy nie zna trybu dontAsk z listy claude ⇒ invalid_mode (lista narzędzia tego startu)
    status, data = _post_json(f"{test_server['url']}/api/tasks/AgentPulse/AGP-001/launch-agent", {"ai_tool": "agy", "mode": "dontAsk"})
    assert status == 400 and data["reason"] == "invalid_mode"


def test_agp104_c_config_accepts_every_gui_key(test_server, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home-agp104"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    gui_body = {
        "default_ai_tool": "agy", "default_model": "gemini-3.8-flash-high", "agent_mode": "accept-edits", "effort": "high",
        "interactive": True, "sandbox": False, "skip_permissions": False, "scan_interval_seconds": 30,
        "git_user_name": "", "git_user_email": "",
    }
    status, data = _post_json(f"{test_server['url']}/api/config", gui_body)
    assert status == 200, data
    stored = json.loads((test_server["repo_path"] / "agentpulse.json").read_text(encoding="utf-8"))
    assert {key: stored[key] for key in gui_body} == gui_body


@pytest.mark.parametrize("key", ["host", "port", "repositories", "public_origin", "trusted_hosts", "extra_models"])
def test_agp104_c_config_rejects_unknown_key_without_write(test_server, key: str) -> None:
    config_file = test_server["repo_path"] / "agentpulse.json"
    config_file.write_text('{"scan_interval_seconds": 30}\n', encoding="utf-8")
    status, data = _post_json(f"{test_server['url']}/api/config", {"effort": "low", key: "x"})
    assert status == 400 and data["reason"] == "invalid_config_key" and key in data["message"]
    assert config_file.read_text(encoding="utf-8") == '{"scan_interval_seconds": 30}\n'


def test_agp104_d_archive_and_restore_reject_path_ids(test_server, monkeypatch: pytest.MonkeyPatch) -> None:
    from unittest.mock import MagicMock

    import src.archive_api as archive_api

    archive = MagicMock(return_value={"status": "ok", "repo": "AgentPulse"})
    restore = MagicMock(return_value={"status": "ok", "repo": "AgentPulse"})
    monkeypatch.setattr(archive_api, "archive_repository", archive)
    monkeypatch.setattr(archive_api, "restore_repository", restore)

    for path in ("/api/repos/%2Fetc/archive", "/api/repos/..%2Fx/archive", "/api/repos/%2E%2E/archive"):
        status, data = _post_json(f"{test_server['url']}{path}", {"dry_run": True})
        assert status == 404 and data["reason"] == "invalid_repo_id", path
    for path in ("/api/repos/..%2Fx/restore", "/api/repos/%2Fetc/restore"):
        status, data = _post_json(f"{test_server['url']}{path}", {})
        assert status == 404 and data["reason"] == "invalid_repo_id", path
    assert not archive.called and not restore.called

    assert _post_json(f"{test_server['url']}/api/repos/AgentPulse/archive", {"dry_run": True})[0] == 200
    assert archive.call_args.kwargs["repo_name"] == "AgentPulse"
    assert _post_json(f"{test_server['url']}/api/repos/AgentPulse/restore", {})[0] == 200
    assert restore.call_args.kwargs["repo_name"] == "AgentPulse"


def test_agp104_d_task_lookup_never_leaves_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """`..` i nazwa katalogu bieżącego procesu (dawny krok 4) nie wskazują repozytorium; nazwa w repo_root działa."""
    fence = "# AGP-001 — Obce\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `docs/`\n"
    root = tmp_path / "root"
    for repo in (tmp_path, tmp_path / "cwd" / "obce-repo", root / "wlasne-repo"):
        (repo / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
        (repo / "docs" / "tasks" / "AGP-001.md").write_text(fence, encoding="utf-8")
    monkeypatch.chdir(tmp_path / "cwd")
    server = create_server(host="127.0.0.1", port=0, web_dir=tmp_path / "web", repo_root=root)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        for repo_id in ("..", "obce-repo"):
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                urllib.request.urlopen(f"{base}/api/tasks/{repo_id}/AGP-001")
            assert excinfo.value.code == 404, repo_id
        with urllib.request.urlopen(f"{base}/api/tasks/wlasne-repo/AGP-001") as resp:
            assert resp.status == 200 and json.loads(resp.read().decode("utf-8"))["ticket"] == "AGP-001"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_agp108_questions_answer_busy_and_needs_human_allow_option(test_server, monkeypatch: pytest.MonkeyPatch) -> None:
    """`/api/herdr/questions/answer` przy `busy`/`needs_human` ⇒ `warning` i `sent_to_terminal: false`; cyfra (`allow_option=True`) ⇒ `ok`."""
    calls: list[tuple[str, dict[str, Any] | None]] = []
    perm_screen = "Do you want to proceed?\n ❯ 1. Yes\n   2. No\n"

    class WorkingClient:
        def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
            return "w1:p7"

        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
            calls.append((method, params))
            return {"result": {"agent": {"pane_id": "w1:p7", "agent_status": "working"}}}

    monkeypatch.setattr("src.herdr_client.HerdrClient", WorkingClient)
    status, data = _post_json(f"{test_server['url']}/api/herdr/questions/answer", {"ticket": "AGP-108", "answer": "tak"})
    assert status == 200 and data["status"] == "warning" and data["sent_to_terminal"] is False
    assert [m for m, _ in calls] == ["agent.get"]

    calls.clear()

    class PermissionClient:
        def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
            return "w1:p7"

        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
            calls.append((method, params))
            if method == "agent.get":
                return {"result": {"agent": {"pane_id": "w1:p7", "agent_status": "blocked"}}}
            if method == "agent.read":
                return {"result": {"read": {"text": perm_screen}}}
            return {"result": {"type": "ok"}}

    monkeypatch.setattr("src.herdr_client.HerdrClient", PermissionClient)
    st_nh, d_nh = _post_json(f"{test_server['url']}/api/herdr/questions/answer", {"ticket": "AGP-108", "answer": "nie"})
    assert st_nh == 200 and d_nh["status"] == "warning" and d_nh["sent_to_terminal"] is False
    assert "numer opcji" in d_nh["message"]
    assert [m for m, _ in calls] == ["agent.get", "agent.read"]

    calls.clear()
    st_ok, data_ok = _post_json(f"{test_server['url']}/api/herdr/questions/answer", {"ticket": "AGP-108", "answer": "2"})
    assert st_ok == 200 and data_ok["status"] == "ok" and data_ok["sent_to_terminal"] is True
    assert calls == [
        ("agent.get", {"target": "w1:p7"}),
        ("agent.read", {"target": "w1:p7", "source": "visible", "lines": 200}),
        ("pane.send_keys", {"pane_id": "w1:p7", "keys": ["2"]}),
    ]


def test_agp108_questions_answer_undelivered_restores_pending_human_in_sqlite(
    test_server: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Niedoręczona odpowiedź z `question_id` wraca do `PENDING_HUMAN` w SQLite i po resecie bufora."""
    from src.question_buffer import get_question_buffer, reset_global_question_buffer

    class BusyClient:
        def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
            return "w1:p8"

        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
            return {"result": {"agent": {"pane_id": "w1:p8", "agent_status": "working"}}}

    monkeypatch.setattr("src.herdr_client.HerdrClient", BusyClient)
    db_file = tmp_path / "test_server.db"
    q = get_question_buffer(db_path=db_file).add_or_update("AGP-108", "AGP-108", "Czy wykonać?", initial_state="PENDING_HUMAN")
    st, data = _post_json(f"{test_server['url']}/api/herdr/questions/answer", {"ticket": "AGP-108", "question_id": q.id, "answer": "1"})
    assert st == 200 and data["status"] == "warning" and data["sent_to_terminal"] is False

    conn = open_db(db_file)
    row = conn.execute("SELECT state, human_answer FROM questions WHERE id = ?;", (q.id,)).fetchone()
    conn.close()
    assert row is not None and row["state"] == "PENDING_HUMAN" and row["human_answer"] == "1"

    reset_global_question_buffer()
    with urllib.request.urlopen(f"{test_server['url']}/api/herdr/questions", timeout=3.0) as resp:
        after = json.loads(resp.read().decode("utf-8"))
    assert any(item["id"] == q.id for item in after.get("pending_human", {}).get("AGP-108", []))


# ---------------------------------------------------------------- AGP-137: qa_dispatch i nakładka zależności w szczegółach zadania

def _get_task_json(url: str) -> dict[str, Any]:
    with urllib.request.urlopen(url, timeout=5.0) as resp:
        return json.loads(resp.read().decode("utf-8"))


def test_agp137_get_task_qa_dispatch_follows_pulse_rule(qa_server: dict[str, Any]) -> None:
    from tests.test_qa_handoff import SCHEMA_PATH
    import jsonschema

    base, repo = qa_server["url"], qa_server["repo"]
    assert _get_task_json(f"{base}/api/tasks/QARepo/AGP-201")["qa_dispatch"] is None, "recenzent bez rekordu ⇒ null"

    qa_server["sup"].store.update(
        "QARepo", "AGP-201", round=1, state="limit_wait", attempts=0, reviewer_status="idle",
        last_error="usage_limit: claude five_hour — wznowienie po 16:20 UTC", next_retry_at="2026-11-18T16:20:00Z",
        started_at="2026-11-18T15:00:00Z", limit_until="2026-11-18T16:20:00Z", limit_resends=0,
    )
    details = _get_task_json(f"{base}/api/tasks/QARepo/AGP-201")["qa_dispatch"]
    pulse, _etag = _pulse(base)
    in_pulse = next(t for r in pulse["repositories"] for t in r["tasks"] if t["ticket"] == "AGP-201")["qa_dispatch"]
    assert details == in_pulse and details["state"] == "limit_wait" and "limit_until" not in details
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.Draft202012Validator({"$ref": "#/$defs/qa_dispatch", "$defs": schema["$defs"]}).validate(details)

    (repo / "docs" / "tasks" / "AGP-202.md").write_text(
        "# AGP-202 — Zadanie bez recenzenta\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Cel\nCel testowy\n\n## Dozwolone ścieżki\n- `src/solo.py`\n",
        encoding="utf-8",
    )
    assert "qa_dispatch" not in _get_task_json(f"{base}/api/tasks/QARepo/AGP-202"), "zadanie bez recenzenta ⇒ bez pola"
    (repo / "docs" / "plans" / "backlog.md").write_text(
        "| Ticket | Tytuł | Ścieżki | Status |\n|---|---|---|---|\n| `AGP-203` | Pomysł bez płotu | `src/` | OTWARTY |\n",
        encoding="utf-8",
    )
    row = _get_task_json(f"{base}/api/tasks/QARepo/AGP-203")
    assert row["file_path"] == "docs/plans/backlog.md" and "qa_dispatch" not in row, "wiersz backlogu bez płotu ⇒ bez pola"


def _agp137_git_repo(root: Path, ticket: str, requires: str) -> Path:
    root.mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(root), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True)
    tasks = root / "docs" / "tasks"
    tasks.mkdir(parents=True)
    (tasks / f"{ticket}.md").write_text(
        f"# {ticket} — Zadanie\n\n> **Rola:** python-backend-developer\n> **Wymaga:** {requires}\n\n"
        f"## Cel\nCel {ticket}\n\n## Dozwolone ścieżki\n- `src/{ticket.lower()}\\.py`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(root), check=True)
    subprocess.run(["git", "commit", "-m", f"docs(tasks): {ticket}"], cwd=str(root), check=True, capture_output=True)
    return root


def test_agp137_get_task_cross_repo_overlay_from_db_repositories(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from src.scanner import scan_and_save

    repo_a = _agp137_git_repo(tmp_path / "repoA", "RA-001", "brak")
    repo_b = _agp137_git_repo(tmp_path / "repoB", "RB-002", "RA-001")
    db_file = tmp_path / "agentpulse.db"
    conn = open_db(db_file)
    init_schema(conn)
    scan_and_save(repo_a, conn)
    scan_and_save(repo_b, conn)
    conn.close()
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, repo_root=tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with caplog.at_level("WARNING"):
            details = _get_task_json(f"http://127.0.0.1:{server.server_address[1]}/api/tasks/repoB/RB-002")
    finally:
        server.shutdown()
        server.server_close()
    assert details["blocked_by_repo"] == {"RA-001": "repoA"} and details["is_blocked"] is True
    assert not any("Nie udało się wyznaczyć nakładki" in r.getMessage() for r in caplog.records)


def test_agp141_run_server_starts_herdr_runtime_in_background_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import src.herdr_supervisor as herdr_supervisor_mod
    import src.server as srv

    repo = tmp_path / "AgentPulse"
    (repo / ".git").mkdir(parents=True)
    config_file = tmp_path / "agentpulse.json"
    config_file.write_text(json.dumps({"host": "127.0.0.1", "repositories": [str(repo)], "discover_directories": []}), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    class FakeServer:
        server_address = ("127.0.0.1", 8765)

        def serve_forever(self) -> None:
            raise KeyboardInterrupt

        def server_close(self) -> None:
            return None

    starts: list[str] = []
    monkeypatch.setattr(srv, "create_server", lambda host, port, **kwargs: FakeServer())
    monkeypatch.setattr(herdr_supervisor_mod, "start_herdr_runtime_in_background", lambda: starts.append("started"))

    rc = srv.run_server(host="127.0.0.1", port=8765, db_path=tmp_path / "t.db", config_path=config_file, scan_interval=0)

    assert rc == 0
    assert starts == ["started"]


def test_agp135_background_scanner_sets_and_clears_is_scanning(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AGP-135: `BackgroundScanner.is_scanning` jest True w trakcie `scan_once` i czyszczone także po wyjątku."""
    import src.server as srv

    db_file = tmp_path / "scan.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()

    scanner = BackgroundScanner(db_path=db_file, target_repos=[], interval_seconds=60.0)
    assert scanner.is_scanning is False

    observed: list[bool] = []
    monkeypatch.setattr(srv, "scan_multiple_repositories", lambda repos, c: observed.append(scanner.is_scanning) or [])
    scanner.scan_once()
    assert observed == [True]
    assert scanner.is_scanning is False

    def boom(_repos: Any, _c: Any) -> list[dict[str, Any]]:
        observed.append(scanner.is_scanning)
        raise RuntimeError("symulowany błąd skanu")

    monkeypatch.setattr(srv, "scan_multiple_repositories", boom)
    scanner.scan_once()
    assert observed == [True, True]
    assert scanner.is_scanning is False


def test_agp045_launch_planner_forces_claude_interactive_and_filters_config_mode(
    test_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, planner = _launch_mocks(monkeypatch)
    (test_server["repo_path"] / "agentpulse.json").write_text(
        json.dumps(
            {
                "default_ai_tool": "agy",
                "default_model": "gemini-4-argon",
                "effort": "max",
                "interactive": False,
                "agent_mode": "agy-only-custom-mode",
            }
        ),
        encoding="utf-8",
    )

    status, data = _post_json(
        f"{test_server['url']}/api/tasks/AgentPulse/launch-planner",
        {"ticket": "AGP-045", "ai_tool": "agy", "model": "opus", "effort": "low", "interactive": False},
    )

    assert status == 200 and data["status"] == "ok"
    kw = planner.call_args.kwargs
    assert kw["ai_tool"] == "claude"
    assert kw["model"] == ""
    assert kw["effort"] == ""
    assert kw["interactive"] is True
    assert kw["mode"] == ""


def test_agp045_launch_planner_409_busy_and_503_unavailable_and_400_body_mode(
    test_server, monkeypatch: pytest.MonkeyPatch
) -> None:
    import src.server as srv
    from src.planner_launch import PlannerBusyError, PlannerTerminalUnavailableError

    url = f"{test_server['url']}/api/tasks/AgentPulse/launch-planner"
    status_400, data_400 = _post_json(url, {"ticket": "AGP-045", "mode": "nieistniejacy"})
    assert status_400 == 400 and data_400["reason"] == "invalid_mode"

    def _raise_busy(**kwargs: Any) -> dict[str, Any]:
        raise PlannerBusyError("Karta planner zajęta", saved_to="/workspace/secound-brain/docs/plans/.last_planner_prompt.md")

    monkeypatch.setattr(srv, "launch_planner_cli", _raise_busy)
    status_409, data_409 = _post_json(url, {"ticket": "AGP-045"})
    assert status_409 == 409
    assert data_409["status"] == "error" and data_409["reason"] == "planner_busy"
    assert data_409["saved_to"] == "/workspace/secound-brain/docs/plans/.last_planner_prompt.md"
    assert "Karta planner zajęta" in data_409["message"]

    def _raise_unavail(**kwargs: Any) -> dict[str, Any]:
        raise PlannerTerminalUnavailableError("Brak przestrzeni Supervisor")

    monkeypatch.setattr(srv, "launch_planner_cli", _raise_unavail)
    status_503, data_503 = _post_json(url, {"ticket": "AGP-045"})
    assert status_503 == 503
    assert data_503["status"] == "error" and data_503["reason"] == "terminal_unavailable"
    assert "Supervisor" in data_503["message"]


# --- AGP-166: POST budzi demona (Wyrocznia e), BackgroundScanner w idle (Wyrocznia f) ---


def _raw_http_post(
    port: int,
    path: str,
    body: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    import http.client

    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    req_headers = {"Host": f"127.0.0.1:{port}", "Content-Type": "application/json"}
    if headers:
        req_headers.update(headers)
    conn.request("POST", path, body=json.dumps(body).encode("utf-8"), headers=req_headers)
    resp = conn.getresponse()
    raw = resp.read().decode("utf-8")
    code = resp.status
    conn.close()
    return code, json.loads(raw)


def _start_daemon_http_server(tmp_path: Path, daemon: Any) -> tuple[Any, int, threading.Thread]:
    web_dir = tmp_path / "web"
    web_dir.mkdir(exist_ok=True)
    (web_dir / "index.html").write_text("<h1>Test</h1>\n", encoding="utf-8")
    db_file = tmp_path / "agp166.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=tmp_path, daemon=daemon)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1], thread


def test_agp166_e_post_wakes_daemon_and_guards_block_wake(tmp_path: Path) -> None:
    """Wyrocznia (e): przyjęty POST budzi demona raz; 401/403/415 i 409 `reload_pending` nie budzą; brak demona bez błędu."""
    from tests.conftest import TEST_INSTANCE_TOKEN

    class _SpyDaemon:
        def __init__(self) -> None:
            self.wake_calls = 0

        def wake(self) -> None:
            self.wake_calls += 1

        def reload_config(self) -> dict[str, Any]:
            return {}

    spy = _SpyDaemon()
    server, port, thread = _start_daemon_http_server(tmp_path, spy)
    auth_h = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}"}
    try:
        st1, _ = _raw_http_post(port, "/api/daemon/control", {"poll_interval_sec": 6}, headers=auth_h)
        st2, _ = _raw_http_post(port, "/api/config", {"scan_interval_seconds": 60}, headers=auth_h)
        assert st1 == 200 and st2 == 200 and spy.wake_calls == 2

        st_401, _ = _raw_http_post(port, "/api/daemon/control", {"poll_interval_sec": 6})
        st_403, _ = _raw_http_post(port, "/api/daemon/control", {"poll_interval_sec": 6}, headers={**auth_h, "Host": "evil.example"})
        st_415, _ = _raw_http_post(port, "/api/daemon/control", {"poll_interval_sec": 6}, headers={**auth_h, "Content-Type": "text/plain"})
        assert (st_401, st_403, st_415) == (401, 403, 415)
        assert spy.wake_calls == 2

        server.reload_pending = True
        st_409, d_409 = _raw_http_post(port, "/api/daemon/control", {"poll_interval_sec": 6}, headers=auth_h)
        assert st_409 == 409 and d_409["reason"] == "reload_pending"
        assert spy.wake_calls == 2

        server.reload_pending = False
        server.daemon = None
        st_no_daemon, _ = _raw_http_post(port, "/api/daemon/control", {"poll_interval_sec": 6}, headers=auth_h)
        assert st_no_daemon == 200
    finally:
        server.shutdown()
        thread.join(timeout=3.0)
        server.server_close()


def test_agp166_e_live_status_after_wake_and_control_persists_idle_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wyrocznia (e): `wake()` od razu zmienia `activity_mode` na żywo; POST zapisuje i ogranicza pola."""
    from datetime import datetime, timezone
    from src.daemon import TaskDaemon, load_daemon_control, save_daemon_control
    from tests.conftest import TEST_INSTANCE_TOKEN

    now = [0.0]
    ctrl = tmp_path / ".apcfg" / "daemon_control.json"
    ctrl.parent.mkdir(parents=True, exist_ok=True)
    save_daemon_control({"mode": "manual", "poll_interval_sec": 5, "idle_poll_interval_sec": 30, "idle_after_sec": 120}, ctrl)
    daemon = TaskDaemon(target_repos=[tmp_path], control_file=ctrl, dry_run=True, clock=lambda: now[0])

    now[0] = 200.0
    monkeypatch.setattr("src.daemon.scan_tasks", lambda _p: [])
    assert daemon.tick()["activity_mode"] == "idle"

    server, port, thread = _start_daemon_http_server(tmp_path, daemon)
    auth_h = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}"}
    try:
        before_wake = datetime.now(timezone.utc).replace(microsecond=0)
        daemon.wake()
        after_wake = datetime.now(timezone.utc)
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/daemon/status") as resp:
            live = json.loads(resp.read().decode("utf-8"))
        assert live["activity_mode"] == "active"
        wake_ts = datetime.fromisoformat(live["last_activity_at"].replace("Z", "+00:00"))
        assert before_wake <= wake_ts <= after_wake

        st, _ = _raw_http_post(port, "/api/daemon/control", {"idle_poll_interval_sec": 45, "idle_after_sec": 300}, headers=auth_h)
        assert st == 200
        saved = load_daemon_control(ctrl)
        assert saved["idle_poll_interval_sec"] == 45 and saved["idle_after_sec"] == 300
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/daemon/status") as resp:
            after = json.loads(resp.read().decode("utf-8"))
        assert after["idle_poll_interval_sec"] == 45 and after["idle_after_sec"] == 300
        assert after["activity_mode"] == "active" and str(after["last_activity_at"]).endswith("Z")
    finally:
        server.shutdown()
        thread.join(timeout=3.0)
        server.server_close()


def test_agp166_f_background_scanner_skips_unchanged_repos_in_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wyrocznia (f): w `idle` bez zmian i < 600 s skaner pomija repo, `prune` dostaje pełną listę; zmiana / >= 600 s / `active` ⇒ pełny skan."""
    import src.server as srv

    db_file = tmp_path / "bg_idle.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    repo_a, repo_b = tmp_path / "RepoA", tmp_path / "RepoB"
    (repo_a / ".git").mkdir(parents=True)
    (repo_b / ".git").mkdir(parents=True)

    now, mode = [1000.0], ["idle"]
    fps = {repo_a.resolve(): "fp-a-1", repo_b.resolve(): "fp-b-1"}
    scanned, pruned = [], []
    monkeypatch.setattr(srv, "compute_repo_fingerprint", lambda p: fps[Path(p).resolve()])
    monkeypatch.setattr(srv, "scan_multiple_repositories", lambda repos, _c: scanned.append(list(repos)) or [])
    monkeypatch.setattr(srv, "prune_unmonitored_repositories", lambda _c, repos: pruned.append(list(repos)) or [])

    scanner = BackgroundScanner(db_path=db_file, target_repos=[repo_a, repo_b], interval_seconds=60.0, activity_mode_provider=lambda: mode[0])
    scanner._clock = lambda: now[0]

    scanner.scan_once()
    assert scanned == [[repo_a, repo_b]] and pruned[-1] == [repo_a, repo_b]
    now[0] = 1100.0
    scanner.scan_once()
    assert len(scanned) == 1 and pruned[-1] == [repo_a, repo_b]
    now[0] = 1150.0
    fps[repo_b.resolve()] = "fp-b-2"
    scanner.scan_once()
    assert scanned[-1] == [repo_b] and pruned[-1] == [repo_a, repo_b]
    now[0] = 1600.0
    scanner.scan_once()
    assert scanned[-1] == [repo_a] and pruned[-1] == [repo_a, repo_b]
    mode[0] = "active"
    now[0] = 1610.0
    scanner.scan_once()
    assert scanned[-1] == [repo_a, repo_b]
