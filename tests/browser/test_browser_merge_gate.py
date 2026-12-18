"""Testy przeglądarkowe bramki scalenia w oknie odbioru i w Ustawieniach (AGP-239, Wyrocznia c, scenariusze (i)–(xi)).

Okno otwiera `openTaskModal` na prawdziwej stronie z serwera z fikstur `tests/browser/conftest.py`; `/api/merge-gate/*`,
szczegóły zadań, szkic odbioru, `/api/config` z tożsamością gita i `POST …/signoff` podają atrapy `page.route`.
Zegar strony to `page.clock` zainstalowany przed `goto`, więc odpytywanie co 5 s przesuwa `run_for` — bez `sleep`.
Wywołania `fetch` do bramki i do zapisu odbioru liczy w stronie opakowanie z `add_init_script` (synchronicznie, w chwili
wywołania), a wstrzyknięty `onerror` — licznik `window.__xss`.
"""
from __future__ import annotations

import json
import re
from typing import Any

import pytest

from tests.browser.conftest import ServerCallCounter

REPO = "ProbaRepo"
TICKET = "AGP-401"
POLL_MS = 5000
HEAD = "1111111111111111111111111111111111111111"
MAIN = "2222222222222222222222222222222222222222"
XSS_LOG = 'FAILED tests/test_a.py::test_one\nFAILED tests/test_b.py::test_two\n<img src=x onerror="window.__xss += 1">'
GATE_IDS = ("refs", "main-drift", "range", "tests")
OFF_TEXT = "Bramka scalenia wyłączona dla tego repozytorium"
REASON_REQUIRED_TEXT = "Podaj powód obejścia czerwonego wyniku (co najmniej 10 znaków)."
SESSION_REQUIRED_TEXT = "Ta operacja wymaga zalogowanej sesji przeglądarki — zaloguj się ponownie."
SIGNOFF_FIELDS = ("#signoff-zmieniono", "#signoff-zmierzono", "#signoff-nie-uruchomiono", "#signoff-co-by-to-obalilo")
INIT_SCRIPT = r"""
window.__xss = 0;
window.__calls = [];
const __apFetch = window.fetch;
window.fetch = function (input, init) {
  const url = typeof input === 'string' ? input : input.url;
  const path = new URL(url, location.href).pathname;
  if (path.startsWith('/api/merge-gate/') || /\/signoff$/.test(path)) {
    window.__calls.push(((init && init.method) || 'GET') + ' ' + path);
  }
  return __apFetch.apply(this, arguments);
};
"""


def _fulfill(route: Any, payload: dict[str, Any] | None, status: int = 200) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _gate(gate_id: str, status: str = "pass", summary: str = "OK", log_tail: str = "") -> dict[str, Any]:
    return {"gate_id": gate_id, "sha": HEAD, "status": status, "exit_code": 0 if status == "pass" else 1,
            "duration_ms": 1200, "summary": summary, "log_tail": log_tail, "tool_versions": {}}


def _gate_response(verdict: str, gates: list[dict[str, Any]] | None = None, **changes: Any) -> dict[str, Any]:
    response = {"status": "ok", "repo": REPO, "ticket": TICKET, "mode": "block", "verdict": verdict,
                "branch": f"feat/{TICKET}-x", "head": HEAD, "run_head": HEAD, "main_sha": MAIN, "tree_hash": "a" * 64,
                "summary": "", "started_at": 1765800000.0, "finished_at": None, "updated_at": 1765800000.0,
                "gates": gates if gates is not None else [], "fence_diff": "", "confirmation": None}
    response.update(changes)
    return response


def _pass_response() -> dict[str, Any]:
    return _gate_response("pass", [_gate(g) for g in GATE_IDS], finished_at=1765800012.0)


def _fail_response() -> dict[str, Any]:
    gates = [_gate("refs"), _gate("main-drift"), _gate("range"),
             _gate("tests", "fail", "passed=10, failed=2", XSS_LOG)]
    return _gate_response("fail", gates, finished_at=1765800012.0)


def _error(reason: str, message: str = "komunikat serwera") -> dict[str, Any]:
    return {"status": "error", "reason": reason, "message": message}


def _details() -> dict[str, Any]:
    return {"ticket": TICKET, "title": f"Tytuł {TICKET}", "status": "READY_FOR_REVIEW", "role": "ui-developer",
            "primary_role": "ui-developer", "verifier_role": "contract-fence-reviewer", "verification_round": 1,
            "allowed_paths": ["web/"], "fence_committed": True, "depends_on": [], "is_blocked": False,
            "blocked_by": [], "blocked_by_repo": {}, "dependency_warnings": [], "path_conflicts_with": [],
            "content": f"# {TICKET}", "file_path": f"docs/tasks/{TICKET}.md",
            "receipt": {"zmieniono": "", "zmierzono": "", "nie_uruchomiono": "", "co_by_to_obaliło": ""}}


class GatePage:
    """Strona z atrapami bramki: kolejka odpowiedzi `GET` (ostatnia zostaje), odpowiedzi akcji i zapisu odbioru."""

    def __init__(self, page: Any, base_url: str) -> None:
        self.page = page
        self.statuses: list[tuple[int, dict[str, Any]]] = []
        self.actions: dict[str, tuple[int, dict[str, Any]]] = {}
        self.posted: dict[str, list[dict[str, Any]]] = {"run": [], "confirm": [], "mode": [], "signoff": []}
        self.mode_get: tuple[int, dict[str, Any]] = (200, {"status": "ok", "repo": REPO, "mode": "warn"})
        self.mode_post: tuple[int, dict[str, Any]] | None = None
        self.signoff: tuple[int, dict[str, Any]] = (409, _error("merge_gate_failed", "Bramka scalenia jest czerwona."))
        self.page_errors: list[str] = []
        page.on("pageerror", lambda err: self.page_errors.append(str(err)))
        page.clock.install()
        page.add_init_script(INIT_SCRIPT)
        page.route(re.compile(rf".*/api/merge-gate/{REPO}/mode$"), self._mode_route)
        page.route(re.compile(rf".*/api/merge-gate/{REPO}/{TICKET}(/run|/confirm)?$"), self._gate_route)
        page.route(re.compile(rf".*/api/tasks/{REPO}/{TICKET}$"), lambda route: _fulfill(route, _details()))
        page.route(re.compile(rf".*/api/tasks/{REPO}/{TICKET}/signoff-draft$"), lambda route: _fulfill(route, {
            "status": "ok", "ticket": TICKET, "source": "agentpulse", "available": False, "reason": "brak szkicu",
            "verdict_stale": None, "draft": None, "draft_stale": None, "facts_draft": None}))
        page.route(re.compile(rf".*/api/tasks/{REPO}/{TICKET}/signoff-progress$"),
                   lambda route: _fulfill(route, {"steps": [], "total_duration_ms": 0}))
        page.route(re.compile(rf".*/api/tasks/{REPO}/{TICKET}/signoff$"), self._signoff_route)
        page.route(re.compile(r".*/api/config$"), lambda route: _fulfill(route, {
            "status": "ok", "config": {}, "git_identity": {"git_user_name": "Jan Testowy", "git_user_email": "jan@example.test"}}))
        page.goto(f"{base_url}/index.html")
        page.wait_for_load_state("networkidle")

    def _gate_route(self, route: Any) -> None:
        action = route.request.url.rsplit("/", 1)[-1]
        if action in ("run", "confirm"):
            self.posted[action].append(json.loads(route.request.post_data or "{}"))
            status, payload = self.actions[action]
            _fulfill(route, payload, status)
            return
        status, payload = self.statuses[0] if len(self.statuses) == 1 else self.statuses.pop(0)
        _fulfill(route, payload, status)

    def _mode_route(self, route: Any) -> None:
        if route.request.method == "POST":
            body = json.loads(route.request.post_data or "{}")
            self.posted["mode"].append(body)
            status, payload = self.mode_post or (200, {"status": "ok", "repo": REPO, "mode": body.get("mode")})
            _fulfill(route, payload, status)
            return
        _fulfill(route, self.mode_get[1], self.mode_get[0])

    def _signoff_route(self, route: Any) -> None:
        self.posted["signoff"].append(json.loads(route.request.post_data or "{}"))
        _fulfill(route, self.signoff[1], self.signoff[0])

    def open(self, *statuses: tuple[int, dict[str, Any]] | dict[str, Any]) -> Any:
        self.statuses = [s if isinstance(s, tuple) else (200, s) for s in statuses]
        self.page.evaluate(f"() => openTaskModal('{REPO}', '{TICKET}')")
        return self.panel

    @property
    def panel(self) -> Any:
        return self.page.locator("#merge-gate-panel")

    def calls(self, prefix: str = "") -> list[str]:
        return [c for c in self.page.evaluate("window.__calls") if c.startswith(prefix)]

    def gate_gets(self) -> int:
        return len(self.calls(f"GET /api/merge-gate/{REPO}/{TICKET}"))


@pytest.fixture
def gp(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> Any:
    base_url, counter = browser_server
    view = GatePage(browser_context.new_page(), base_url)
    yield view
    assert counter.count == 0, f"Żądania dotarły do blokowanych endpointów: {counter.intercepted_calls}"
    assert view.page_errors == [], f"Błędy strony: {view.page_errors}"


def _verdict(panel: Any) -> Any:
    return panel.locator(".merge-gate-verdict")


def test_i_pass_shows_green_verdict_and_four_gates(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_pass_response())
    expect_api(_verdict(panel)).to_have_text("Zielona")
    expect_api(_verdict(panel)).to_have_class(re.compile(r"\bmerge-gate-pass\b"))
    expect_api(panel.locator(".merge-gate-gate")).to_have_count(4)
    assert panel.locator(".merge-gate-gate-id").all_inner_texts() == list(GATE_IDS)
    expect_api(panel.locator(".merge-gate-meta")).to_contain_text(f"HEAD {HEAD[:7]} · main {MAIN[:7]}")
    expect_api(panel.locator(".merge-gate-mode")).to_contain_text("block")


def test_ii_fail_shows_red_test_names_and_log_as_text(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_fail_response())
    expect_api(_verdict(panel)).to_have_text("Czerwona")
    tests_gate = panel.locator('.merge-gate-gate[data-gate="tests"]')
    expect_api(tests_gate.locator("summary")).to_contain_text("passed=10, failed=2")
    tests_gate.locator("summary").click()
    log = tests_gate.locator("pre.merge-gate-log")
    expect_api(log).to_be_visible()
    expect_api(log).to_contain_text("FAILED tests/test_a.py::test_one")
    expect_api(log).to_contain_text("FAILED tests/test_b.py::test_two")
    assert log.text_content() == XSS_LOG
    assert panel.locator("img").count() == 0
    gp.page.clock.run_for(POLL_MS)
    assert gp.page.evaluate("window.__xss") == 0


def test_iii_running_shows_progress_then_pass_and_polling_stops(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_gate_response("running", [_gate("refs"), _gate("main-drift")]), _pass_response())
    expect_api(panel.locator(".merge-gate-progress-text")).to_have_text("Postęp: 2 z 4 bramek")
    expect_api(_verdict(panel)).to_have_text("W toku")
    expect_api(panel.locator(".merge-gate-run")).to_have_count(0)
    assert gp.gate_gets() == 1
    gp.page.clock.run_for(POLL_MS)
    expect_api(_verdict(panel)).to_have_text("Zielona")
    expect_api(panel.locator(".merge-gate-progress-text")).to_have_count(0)
    assert gp.gate_gets() == 2
    gp.page.clock.run_for(POLL_MS * 3)
    assert gp.gate_gets() == 2


def test_iv_panel_buttons_and_enter_never_submit_signoff(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_fail_response())
    expect_api(panel.locator(".merge-gate-confirm")).to_be_visible()
    types = panel.locator("button").evaluate_all("els => els.map(el => el.getAttribute('type'))")
    assert types and all(t == "button" for t in types), f"przyciski panelu bez type=button: {types}"
    panel.locator(".merge-gate-reason").fill("krótki")
    panel.locator(".merge-gate-confirm").click()
    panel.locator(".merge-gate-reason").press("Enter")
    expect_api(panel.locator(".merge-gate-message")).to_have_text(REASON_REQUIRED_TEXT)
    gp.actions["run"] = (202, _gate_response("queued"))
    panel.locator(".merge-gate-run").click()
    expect_api(_verdict(panel)).to_have_text("W kolejce")
    expect_api(panel.locator(".merge-gate-run")).to_have_count(0)
    assert gp.posted["run"] == [{}]
    assert gp.posted["confirm"] == []
    assert gp.calls("POST /api/tasks/") == [] and gp.posted["signoff"] == []


def test_v_needs_confirmation_shows_fence_diff_and_confirms_with_empty_reason(gp: GatePage, expect_api: Any) -> None:
    diff = "--- a/docs/tasks/AGP-401.md\n+++ b/docs/tasks/AGP-401.md\n+- `web/nowy\\.js`"
    panel = gp.open(_gate_response("needs_confirmation", [_gate(g) for g in GATE_IDS], fence_diff=diff))
    expect_api(panel.locator("pre.merge-gate-fence-diff")).to_have_text(diff)
    confirmation = {"confirmed_at": 1765800100.0, "reason": "", "session_hash": "s" * 16, "tree_hash": "a" * 64}
    gp.actions["confirm"] = (200, _gate_response("confirmed", [_gate(g) for g in GATE_IDS], confirmation=confirmation))
    panel.locator(".merge-gate-confirm").click()
    expect_api(_verdict(panel)).to_have_text("Potwierdzona przez człowieka")
    expect_api(panel.locator(".merge-gate-confirmation")).to_contain_text("Potwierdzono")
    assert gp.posted["confirm"] == [{"head": HEAD, "reason": ""}]


def test_vi_fail_confirm_needs_ten_characters(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_fail_response())
    reason = panel.locator(".merge-gate-reason")
    reason.fill("123456789")
    panel.locator(".merge-gate-confirm").click()
    expect_api(panel.locator(".merge-gate-message")).to_have_text(REASON_REQUIRED_TEXT)
    assert gp.posted["confirm"] == []
    confirmation = {"confirmed_at": 1765800100.0, "reason": "1234567890", "session_hash": "s" * 16, "tree_hash": "a" * 64}
    gp.actions["confirm"] = (200, _gate_response("confirmed", confirmation=confirmation))
    reason.fill("1234567890")
    panel.locator(".merge-gate-confirm").click()
    expect_api(panel.locator(".merge-gate-confirmation")).to_contain_text("powód: 1234567890")
    assert gp.posted["confirm"] == [{"head": HEAD, "reason": "1234567890"}]


def test_vii_human_session_required_shown_in_panel(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_fail_response())
    gp.actions["confirm"] = (403, _error("human_session_required"))
    panel.locator(".merge-gate-reason").fill("Znany niestabilny test sieci")
    panel.locator(".merge-gate-confirm").click()
    expect_api(panel.locator(".merge-gate-message")).to_have_text(SESSION_REQUIRED_TEXT)
    expect_api(_verdict(panel)).to_have_text("Czerwona")
    assert len(gp.posted["confirm"]) == 1


def test_viii_off_is_one_line_without_buttons(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_gate_response("off", mode="off"))
    expect_api(panel).to_have_text(OFF_TEXT)
    expect_api(panel.locator("button")).to_have_count(0)
    expect_api(panel.locator(".merge-gate-gate")).to_have_count(0)


def test_ix_signoff_refused_by_gate_refreshes_panel(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_gate_response("missing"), _fail_response())
    expect_api(_verdict(panel)).to_have_text("Brak wyniku dla bieżącego HEAD")
    for selector in SIGNOFF_FIELDS:
        gp.page.locator(selector).fill("treść odbioru")
    gp.page.locator("#btn-submit-signoff").click()
    expect_api(_verdict(panel)).to_have_text("Czerwona")
    expect_api(gp.page.locator("#signoff-feedback")).to_contain_text("Bramka scalenia jest czerwona.")
    assert len(gp.posted["signoff"]) == 1
    assert gp.gate_gets() == 2


def test_x_settings_mode_select_reads_saves_and_reverts_on_error(gp: GatePage, expect_api: Any) -> None:
    gp.page.evaluate("() => openSettingsModal('daemon')")
    select = gp.page.locator(f'.daemon-repo-row[data-repo="{REPO}"] select.daemon-repo-merge-gate')
    expect_api(select).to_be_enabled()
    expect_api(select).to_have_value("warn")
    expect_api(select).to_have_attribute("title", "Bramka scalenia")
    select.select_option("block")
    expect_api(gp.page.locator(".toast-success")).to_contain_text("Bramka scalenia ProbaRepo")
    assert gp.posted["mode"] == [{"mode": "block"}]
    expect_api(select).to_have_value("block")
    gp.mode_post = (403, _error("human_session_required"))
    select.select_option("off")
    expect_api(gp.page.locator(".toast-error")).to_contain_text(SESSION_REQUIRED_TEXT)
    expect_api(select).to_have_value("block")
    assert gp.posted["mode"] == [{"mode": "block"}, {"mode": "off"}]


def test_xi_closing_modal_while_running_stops_polling(gp: GatePage, expect_api: Any) -> None:
    panel = gp.open(_gate_response("running", [_gate("refs")]))
    expect_api(_verdict(panel)).to_have_text("W toku")
    gp.page.evaluate("() => closeTaskModal()")
    before = gp.gate_gets()
    gp.page.clock.run_for(POLL_MS * 3)
    assert gp.gate_gets() == before
