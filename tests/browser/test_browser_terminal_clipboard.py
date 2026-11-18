"""Testy przeglądarkowe kopiowania ze schowka Web Terminala (AGP-136).

Odtwarzają obsługę OSC 52 jedną ścieżką, komunikat sukcesu z długością i podglądem,
przycisk ponowienia przy odrzuceniu zapisu, brak cichego zapisu starego tekstu przy
kolejnych gestach oraz wyścigi między równoległymi próbami zapisu.
"""
from __future__ import annotations

import base64
import re
from typing import Any

from tests.browser.conftest import ServerCallCounter

CLIPBOARD_INIT_SCRIPT = """
(() => {
  const ctrl = {
    rejectWriteText: false,
    rejectExecCommand: false,
    delayResolveMsByText: {},
    delayRejectMsByText: {},
    delayedPromises: [],
    execCopyCalls: [],
    origWriteText: null,
    origReadText: null,
  };
  window.__clipTestCtrl = ctrl;

  const origWrite = Clipboard.prototype.writeText;
  const origRead = Clipboard.prototype.readText;
  ctrl.origWriteText = (text) => origWrite.call(navigator.clipboard, text);
  ctrl.origReadText = () => origRead.call(navigator.clipboard);

  Clipboard.prototype.writeText = function (text) {
    if (ctrl.rejectWriteText) {
      return Promise.reject(new DOMException('Clipboard write denied', 'NotAllowedError'));
    }
    const rejectDelay = ctrl.delayRejectMsByText[text];
    if (typeof rejectDelay === 'number') {
      const p = new Promise((_, reject) => {
        setTimeout(() => reject(new DOMException('Delayed clipboard deny', 'NotAllowedError')), rejectDelay);
      });
      ctrl.delayedPromises.push(p.catch(() => {}));
      return p;
    }
    const resolveDelay = ctrl.delayResolveMsByText[text];
    if (typeof resolveDelay === 'number') {
      const writePromise = origWrite.call(this, text);
      const p = writePromise.then(
        () => new Promise((resolve) => setTimeout(resolve, resolveDelay))
      );
      ctrl.delayedPromises.push(p);
      return p;
    }
    return origWrite.call(this, text);
  };

  const origExecCommand = document.execCommand.bind(document);
  document.execCommand = function (cmd, ...args) {
    if (String(cmd).toLowerCase() === 'copy') {
      const active = document.activeElement;
      const value = active && 'value' in active ? String(active.value) : '';
      ctrl.execCopyCalls.push(value);
      if (ctrl.rejectExecCommand) {
        return false;
      }
    }
    return origExecCommand(cmd, ...args);
  };
})();
"""


def _osc52_sequence(text: str) -> str:
    b64 = base64.b64encode(text.encode("utf-8")).decode("ascii")
    return f"\x1b]52;c;{b64}\x07"


def _open_terminal_page(
    browser_context: Any,
    base_url: str,
    expect_api: Any,
) -> tuple[Any, list[str], list[str]]:
    browser_context.grant_permissions(["clipboard-read", "clipboard-write"], origin=base_url)
    page = browser_context.new_page()
    console_errors: list[str] = []
    page_errors: list[str] = []
    page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.add_init_script(CLIPBOARD_INIT_SCRIPT)

    response = page.goto(f"{base_url}/terminal.html")
    assert response is not None and response.status == 200
    page.wait_for_load_state("networkidle")
    expect_api(page.locator("#terminal-ws-indicator")).to_contain_text(re.compile(r"połączono", re.I))
    expect_api(page.locator("#status-label")).to_contain_text("Połączono")
    return page, console_errors, page_errors


def _send_osc52(page: Any, text: str) -> None:
    seq = _osc52_sequence(text)
    page.evaluate("(data) => new Promise((resolve) => term.write(data, resolve))", seq)


def _send_osc52_pair(page: Any, first: str, second: str) -> None:
    seq_first = _osc52_sequence(first)
    seq_second = _osc52_sequence(second)
    page.evaluate(
        "([a, b]) => new Promise((resolve) => term.write(a, () => term.write(b, resolve)))",
        [seq_first, seq_second],
    )


def _set_clipboard_control(page: Any, **kwargs: Any) -> None:
    page.evaluate("(opts) => Object.assign(window.__clipTestCtrl, opts)", kwargs)


def _read_clipboard(page: Any) -> str:
    return page.evaluate("() => window.__clipTestCtrl.origReadText()")


def _write_clipboard(page: Any, text: str) -> None:
    page.evaluate("(t) => window.__clipTestCtrl.origWriteText(t)", text)


def _retry_buttons(page: Any) -> Any:
    return page.locator(".status-left button.btn-quick-action")


def _assert_clean_session(
    server_counter: ServerCallCounter,
    console_errors: list[str],
    page_errors: list[str],
) -> None:
    assert server_counter.count == 0, f"Żądania do zablokowanych endpointów: {server_counter.intercepted_calls}"
    assert console_errors == [], f"Błędy konsoli: {console_errors}"
    assert page_errors == [], f"Błędy strony: {page_errors}"


def test_osc52_success_updates_clipboard_and_status_hint(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """(a) Udany zapis OSC 52 wpisuje tekst do schowka, formatuje komunikat i nie woła execCommand."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    status_label = page.locator("#status-label")

    short_multi = "Pierwsza\ndruga linia"
    _send_osc52(page, short_multi)
    expect_api(status_label).to_have_text(re.compile(rf"Skopiowano: {len(short_multi)} zn\. «Pierwsza⏎druga linia»"))
    assert _read_clipboard(page) == short_multi
    assert page.evaluate("() => window.__clipTestCtrl.execCopyCalls") == []
    expect_api(_retry_buttons(page)).to_have_count(0)

    exact_40 = "x" * 40
    _send_osc52(page, exact_40)
    expect_api(status_label).to_have_text(f"📋 Skopiowano: 40 zn. «{exact_40}»")
    assert _read_clipboard(page) == exact_40

    over_40 = "a" * 45
    _send_osc52(page, over_40)
    expect_api(status_label).to_have_text(f"📋 Skopiowano: 45 zn. «{'a' * 40}…»")
    assert _read_clipboard(page) == over_40

    _assert_clean_session(server_counter, console_errors, page_errors)


def test_osc52_rejection_keeps_previous_clipboard_and_retry_recovers(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """(b) Odrzucenie B po A zostawia A w schowku i daje przycisk dla B; kliknięcie zapisuje B i usuwa przycisk."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    status_label = page.locator("#status-label")

    text_a = "tekst-alfa"
    text_b = "tekst-bravo-dluzszy"
    _send_osc52(page, text_a)
    expect_api(status_label).to_contain_text("Skopiowano: 10 zn.")
    assert _read_clipboard(page) == text_a

    _set_clipboard_control(page, rejectWriteText=True, rejectExecCommand=True)
    _send_osc52(page, text_b)

    expect_api(status_label).to_contain_text("Nie skopiowano")
    assert _read_clipboard(page) == text_a

    retry_btn = _retry_buttons(page)
    expect_api(retry_btn).to_have_count(1)
    expect_api(retry_btn).to_be_visible()
    expect_api(retry_btn).to_have_text(f"📋 Kliknij, aby skopiować ({len(text_b)} zn.)")
    is_after_label = page.evaluate(
        "() => document.getElementById('status-label').nextElementSibling === document.querySelector('.status-left button.btn-quick-action')"
    )
    assert is_after_label is True

    _set_clipboard_control(page, rejectExecCommand=False)
    retry_btn.click()

    expect_api(retry_btn).to_have_count(0)
    expect_api(status_label).to_contain_text(f"Skopiowano: {len(text_b)} zn.")
    assert _read_clipboard(page) == text_b

    _assert_clean_session(server_counter, console_errors, page_errors)


def test_rejected_osc52_never_flushes_stale_text_on_subsequent_gesture(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """(c) Po odrzuconym A zwykły gest nie dopisuje A do schowka; kolejne udane B zastępuje stan i usuwa przycisk."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    status_label = page.locator("#status-label")
    retry_btn = _retry_buttons(page)

    start_clip = "START-SCHOWEK"
    text_a = "stary-odrzucony-A"
    text_b = "nowy-udany-B"
    _write_clipboard(page, start_clip)

    _set_clipboard_control(page, rejectWriteText=True, rejectExecCommand=True)
    _send_osc52(page, text_a)
    expect_api(retry_btn).to_have_text(f"📋 Kliknij, aby skopiować ({len(text_a)} zn.)")
    assert _read_clipboard(page) == start_clip

    _set_clipboard_control(page, rejectWriteText=False, rejectExecCommand=False)
    page.locator("#terminal-container").click()
    page.keyboard.press("Shift")
    page.keyboard.press("a")
    assert _read_clipboard(page) == start_clip

    _send_osc52(page, text_b)
    expect_api(retry_btn).to_have_count(0)
    expect_api(status_label).to_contain_text(f"Skopiowano: {len(text_b)} zn.")
    assert _read_clipboard(page) == text_b

    page.locator("#terminal-container").click()
    page.keyboard.press("b")
    assert _read_clipboard(page) == text_b

    _assert_clean_session(server_counter, console_errors, page_errors)


def test_consecutive_rejections_replace_retry_button_with_latest_text(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """(d) Dwa kolejne odrzucone zapisy zostawiają jeden przycisk opisujący nowszy tekst B."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    retry_btn = _retry_buttons(page)

    text_a = "krotki"
    text_b = "dluzszy-najnowszy"
    _set_clipboard_control(page, rejectWriteText=True, rejectExecCommand=True)
    _send_osc52(page, text_a)
    expect_api(retry_btn).to_have_text(f"📋 Kliknij, aby skopiować ({len(text_a)} zn.)")

    _send_osc52(page, text_b)
    expect_api(retry_btn).to_have_count(1)
    expect_api(retry_btn).to_have_text(f"📋 Kliknij, aby skopiować ({len(text_b)} zn.)")

    _set_clipboard_control(page, rejectWriteText=False, rejectExecCommand=False)
    retry_btn.click()
    expect_api(retry_btn).to_have_count(0)
    assert _read_clipboard(page) == text_b

    _assert_clean_session(server_counter, console_errors, page_errors)


def test_delayed_write_text_resolution_never_overwrites_newer_selection(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """(e) Później rozwiązana obietnica starszej próby A nie nadpisuje paska stanu po szybszej próbie B."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    status_label = page.locator("#status-label")

    text_a = "wolny-starszy-A"
    text_b = "szybki-nowszy-B"
    _set_clipboard_control(page, delayResolveMsByText={text_a: 250})
    _send_osc52_pair(page, text_a, text_b)

    expect_api(status_label).to_contain_text(f"Skopiowano: {len(text_b)} zn. «{text_b}»")
    page.evaluate("() => Promise.all(window.__clipTestCtrl.delayedPromises)")

    expect_api(status_label).to_contain_text(f"Skopiowano: {len(text_b)} zn. «{text_b}»")
    assert _read_clipboard(page) == text_b

    _assert_clean_session(server_counter, console_errors, page_errors)


def test_delayed_write_text_rejection_skips_exec_fallback_after_newer_selection(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """(e2) Opóźnione odrzucenie writeText(A) po udanym B nie wywołuje execCommand dla A i nie psuje B."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    status_label = page.locator("#status-label")

    text_a = "opozniona-porazka-A"
    text_b = "nowy-sukces-B"
    _set_clipboard_control(page, delayRejectMsByText={text_a: 250})
    _send_osc52_pair(page, text_a, text_b)

    expect_api(status_label).to_contain_text(f"Skopiowano: {len(text_b)} zn. «{text_b}»")
    page.evaluate("() => Promise.all(window.__clipTestCtrl.delayedPromises)")

    exec_calls = page.evaluate("() => window.__clipTestCtrl.execCopyCalls")
    assert text_a not in exec_calls
    expect_api(_retry_buttons(page)).to_have_count(0)
    expect_api(status_label).to_contain_text(f"Skopiowano: {len(text_b)} zn. «{text_b}»")
    assert _read_clipboard(page) == text_b

    _assert_clean_session(server_counter, console_errors, page_errors)


def test_source_specific_fallback_order(
    browser_context: Any,
    browser_server: tuple[str, ServerCallCounter],
    expect_api: Any,
) -> None:
    """OSC 52 przy odrzuceniu writeText sięga po execCommand; przycisk z gestu przy false w execCommand sięga po writeText."""
    base_url, server_counter = browser_server
    page, console_errors, page_errors = _open_terminal_page(browser_context, base_url, expect_api)
    status_label = page.locator("#status-label")
    retry_btn = _retry_buttons(page)

    _set_clipboard_control(page, rejectWriteText=True, rejectExecCommand=False)
    _send_osc52(page, "fallback-osc")
    expect_api(status_label).to_contain_text("Skopiowano: 12 zn. «fallback-osc»")
    assert page.evaluate("() => window.__clipTestCtrl.execCopyCalls") == ["fallback-osc"]
    assert _read_clipboard(page) == "fallback-osc"

    _set_clipboard_control(page, rejectWriteText=True, rejectExecCommand=True, execCopyCalls=[])
    _send_osc52(page, "fallback-gest")
    expect_api(retry_btn).to_have_count(1)

    _set_clipboard_control(page, rejectWriteText=False, rejectExecCommand=True, execCopyCalls=[])
    retry_btn.click()
    expect_api(retry_btn).to_have_count(0)
    expect_api(status_label).to_contain_text("Skopiowano: 13 zn. «fallback-gest»")
    assert page.evaluate("() => window.__clipTestCtrl.execCopyCalls") == ["fallback-gest"]
    assert _read_clipboard(page) == "fallback-gest"

    _assert_clean_session(server_counter, console_errors, page_errors)
