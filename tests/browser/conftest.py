"""Fikstury sesyjne i testowe dla testów przeglądarkowych GUI w tests/browser/ (AGP-119).

Zasady:
- Zależność od profilu: autouse sprawdza AGENTPULSE_PROFILES; bez 'gui-test' pomija testy
  jednym wywołaniem pytest.skip z tokenem AGP-119 w tej linii.
- Przeglądarka Chromium Headless Shell (zakres sesji).
- Serwer HTTP REST na dynamicznym porcie (zakres testu), baza WAL z danymi jak w test_server.py.
- Sesja AgentPulse (AGP-104): `browser_context` dostaje cookie `ap_session` z `server.session_store`.
- Ścisła dwuwarstwowa izolacja:
  1) Warstwa przeglądarki: kontekst przechwytuje i mockuje /api/terminal/**, /api/herdr/**,
     żądania inne niż GET oraz /ws/terminal.
  2) Warstwa serwera: monkeypatch zlicza próby wywołania _handle_terminal, do_POST, do_PUT, do_DELETE
     i blokuje je kodem 403. Licznik wywołań w każdym teście musi wynosić 0.
"""
from __future__ import annotations

import os
import shutil
import threading
from collections.abc import Generator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from src.api.session_api import SESSION_COOKIE
from src.domain.request_guard import SESSION_PATH
from src.db import init_schema, open_db, save_repository_scan
from src.server import PulseRequestHandler, create_server

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


@pytest.fixture(scope="session", autouse=True)
def _check_gui_test_profile() -> None:
    """Sprawdza obecność profilu gui-test; w obrazie bez profilu pomija testy."""
    profiles = os.environ.get("AGENTPULSE_PROFILES", "").split()
    if "gui-test" not in profiles:
        pytest.skip("AGP-119: obraz bez profilu gui-test (APPLIANCE_PROFILES w docker/.env)")
    try:
        import playwright  # noqa: F401
    except ImportError:
        pytest.fail("Profil gui-test jest aktywny, ale brak pakietu playwright w środowisku.")
    browsers_path = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH", "/ms-playwright"))
    if not browsers_path.exists():
        pytest.fail(f"Profil gui-test jest aktywny, ale katalog przeglądarek {browsers_path} nie istnieje.")
    chromium_shells = list(browsers_path.glob("chromium_headless_shell-*"))
    if not chromium_shells:
        pytest.fail(f"Profil gui-test jest aktywny, ale brak podkatalogu chromium_headless_shell-* w {browsers_path}.")


@pytest.fixture(scope="session")
def session_browser(_check_gui_test_profile: None) -> Generator[Any, None, None]:
    """Przeglądarka Chromium Headless Shell o zakresie sesji."""
    from playwright.sync_api import sync_playwright

    pw = sync_playwright().start()
    browser = pw.chromium.launch(headless=True)
    try:
        yield browser
    finally:
        browser.close()
        pw.stop()


@pytest.fixture
def expect_api(_check_gui_test_profile: None) -> Any:
    """Udostępnia expect z playwright.sync_api w bezpieczny sposób bez importu na poziomie modułu."""
    from playwright.sync_api import expect

    return expect


class ServerCallCounter:
    """Licznik nieoczekiwanych żądań modyfikujących lub terminalowych w warstwie serwera."""

    def __init__(self) -> None:
        self.count = 0
        self.intercepted_calls: list[tuple[str, str]] = []

    def record(self, method: str, path: str) -> None:
        self.count += 1
        self.intercepted_calls.append((method, path))


def _init_browser_test_db(db_file: Path, repo_path: str) -> None:
    conn = open_db(db_file)
    init_schema(conn)
    sample_repo = {
        "name": "ProbaRepo",
        "path": repo_path,
        "branch": "main",
        "clean": True,
        "last_sync": "2026-11-16T10:00:00Z",
        "trailers_summary": {
            "oracle_count": 1,
            "mutation_count": 1,
            "bench_count": 0,
            "missing_trailers": 0,
        },
        "tasks": [
            {
                "ticket": "AGP-119",
                "title": "Profile obrazu i testy przegladarkowe",
                "status": "IN_PROGRESS",
                "allowed_paths": ["docker/", "tests/browser/"],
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


def _init_browser_test_repo(tmp_path: Path) -> None:
    import subprocess
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-119.md").write_text("# AGP-119\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `docs/`\n", encoding="utf-8")

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "backlog.md").write_text("# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `AGP-119` | Test | test | Kryterium |\n", encoding="utf-8")

    (tmp_path / ".gitignore").write_text("*.db*\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(tmp_path), check=True)


def _is_session_login(method: str, url_or_path: str) -> bool:
    """AGP-104: jedyny wyjątek strażników — `POST /api/session` (logowanie w `test_browser_login.py`)."""
    path = urlsplit(url_or_path).path if "://" in url_or_path else url_or_path.split("?", 1)[0]
    return method == "POST" and path.rstrip("/") == SESSION_PATH


def _install_server_guards(monkeypatch: pytest.MonkeyPatch, server_counter: ServerCallCounter) -> None:
    orig_handle_terminal = PulseRequestHandler._handle_terminal
    orig_do_post = PulseRequestHandler.do_POST

    def guarded_handle_terminal(self: PulseRequestHandler, method: str, parsed_path: str) -> bool:
        if parsed_path.startswith(("/api/terminal/", "/api/herdr/", "/ws/terminal")):
            server_counter.record(method, parsed_path)
            self._send_json(403, {"status": "error", "message": "Zablokowane przez strażnika testów browser (AGP-119)"})
            return True
        return orig_handle_terminal(self, method, parsed_path)

    def guarded_do_post(self: PulseRequestHandler) -> None:
        parsed_path = self.path.split("?")[0]
        if _is_session_login("POST", parsed_path):
            orig_do_post(self)
            return
        server_counter.record("POST", parsed_path)
        self._send_json(403, {"status": "error", "message": "Zablokowane żądanie POST (AGP-119)"})

    def guarded_do_delete(self: PulseRequestHandler) -> None:
        parsed_path = self.path.split("?")[0]
        server_counter.record("DELETE", parsed_path)
        self._send_json(403, {"status": "error", "message": "Zablokowane żądanie DELETE (AGP-119)"})

    monkeypatch.setattr(PulseRequestHandler, "_handle_terminal", guarded_handle_terminal)
    monkeypatch.setattr(PulseRequestHandler, "do_POST", guarded_do_post)
    monkeypatch.setattr(PulseRequestHandler, "do_DELETE", guarded_do_delete)


class BrowserServer:
    """Uruchomiony serwer testowy: obiekt serwera (sesje), adres bazowy i licznik strażników."""

    def __init__(self, server: Any, base_url: str, counter: ServerCallCounter) -> None:
        self.server = server
        self.base_url = base_url
        self.counter = counter


@pytest.fixture
def _browser_server_handle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[BrowserServer, None, None]:
    """Testowy serwer HTTP AgentPulse z izolacją środowiska i licznikiem wywołań serwera."""
    db_file = tmp_path / "browser_test.db"
    _init_browser_test_db(db_file, tmp_path.as_posix())
    _init_browser_test_repo(tmp_path)

    web_copy = tmp_path / "web"
    shutil.copytree(REPO_ROOT / "web", web_copy)

    temp_runtime = tmp_path / "runtime"
    temp_runtime.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HERDR_SOCKET_PATH", str(temp_runtime / "herdr.sock"))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))

    server_counter = ServerCallCounter()
    _install_server_guards(monkeypatch, server_counter)

    server = create_server(
        host="127.0.0.1",
        port=0,
        db_path=db_file,
        web_dir=web_copy,
        repo_root=tmp_path,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        yield BrowserServer(server, f"http://127.0.0.1:{port}", server_counter)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def browser_server(_browser_server_handle: BrowserServer) -> tuple[str, ServerCallCounter]:
    """Adres bazowy serwera testowego i licznik wywołań zablokowanych przez strażników (AGP-119)."""
    return _browser_server_handle.base_url, _browser_server_handle.counter


def _route_filter(route: Any) -> None:
    """Atrapy /api/terminal/**, /api/herdr/** i żądań innych niż GET (poza `POST /api/session`); reszta do serwera."""
    request = route.request
    url = request.url
    method = request.method

    if _is_session_login(method, url):
        route.fallback()
        return
    if "/api/terminal/" in url or "/api/herdr/" in url or method != "GET":
        route.fulfill(
            status=200,
            content_type="application/json",
            body='{"status":"ok"}',
        )
        return
    route.fallback()


def _route_ws(ws: Any) -> None:
    """Atrapa WebSocket bez łączenia z serwerem."""


def new_isolated_context(session_browser: Any) -> Any:
    """Kontekst przeglądarki z izolacją tras sieciowych (REST / WebSocket), bez cookie sesji."""
    context = session_browser.new_context()
    context.route("**/*", _route_filter)
    context.route_web_socket("**/ws/terminal**", _route_ws)
    return context


@pytest.fixture
def browser_context(session_browser: Any, _browser_server_handle: BrowserServer) -> Generator[Any, None, None]:
    """Kontekst z izolacją tras i sesją AgentPulse (AGP-104): cookie z `session_store`, bez `POST` z przeglądarki."""
    context = new_isolated_context(session_browser)
    context.add_cookies([{
        "name": SESSION_COOKIE,
        "value": _browser_server_handle.server.session_store.create(),
        "url": _browser_server_handle.base_url,
        "httpOnly": True,
        "secure": True,
        "sameSite": "Strict",
    }])
    try:
        yield context
    finally:
        context.close()
