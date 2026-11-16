"""Dymne testy przeglądarkowe Web Terminala (web/terminal.html) w Playwright (AGP-119)."""
from __future__ import annotations

from typing import Any

from tests.browser.conftest import ServerCallCounter


def test_browser_terminal_page(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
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

    response = page.goto(f"{base_url}/terminal.html")
    assert response is not None
    assert response.status == 200

    page.wait_for_load_state("networkidle")

    # Kluczowe elementy widoku Web Terminala
    terminal_container = page.locator("#terminal-container")
    expect_api(terminal_container).to_be_visible()

    agent_tabs = page.locator("#agent-tabs-list")
    expect_api(agent_tabs).to_be_visible()

    ws_indicator = page.locator("#terminal-ws-indicator")
    expect_api(ws_indicator).to_be_visible()

    status_label = page.locator("#status-label")
    expect_api(status_label).to_be_visible()

    # Izolacja serwera: weryfikacja licznika zablokowanych żądań przed sprawdzeniem konsoli
    assert server_counter.count == 0, f"Żądania dotarły do blokowanych endpointów: {server_counter.intercepted_calls}"

    # Brak błędów konsoli i wyjątków strony
    assert console_errors == [], f"Wystąpiły błędy konsoli: {console_errors}"
    assert page_errors == [], f"Wystąpiły błędy strony: {page_errors}"
