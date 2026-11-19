"""Testy przeglądarkowe okna szczegółów zadania według stanu (AGP-140, Wyrocznia b, c).

Start na zakładce „Produkty & Scrum” (`agentpulse_active_tab` w `localStorage`); `/api/products`,
`/api/products/<id>` i `GET /api/tasks/ProbaRepo/<ticket>` podaje atrapa Playwright (`page.route`) z danymi
testowymi dla każdego stanu, lista infra korzysta z prawdziwego serwera z fikstur `tests/browser/conftest.py`.
Opóźnioną odpowiedź szczegółów test wstrzymuje w trasie i zwalnia ręcznie — bez `sleep`; zakończenie
`res.json()` w stronie liczy licznik `__apJsonDone` z `add_init_script`.
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any

import pytest

from tests.browser.conftest import ServerCallCounter

REPO = "ProbaRepo"
PRODUCT_ID = "proba"
LAUNCH_STARTED_LABEL = "✓ Uruchomiono — odświeżam status…"

# ticket ⇒ (stan, kolumna tablicy albo None = „Poza Sprintem”)
BOARD = {
    "AGP-201": ("NEED_FENCE", "BACKLOG"),
    "AGP-202": ("FENCED", "READY"),
    "AGP-203": ("IN_PROGRESS", "IN_PROGRESS"),
    "AGP-204": ("READY_FOR_REVIEW", "REVIEW"),
    "AGP-205": ("CLOSED", "DONE"),
    "AGP-206": ("DRAFT", None),
    "AGP-207": ("FENCED", "READY"),
    "AGP-208": ("QA_FAILED", "IN_PROGRESS"),
    "AGP-209": ("FENCED", "READY"),
    "AGP-210": ("FENCED", "READY"),
}
FAILING_TICKET = "AGP-209"
RECEIPT = {"zmieniono": "Odpowiedź 1", "zmierzono": "Odpowiedź 2", "nie_uruchomiono": "", "co_by_to_obaliło": "Odpowiedź 4"}
INIT_SCRIPT = """
try { localStorage.setItem('agentpulse_active_tab', 'scrum'); } catch (e) {}
window.__apJsonDone = 0;
const __apJson = Response.prototype.json;
Response.prototype.json = function () {
  return __apJson.call(this).finally(() => { window.__apJsonDone += 1; });
};
"""


def _server_title(ticket: str) -> str:
    return f"Tytuł z serwera {ticket}"


def _server_path(ticket: str) -> str:
    return f"src/{ticket.lower()}/"


def _details(ticket: str) -> dict[str, Any]:
    status = BOARD[ticket][0]
    details: dict[str, Any] = {
        "ticket": ticket, "title": _server_title(ticket), "status": status, "role": "ui-developer",
        "primary_role": "ui-developer", "verifier_role": "contract-fence-reviewer", "verification_round": 1,
        "allowed_paths": [_server_path(ticket), "tests/"], "fence_committed": status != "DRAFT",
        "depends_on": [], "is_blocked": False, "blocked_by": [], "blocked_by_repo": {}, "dependency_warnings": [],
        "path_conflicts_with": [], "content": f"# {ticket}\n\nTreść płotu {ticket}.", "file_path": f"docs/tasks/{ticket}.md",
        "receipt": RECEIPT if status == "CLOSED" else {"zmieniono": "", "zmierzono": "", "nie_uruchomiono": "", "co_by_to_obaliło": ""},
    }
    if ticket == "AGP-207":
        details.update(depends_on=["AGP-100"], is_blocked=True, blocked_by=["AGP-100"])
    return details


def _item(ticket: str) -> dict[str, Any]:
    status, column = BOARD[ticket]
    return {"ticket": ticket, "epic": "EP-01", "repo": REPO, "title": f"Karta {ticket}", "role": "ui-developer",
            "status": status, "column": column or "BACKLOG", "is_blocked": False, "blocked_by": [],
            "blocked_by_repo": {}, "dependency_warnings": []}


def _repo_info() -> dict[str, Any]:
    return {"name": REPO, "key": "AGP", "domain": "proba", "present": True}


def _products() -> dict[str, Any]:
    sprint = {"id": "S-01", "goal": "Cel testowy", "start": "2026-11-01", "end": "2026-11-30", "done": 1, "total": 9}
    return {"status": "ok", "products": [{"id": PRODUCT_ID, "title": "Produkt próbny", "layout": "flat", "valid": True,
                                          "repos": [_repo_info()], "active_sprint": sprint, "warnings": []}]}


def _product_detail() -> dict[str, Any]:
    in_sprint = [_item(t) for t, (_, column) in BOARD.items() if column]
    outside = [_item(t) for t, (_, column) in BOARD.items() if not column]
    sprint = {"id": "S-01", "goal": "Cel testowy", "state": "active", "start": "2026-11-01", "end": "2026-11-30",
              "done": 1, "total": len(in_sprint), "items": in_sprint}
    return {"status": "ok", "product": {
        "id": PRODUCT_ID, "title": "Produkt próbny", "layout": "flat", "root": None, "valid": True,
        "repos": [_repo_info()], "contracts": [], "epics": [{"id": "EP-01", "title": "Epik", "kind": "product", "done": 1, "total": 9}],
        "sprints": [sprint], "outside_sprint": outside, "warnings": []}}


def _fulfill_json(route: Any, payload: dict[str, Any], status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


class ScrumPage:
    """Strona ze startem na zakładce Scrum, atrapami produktu i szczegółów zadań oraz wstrzymywanymi odpowiedziami."""

    def __init__(self, page: Any, base_url: str) -> None:
        self.page = page
        self.held: dict[str, list[Any]] = {}
        self.hold_tickets: set[str] = set()
        self.page_errors: list[str] = []
        page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        page.add_init_script(INIT_SCRIPT)
        page.route(re.compile(r".*/api/products$"), lambda route: _fulfill_json(route, _products()))
        page.route(re.compile(rf".*/api/products/{PRODUCT_ID}$"), lambda route: _fulfill_json(route, _product_detail()))
        page.route(re.compile(rf".*/api/tasks/{REPO}/AGP-2\d\d$"), self._task_route)
        page.goto(f"{base_url}/index.html")
        page.wait_for_load_state("networkidle")

    def _task_route(self, route: Any) -> None:
        if route.request.method != "GET":
            route.fallback()
            return
        ticket = route.request.url.rsplit("/", 1)[-1]
        if ticket in self.hold_tickets:
            self.held.setdefault(ticket, []).append(route)
        elif ticket == FAILING_TICKET:
            _fulfill_json(route, {"status": "error", "message": "awaria testowa"}, status=500)
        else:
            _fulfill_json(route, _details(ticket))

    def release(self, ticket: str) -> None:
        """Zwalnia wstrzymaną odpowiedź i czeka, aż strona skończy `res.json()` (kontynuacja okna po mikrozadaniu)."""
        before = self.page.evaluate("window.__apJsonDone")
        route = self.held[ticket].pop(0)
        _fulfill_json(route, _details(ticket))
        self.page.wait_for_function(f"window.__apJsonDone > {before}")

    def open_card(self, ticket: str) -> None:
        if BOARD[ticket][1] is None:
            if self.page.locator(".scrum-outside-item").count() == 0:
                self.page.locator(".scrum-outside-toggle").click()
            self.page.locator(".scrum-outside-item", has_text=ticket).click()
        else:
            column = self.page.locator(f'.scrum-column[data-column="{BOARD[ticket][1]}"]')
            column.locator(".scrum-card", has_text=ticket).click()

    def close_modal(self) -> None:
        self.page.locator("#task-modal .btn-close").click()


@pytest.fixture
def scrum(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> Any:
    base_url, counter = browser_server
    view = ScrumPage(browser_context.new_page(), base_url)
    yield view
    assert counter.count == 0, f"Żądania dotarły do blokowanych endpointów: {counter.intercepted_calls}"
    assert view.page_errors == [], f"Błędy strony: {view.page_errors}"


def _open_without_waiting(page: Any, ticket: str) -> None:
    """Otwiera okno bez czekania na obietnicę `openTaskModal` (wstrzymana odpowiedź blokowałaby `evaluate`)."""
    page.evaluate(f"() => {{ openTaskModal('{REPO}', '{ticket}'); }}")


def _expect_server_details(expect: Callable[..., Any], page: Any, ticket: str) -> None:
    expect(page.locator("#task-modal")).to_be_visible()
    expect(page.locator("#modal-task-title")).to_have_text(_server_title(ticket))
    expect(page.locator("#modal-allowed-paths")).to_contain_text(_server_path(ticket))


@pytest.mark.parametrize("ticket", ["AGP-201", "AGP-202", "AGP-203", "AGP-204", "AGP-205", "AGP-206"])
def test_card_in_every_column_and_outside_sprint_opens_server_details(scrum: ScrumPage, expect_api: Any, ticket: str) -> None:
    expect_api(scrum.page.locator("#tab-view-scrum")).to_be_visible()
    scrum.open_card(ticket)
    _expect_server_details(expect_api, scrum.page, ticket)


def test_fenced_hides_signoff_and_shows_launch(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-202")
    _expect_server_details(expect_api, scrum.page, "AGP-202")
    expect_api(scrum.page.locator("#btn-modal-launch-agent")).to_be_visible()
    expect_api(scrum.page.locator("#signoff-section")).to_be_hidden()
    expect_api(scrum.page.locator("#modal-state-note")).to_contain_text("zdefiniowany płot i rolę (ui-developer)")


def test_draft_without_launch_and_with_draft_note(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-206")
    _expect_server_details(expect_api, scrum.page, "AGP-206")
    expect_api(scrum.page.locator("#signoff-section")).to_be_hidden()
    expect_api(scrum.page.locator("#btn-modal-launch-agent")).to_be_hidden()
    expect_api(scrum.page.locator("#modal-state-note")).to_have_text(
        "✏️ Płot jest zapisany, ale nie zacommitowany w gałęzi bazowej — zadanie wystartuje po commicie Planisty.")


def test_fenced_with_open_dependency_shows_block_note_outside_signoff(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-207")
    _expect_server_details(expect_api, scrum.page, "AGP-207")
    note = scrum.page.locator("#modal-state-note")
    expect_api(note).to_be_visible()
    expect_api(note).to_contain_text("🔒 Zadanie jest zablokowane przez niezamknięte zadania: AGP-100.")
    expect_api(scrum.page.locator("#btn-modal-launch-agent")).to_be_disabled()
    expect_api(scrum.page.locator("#signoff-feedback")).to_be_hidden()


def test_qa_failed_shows_qa_note(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-208")
    _expect_server_details(expect_api, scrum.page, "AGP-208")
    note = scrum.page.locator("#modal-state-note")
    expect_api(note).to_be_visible()
    expect_api(note).not_to_have_text("")
    expect_api(scrum.page.locator("#modal-qa-pipeline")).to_be_visible()
    expect_api(scrum.page.locator("#signoff-section")).to_be_hidden()


def test_ready_for_review_has_editable_fields_and_submit(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-204")
    _expect_server_details(expect_api, scrum.page, "AGP-204")
    expect_api(scrum.page.locator("#signoff-section")).to_be_visible()
    for field in ("#signoff-zmieniono", "#signoff-zmierzono", "#signoff-nie-uruchomiono", "#signoff-co-by-to-obalilo"):
        expect_api(scrum.page.locator(field)).to_be_editable()
    expect_api(scrum.page.locator("#btn-submit-signoff")).to_be_visible()
    expect_api(scrum.page.locator("#signoff-section-title")).to_have_text("Odbiór Techniczny Właściciela (4 Pytania)")


def test_closed_is_readonly_with_receipt_and_without_actions(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-205")
    _expect_server_details(expect_api, scrum.page, "AGP-205")
    page = scrum.page
    expect_api(page.locator("#signoff-section")).to_be_visible()
    expect_api(page.locator("#signoff-section-title")).to_have_text("Odbiór Techniczny Właściciela (zapisany)")
    expected = {"#signoff-zmieniono": "Odpowiedź 1", "#signoff-zmierzono": "Odpowiedź 2",
                "#signoff-nie-uruchomiono": "—", "#signoff-co-by-to-obalilo": "Odpowiedź 4"}
    for field, value in expected.items():
        expect_api(page.locator(field)).to_have_value(value)
        expect_api(page.locator(field)).not_to_be_editable()
        assert page.locator(field).evaluate("el => el.readOnly && el.placeholder === ''"), field
    expect_api(page.locator("#btn-submit-signoff")).to_be_hidden()
    expect_api(page.locator("#modal-agent-actions")).to_be_hidden()
    expect_api(page.locator("#closed-task-section")).to_be_visible()


def test_details_error_shows_message_without_signoff(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card(FAILING_TICKET)
    page = scrum.page
    expect_api(page.locator("#modal-allowed-paths")).to_have_text(
        "Nie udało się wczytać szczegółów zadania (HTTP 500) — zamknij okno i spróbuj ponownie.")
    expect_api(page.locator("#signoff-section")).to_be_hidden()
    expect_api(page.locator("#modal-agent-actions")).to_be_hidden()


def test_fence_preview_opens_and_task_modal_stays(scrum: ScrumPage, expect_api: Any) -> None:
    scrum.open_card("AGP-202")
    _expect_server_details(expect_api, scrum.page, "AGP-202")
    page = scrum.page
    page.locator("#btn-modal-fence-preview").click()
    expect_api(page.locator("#task-preview-modal")).to_be_visible()
    expect_api(page.locator("#task-preview-modal-title")).to_have_text(_server_title("AGP-202"))
    page.locator("#btn-close-task-preview").click()
    expect_api(page.locator("#task-preview-modal")).to_be_hidden()
    expect_api(page.locator("#task-modal")).to_be_visible()
    expect_api(page.locator("#modal-task-title")).to_have_text(_server_title("AGP-202"))


def test_in_progress_already_running_shows_message_without_started_label(scrum: ScrumPage, expect_api: Any) -> None:
    page = scrum.page
    launches: list[str] = []

    def launch_route(route: Any) -> None:
        launches.append(route.request.url)
        _fulfill_json(route, {"status": "ok", "already_running": True, "message": "Agent AGP-203 już działa"})

    page.route(re.compile(rf".*/api/tasks/{REPO}/AGP-203/launch-agent$"), launch_route)
    page.on("dialog", lambda dialog: dialog.accept())
    scrum.open_card("AGP-203")
    _expect_server_details(expect_api, page, "AGP-203")
    relaunch = page.locator("#btn-modal-relaunch-agent")
    expect_api(relaunch).to_be_visible()
    relaunch.click()
    expect_api(page.locator(".launch-agent-feedback")).to_have_text("✓ Agent AGP-203 już działa — przełączono na jego kartę")
    expect_api(relaunch).to_be_hidden()
    expect_api(page.locator("#task-modal")).not_to_contain_text(LAUNCH_STARTED_LABEL)
    assert len(launches) == 1


def test_quick_switch_keeps_second_task_after_late_first_response(scrum: ScrumPage, expect_api: Any) -> None:
    page = scrum.page
    scrum.hold_tickets.add("AGP-210")
    _open_without_waiting(page, "AGP-210")
    page.wait_for_function("document.getElementById('modal-ticket-badge').textContent === 'AGP-210'")
    _open_without_waiting(page, "AGP-201")
    _expect_server_details(expect_api, page, "AGP-201")
    expect_api(page.locator("#btn-modal-launch-planner")).to_be_visible()
    scrum.release("AGP-210")
    expect_api(page.locator("#modal-ticket-badge")).to_have_text("AGP-201")
    _expect_server_details(expect_api, page, "AGP-201")
    expect_api(page.locator("#btn-modal-launch-agent")).to_be_hidden()


def test_close_before_response_keeps_modal_closed(scrum: ScrumPage, expect_api: Any) -> None:
    page = scrum.page
    scrum.hold_tickets.add("AGP-210")
    _open_without_waiting(page, "AGP-210")
    expect_api(page.locator("#modal-allowed-paths")).to_have_text("Wczytywanie szczegółów…")
    scrum.close_modal()
    expect_api(page.locator("#task-modal")).to_be_hidden()
    scrum.release("AGP-210")
    expect_api(page.locator("#task-modal")).to_be_hidden()


def test_infra_list_row_opens_same_modal(scrum: ScrumPage, expect_api: Any) -> None:
    page = scrum.page
    page.locator("#tab-btn-infra").click()
    expect_api(page.locator("#tab-view-infra")).to_be_visible()
    row = page.locator("#tasks-accordion-container tr", has_text="AGP-119").first
    expect_api(row).to_be_attached()
    if not row.is_visible():
        page.locator("#tasks-accordion-container .accordion-header", has_text=REPO).first.click()
    expect_api(row).to_be_visible()
    row.click()
    expect_api(page.locator("#task-modal")).to_be_visible()
    expect_api(page.locator("#modal-ticket-badge")).to_have_text("AGP-119")
    expect_api(page.locator("#modal-allowed-paths")).to_contain_text("docs/")
    expect_api(page.locator("#signoff-section")).to_be_hidden()
