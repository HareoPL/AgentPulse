"""AGP-190: pliki `web/` z `Cache-Control: no-cache`, REST bez zmian (RFC 9111 § 5.2.2.4)."""
from __future__ import annotations

import http.client
import threading
from collections.abc import Generator
from pathlib import Path

import pytest

from tests.conftest import TEST_INSTANCE_TOKEN
from src.db import init_schema, open_db
from src.server import create_server


@pytest.fixture
def host_port(tmp_path: Path) -> Generator[tuple[str, int], None, None]:
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    for name in ("index.html", "app.js", "terminal.html"):
        (web_dir / name).write_text(f"/* {name} */", encoding="utf-8")
    db_file = tmp_path / "cache.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield "127.0.0.1", server.server_address[1]
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _get(host_port: tuple[str, int], path: str, extra: dict[str, str] | None = None) -> http.client.HTTPResponse:
    conn = http.client.HTTPConnection(*host_port, timeout=10)
    headers = {"Authorization": f"Bearer {TEST_INSTANCE_TOKEN}", **(extra or {})}
    conn.request("GET", path, headers=headers)
    response = conn.getresponse()
    response.read()
    conn.close()
    return response


def test_static_file_200_has_single_no_cache(host_port):
    response = _get(host_port, "/app.js")
    assert response.status == 200
    assert response.headers.get_all("Cache-Control") == ["no-cache"]
    assert response.headers.get("Last-Modified")


def test_static_file_304_has_single_no_cache(host_port):
    last_modified = _get(host_port, "/app.js").headers.get("Last-Modified")
    response = _get(host_port, "/app.js", {"If-Modified-Since": last_modified})
    assert response.status == 304
    assert response.headers.get_all("Cache-Control") == ["no-cache"]


@pytest.mark.parametrize("path", ["/", "/terminal"])
def test_pages_have_single_no_cache(host_port, path):
    response = _get(host_port, path)
    assert response.status == 200
    assert response.headers.get_all("Cache-Control") == ["no-cache"]


def test_rest_responses_unchanged_after_static_request(host_port):
    _get(host_port, "/app.js")
    assert _get(host_port, "/api/pulse").headers.get_all("Cache-Control") == ["no-cache"]
    assert _get(host_port, "/api/config").headers.get_all("Cache-Control") is None
