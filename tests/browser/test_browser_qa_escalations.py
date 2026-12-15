"""Testy przeglądarkowe AGP-222: sekcja eskalacji QA w Centrum Decyzji i opcja A jednym przyciskiem (Playwright)."""
from __future__ import annotations

import json
import re
from typing import Any

from src.domain.supervisor_escalation import OPTION_CATALOG
from tests.browser.conftest import ServerCallCounter

OPTIONS = [{"key": k, "text": t} for k, t in OPTION_CATALOG]
EID_DIAG = "e-AGP-900-a1b2c3"
EID_PEND = "e-AGP-901-a1b2c3"
EID_STALE = "e-AGP-902-a1b2c3"


def _esc(eid: str, ticket: str, *, diagnosis: dict[str, str] | None = None, fix_sent: bool = False, head_stale: bool | None = False) -> dict[str, Any]:
    return {
        "id": eid, "repo": "AgentPulse", "ticket": ticket, "round": 2, "head": "abc1234",
        "state": "DIAGNOSED" if diagnosis else "PENDING_SUPERVISOR", "created_at": 1796025600.0,
        "waiting_s": 42, "diagnosis": diagnosis, "fix_sent": fix_sent, "head_stale": head_stale,
    }


def _fulfill(route: Any, status: int, payload: dict[str, Any]) -> None:
    route.fulfill(status=status, content_type="application/json", body=json.dumps(payload, ensure_ascii=False))


def _open_page(context: Any, base_url: str, escalations: list[dict[str, Any]], fix_resp: tuple[int, dict[str, Any]] | None = None) -> tuple[Any, list[str], list[str]]:
    page = context.new_page()
    errors: list[str] = []
    posts: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.route(re.compile(r".*/api/herdr/questions$"), lambda r: _fulfill(r, 200, {"status": "ok", "pending_human": {}, "resolved_by_planner": [], "total_pending_human_count": 0, "total_resolved_count": 0}))
    page.route(re.compile(r".*/api/supervisor/escalations$"), lambda r: _fulfill(r, 200, {"status": "ok", "options": OPTIONS, "escalations": escalations}))

    def _on_fix(route: Any) -> None:
        posts.append(route.request.url)
        code, body = fix_resp or (200, {"status": "ok", "event_id": EID_DIAG, "ticket": "AGP-900", "prompt_path": ".agentpulse/prompts/AGP-900-fix-r2-owner.md"})
        _fulfill(route, code, body)

    page.route(re.compile(r".*/api/supervisor/escalations/[^/]+/fix$"), _on_fix)
    page.goto(f"{base_url}/terminal.html")
    page.wait_for_load_state("networkidle")
    page.evaluate("() => window.loadQaEscalations()")
    return page, errors, posts


def test_c_empty_section_and_badge(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> None:
    base_url, counter = browser_server
    page, errors, _ = _open_page(browser_context, base_url, [])
    assert page.locator("#badge-qa-escalations").text_content() == "0"
    assert page.locator("#container-qa-escalations").text_content().strip() == "Brak eskalacji QA."
    assert (counter.count, errors) == (0, [])


def test_c_cards_pending_diagnosed_stale_and_literal_html(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> None:
    base_url, counter = browser_server
    diag_html = {"option": "B", "cause": "Brak <b>tagu</b> w płocie", "rationale": '<img src=x onerror="window.__xss=1">'}
    escs = [
        _esc(EID_PEND, "AGP-901", diagnosis=None),
        _esc(EID_DIAG, "AGP-900", diagnosis=diag_html, head_stale=False),
        _esc(EID_STALE, "AGP-902", diagnosis={"option": "A", "cause": "c", "rationale": "r"}, head_stale=True),
    ]
    page, errors, _ = _open_page(browser_context, base_url, escs)
    assert page.locator("#badge-qa-escalations").text_content() == "3"
    pend = page.locator(f".qa-escalation-card[data-escalation-id='{EID_PEND}']")
    assert "Zarządca przygotowuje diagnozę (poziom Z2) — w Z1 diagnozy nie będzie." in pend.text_content()
    assert pend.locator("button[data-escalation-id]").count() == 0

    diag_card = page.locator(f".qa-escalation-card[data-escalation-id='{EID_DIAG}']")
    assert "Brak <b>tagu</b> w płocie" in diag_card.text_content()
    assert '<img src=x onerror="window.__xss=1">' in diag_card.text_content()
    assert "rekomendacja Zarządcy" in diag_card.locator(".qa-option-recommended").text_content()
    assert diag_card.locator("b, img").count() == 0
    assert diag_card.locator(f"button[data-escalation-id='{EID_DIAG}']").count() == 1
    assert diag_card.locator("button").count() == 1

    stale_card = page.locator(f".qa-escalation-card[data-escalation-id='{EID_STALE}']")
    assert stale_card.locator("button[data-escalation-id]").count() == 0
    assert "Na gałęzi są nowe commity po eskalacji" in stale_card.text_content()
    assert (page.evaluate("() => typeof window.__xss"), counter.count, errors) == ("undefined", 0, [])


def test_c_option_a_confirm_success_and_409_error(browser_context: Any, browser_server: tuple[str, ServerCallCounter]) -> None:
    base_url, counter = browser_server
    esc = _esc(EID_DIAG, "AGP-900", diagnosis={"option": "A", "cause": "c", "rationale": "r"})
    page, errors, posts = _open_page(browser_context, base_url, [esc])
    page.on("dialog", lambda d: d.accept())
    btn = page.locator(f"button[data-escalation-id='{EID_DIAG}']")
    btn.evaluate("el => el.click()")
    note = page.locator(f".qa-escalation-card[data-escalation-id='{EID_DIAG}'] .qa-escalation-note")
    page.wait_for_function("() => document.querySelector('.qa-escalation-note').textContent.includes('Zlecenie wysłane:')")
    assert note.text_content() == "Zlecenie wysłane: .agentpulse/prompts/AGP-900-fix-r2-owner.md"
    assert btn.is_hidden() and len(posts) == 1 and posts[0].endswith(f"/api/supervisor/escalations/{EID_DIAG}/fix")

    page_err, errors2, posts2 = _open_page(
        browser_context, base_url, [esc], (409, {"status": "error", "reason": "executor_unavailable", "message": "Karta wykonawcy AGP-900 niedostępna"}),
    )
    page_err.on("dialog", lambda d: d.accept())
    page_err.locator(f"button[data-escalation-id='{EID_DIAG}']").evaluate("el => el.click()")
    page_err.wait_for_function("() => document.querySelector('.qa-escalation-note').textContent.includes('niedostępna')")
    assert "Karta wykonawcy AGP-900 niedostępna" in page_err.locator(".qa-escalation-note").text_content()
    unexpected_err = [e for e in errors2 if "status of 409 (Conflict)" not in e]
    assert (len(posts2), counter.count, errors, unexpected_err) == (1, 0, [], [])
