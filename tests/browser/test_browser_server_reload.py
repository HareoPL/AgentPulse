"""Testy przeglądarkowe Playwright dla przeładowania serwera i banera restartów (AGP-161, Wyrocznia e)."""
from __future__ import annotations

import json
import re
from typing import Any

from tests.browser.conftest import ServerCallCounter

BROWSER_HTTP_ERROR_RE = {
    409: re.compile(r"status of 409"),
    503: re.compile(r"status of 503"),
}


def _attach_watchers(page: Any) -> tuple[list[str], list[str]]:
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    return console_errors, page_errors


def _json_fulfill(route: Any, status: int, body: dict[str, Any]) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def _base_restarts(**overrides: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "status": "ok",
        "started_at": "2026-11-26T10:00:00Z",
        "pid": 1001,
        "restarts": [],
        "src_changed": False,
        "src_tree_at_start": "aaa111",
        "src_tree_now": "aaa111",
        "acknowledged_ts": None,
    }
    data.update(overrides)
    return data


def test_e1_src_changed_highlights_reload_button_and_shows_banner(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """Scenariusz 1: `src_changed: true` wyróżnia `#btn-header-reload` i pokazuje `#server-src-changed-banner`."""
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    console_errors, page_errors = _attach_watchers(page)

    page.route(
        "**/api/server/restarts",
        lambda route: _json_fulfill(route, 200, _base_restarts(src_changed=True, src_tree_now="bbb222")),
    )
    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")

    reload_btn = page.locator("#btn-header-reload")
    src_banner = page.locator("#server-src-changed-banner")
    expect_api(reload_btn).to_be_visible()
    expect_api(reload_btn).to_have_class(re.compile(r"\bbtn-reload-needed\b"))
    expect_api(src_banner).to_be_visible()
    expect_api(src_banner).to_contain_text("src/")
    expect_api(page.locator("#server-restarts-banner")).to_be_hidden()

    assert server_counter.count == 0, server_counter.intercepted_calls
    assert console_errors == [], console_errors
    assert page_errors == [], page_errors


def test_e2_reload_409_busy_shows_reasons_and_unlocks_button(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """Scenariusz 2: `409 server_busy` pokazuje przyczyny w `#server-reload-feedback` i odblokowuje przycisk."""
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    console_errors, page_errors = _attach_watchers(page)

    page.route("**/api/server/restarts", lambda route: _json_fulfill(route, 200, _base_restarts()))
    page.route(
        "**/api/server/reload",
        lambda route: _json_fulfill(
            route,
            409,
            {
                "status": "error",
                "reason": "server_busy",
                "message": "Nie można przeładować serwera — w toku: odbiór AgentPulse/AGP-161, weryfikacja QA.",
                "busy": [
                    {"kind": "signoff", "repo": "AgentPulse", "ticket": "AGP-161"},
                    {"kind": "qa"},
                ],
            },
        ),
    )

    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")

    page.once("dialog", lambda dialog: dialog.accept())
    page.click("#btn-header-reload")

    feedback = page.locator("#server-reload-feedback")
    expect_api(feedback).to_be_visible()
    expect_api(feedback).to_contain_text("odbiór AgentPulse/AGP-161")
    expect_api(feedback).to_contain_text("weryfikacja QA")
    expect_api(page.locator("#btn-header-reload")).to_be_enabled()

    feedback.locator(".server-reload-close").click()
    expect_api(feedback).to_be_hidden()

    assert server_counter.count == 0, server_counter.intercepted_calls
    assert page_errors == [], page_errors
    assert all(BROWSER_HTTP_ERROR_RE[409].search(e) for e in console_errors), console_errors


def test_e3_reload_202_and_new_pid_finishes_cleanly(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """Scenariusz 3: `202` + zmiana `pid` na kolejnym `/api/server/restarts` kończy cykl bez błędów."""
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    console_errors, page_errors = _attach_watchers(page)
    state = {"reloaded": False}

    def handle_restarts(route: Any) -> None:
        if state["reloaded"]:
            _json_fulfill(route, 200, _base_restarts(pid=2002, started_at="2026-11-26T10:02:00Z", src_changed=False))
        else:
            _json_fulfill(route, 200, _base_restarts(pid=1001, started_at="2026-11-26T10:00:00Z", src_changed=True))

    def handle_reload(route: Any) -> None:
        state["reloaded"] = True
        _json_fulfill(route, 202, {"status": "ok", "reload": "scheduled"})

    page.route("**/api/server/restarts", handle_restarts)
    page.route("**/api/server/reload", handle_reload)

    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")
    expect_api(page.locator("#server-src-changed-banner")).to_be_visible()

    page.once("dialog", lambda dialog: dialog.accept())
    page.click("#btn-header-reload")

    expect_api(page.locator("#server-src-changed-banner")).to_be_hidden(timeout=5000)
    expect_api(page.locator("#btn-header-reload")).to_be_enabled()
    expect_api(page.locator("#server-reload-feedback")).to_be_hidden()

    assert server_counter.count == 0, server_counter.intercepted_calls
    assert console_errors == [], console_errors
    assert page_errors == [], page_errors


def test_e4_restarts_banner_xss_safe_and_ack_hides_banner(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """Scenariusz 4: literalny tekst z ładunkiem XSS (brak `<img>` i wykonania) + kliknięcie `✓ Potwierdź` ukrywa baner."""
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    console_errors, page_errors = _attach_watchers(page)
    xss_payload = "<img src=x onerror=window.__agp161Xss=1>"
    latest_ts = "2026-11-26T09:59:58Z"
    captured_ack: list[dict[str, Any]] = []

    def handle_restarts(route: Any) -> None:
        ack_ts = captured_ack[-1]["acknowledged_ts"] if captured_ack else None
        _json_fulfill(
            route,
            200,
            _base_restarts(
                acknowledged_ts=ack_ts,
                restarts=[
                    {
                        "ts": latest_ts,
                        "kind": "exit",
                        "rc": 1,
                        "ran_s": 42.0,
                        "attempts": 0,
                        "error": xss_payload,
                    }
                ],
            ),
        )

    def handle_ack(route: Any) -> None:
        body = json.loads(route.request.post_data or "{}")
        captured_ack.append(body)
        _json_fulfill(route, 200, {"status": "ok", "acknowledged_ts": body.get("acknowledged_ts", latest_ts)})

    page.route("**/api/server/restarts/ack", handle_ack)
    page.route("**/api/server/restarts", handle_restarts)

    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")

    banner = page.locator("#server-restarts-banner")
    expect_api(banner).to_be_visible()
    expect_api(banner).to_contain_text(xss_payload)
    assert banner.locator("img").count() == 0, "XSS: w banerze powstał element <img>"
    assert page.evaluate("Boolean(window.__agp161Xss)") is False

    banner.locator(".btn-ack-restarts").click()
    expect_api(banner).to_be_hidden()
    assert captured_ack == [{"acknowledged_ts": latest_ts}]

    assert server_counter.count == 0, server_counter.intercepted_calls
    assert console_errors == [], console_errors
    assert page_errors == [], page_errors


def test_e5_server_down_503_shows_emergency_banner_and_keeps_status_badge(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """Scenariusz 5: `503 server_down` pokazuje komunikat awaryjny bez „Potwierdź”, a `#system-status` = `SERWER NIE WSTAJE`."""
    base_url, server_counter = browser_server
    page = browser_context.new_page()
    console_errors, page_errors = _attach_watchers(page)

    down_payload = {
        "status": "server_down",
        "since": "2026-11-26T10:00:00Z",
        "attempts": 5,
        "error": "SyntaxError w src/server.py:123",
    }
    page.route("**/api/pulse", lambda route: _json_fulfill(route, 503, down_payload))
    page.route("**/api/server/restarts", lambda route: _json_fulfill(route, 503, down_payload))

    page.goto(f"{base_url}/index.html")
    page.wait_for_load_state("networkidle")

    banner = page.locator("#server-restarts-banner")
    status_badge = page.locator("#system-status")
    expect_api(banner).to_be_visible()
    expect_api(banner).to_contain_text("Serwer AgentPulse nie wstaje")
    expect_api(banner).to_contain_text("SyntaxError w src/server.py:123")
    expect_api(banner).to_contain_text("Herdr i workerzy")
    assert banner.locator(".btn-ack-restarts").count() == 0
    expect_api(status_badge).to_have_text("SERWER NIE WSTAJE")

    # Ręczne „Odśwież” przy 503 server_down nie może nadpisać `#system-status` przez „Błąd połączenia”.
    page.click("#refresh-btn")
    expect_api(status_badge).to_have_text("SERWER NIE WSTAJE")
    expect_api(page.locator("#refresh-btn")).to_be_enabled()

    assert server_counter.count == 0, server_counter.intercepted_calls
    assert page_errors == [], page_errors
    assert all(BROWSER_HTTP_ERROR_RE[503].search(e) for e in console_errors), console_errors
