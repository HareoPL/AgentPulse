"""Testy przeglądarkowe szkicu odbioru w oknie odbioru (AGP-212, Wyrocznia b).

Okno otwiera `openTaskModal` na prawdziwej stronie z serwera z fikstur `tests/browser/conftest.py`; `GET …/signoff-draft`
(z licznikiem żądań), szczegóły zadań, `/api/config` z tożsamością gita i `POST …/signoff` podają atrapy `page.route`.
Odpowiedź szkicu test wstrzymuje w trasie i zwalnia ręcznie — bez `sleep`; zakończenie `res.json()` w stronie liczy
licznik `__apJsonDone` z `add_init_script`.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from tests.browser.conftest import ServerCallCounter

REPO = "ProbaRepo"
READY, CLOSED, FENCED, READY_NO_DRAFT, READY_HTTP_ERROR = "AGP-301", "AGP-302", "AGP-303", "AGP-304", "AGP-305"
STATUS = {READY: "READY_FOR_REVIEW", CLOSED: "CLOSED", FENCED: "FENCED", READY_NO_DRAFT: "READY_FOR_REVIEW",
          READY_HTTP_ERROR: "READY_FOR_REVIEW"}
FIELDS = {
    "zmieniono": "#signoff-zmieniono",
    "zmierzono": "#signoff-zmierzono",
    "nie_uruchomiono": "#signoff-nie-uruchomiono",
    "co_by_to_obaliło": "#signoff-co-by-to-obalilo",
}
LABEL_IDS = {"zmieniono": "zmieniono", "zmierzono": "zmierzono", "nie_uruchomiono": "nie-uruchomiono",
             "co_by_to_obaliło": "co-by-to-obalilo"}
LABEL_TEXT = "Szkic — AgentPulse (fakty gałęzi), przejrzyj"
CHECKING_TEXT = "Sprawdzam szkic odbioru…"
NO_DRAFT_REASON = "brak commitów implementacji na gałęzi zadania"
STALE_NOTE = "Werdykt QA w szkicu jest nieaktualny: Recenzja-HEAD różni się od ostatniego commitu implementacji."
DRAFT = {
    "zmieniono": "- Zmiana A\n- Zmiana B",
    "zmierzono": "Pomiar: 12 passed",
    "nie_uruchomiono": "- (f) na żywo po odbiorze",
    "co_by_to_obaliło": "Czerwony test mutacji",
}
CLOSED_RECEIPT = {"zmieniono": "- poziom 1\n  - poziom 2", "zmierzono": "Zmierzono", "nie_uruchomiono": "",
                  "co_by_to_obaliło": "Obalenie"}
INIT_SCRIPT = """
window.__apJsonDone = 0;
const __apJson = Response.prototype.json;
Response.prototype.json = function () {
  return __apJson.call(this).finally(() => { window.__apJsonDone += 1; });
};
"""
VIEWPORT_WIDE = {"width": 1400, "height": 900}
WIDE_CARD_MIN_PX = 1000
SHORT_FIELD_MIN_PX = 150
TALL_FIELD_GAIN_PX = 200
FIELD_HEIGHT_RATIO = 0.6
SUBMIT_REQUEST = re.compile(r".*/api/tasks/ProbaRepo/AGP-30\d/signoff$")


def _fulfill(route: Any, payload: dict[str, Any], status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _draft_response(**changes: Any) -> dict[str, Any]:
    response = {"status": "ok", "ticket": "AGP-301", "source": "agentpulse", "available": True, "reason": None,
                "verdict_stale": False, "draft": dict(DRAFT), "draft_stale": None, "facts_draft": None}
    response.update(changes)
    return response


def _details(ticket: str) -> dict[str, Any]:
    receipt = CLOSED_RECEIPT if STATUS[ticket] == "CLOSED" else dict.fromkeys(FIELDS, "")
    return {"ticket": ticket, "title": f"Tytuł {ticket}", "status": STATUS[ticket], "role": "ui-developer",
            "primary_role": "ui-developer", "verifier_role": "contract-fence-reviewer", "verification_round": 1,
            "allowed_paths": ["web/"], "fence_committed": True, "depends_on": [], "is_blocked": False,
            "blocked_by": [], "blocked_by_repo": {}, "dependency_warnings": [], "path_conflicts_with": [],
            "content": f"# {ticket}", "file_path": f"docs/tasks/{ticket}.md", "receipt": receipt}


class SignoffPage:
    """Strona z atrapami szkicu, szczegółów, konfiguracji i zapisu odbioru; liczy żądania i wstrzymuje szkice."""

    def __init__(self, page: Any, base_url: str) -> None:
        self.page = page
        self.draft_requests: list[str] = []
        self.submitted: list[dict[str, Any]] = []
        self.drafts: dict[str, dict[str, Any]] = {READY: _draft_response()}
        self.hold: set[str] = set()
        self.held: dict[str, list[Any]] = {}
        self.page_errors: list[str] = []
        self.image_requests: list[str] = []
        page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        page.on("request", lambda req: self.image_requests.append(req.url) if req.url.endswith(".png") else None)
        page.add_init_script(INIT_SCRIPT)
        page.route(re.compile(r".*/api/tasks/ProbaRepo/AGP-30\d$"), self._details_route)
        page.route(re.compile(r".*/api/tasks/ProbaRepo/AGP-30\d/signoff-draft$"), self._draft_route)
        page.route(re.compile(r".*/api/tasks/ProbaRepo/AGP-30\d/signoff-progress$"),
                   lambda route: _fulfill(route, {"steps": [], "total_duration_ms": 0}))
        page.route(SUBMIT_REQUEST, self._submit_route)
        page.route(re.compile(r".*/api/config$"), lambda route: _fulfill(route, {
            "status": "ok", "config": {}, "git_identity": {"git_user_name": "Jan Testowy", "git_user_email": "jan@example.test"}}))
        page.goto(f"{base_url}/index.html")
        page.wait_for_load_state("networkidle")

    def _details_route(self, route: Any) -> None:
        _fulfill(route, _details(route.request.url.rsplit("/", 1)[-1]))

    def _draft_route(self, route: Any) -> None:
        ticket = route.request.url.rsplit("/", 2)[-2]
        self.draft_requests.append(ticket)
        if ticket in self.hold:
            self.held.setdefault(ticket, []).append(route)
        else:
            self._answer(route, ticket)

    def _answer(self, route: Any, ticket: str) -> None:
        if ticket == READY_HTTP_ERROR:
            route.fulfill(status=500, content_type="text/plain", body="awaria")
        else:
            _fulfill(route, self.drafts[ticket])

    def _submit_route(self, route: Any) -> None:
        if route.request.method != "POST":
            route.fallback()
            return
        self.submitted.append(json.loads(route.request.post_data))
        _fulfill(route, {"status": "ok", "commit_sha": "abc1234", "message": "Odebrano"})

    def release(self, ticket: str) -> None:
        """Zwalnia wstrzymany szkic i czeka, aż strona skończy `res.json()`."""
        before = self.page.evaluate("window.__apJsonDone")
        self._answer(self.held[ticket].pop(0), ticket)
        self.page.wait_for_function(f"window.__apJsonDone > {before}")
        self.page.evaluate("1")

    def open(self, ticket: str) -> None:
        self.page.evaluate(f"() => openTaskModal('{REPO}', '{ticket}')")

    def open_without_waiting(self, ticket: str) -> None:
        self.page.evaluate(f"() => {{ openTaskModal('{REPO}', '{ticket}'); }}")

    def open_ready(self, ticket: str = READY) -> None:
        self.open(ticket)
        self.page.wait_for_function("document.getElementById('btn-signoff-draft-insert') !== null")

    def insert_draft(self, expect: Any) -> None:
        button = self.page.locator("#btn-signoff-draft-insert")
        expect(button).to_be_enabled()
        button.click()

    def set_draft_fields(self, **fields: str) -> None:
        for key, text in fields.items():
            self.page.locator(FIELDS[key]).fill(text)

    def values(self) -> dict[str, str]:
        return {key: self.page.locator(selector).input_value() for key, selector in FIELDS.items()}


@pytest.fixture
def sp(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> Any:
    base_url, counter = browser_server
    view = SignoffPage(browser_context.new_page(), base_url)
    view.drafts[READY_NO_DRAFT] = _draft_response(available=False, reason=NO_DRAFT_REASON, draft=None, verdict_stale=None)
    yield view
    assert counter.count == 0, f"Żądania dotarły do blokowanych endpointów: {counter.intercepted_calls}"
    assert view.page_errors == [], f"Błędy strony: {view.page_errors}"


def _label(page: Any, key: str) -> Any:
    return page.locator(f"#signoff-draft-label-{LABEL_IDS[key]}")


def _preview(page: Any, key: str) -> Any:
    return page.locator(f"#signoff-preview-{LABEL_IDS[key]}")


def test_insert_fills_empty_fields_with_labels_outside_values(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.insert_draft(expect_api)
    for key in FIELDS:
        expect_api(page.locator(FIELDS[key])).to_have_value(DRAFT[key])
        expect_api(_label(page, key)).to_have_text(LABEL_TEXT)
    expect_api(page.locator("#signoff-draft-overwrite")).to_be_hidden()
    assert sp.draft_requests == [READY]


def test_typing_removes_only_the_label_of_that_field(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.insert_draft(expect_api)
    page.locator(FIELDS["zmierzono"]).press("x")
    expect_api(_label(page, "zmierzono")).to_be_hidden()
    for key in ("zmieniono", "nie_uruchomiono", "co_by_to_obaliło"):
        expect_api(_label(page, key)).to_be_visible()


def test_overwrite_warns_and_undo_restores_only_overwritten_fields(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.set_draft_fields(zmieniono="Moje 1", nie_uruchomiono="Moje 3")
    sp.insert_draft(expect_api)
    warning = page.locator("#signoff-draft-overwrite")
    expect_api(warning).to_be_visible()
    expect_api(warning).to_contain_text("Szkic nadpisał pola: 1. Co zmieniono, 3. Czego nie uruchomiono.")
    assert sp.values() == DRAFT
    page.locator("#btn-signoff-draft-undo").click()
    assert sp.values() == {**DRAFT, "zmieniono": "Moje 1", "nie_uruchomiono": "Moje 3"}
    expect_api(warning).to_be_hidden()
    expect_api(_label(page, "zmieniono")).to_be_hidden()
    expect_api(_label(page, "nie_uruchomiono")).to_be_hidden()
    expect_api(_label(page, "zmierzono")).to_have_text(LABEL_TEXT)
    expect_api(_label(page, "co_by_to_obaliło")).to_have_text(LABEL_TEXT)


def test_second_insert_replaces_undo_state(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.set_draft_fields(zmieniono="Moje 1")
    sp.insert_draft(expect_api)
    expect_api(page.locator("#signoff-draft-overwrite")).to_be_visible()
    sp.set_draft_fields(zmierzono="Poprawka")
    sp.insert_draft(expect_api)
    expect_api(page.locator("#signoff-draft-overwrite-text")).to_contain_text("2. Co zmierzono")
    expect_api(page.locator("#signoff-draft-overwrite-text")).not_to_contain_text("1. Co zmieniono")
    page.locator("#btn-signoff-draft-undo").click()
    assert sp.values() == {**DRAFT, "zmierzono": "Poprawka"}


def test_unavailable_draft_disables_button_with_reason(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready(READY_NO_DRAFT)
    button = page.locator("#btn-signoff-draft-insert")
    reason = f"Brak szkicu: {NO_DRAFT_REASON}"
    expect_api(button).to_be_disabled()
    expect_api(button).to_have_attribute("title", reason)
    expect_api(page.locator("#signoff-draft-status")).to_have_text(reason)


def test_http_error_without_json_disables_button_with_error(sp: SignoffPage, expect_api: Any) -> None:
    sp.open_ready(READY_HTTP_ERROR)
    expect_api(sp.page.locator("#btn-signoff-draft-insert")).to_be_disabled()
    expect_api(sp.page.locator("#signoff-draft-status")).to_have_text("Nie udało się pobrać szkicu: HTTP 500")


@pytest.mark.parametrize(("stale", "is_shown"), [(True, True), (False, False), (None, False)])
def test_stale_verdict_note_follows_verdict_stale(sp: SignoffPage, expect_api: Any, stale: bool | None, is_shown: bool) -> None:
    sp.drafts[READY] = _draft_response(verdict_stale=stale)
    sp.open_ready()
    expect_api(sp.page.locator("#btn-signoff-draft-insert")).to_be_enabled()
    note = sp.page.locator("#signoff-draft-stale-note")
    if is_shown:
        expect_api(note).to_have_text(STALE_NOTE)
    else:
        expect_api(note).to_be_hidden()


def test_preview_renders_markdown_and_edit_returns_to_fields(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.set_draft_fields(
        zmieniono="- poziom 1\n  - poziom 2\n    - poziom 3",
        zmierzono="Kod `pytest -q` i tabela:\n\n| Lewa | Prawa |\n|:--|--:|\n| a | 1 |",
        nie_uruchomiono="- [x] zrobione\n- [ ] czeka",
    )
    page.locator("#btn-signoff-mode-preview").click()
    expect_api(page.locator("#btn-signoff-mode-preview")).to_have_attribute("aria-pressed", "true")
    expect_api(page.locator(FIELDS["zmieniono"])).to_be_hidden()
    expect_api(_preview(page, "zmieniono").locator("li li")).not_to_have_count(0)
    expect_api(_preview(page, "zmierzono").locator("code")).to_have_text("pytest -q")
    expect_api(_preview(page, "zmierzono").locator('th[align="left"]')).to_have_text("Lewa")
    expect_api(_preview(page, "zmierzono").locator('td[align="right"]')).to_have_text("1")
    expect_api(_preview(page, "nie_uruchomiono").locator('input[type="checkbox"][disabled][checked]')).to_have_count(1)
    expect_api(_preview(page, "co_by_to_obaliło")).to_have_text("—")
    page.locator("#btn-signoff-mode-edit").click()
    expect_api(page.locator(FIELDS["zmieniono"])).to_be_visible()
    expect_api(_preview(page, "zmieniono")).to_be_hidden()
    assert page.locator(FIELDS["zmieniono"]).evaluate("el => el.offsetHeight") >= SHORT_FIELD_MIN_PX


def test_preview_refreshes_after_insert_and_undo(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.set_draft_fields(zmierzono="Moje 2")
    page.locator("#btn-signoff-mode-preview").click()
    expect_api(_preview(page, "zmierzono")).to_have_text("Moje 2")
    sp.insert_draft(expect_api)
    expect_api(_preview(page, "zmierzono")).to_have_text(DRAFT["zmierzono"])
    page.locator("#btn-signoff-draft-undo").click()
    expect_api(_preview(page, "zmierzono")).to_have_text("Moje 2")


def test_save_after_insert_and_edit_sends_exactly_the_field_texts(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.insert_draft(expect_api)
    page.locator(FIELDS["zmierzono"]).fill("Pomiar po poprawce")
    page.locator("#btn-submit-signoff").click()
    expect_api(page.locator("#signoff-feedback")).to_contain_text("Odebrano")
    assert sp.submitted == [{**DRAFT, "zmierzono": "Pomiar po poprawce"}]


def test_save_in_preview_mode_sends_field_texts(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.insert_draft(expect_api)
    page.locator("#btn-signoff-mode-preview").click()
    page.locator("#btn-submit-signoff").click()
    expect_api(page.locator("#signoff-feedback")).to_contain_text("Odebrano")
    assert sp.submitted == [DRAFT]


def test_preview_cannot_replace_window_elements_found_by_id(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.drafts[READY] = _draft_response(draft={**DRAFT, "zmieniono": (
        'Tekst <input id="signoff-zmierzono" value="PODMIANA"> oraz <span id="signoff-feedback">X</span>')})
    sp.open_ready()
    sp.insert_draft(expect_api)
    page.locator("#btn-signoff-mode-preview").click()
    expect_api(_preview(page, "zmieniono")).to_contain_text("Tekst")
    assert page.locator("#signoff-zmierzono").count() == 1
    assert page.locator("#signoff-feedback").count() == 1
    assert page.locator("#task-modal .signoff-preview input").count() == 0
    assert page.locator("#task-modal .signoff-preview [id]").count() == 0
    page.locator("#btn-submit-signoff").click()
    expect_api(page.locator("#signoff-feedback")).to_contain_text("Odebrano")
    assert sp.submitted[0]["zmierzono"] == DRAFT["zmierzono"]
    assert page.locator("#signoff-feedback").count() == 1


def test_preview_replaces_images_and_secures_links_and_events(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    content = ('![obrazek-alt](http://127.0.0.1:1/x.png) [dobry](https://example.test/a) [zly](javascript:alert(1)) '
               '<b onclick="window.__clicked = 1">KLIK</b>')
    sp.drafts[READY] = _draft_response(draft={**DRAFT, "zmieniono": content})
    sp.open_ready()
    sp.insert_draft(expect_api)
    page.locator("#btn-signoff-mode-preview").click()
    block = _preview(page, "zmieniono")
    expect_api(block).to_contain_text("obrazek-alt")
    assert block.locator("img").count() == 0
    good = block.locator("a", has_text="dobry")
    assert good.get_attribute("href") == "https://example.test/a"
    assert good.get_attribute("target") == "_blank"
    assert good.get_attribute("rel") == "noopener noreferrer"
    assert block.locator("a", has_text="zly").get_attribute("href") is None
    assert block.locator("b").get_attribute("onclick") is None
    block.locator("b").click()
    assert page.evaluate("window.__clicked") is None
    assert sp.image_requests == []


def test_preview_label_cannot_forward_clicks_to_submit(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    overlay = ('<label for="btn-submit-signoff" class="modal-backdrop" '
               'style="position:fixed;inset:0;z-index:99999;display:block">KLIKNIJ</label>')
    sp.drafts[READY] = _draft_response(draft={**DRAFT, "zmieniono": overlay})
    sp.open_ready()
    sp.insert_draft(expect_api)
    page.locator("#btn-signoff-mode-preview").click()
    block = _preview(page, "zmieniono")
    expect_api(block).to_contain_text("KLIKNIJ")
    for selector in ("[style]", "[class]", "label"):
        assert block.locator(selector).count() == 0, selector
    block.get_by_text("KLIKNIJ").click()
    card = page.locator("#task-modal .modal-card").bounding_box()
    page.mouse.click(card["x"] + card["width"] / 2, card["y"] + card["height"] / 2)
    assert sp.submitted == []
    expect_api(page.locator("#signoff-progress-box")).to_be_hidden()


def test_checking_text_until_response_arrives(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.hold.add(READY)
    sp.open_ready()
    button = page.locator("#btn-signoff-draft-insert")
    expect_api(button).to_be_disabled()
    expect_api(page.locator("#signoff-draft-status")).to_have_text(CHECKING_TEXT)
    sp.release(READY)
    expect_api(button).to_be_enabled()
    expect_api(page.locator("#signoff-draft-status")).to_have_text("")


def test_late_draft_response_of_previous_open_does_not_enable_button(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.hold.add(READY)
    sp.open_without_waiting(READY)
    page.wait_for_function("document.getElementById('modal-ticket-badge').textContent === 'AGP-301'")
    expect_api(page.locator("#btn-signoff-draft-insert")).to_be_disabled()
    expect_api(page.locator("#signoff-draft-bar")).to_be_visible()
    sp.open(READY_NO_DRAFT)
    expect_api(page.locator("#modal-ticket-badge")).to_have_text(READY_NO_DRAFT)
    expect_api(page.locator("#signoff-draft-status")).to_have_text(f"Brak szkicu: {NO_DRAFT_REASON}")
    sp.release(READY)
    expect_api(page.locator("#btn-signoff-draft-insert")).to_be_disabled()
    expect_api(page.locator("#signoff-draft-status")).to_have_text(f"Brak szkicu: {NO_DRAFT_REASON}")


def test_window_is_wider_and_fields_grow_with_content(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    page.set_viewport_size(VIEWPORT_WIDE)
    sp.open_ready()
    field = page.locator(FIELDS["zmieniono"])
    expect_api(field).to_be_visible()
    assert page.locator("#task-modal .modal-card").bounding_box()["width"] > WIDE_CARD_MIN_PX
    short = field.bounding_box()["height"]
    assert short >= SHORT_FIELD_MIN_PX
    field.fill("\n".join(f"linia {number}" for number in range(30)))
    tall = field.bounding_box()["height"]
    assert tall - short > TALL_FIELD_GAIN_PX
    assert tall <= VIEWPORT_WIDE["height"] * FIELD_HEIGHT_RATIO + 1
    page.locator("#btn-signoff-mode-preview").click()
    page.locator("#btn-signoff-mode-edit").click()
    assert field.bounding_box()["height"] >= tall - 1


def test_window_keeps_default_width_without_signoff_section(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    page.set_viewport_size(VIEWPORT_WIDE)
    sp.open(FENCED)
    expect_api(page.locator("#signoff-section")).to_be_hidden()
    assert page.locator("#task-modal .modal-card").bounding_box()["width"] <= 760


def test_closed_task_has_no_draft_bar_and_previews_saved_receipt(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open(CLOSED)
    expect_api(page.locator("#signoff-section")).to_be_visible()
    expect_api(page.locator("#signoff-draft-bar")).to_be_hidden()
    page.locator("#btn-signoff-mode-preview").click()
    expect_api(_preview(page, "zmieniono").locator("li li")).to_have_count(1)
    expect_api(_preview(page, "nie_uruchomiono")).to_have_text("—")
    page.locator("#btn-signoff-mode-edit").click()
    expect_api(page.locator(FIELDS["zmieniono"])).to_have_value(CLOSED_RECEIPT["zmieniono"])
    assert sp.draft_requests == []


def test_task_without_signoff_section_requests_no_draft(sp: SignoffPage, expect_api: Any) -> None:
    sp.open(FENCED)
    expect_api(sp.page.locator("#signoff-draft-bar")).to_be_hidden()
    assert sp.draft_requests == []


def test_switching_task_resets_warning_labels_and_mode(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.set_draft_fields(zmieniono="Moje 1")
    sp.insert_draft(expect_api)
    page.locator("#btn-signoff-mode-preview").click()
    expect_api(page.locator("#signoff-draft-overwrite")).to_be_visible()
    sp.open(READY_NO_DRAFT)
    expect_api(page.locator("#modal-ticket-badge")).to_have_text(READY_NO_DRAFT)
    expect_api(page.locator("#signoff-draft-overwrite")).to_be_hidden()
    expect_api(page.locator("#signoff-draft-stale-note")).to_be_hidden()
    expect_api(page.locator("#btn-signoff-mode-edit")).to_have_attribute("aria-pressed", "true")
    expect_api(page.locator(FIELDS["zmieniono"])).to_be_visible()
    for key in FIELDS:
        expect_api(_label(page, key)).to_be_hidden()
        expect_api(page.locator(FIELDS[key])).to_have_value("")


def test_close_resets_draft_state(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    sp.open_ready()
    sp.set_draft_fields(zmieniono="Moje 1")
    sp.insert_draft(expect_api)
    page.locator("#task-modal .btn-close").click()
    expect_api(page.locator("#task-modal")).to_be_hidden()
    assert page.evaluate("signoffDraftState.draft === null && signoffDraftState.undo === null")
    expect_api(page.locator("#signoff-draft-overwrite")).to_be_hidden()
    expect_api(page.locator("#signoff-draft-status")).to_have_text(CHECKING_TEXT)
    expect_api(page.locator("#btn-signoff-draft-insert")).to_be_disabled()


SUPERVISOR_LABEL = "Szkic — Zarządca (przegląd po QA PASS), przejrzyj"
SUPERVISOR_STALE_NOTE = (
    "Szkic Zarządcy dotyczy starszego commitu niż bieżący HEAD gałęzi zadania — przejrzyj albo wstaw szkic z faktów.")
FACTS_DRAFT = {"zmieniono": "- fakt 1", "zmierzono": "- fakt 2", "nie_uruchomiono": "- fakt 3", "co_by_to_obaliło": "- fakt 4"}


def test_stale_supervisor_draft_shows_note_and_facts_button_agp180(sp: SignoffPage, expect_api: Any) -> None:
    page = sp.page
    console_errors: list[str] = []
    # 404 `launch-progress` spoza atrap tego pliku przeglądarka zgłasza jako „Failed to load resource” — to nie błąd JS.
    page.on("console", lambda msg: console_errors.append(msg.text)
            if msg.type == "error" and not msg.text.startswith("Failed to load resource") else None)
    sp.drafts[READY] = _draft_response(source="supervisor", draft_stale=True, facts_draft=dict(FACTS_DRAFT))
    sp.open_ready()
    expect_api(page.locator("#signoff-draft-stale-note")).to_have_text(SUPERVISOR_STALE_NOTE)
    facts_button = page.locator("#btn-signoff-draft-facts")
    expect_api(facts_button).to_be_visible()
    sp.insert_draft(expect_api)
    assert sp.values() == DRAFT
    expect_api(_label(page, "zmieniono")).to_have_text(SUPERVISOR_LABEL)
    facts_button.click()
    assert sp.values() == FACTS_DRAFT
    expect_api(page.locator("#signoff-draft-overwrite")).to_be_visible()
    expect_api(_label(page, "zmieniono")).to_have_text(LABEL_TEXT)
    page.locator("#btn-signoff-draft-undo").click()
    assert sp.values() == DRAFT
    assert console_errors == []


@pytest.mark.parametrize("changes", [{"draft_stale": False, "facts_draft": dict(FACTS_DRAFT)},
                                     {"draft_stale": True, "facts_draft": None}])
def test_supervisor_draft_without_stale_or_facts_hides_facts_button_agp180(
    sp: SignoffPage, expect_api: Any, changes: dict[str, Any],
) -> None:
    sp.drafts[READY] = _draft_response(source="supervisor", **changes)
    sp.open_ready()
    expect_api(sp.page.locator("#btn-signoff-draft-insert")).to_be_enabled()
    expect_api(sp.page.locator("#btn-signoff-draft-facts")).to_be_hidden()
    note = sp.page.locator("#signoff-draft-stale-note")
    if changes["draft_stale"]:
        expect_api(note).to_have_text(SUPERVISOR_STALE_NOTE)
    else:
        expect_api(note).to_be_hidden()
