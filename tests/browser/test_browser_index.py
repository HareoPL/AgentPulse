"""Dymne testy przeglądarkowe ekranu głównego (web/index.html) w Playwright (AGP-119)."""
from __future__ import annotations

from typing import Any

from playwright.sync_api import expect

from src.__version__ import __version__
from tests.browser.conftest import ServerCallCounter


def test_browser_index_page(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> None:
    base_url, server_counter = browser_server
    page = browser_context.new_page()

    console_errors: list[str] = []
    page_errors: list[str] = []

    def on_console(msg: Any) -> None:
        if msg.type == "error":
            console_errors.append(msg.text)

    def on_page_error(err: Any) -> None:
        page_errors.append(str(err))

    page.on("console", on_console)
    page.on("pageerror", on_page_error)

    response = page.goto(f"{base_url}/index.html")
    assert response is not None
    assert response.status == 200

    page.wait_for_load_state("networkidle")

    # Kluczowe elementy widoku
    app_version = page.locator("#app-version")
    expect(app_version).to_be_visible()
    expect(app_version).to_contain_text(__version__)

    repos_tbody = page.locator("#repos-tbody")
    expect(repos_tbody).to_be_visible()
    expect(repos_tbody).to_contain_text("ProbaRepo")

    tasks_container = page.locator("#tasks-accordion-container")
    expect(tasks_container).to_be_visible()

    # Stan startowy zakładek (brak produktów -> aktywny infra, ukryty scrum)
    tab_infra = page.locator("#tab-view-infra")
    tab_scrum = page.locator("#tab-view-scrum")
    expect(tab_infra).to_be_visible()
    expect(tab_scrum).to_be_hidden()

    # Przełączenie na scrum
    btn_scrum = page.locator("#tab-btn-scrum")
    btn_scrum.click()
    expect(tab_scrum).to_be_visible()
    expect(tab_infra).to_be_hidden()

    # Przełączenie z powrotem na infra
    btn_infra = page.locator("#tab-btn-infra")
    btn_infra.click()
    expect(tab_infra).to_be_visible()
    expect(tab_scrum).to_be_hidden()

    # Brak błędów konsoli i wyjątków strony
    assert console_errors == [], f"Wystąpiły błędy konsoli: {console_errors}"
    assert page_errors == [], f"Wystąpiły błędy strony: {page_errors}"

    # Izolacja serwera: brak nieoczekiwanych żądań modyfikujących
    assert server_counter.count == 0, f"Żądania dotarły do blokowanych endpointów: {server_counter.intercepted_calls}"
