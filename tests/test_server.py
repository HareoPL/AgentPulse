"""Testy jednostkowe i integracyjne serwera HTTP REST (src/server.py).

Weryfikuje:
- Dostępność i poprawność endpointu GET /api/pulse,
- Zgodność zwracanego payloadu JSON ze schematem kontraktu (contracts/pulse-api.schema.json),
- Poprawność nagłówków Content-Type oraz obsługę CORS,
- Serwowanie plików statycznych z katalogu web/ oraz obsługę błędów 404.
"""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from src.__version__ import __version__
from src.db import init_schema, open_db, save_repository_scan
from src.server import create_server
from tests.contract.test_pulse_contract import validate_pulse_response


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

    web_dir = tmp_path / "web"
    web_dir.mkdir(parents=True, exist_ok=True)
    (web_dir / "index.html").write_text("<h1>AgentPulse Test</h1>", encoding="utf-8")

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
    yield {"url": base_url, "web_dir": web_dir}

    server.shutdown()
    server.server_close()


def test_server_get_pulse_status_code_and_headers(test_server):
    """Weryfikuje kod 200, Content-Type application/json oraz nagłówki CORS."""
    url = f"{test_server['url']}/api/pulse"
    req = urllib.request.Request(url)

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200
        content_type = resp.headers.get("Content-Type", "")
        assert "application/json" in content_type
        assert resp.headers.get("Access-Control-Allow-Origin") == "*"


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
    """Weryfikuje zapytanie OPTIONS (CORS preflight)."""
    url = f"{test_server['url']}/api/pulse"
    req = urllib.request.Request(url, method="OPTIONS")

    with urllib.request.urlopen(req) as resp:
        assert resp.status == 204
        assert resp.headers.get("Access-Control-Allow-Origin") == "*"
        assert "GET" in resp.headers.get("Access-Control-Allow-Methods", "")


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
