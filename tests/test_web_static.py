"""Testy statyczne frontendu (AGP-060): płynność GUI bez środowiska JS.

Pytest czyta pliki `web/*` i sprawdza niezmienniki z płotu `docs/tasks/AGP-060.md`:
a) każde `setInterval` w `web/app.js` i `web/terminal.html` leży wyłącznie wewnątrz pomocnika
   `startVisiblePoll`, a cykliczne odpytywania idą przez ten pomocnik;
b) pomocnik pomija wywołanie przy `document.hidden`, rejestruje `visibilitychange` i ma flagę „w toku”;
c) funkcje renderujące porównują sygnaturę danych przed przypisaniem `innerHTML`;
d) `web/styles.css`: `@keyframes` bez `box-shadow` / `filter`, `.modal-backdrop` bez `backdrop-filter`,
   blok `prefers-reduced-motion: reduce`;
e) odznaka demona korzysta z `last_cycle_duration_ms` i `poll_interval_sec` (AGP-057);
f) podgląd Zarządcy nie nadpisuje tekstu bez zmiany i nie przewija bezwarunkowo na dół;
g) pliki `web/*` bez białych znaków na końcach wierszy (CLAUDE.md, reguła 10);
h) otwarcie okna decyzji i zmiana celu wymuszają przewinięcie podglądu na dół, cykl 3 s — nie.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
POLL_HELPER = "startVisiblePoll"
RENDER_HELPER = "renderIfChanged"


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def _block_span(source: str, open_index: int) -> tuple[int, int]:
    """Zwraca zakres [start, koniec) bloku `{...}` zaczynającego się od nawiasu w `open_index`."""
    assert source[open_index] == "{", "oczekiwano nawiasu otwierającego blok"
    depth = 0
    for index in range(open_index, len(source)):
        char = source[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return open_index, index + 1
    raise AssertionError("niezamknięty blok w źródle")


def _function_span(source: str, name: str) -> tuple[int, int]:
    match = re.search(rf"function\s+{re.escape(name)}\s*\([^)]*\)\s*\{{", source)
    assert match, f"brak funkcji {name}"
    return _block_span(source, match.end() - 1)


def _function_body(source: str, name: str) -> str:
    start, end = _function_span(source, name)
    return source[start:end]


def _assigned_function_body(source: str, target: str) -> str:
    """Treść funkcji przypisanej wyrażeniem, np. `window.name = function (...) {...}`."""
    match = re.search(rf"{re.escape(target)}\s*=\s*function\s*\([^)]*\)\s*\{{", source)
    assert match, f"brak przypisania funkcji {target}"
    start, end = _block_span(source, match.end() - 1)
    return source[start:end]


@pytest.fixture(scope="module")
def app_js() -> str:
    return _read("app.js")


@pytest.fixture(scope="module")
def terminal_html() -> str:
    return _read("terminal.html")


@pytest.fixture(scope="module")
def styles_css() -> str:
    return _read("styles.css")


# a) setInterval wyłącznie w pomocniku odpytywania widocznej karty
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html"])
def test_a_set_interval_only_inside_visible_poll_helper(file_name: str) -> None:
    source = _read(file_name)
    start, end = _function_span(source, POLL_HELPER)
    positions = [m.start() for m in re.finditer(r"\bsetInterval\s*\(", source)]
    assert positions, f"{file_name}: pomocnik powinien używać setInterval"
    outside = [source.count("\n", 0, pos) + 1 for pos in positions if not start <= pos < end]
    assert outside == [], f"{file_name}: setInterval poza {POLL_HELPER} w liniach {outside}"


@pytest.mark.parametrize(
    ("file_name", "polled"),
    [
        ("app.js", ["fetchAiSwitchStatus", "fetchDaemonStatus"]),
        ("terminal.html", ["loadActiveAgents", "pollDecisionHub"]),
    ],
)
def test_a_periodic_polls_use_helper(file_name: str, polled: list[str]) -> None:
    source = _read(file_name)
    for fn in polled:
        assert re.search(rf"{POLL_HELPER}\(\s*{fn}\s*,", source), f"{file_name}: {fn} poza {POLL_HELPER}"


def test_a_decision_hub_poll_covers_questions_and_preview(terminal_html: str) -> None:
    body = _function_body(terminal_html, "pollDecisionHub")
    assert "loadHerdrQuestions()" in body
    assert "refreshSupervisorPreview()" in body


@pytest.mark.parametrize(
    ("file_name", "constant", "value"),
    [
        ("app.js", "AI_SWITCH_POLL_MS", 5000),
        ("app.js", "DAEMON_STATUS_POLL_MS", 5000),
        ("terminal.html", "DECISION_HUB_POLL_MS", 3000),
        ("terminal.html", "AGENTS_POLL_MS", 2000),
    ],
)
def test_a_poll_intervals_unchanged(file_name: str, constant: str, value: int) -> None:
    assert re.search(rf"const\s+{constant}\s*=\s*{value}\s*;", _read(file_name)), f"{constant} != {value}"


# b) pomocnik: document.hidden, visibilitychange, flaga „w toku”
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html"])
def test_b_helper_skips_hidden_tab_and_overlapping_calls(file_name: str) -> None:
    body = _function_body(_read(file_name), POLL_HELPER)
    assert re.search(r"if\s*\(\s*document\.hidden\s*\|\|\s*isInFlight\s*\)\s*return\s*;", body), (
        "brak strażnika document.hidden / isInFlight przed wywołaniem"
    )
    assert "addEventListener('visibilitychange'" in body
    assert "isInFlight = true" in body
    assert re.search(r"\.finally\(\s*\(\)\s*=>\s*\{\s*isInFlight\s*=\s*false", body), "flaga w toku nie jest zwalniana"
    assert "clearInterval(" in body, "karta w tle powinna zatrzymywać rytm"


@pytest.mark.parametrize(
    ("file_name", "functions"),
    [("terminal.html", ["loadActiveAgents", "loadHerdrQuestions", "refreshSupervisorPreview"])],
)
def test_b_polled_functions_return_promise(file_name: str, functions: list[str]) -> None:
    source = _read(file_name)
    for fn in functions:
        assert "return fetch(" in _function_body(source, fn), f"{fn} nie zwraca Promise (flaga w toku nie działa)"


# c) sygnatura danych przed przypisaniem innerHTML
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html"])
def test_c_render_helper_compares_signature_before_inner_html(file_name: str) -> None:
    body = _function_body(_read(file_name), RENDER_HELPER)
    compare = re.search(r"renderedSignatures\.get\(\s*el\s*\)\s*===\s*signature", body)
    assign = body.find(".innerHTML =")
    assert compare and assign != -1
    assert compare.start() < assign, "porównanie sygnatury musi poprzedzać przypisanie innerHTML"
    assert "scrollTop" in body, "przewinięcie kontenerów nie jest zachowywane"
    assert "restoreFocusedChild(el, focusPath)" in body, "fokus klawiatury nie jest przywracany"
    assert ".focus(" in _function_body(_read(file_name), "restoreFocusedChild")


@pytest.mark.parametrize(
    ("file_name", "functions"),
    [
        ("app.js", ["renderRepositories", "renderTasksAccordion", "renderTasksAndContracts"]),
        ("terminal.html", ["loadActiveAgents", "loadHerdrQuestions"]),
    ],
)
def test_c_render_functions_use_signature_helper(file_name: str, functions: list[str]) -> None:
    source = _read(file_name)
    for fn in functions:
        body = _function_body(source, fn)
        assert f"{RENDER_HELPER}(" in body, f"{fn} nie porównuje sygnatury"
        assert ".innerHTML =" not in body, f"{fn} przypisuje innerHTML z pominięciem sygnatury"


def test_c_accordion_signature_covers_ui_state(app_js: str) -> None:
    body = _function_body(app_js, "renderTasksAccordion")
    for state in ("expandedRepos", "currentTaskStatusFilter", "launchingTickets"):
        assert state in body, f"sygnatura akordeonu pomija {state}"


# d) tańsze efekty CSS
def _keyframes_blocks(source: str) -> list[tuple[str, str]]:
    blocks = []
    for match in re.finditer(r"@keyframes\s+([\w-]+)\s*\{", source):
        start, end = _block_span(source, match.end() - 1)
        blocks.append((match.group(1), source[start:end]))
    return blocks


@pytest.mark.parametrize("file_name", ["styles.css", "terminal.html"])
def test_d_keyframes_animate_only_compositor_properties(file_name: str) -> None:
    blocks = _keyframes_blocks(_read(file_name))
    assert blocks or file_name == "terminal.html"
    for name, body in blocks:
        assert not re.search(r"(?<![\w-])(box-shadow|filter)\s*:", body), f"@keyframes {name} animuje box-shadow/filter"


def test_d_pulse_soft_uses_opacity(styles_css: str) -> None:
    pulse = dict(_keyframes_blocks(styles_css)).get("pulse-soft")
    assert pulse is not None and "opacity" in pulse
    assert re.search(r"\.pill-in-progress::after\s*\{[^}]*animation:\s*pulse-soft", styles_css)


def test_d_modal_backdrop_without_backdrop_filter(styles_css: str) -> None:
    rules = re.findall(r"\.modal-backdrop\s*\{([^}]*)\}", styles_css)
    assert rules, "brak reguły .modal-backdrop"
    for rule in rules:
        assert "backdrop-filter" not in rule


def test_d_prefers_reduced_motion_disables_animations(styles_css: str) -> None:
    match = re.search(r"@media\s*\(\s*prefers-reduced-motion:\s*reduce\s*\)\s*\{", styles_css)
    assert match, "brak bloku prefers-reduced-motion: reduce"
    start, end = _block_span(styles_css, match.end() - 1)
    assert re.search(r"animation:\s*none\s*!important", styles_css[start:end])


# e) rzeczywisty czas cyklu demona w odznace
def test_e_daemon_badge_shows_cycle_duration(app_js: str) -> None:
    body = _function_body(app_js, "updateDaemonBadge")
    assert "describeDaemonCycle(" in body
    cycle = _function_body(app_js, "describeDaemonCycle")
    for token in ("last_cycle_duration_ms", "poll_interval_sec", "brak cyklu", "cykl dłuższy niż interwał"):
        assert token in cycle, f"describeDaemonCycle pomija {token}"
    assert "daemon-badge-slow" in body


def test_e_daemon_slow_badge_style_exists(styles_css: str) -> None:
    assert ".daemon-badge-slow" in styles_css


# f) podgląd Zarządcy bez skoku przewinięcia co 3 s
def test_f_supervisor_preview_skips_unchanged_text_and_keeps_scroll(terminal_html: str) -> None:
    body = _function_body(terminal_html, "refreshSupervisorPreview")
    compare = re.search(r"const\s+isUnchanged\s*=\s*supervisorLiveOutput\.textContent\s*===\s*nextText\s*;", body)
    assign = body.find("supervisorLiveOutput.textContent = nextText")
    assert compare and assign != -1, "brak porównania nowego tekstu z bieżącym"
    assert compare.start() < assign, "porównanie tekstu musi poprzedzać przypisanie textContent"
    assert re.search(r"if\s*\(\s*isUnchanged\s*&&\s*!forceBottom\s*\)\s*return\s*;", body), (
        "ten sam tekst bez forceBottom musi kończyć bez zmiany tekstu i przewinięcia"
    )
    for line in body.splitlines():
        if "supervisorLiveOutput.textContent = nextText" in line:
            assert re.match(r"\s*if\s*\(\s*!isUnchanged\s*\)", line), f"nadpisanie bez zmiany tekstu: {line.strip()}"
    scroll = "supervisorLiveOutput.scrollTop = supervisorLiveOutput.scrollHeight"
    for line in body.splitlines():
        if scroll in line:
            assert re.match(r"\s*if\s*\(\s*forceBottom\s*\|\|\s*isAtBottom\s*\)", line), (
                f"przewinięcie bezwarunkowe: {line.strip()}"
            )
    assert "PREVIEW_STICK_TO_BOTTOM_PX" in body


def test_f_supervisor_preview_keeps_closed_modal_guard(terminal_html: str) -> None:
    body = _function_body(terminal_html, "refreshSupervisorPreview")
    assert re.search(r"classList\.contains\('open'\)\)\s*return\s+Promise\.resolve\(\)\s*;", body)


# g) higiena białych znaków
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html", "styles.css"])
def test_g_no_trailing_whitespace(file_name: str) -> None:
    lines = _read(file_name).split("\n")
    bad = [number for number, line in enumerate(lines, start=1) if line != line.rstrip()]
    assert bad == [], f"{file_name}: białe znaki na końcu wierszy {bad[:10]}"


# h) podgląd na dole po otwarciu okna decyzji i zmianie celu; cykl 3 s bez wymuszenia
FORCE_BOTTOM_CALL = r"refreshSupervisorPreview\(\s*\{\s*forceBottom:\s*true\s*\}\s*\)"


def test_h_preview_reads_force_bottom_option(terminal_html: str) -> None:
    start = terminal_html.find("function refreshSupervisorPreview(options)")
    assert start != -1, "refreshSupervisorPreview nie przyjmuje opcji"
    assert "options.forceBottom === true" in _function_body(terminal_html, "refreshSupervisorPreview")


@pytest.mark.parametrize("target", ["window.switchModalChatTarget", "openDecisionModal"])
def test_h_target_switch_and_modal_open_force_bottom(terminal_html: str, target: str) -> None:
    if target.startswith("window."):
        body = _assigned_function_body(terminal_html, target)
    else:
        body = _function_body(terminal_html, target)
    assert re.search(FORCE_BOTTOM_CALL, body), f"{target} nie wymusza przewinięcia podglądu na dół"


def test_h_periodic_poll_does_not_force_bottom(terminal_html: str) -> None:
    body = _function_body(terminal_html, "pollDecisionHub")
    assert "refreshSupervisorPreview()" in body
    assert "forceBottom" not in body, "cykl 3 s nie może ściągać użytkownika na dół"
