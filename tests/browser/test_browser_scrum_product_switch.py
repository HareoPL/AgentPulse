"""Testy przeglądarkowe AGP-227: przełączanie produktu w tablicy „Produkty & Scrum” po odpowiedzi `304`.

`GET /api/products` i `GET /api/products/<id>` podaje atrapa Playwright (`page.route`) o kształcie odpowiedzi
`src/product_api.py`: szczegóły produktu zwracają `200` z `ETag` bez `If-None-Match`, a `304` przy pasującym
`If-None-Match` (jak `send_json_response_with_etag`). Opóźnienie odpowiedzi produktu B: handler zatrzymuje obiekt
`route`, a ciało testu wywołuje `route.fulfill` po wyrenderowaniu C. Zakończenie `res.json()` w stronie liczy
`__apJsonDone` z `add_init_script` — bez `sleep`.
"""
from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import unquote, urlsplit

from tests.browser.conftest import ServerCallCounter

INIT_SCRIPT = """
window.__apJsonDone = 0;
const __apJson = Response.prototype.json;
Response.prototype.json = function () {
  return __apJson.call(this).finally(() => { window.__apJsonDone += 1; });
};
try { localStorage.setItem('agentpulse_active_tab', 'scrum'); } catch (e) { console.warn(e); }
"""
PRODUCTS = {
    "alpha": ("Produkt Alfa", ["S-A1", "S-A2"]),
    "beta": ("Produkt Beta", ["S-B1"]),
    "gamma": ("Produkt Gamma", ["S-G1", "S-G2"]),
}
DETAIL_RE = re.compile(r"/api/products/([^/?]+)$")
BOARD_SNAPSHOT_JS = """() => [
  document.querySelector('#scrum-product-select option:checked').textContent.trim(),
  document.querySelector('.sprint-banner-id').textContent.trim(),
]"""


def _sprint(sprint_id: str, state: str, product_title: str) -> dict[str, Any]:
    return {"id": sprint_id, "goal": f"Cel {sprint_id} ({product_title})", "start": "2026-12-01", "end": "2026-12-14",
            "state": state, "done": 0, "total": 0, "items": []}


def _detail(product_id: str) -> dict[str, Any]:
    title, sprint_ids = PRODUCTS[product_id]
    sprints = [_sprint(sid, "active" if i == 0 else "planned", title) for i, sid in enumerate(sprint_ids)]
    return {"status": "ok", "product": {
        "id": product_id, "title": title, "layout": "flat", "root": None, "valid": True, "repos": [],
        "contracts": [], "epics": [], "sprints": sprints, "outside_sprint": [], "warnings": [],
    }}


def _products_list() -> dict[str, Any]:
    return {"status": "ok", "products": [
        {"id": pid, "title": title, "valid": True, "repos_count": 0, "active_sprint": sprint_ids[0], "warnings": []}
        for pid, (title, sprint_ids) in PRODUCTS.items()
    ]}


class ProductsApiFake:
    """Atrapa `/api/products**` z ETag/304 per produkt; zapisuje (produkt, status) i może zatrzymać jedną odpowiedź."""

    def __init__(self) -> None:
        self.responses: list[tuple[str, int]] = []
        self.hold_product: str | None = None
        self.held: list[Any] = []

    def handle(self, route: Any) -> None:
        match = DETAIL_RE.search(urlsplit(route.request.url).path)
        if match is None:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(_products_list()))
            return
        product_id = unquote(match.group(1))
        if product_id == self.hold_product:
            self.hold_product = None
            self.held.append(route)
            return
        self.fulfill_detail(route, product_id)

    def fulfill_detail(self, route: Any, product_id: str) -> None:
        etag = f'"etag-{product_id}"'
        if route.request.headers.get("if-none-match") == etag:
            self.responses.append((product_id, 304))
            route.fulfill(status=304, headers={"ETag": etag, "Cache-Control": "no-cache"}, body="")
            return
        self.responses.append((product_id, 200))
        route.fulfill(status=200, content_type="application/json", headers={"ETag": etag, "Cache-Control": "no-cache"},
                      body=json.dumps(_detail(product_id), ensure_ascii=False))


def _errors(page: Any) -> list[str]:
    errors: list[str] = []
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: errors.append(str(err)))
    return errors


def _open_board(browser_context: Any, base_url: str, fake: ProductsApiFake, expect_api: Any) -> tuple[Any, list[str]]:
    page = browser_context.new_page()
    page.add_init_script(INIT_SCRIPT)
    errors = _errors(page)
    page.route("**/api/products**", fake.handle)
    page.goto(f"{base_url}/index.html")
    _expect_board(page, expect_api, "alpha", "S-A1")
    return page, errors


def _expect_board(page: Any, expect_api: Any, product_id: str, sprint_id: str) -> None:
    title, sprint_ids = PRODUCTS[product_id]
    expect_api(page.locator("#scrum-product-select option:checked")).to_have_text(title)
    expect_api(page.locator(".sprint-banner-id")).to_have_text(sprint_id)
    expect_api(page.locator(".sprint-banner-goal")).to_contain_text(f"Cel {sprint_id} ({title})")
    expect_api(page.locator("#scrum-sprint-select")).to_have_value(sprint_id)
    expect_api(page.locator("#scrum-sprint-select option")).to_have_count(len(sprint_ids))
    for index, sid in enumerate(sprint_ids):
        expect_api(page.locator("#scrum-sprint-select option").nth(index)).to_have_attribute("value", sid)


def _assert_clean(server_counter: ServerCallCounter, errors: list[str]) -> None:
    assert server_counter.count == 0, server_counter.intercepted_calls
    assert errors == []


def test_1_switch_back_and_forth_shows_selected_product_after_304(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    fake = ProductsApiFake()
    page, errors = _open_board(browser_context, base_url, fake, expect_api)

    page.select_option("#scrum-product-select", "beta")
    _expect_board(page, expect_api, "beta", "S-B1")
    page.select_option("#scrum-product-select", "alpha")
    _expect_board(page, expect_api, "alpha", "S-A1")
    page.select_option("#scrum-product-select", "beta")
    _expect_board(page, expect_api, "beta", "S-B1")

    assert ("alpha", 304) in fake.responses
    assert ("beta", 304) in fake.responses
    _assert_clean(server_counter, errors)


def test_2_late_response_of_previous_product_does_not_override_current(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    fake = ProductsApiFake()
    page, errors = _open_board(browser_context, base_url, fake, expect_api)

    fake.hold_product = "beta"
    with page.expect_request(DETAIL_RE):
        page.select_option("#scrum-product-select", "beta")
    page.select_option("#scrum-product-select", "gamma")
    _expect_board(page, expect_api, "gamma", "S-G1")
    assert len(fake.held) == 1

    json_done = page.evaluate("() => window.__apJsonDone")
    fake.fulfill_detail(fake.held[0], "beta")
    page.wait_for_function("n => window.__apJsonDone > n", arg=json_done)
    # Odczyt bez ponawiania: odpytywanie co SCRUM_POLL_MS przywróciłoby C i ukryło nadpisanie tablicy przez B.
    assert page.evaluate(BOARD_SNAPSHOT_JS) == ["Produkt Gamma", "S-G1"]

    _expect_board(page, expect_api, "gamma", "S-G1")
    _assert_clean(server_counter, errors)


def test_3_return_to_product_restores_saved_sprint(
    browser_context: Any, browser_server: tuple[str, ServerCallCounter], expect_api: Any,
) -> None:
    base_url, server_counter = browser_server
    fake = ProductsApiFake()
    page, errors = _open_board(browser_context, base_url, fake, expect_api)

    page.select_option("#scrum-sprint-select", "S-A2")
    _expect_board(page, expect_api, "alpha", "S-A2")
    assert page.evaluate("() => localStorage.getItem('scrum_sprint_alpha')") == "S-A2"

    page.select_option("#scrum-product-select", "gamma")
    _expect_board(page, expect_api, "gamma", "S-G1")
    page.select_option("#scrum-product-select", "alpha")
    _expect_board(page, expect_api, "alpha", "S-A2")

    assert ("alpha", 304) in fake.responses
    _assert_clean(server_counter, errors)
