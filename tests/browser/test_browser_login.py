"""Test przeglądarkowy logowania sekretem instancji i powrotu do logowania po 401 (D-19, AGP-104).

Kontekst bez cookie sesji (`new_isolated_context`) z tymi samymi trasami co `browser_context`; jedyny wyjątek
strażników to `POST /api/session`. Wyrocznia: punkt 6 płotu AGP-104 i kryterium (f).
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from tests.browser.conftest import ServerCallCounter, new_isolated_context

# Etap przed zalogowaniem: dozwolone wyłącznie błędy konsoli z kodem 401 — „Failed to load resource: … status of 401”
# przeglądarki (`fetch` strony głównej, zły sekret) i komunikaty GUI o odpowiedzi „HTTP 401” (np. pobieranie modeli).
UNAUTHORIZED_CONSOLE_ERROR = re.compile(r"(status of 401 \(Unauthorized\)|HTTP 401)")
WRONG_SECRET = "zly-sekret-fikcyjny"


class PageWatcher:
    """Błędy konsoli i wyjątki strony z możliwością wyczyszczenia po etapie z dozwolonymi 401."""

    def __init__(self, page: Any) -> None:
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        page.on("console", lambda msg: self.console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("pageerror", lambda err: self.page_errors.append(str(err)))

    def take_unauthorized_stage(self) -> list[str]:
        errors, self.console_errors = self.console_errors, []
        assert all(UNAUTHORIZED_CONSOLE_ERROR.search(e) for e in errors), f"błędy inne niż 401: {errors}"
        assert self.page_errors == [], f"wyjątki strony przed logowaniem: {self.page_errors}"
        return errors


def _submit_secret(page: Any, secret: str) -> None:
    page.fill("#login-token", secret)
    page.click("#login-submit")


def _with_login_page(session_browser: Any, scenario: Callable[[Any, PageWatcher], None]) -> None:
    context = new_isolated_context(session_browser)
    try:
        page = context.new_page()
        scenario(page, PageWatcher(page))
    finally:
        context.close()


def test_browser_login_redirects_and_loads_dashboard(
    session_browser: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
    _test_instance_session: str,
) -> None:
    base_url, server_counter = browser_server

    def scenario(page: Any, watcher: PageWatcher) -> None:
        page.goto(f"{base_url}/")
        page.wait_for_url(f"{base_url}/login.html?next=%2F")
        expect_api(page.locator("#login-token")).to_be_visible()

        _submit_secret(page, WRONG_SECRET)
        expect_api(page.locator("#login-message")).to_contain_text("Niepoprawny sekret")
        assert page.url == f"{base_url}/login.html?next=%2F"
        assert watcher.take_unauthorized_stage(), "oczekiwano błędów konsoli 401 przed zalogowaniem"

        _submit_secret(page, _test_instance_session)
        page.wait_for_url(f"{base_url}/")
        page.wait_for_load_state("networkidle")
        expect_api(page.locator("#repos-tbody")).to_contain_text("ProbaRepo")

        assert server_counter.count == 0, f"Żądania dotarły do blokowanych endpointów: {server_counter.intercepted_calls}"
        assert watcher.console_errors == [], f"Wystąpiły błędy konsoli: {watcher.console_errors}"
        assert watcher.page_errors == [], f"Wystąpiły błędy strony: {watcher.page_errors}"

    _with_login_page(session_browser, scenario)


def test_browser_login_next_only_relative_path(
    session_browser: Any,
    browser_server: tuple[str, ServerCallCounter],
    _test_instance_session: str,
) -> None:
    base_url, server_counter = browser_server
    cases = (
        ("%2F%2Fevil.example%2Fx", f"{base_url}/"),
        ("%2F%5Cevil.example", f"{base_url}/"),
        ("https%3A%2F%2Fevil.example", f"{base_url}/"),
        ("%2F%09%2Fevil.example", f"{base_url}/"),
        ("%2Fterminal.html%3Fx%3D1", f"{base_url}/terminal.html?x=1"),
    )

    def scenario(page: Any, watcher: PageWatcher) -> None:
        for raw_next, expected in cases:
            page.goto(f"{base_url}/login.html?next={raw_next}")
            _submit_secret(page, _test_instance_session)
            page.wait_for_url(expected)
            page.wait_for_load_state("networkidle")
        assert server_counter.count == 0, server_counter.intercepted_calls
        assert watcher.page_errors == [], watcher.page_errors

    _with_login_page(session_browser, scenario)
