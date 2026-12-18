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
h) otwarcie okna decyzji i zmiana celu wymuszają przewinięcie podglądu na dół, cykl 3 s — nie;
i) AGP-064: cichy puls `/api/pulse` co 3 s z `If-None-Match`, przycisk startu czeka na zmianę statusu (limit 15 s),
   automatyczne odświeżenie nie przebudowuje modalu ani formularza Odbioru, dymek „gotowe do odbioru” tylko przy przejściu.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest
from web_sources import asset_group_source, local_assets, page_source, script_group_source

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
POLL_HELPER = "startVisiblePoll"
RENDER_HELPER = "renderIfChanged"


def _read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def _source(file_name: str) -> str:
    """Źródło do asercji: dla `terminal.html` cała strona z lokalnymi plikami CSS i JS (AGP-096),
    dla `app.js` grupa skryptów `app.js` i `app_*.js` z `index.html` w kolejności dokumentu (AGP-117),
    dla `styles.css` grupa arkuszy `styles.css` i `styles_*.css` z `index.html` w kolejności dokumentu (AGP-118)."""
    if file_name == "terminal.html":
        return page_source(file_name)
    if file_name == "app.js":
        return script_group_source("index.html", "app")
    if file_name == "styles.css":
        return asset_group_source("index.html", "styles", ".css")
    return _read(file_name)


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
    return _source("app.js")


@pytest.fixture(scope="module")
def terminal_html() -> str:
    return page_source("terminal.html")


@pytest.fixture(scope="module")
def styles_css() -> str:
    return _source("styles.css")


@pytest.fixture(scope="module")
def scrum_board_js() -> str:
    return _read("scrum_board.js")


@pytest.fixture(scope="module")
def index_html() -> str:
    return _read("index.html")


@pytest.fixture(scope="module")
def conflict_resolver_js() -> str:
    return _read("conflict_resolver.js")


# a) setInterval wyłącznie w pomocniku odpytywania widocznej karty
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html"])
def test_a_set_interval_only_inside_visible_poll_helper(file_name: str) -> None:
    source = _source(file_name)
    start, end = _function_span(source, POLL_HELPER)
    positions = [m.start() for m in re.finditer(r"\bsetInterval\s*\(", source)]
    assert positions, f"{file_name}: pomocnik powinien używać setInterval"
    outside = [source.count("\n", 0, pos) + 1 for pos in positions if not start <= pos < end]
    assert outside == [], f"{file_name}: setInterval poza {POLL_HELPER} w liniach {outside}"


@pytest.mark.parametrize(
    ("file_name", "polled"),
    [
        ("app.js", ["fetchAiSwitchStatus", "fetchDaemonStatus", "refreshPulseQuietly"]),
        ("terminal.html", ["loadActiveAgents", "pollDecisionHub"]),
    ],
)
def test_a_periodic_polls_use_helper(file_name: str, polled: list[str]) -> None:
    source = _source(file_name)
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
        ("app.js", "PULSE_POLL_MS", 3000),
        ("terminal.html", "DECISION_HUB_POLL_MS", 3000),
        ("terminal.html", "AGENTS_POLL_MS", 2000),
    ],
)
def test_a_poll_intervals_unchanged(file_name: str, constant: str, value: int) -> None:
    assert re.search(rf"const\s+{constant}\s*=\s*{value}\s*;", _source(file_name)), f"{constant} != {value}"


# b) pomocnik: document.hidden, visibilitychange, flaga „w toku”
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html"])
def test_b_helper_skips_hidden_tab_and_overlapping_calls(file_name: str) -> None:
    body = _function_body(_source(file_name), POLL_HELPER)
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
    source = _source(file_name)
    for fn in functions:
        assert "return fetch(" in _function_body(source, fn), f"{fn} nie zwraca Promise (flaga w toku nie działa)"


# c) sygnatura danych przed przypisaniem innerHTML
@pytest.mark.parametrize("file_name", ["app.js", "terminal.html"])
def test_c_render_helper_compares_signature_before_inner_html(file_name: str) -> None:
    body = _function_body(_source(file_name), RENDER_HELPER)
    compare = re.search(r"renderedSignatures\.get\(\s*el\s*\)\s*===\s*signature", body)
    assign = body.find(".innerHTML =")
    assert compare and assign != -1
    assert compare.start() < assign, "porównanie sygnatury musi poprzedzać przypisanie innerHTML"
    assert "scrollTop" in body, "przewinięcie kontenerów nie jest zachowywane"
    assert "restoreFocusedChild(el, focusPath)" in body, "fokus klawiatury nie jest przywracany"
    assert ".focus(" in _function_body(_source(file_name), "restoreFocusedChild")


@pytest.mark.parametrize(
    ("file_name", "functions"),
    [
        ("app.js", ["renderRepositories", "renderTasksAccordion", "renderTasksAndContracts"]),
        ("terminal.html", ["loadActiveAgents", "loadHerdrQuestions"]),
    ],
)
def test_c_render_functions_use_signature_helper(file_name: str, functions: list[str]) -> None:
    source = _source(file_name)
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
    blocks = _keyframes_blocks(_source(file_name))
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
@pytest.mark.parametrize(
    "file_name", sorted(path.name for pattern in ("*.html", "*.js", "*.css") for path in WEB.glob(pattern))
)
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


# i) AGP-064: automatyczna aktualizacja stanów zadań
SIGNOFF_FIELD_IDS = ("signoff-zmieniono", "signoff-zmierzono", "signoff-nie-uruchomiono", "signoff-co-by-to-obalilo")
AUTO_REFRESH_FUNCTIONS = (
    "refreshPulseQuietly",
    "applyPulseData",
    "restorePulseStatusBadge",
    "noteModalStatusChange",
    "notifyReadyForReview",
    "settleAwaitingLaunches",
    "restoreModalLaunchButton",
    "renderDashboard",
)


def test_i_quiet_pulse_only_via_visible_poll_and_sends_if_none_match(app_js: str) -> None:
    calls = [m.start() for m in re.finditer(r"\brefreshPulseQuietly\b", app_js)]
    definition = re.search(r"async\s+function\s+refreshPulseQuietly\s*\(", app_js)
    assert definition
    others = [pos for pos in calls if pos != definition.start() + len("async function ")]
    poll_call = re.search(r"startVisiblePoll\(\s*refreshPulseQuietly\s*,\s*PULSE_POLL_MS\s*\)", app_js)
    assert poll_call
    stray = [app_js.count("\n", 0, pos) + 1 for pos in others if not poll_call.start() <= pos < poll_call.end()]
    assert stray == [], f"refreshPulseQuietly wywołane poza startVisiblePoll w liniach {stray}"

    body = _function_body(app_js, "refreshPulseQuietly")
    assert re.search(r"'If-None-Match'\s*:\s*pulseEtag", body), "cichy puls nie wysyła If-None-Match"
    assert re.search(r"status\s*===\s*304", body), "brak obsługi 304"
    not_modified = body[body.find("=== 304"):]
    assert not_modified.find("return;") < not_modified.find("applyPulseData("), "304 nie może przebudowywać pulpitu"
    for noisy in ("Pobieranie...", "refresh-btn", "showToast("):
        assert noisy not in body, f"cichy puls nie powinien używać {noisy!r}"
    assert "showPulseConnectionError()" in body, "błąd sieci powinien dawać stan „Błąd połączenia”"
    assert "pulseEtag = response.headers.get('ETag')" in _function_body(app_js, "fetchPulse")


def test_i_launch_success_does_not_restore_idle_label_before_status_change(app_js: str) -> None:
    body = _function_body(app_js, "launchAgentForTask")
    assert "LAUNCH_IDLE_LABEL" not in body
    success = body.find("beginAwaitingLaunchStatus(repoName, ticket)")
    catch = body.find("} catch (err)")
    assert -1 < success < catch, "sukces startu musi przejść w oczekiwanie na zmianę statusu"
    final = body[body.find("} finally {"):]
    guard = re.search(
        r"if\s*\(\s*awaitingLaunchStatus\.has\(key\)\s*\)\s*\{\s*setLaunchButtonsStarted\(repoName,\s*ticket\);\s*\}"
        r"\s*else\s*\{\s*setLaunchButtonsBusy\(repoName,\s*ticket,\s*false\);",
        final,
    )
    assert guard, "finally może przywracać przycisk wyłącznie przy błędzie startu"
    assert re.search(r"const\s+LAUNCH_STARTED_LABEL\s*=\s*'✓ Uruchomiono — odświeżam status…'", app_js)
    row = _function_body(app_js, "renderTaskRowHtml")
    assert "awaitingLaunchStatus.has(taskKey)" in row and "LAUNCH_STARTED_LABEL" in row
    settle = _function_body(app_js, "settleAwaitingLaunches")
    assert re.search(r"status\s*===\s*'FENCED'\)\s*return", settle), "oczekiwanie kończy dopiero status inny niż FENCED"
    assert "awaiting" in _function_body(app_js, "renderTasksAccordion")


def test_i_launch_status_timeout_15s_with_warning_toast(app_js: str) -> None:
    assert re.search(r"const\s+LAUNCH_STATUS_TIMEOUT_MS\s*=\s*15000\s*;", app_js)
    body = _function_body(app_js, "beginAwaitingLaunchStatus")
    assert "LAUNCH_STATUS_TIMEOUT_MS" in body and "setTimeout(" in body
    assert "Agent uruchomiony, ale status karty się nie odświeżył — kliknij Odśwież" in body
    assert "'warning'" in body
    assert "renderTasksAndContracts(loadedRepositories)" in body, "po limicie karta wraca do stanu z ostatniego pulsu"


@pytest.mark.parametrize("function_name", AUTO_REFRESH_FUNCTIONS)
def test_i_auto_refresh_keeps_task_modal_and_signoff_form(app_js: str, function_name: str) -> None:
    body = _function_body(app_js, function_name)
    for forbidden in ("openTaskModal(", "updateModalViewByStatus(", "closeTaskModal(", "setVal(", ".value ="):
        assert forbidden not in body, f"{function_name}: automatyczne odświeżenie nie może wywoływać {forbidden}"
    for field_id in SIGNOFF_FIELD_IDS:
        assert field_id not in body, f"{function_name}: dotyka pola Odbioru {field_id}"


def test_i_modal_gets_only_status_change_note(app_js: str) -> None:
    body = _function_body(app_js, "noteModalStatusChange")
    assert "Status zmienił się na ${statusLabel(status)}" in body
    assert "classList.contains('hidden')" in body, "informacja tylko przy otwartym modalu"
    assert ".innerHTML" not in body
    assert "noteModalStatusChange(statuses)" in _function_body(app_js, "applyPulseData")


def test_i_ready_for_review_toast_only_on_transition(app_js: str) -> None:
    body = _function_body(app_js, "notifyReadyForReview")
    assert re.search(r"if\s*\(\s*!previous\s*\)\s*return\s*;", body), "pierwsze załadowanie nie może dawać dymków"
    assert re.search(r"before\s*!==\s*undefined\s*&&\s*before\s*!==\s*'READY_FOR_REVIEW'", body), (
        "dymek tylko przy przejściu znanego zadania w READY_FOR_REVIEW"
    )
    assert ": gotowe do odbioru" in body
    apply_body = _function_body(app_js, "applyPulseData")
    notify = apply_body.find("notifyReadyForReview(knownTaskStatuses, statuses)")
    remember = apply_body.find("knownTaskStatuses = statuses")
    assert -1 < notify < remember, "porównanie z poprzednim pulsem przed zapamiętaniem nowego"
    assert re.search(r"let\s+knownTaskStatuses\s*=\s*null\s*;", app_js)


# ==============================================================================
# AGP-065: Renderowanie Markdownu (GFM, tabele, mermaid), bezpieczne zasoby i statusy pomysłów
# ==============================================================================


def test_agp_065_vendor_libraries_offline_and_no_cdn() -> None:
    """Weryfikuje D-01: obecność lokalnych bibliotek w web/vendor/ i brak zewnętrznych URL-i CDN."""
    vendor_marked = WEB / "vendor" / "marked" / "marked.min.js"
    vendor_purify = WEB / "vendor" / "dompurify" / "purify.min.js"
    vendor_mermaid = WEB / "vendor" / "mermaid" / "mermaid.min.js"

    assert vendor_marked.is_file(), "brak lokalnego pliku marked.min.js"
    assert vendor_purify.is_file(), "brak lokalnego pliku purify.min.js"
    assert vendor_mermaid.is_file(), "brak lokalnego pliku mermaid.min.js"

    for fname in ["index.html", "app.js", "markdown_preview.js", "styles.css"]:
        content = _source(fname)
        for cdn in ["unpkg.com", "jsdelivr.net", "cdnjs.cloudflare.com", "cdn."]:
            assert cdn not in content, f"{fname} zawiera zewnętrzny CDN: {cdn}"


def test_agp_065_dompurify_sanitization_in_markdown_preview() -> None:
    """Weryfikuje, że renderer w web/markdown_preview.js wywołuje DOMPurify.sanitize."""
    mp = _read("markdown_preview.js")
    assert "DOMPurify.sanitize(" in mp, "markdown_preview.js musi wywoływać DOMPurify.sanitize"
    assert "renderMarkdownToElement" in mp
    assert "renderMarkdownHtml" in mp
    assert "rewriteAssetUrl" in mp


def test_agp_065_task_preview_default_rendered_and_mode_toggle(app_js: str) -> None:
    """Weryfikuje domyślny tryb sformatowany w openTaskPreviewModal i obecność przełącznika źródeł."""
    body = _function_body(app_js, "openTaskPreviewModal")
    assert "setTaskPreviewMode('rendered')" in body or 'setTaskPreviewMode("rendered")' in body
    assert "renderMarkdownToElement" in body

    toggle_body = _function_body(app_js, "setTaskPreviewMode")
    assert "task-preview-rendered" in toggle_body
    assert "task-preview-content" in toggle_body
    assert "btn-task-preview-rendered" in toggle_body
    assert "btn-task-preview-raw" in toggle_body


def test_agp_065_css_full_width_and_scrollbars(styles_css: str) -> None:
    """Weryfikuje reguły CSS pełnej szerokości (96vw), suwaków i elastyczności opisu."""
    assert "96vw" in styles_css
    assert "92vh" in styles_css
    assert re.search(r"\.modal-card-fullscreen\s*\{[^}]*width:\s*96vw", styles_css)
    assert re.search(r"#planner-feature-desc\s*\{[^}]*flex:\s*1", styles_css)
    assert re.search(r"#idea-desc-preview\s*\{[^}]*flex:\s*1", styles_css)


def test_agp_065_idea_status_actions_and_filter(app_js: str) -> None:
    """Weryfikuje obecność akcji Zrealizuj/Przywróć oraz oparcie filtrowania o status_category."""
    filter_body = _function_body(app_js, "matchesIdeaFilter")
    assert "status_category" in filter_body

    assert "changeIdeaStatus(" in app_js
    assert "btn-action-done" in app_js
    assert "btn-action-restore" in app_js
    assert "setIdeaDescMode" in app_js
    assert "openIdeaDetailView" in app_js


def test_agp071_launch_trust_warning_toast(app_js: str) -> None:
    """AGP-071: `trust_warning` z odpowiedzi launch-agent daje dymek ostrzeżenia (bez blokowania sukcesu)."""
    body = _function_body(app_js, "launchAgentForTask")
    guard = re.search(r"if\s*\(\s*data\.trust_warning\s*\)\s*\{\s*(?://[^\n]*\s*)?showToast\(`[^`]*\$\{data\.trust_warning\}`,\s*'warning'\)", body)
    assert guard, "brak dymku ostrzeżenia dla data.trust_warning"
    assert body.find("data.trust_warning") < body.find("beginAwaitingLaunchStatus(repoName, ticket)")


# --- AGP-074: kolizja ścieżek przy „Realizuj zadanie” ---------------------------------------------------------

SEQUENTIAL_BLOCK_TITLE = "`Tryb sekwencyjny: zadanie zmienia te same pliki co ${others} (w trakcie). Start po zakończeniu ${others}.`"
WORKTREE_CONFIRM = "`${task.ticket} zmienia te same pliki co ${conflicts.join(', ')} (w trakcie). Konflikt wyjdzie przy scalaniu. Uruchomić mimo to?`"


def test_agp074_f_sequential_conflict_disables_launch_buttons(app_js: str) -> None:
    """(f) `sequential` + kolizja ⇒ przycisk na liście i w oknie szczegółów `disabled` z dymkiem ze specyfikacji."""
    block = _function_body(app_js, "sequentialConflictBlockTitle")
    assert SEQUENTIAL_BLOCK_TITLE in block
    assert re.search(r"conflicts\.length\s*===\s*0\s*\|\|\s*repoExecutionMode\(task\.repoName\)\s*!==\s*'sequential'\)\s*return\s*'';", block)
    mode = _function_body(app_js, "repoExecutionMode")
    assert "repo.execution_mode === 'worktree' ? 'worktree' : 'sequential'" in mode, "brak pola ⇒ sequential jak na serwerze"

    row = _function_body(app_js, "renderTaskRowHtml")
    assert re.search(r"else if \(conflictBlock\) \{\s*disabledAttr = `disabled title=\"\$\{escapeHtml\(conflictBlock\)\}\"`;", row)
    declaration = row.find("const conflictBlock = sequentialConflictBlockTitle(task);")
    assert -1 < declaration < row.find("const launchAttr"), "przycisk listy musi liczyć blokadę kolizji przed launchAttr"

    modal = _function_body(app_js, "updateModalViewByStatus")
    assert re.search(r"else if \(modalConflictBlock\) \{\s*btnLaunchAgent\.disabled = true;\s*btnLaunchAgent\.title = modalConflictBlock;", modal)
    restore = _function_body(app_js, "restoreModalLaunchButton")
    assert "sequentialConflictBlockTitle(currentTask)" in restore
    assert "repo.execution_mode" in _function_body(app_js, "renderTasksAccordion"), "zmiana trybu musi przebudować listę"


def test_agp074_g_worktree_conflict_confirms_before_fetch(app_js: str) -> None:
    """(g) `worktree` + kolizja ⇒ `confirm`; anulowanie kończy funkcję przed „busy” i `fetch`."""
    confirm_fn = _function_body(app_js, "confirmPathConflictLaunch")
    assert f"return confirm({WORKTREE_CONFIRM});" in confirm_fn
    assert re.search(r"conflicts\.length\s*===\s*0\s*\|\|\s*repoExecutionMode\(task\.repoName\)\s*!==\s*'worktree'\)\s*return true;", confirm_fn)

    body = _function_body(app_js, "launchAgentForTask")
    guard = body.find("if (!confirmPathConflictLaunch(task)) return;")
    assert guard != -1, "brak potwierdzenia kolizji w launchAgentForTask"
    for later in ("launchingTickets.add(key)", "setLaunchButtonsBusy(repoName, ticket, true)", "fetch(url"):
        assert guard < body.find(later), f"{later} przed pytaniem o potwierdzenie"
    assert "launchAgentForTask(currentTask.repoName, currentTask.ticket)" in _function_body(app_js, "launchAgentFromModal")


def test_agp074_h_one_conflict_pill_for_list_and_modal(app_js: str) -> None:
    """(h) lista i okno szczegółów budują pigułkę kolizji jedną funkcją z dymkiem zależnym od trybu."""
    assert "buildPathConflictPill(task)" in _function_body(app_js, "renderTaskRowHtml")
    assert "buildPathConflictPill(currentTask)" in _function_body(app_js, "openTaskModal")
    start, end = _function_span(app_js, "buildPathConflictPill")
    outside = app_js[:start] + app_js[end:]
    assert "pill-conflict" not in outside, "pigułka kolizji składana poza buildPathConflictPill"
    assert "PATH_CONFLICT_PILL_TITLES[repoExecutionMode(task.repoName)]" in app_js[start:end]
    assert "worktree: 'Te same pliki co zadanie w trakcie — start możliwy w osobnym worktree, konflikt przy scalaniu.'" in app_js
    assert "sequential: 'Te same pliki co zadanie w trakcie — start zablokowany do jego zakończenia.'" in app_js
    assert "path_conflict: 'kolizja ścieżek'" in app_js


# --- AGP-056: ramka konfliktu tylko przy niepustej liście plików, komunikaty git_locked / rebase_failed ---

# (j) brak zastępczego „docs/CHANGELOG.md (lub pliki kodu)”; ramka wymaga niepustej listy conflicted_files
def test_j_conflict_frame_requires_conflicted_files() -> None:
    app = _source("app.js")
    assert "lub pliki kodu" not in app
    assert "data.is_conflict === true && conflictedFiles.length > 0" in app


# (k) czytelne komunikaty dla git_locked i rebase_failed oraz wskazówka o Ustawieniach przy braku tożsamości
def test_k_git_error_messages_and_identity_fields() -> None:
    app = _source("app.js")
    body = _function_body(app, "describeSignoffError")
    assert "git_locked" in body and "GIT_LOCKED_MESSAGE" in body and "GIT_IDENTITY_HINT" in body
    assert "'Repozytorium zajęte przez inny proces git — spróbuj ponownie za chwilę'" in app
    assert "const GIT_IDENTITY_HINT = 'Ustaw nazwę i e-mail do commitów w Ustawieniach → Git / Tożsamość.';" in app
    assert "Ustaw imię" not in app
    assert "rebase_failed:" in app and "git_locked:" in app
    assert "throw new Error(describeSignoffError(data, res.status))" in app

    assert "data.git_identity" in _function_body(app, "loadGlobalConfig")
    html = _read("index.html")
    for element_id in ("global-git-user-name", "global-git-user-email", "settings-git-identity-warning"):
        assert f'id="{element_id}"' in html


# --- AGP-056, poprawka po pomiarze Właściciela (2026-11-09) ---

def _pane(html: str, pane_id: str) -> str:
    start = html.index(f'id="{pane_id}"')
    nxt = html.find('id="settings-tab-pane-', html.index(">", start))
    return html[start: nxt if nxt != -1 else len(html)]


# (o) trzecia zakładka „Git / Tożsamość” z polami, przykładami i tożsamością działającą w gicie
def test_o_git_identity_settings_tab() -> None:
    html = _read("index.html")
    assert "switchSettingsTab('git')" in html and "🪪 Git / Tożsamość" in html
    pane = _pane(html, "settings-tab-pane-git")
    for element_id in ("global-git-user-name", "global-git-user-email", "settings-git-identity-warning", "git-identity-active", "git-identity-stored", "btn-save-git-identity"):
        assert f'id="{element_id}"' in pane, f"{element_id} poza zakładką Git / Tożsamość"
    assert "global-git-user-name" not in _pane(html, "settings-tab-pane-general")
    assert "Nazwa do commitów" in pane and "Imię do commitów" not in html
    assert "Jan Kowalski" in pane and "jan.kowalski@example.com" in pane
    assert "restart" not in pane.lower(), "zmiana działa od razu — bez zdania o restarcie"
    assert "Puste pole = bez zmian" in pane

    app = _source("app.js")
    assert "const SETTINGS_TABS = ['daemon', 'general', 'git'];" in app
    save = _function_body(app, "saveGitIdentitySettings")
    assert "git_user_name: name, git_user_email: email" in save and "git_identity_applied === false" in save
    assert "git_user_name" not in _function_body(app, "saveGlobalSettings")
    render = _function_body(app, "renderGitIdentityWarning")
    assert "git-identity-active" in render and "git-identity-stored" in render


# (o) okno odbioru: brak tożsamości ⇒ ostrzeżenie z odnośnikiem do zakładki i wyłączony „Zapisz odbiór” z powodem
def test_o_signoff_blocked_without_git_identity() -> None:
    html = _read("index.html")
    signoff = html[html.index('id="signoff-form"'): html.index("</form>", html.index('id="signoff-form"'))]
    assert 'id="signoff-identity-warning"' in signoff and "openSettingsModal('git')" in signoff

    app = _source("app.js")
    guard = _function_body(app, "applySignoffIdentityGuard")
    assert "missingGitIdentityKeys()" in guard
    assert "submitBtn.disabled = Boolean(reason)" in guard and "submitBtn.title = reason" in guard
    assert "Odbiór zablokowany: brak tożsamości gita" in guard
    assert "applySignoffIdentityGuard(isReadyForReview)" in _function_body(app, "updateModalViewByStatus")
    assert "await refreshGitIdentity()" in _function_body(app, "openTaskModal")
    submit = _function_body(app, "submitSignoff")
    guard_at = submit.index("applySignoffIdentityGuard(")
    assert guard_at < submit.index("await fetch(url"), "blokada tożsamości przed wysłaniem POST"
    assert "showFeedback('signoff-feedback', 'error', identityBlock)" in submit


# (p) regresja punktu 4: „Zapisz odbiór” z pustymi polami nie może być połykane przez natywną walidację `required`
def test_p_signoff_click_always_reaches_handler_with_visible_message() -> None:
    html = _read("index.html")
    form_tag = re.search(r"<form[^>]*id=\"signoff-form\"[^>]*>", html)
    assert form_tag and "novalidate" in form_tag.group(0), "bez novalidate przeglądarka blokuje submit bez POST i bez komunikatu"
    git_form = re.search(r"<form[^>]*id=\"git-identity-form\"[^>]*>", html)
    assert git_form and "novalidate" in git_form.group(0)

    submit = _function_body(_source("app.js"), "submitSignoff")
    empty_at = submit.index("emptyFields.length > 0")
    assert "showFeedback('signoff-feedback', 'error'" in submit[empty_at: empty_at + 400]
    assert empty_at < submit.index("await fetch(url")
    feedback = _function_body(_source("app.js"), "showFeedback")
    assert "el.className = `feedback-msg ${kind}`" in feedback, "komunikat bez klasy hidden — widoczny"


def _css_rules(css: str) -> list[tuple[list[str], dict[str, str]]]:
    """Reguły CSS w kolejności z pliku: (selektory, deklaracje) — najgłębsze bloki, bez komentarzy."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules = []
    for m in re.finditer(r"([^{}]+)\{([^{}]*)\}", css):
        selectors = [s.strip() for s in m.group(1).split(",") if s.strip()]
        decls = {}
        for part in m.group(2).split(";"):
            if ":" in part:
                key, value = part.split(":", 1)
                decls[key.strip()] = value.strip()
        rules.append((selectors, decls))
    return rules


# (q) AGP-056 (E): wyłączony „Zapisz odbiór” (.btn.btn-success) wygląda na wyłączony — wspólna reguła .btn:disabled
def test_q_disabled_btn_rule_covers_btn_success() -> None:
    rules = _css_rules(_source("styles.css"))
    disabled = [(i, sel, d) for i, (sel, d) in enumerate(rules) if any(s.startswith(".btn:disabled") for s in sel)]
    assert len(disabled) == 1, "dokładnie jedna ogólna reguła .btn:disabled"
    index, selectors, decls = disabled[0]
    assert any(":hover" in s for s in selectors) and any(":hover" not in s for s in selectors), "jeden blok dla stanu zwykłego i :hover"
    assert decls.get("cursor") == "not-allowed"
    assert decls.get("box-shadow") == "none"
    assert decls.get("background-color") == "var(--border-color)" and decls.get("color") == "var(--text-muted)", "wyszarzenie"

    # Obejmuje .btn-success: specyficzność ≥ wariantu i reguła stoi po wszystkich regułach .btn-success / wariantów z :hover
    variant_idx = [i for i, (sel, d) in enumerate(rules) if any(s.startswith(".btn-") for s in sel) and ("background-color" in d or "box-shadow" in d or "background" in d)]
    assert variant_idx and index > max(variant_idx), "reguła musi być po regułach wariantów (np. .btn-success:hover)"
    success = [d for sel, d in rules if ".btn-success" in sel]
    assert any("box-shadow" in d for d in success), "kontrola wyroczni: .btn-success ma cień, który reguła musi zdjąć"

    html = _read("index.html")
    button = re.search(r'<button[^>]*id="btn-submit-signoff"[^>]*>', html)
    assert button and re.search(r'class="[^"]*\bbtn\b[^"]*\bbtn-success\b', button.group(0))


# (q) nic w app.js nie włącza „Zapisz odbiór” z pominięciem blokady tożsamości (finally, catch, konflikt, ponowne otwarcie)
def test_q_signoff_button_never_reenabled_past_identity_guard() -> None:
    app = _source("app.js")
    submit = _function_body(app, "submitSignoff")
    assert "submitBtn.disabled = false" not in submit
    assert submit.count("restoreSignoffButton(submitBtn, serverReason, serverMessage)") == 3
    restore = _function_body(app, "restoreSignoffButton")
    assert "applySignoffIdentityGuard(" in restore and "git_identity_missing" in restore
    assert "submitBtn.disabled = true" in restore
    assert re.findall(r"btn-submit-signoff'\)", app).__len__() == 3, "brak nowych miejsc sterujących przyciskiem"
    assert "applySignoffIdentityGuard(isReadyForReview)" in _function_body(app, "updateModalViewByStatus")


# --- AGP-079: przyciski „Realizuj zadanie” wyłączone tylko w repozytorium na limicie --------------------------
AGENT_LIMIT_TITLE_HEAD = "`Osiągnięto limit równoległych agentów (${slots.used + slots.starting}/${slots.limit}${starting}) dla ${repoName} — `"


def test_agp079_h_agent_limit_disables_only_repository_on_limit(app_js: str) -> None:
    """(h) `used + starting >= limit` ⇒ `disabled` z dymkiem treści 409; `agent_slots` null ⇒ nic; inne repozytoria bez zmian."""
    block = _function_body(app_js, "agentLimitBlockTitle")
    assert "(loadedRepositories || []).find(r => r.name === repoName)" in block, "sloty z repozytorium zadania, nie globalnie"
    assert re.search(r"if \(!slots \|\| slots\.used \+ slots\.starting < slots\.limit\) return '';", block), "null i wolne miejsce ⇒ ''"
    assert AGENT_LIMIT_TITLE_HEAD in block
    assert "`, w tym ${slots.starting} uruchamiane`" in block

    row = _function_body(app_js, "renderTaskRowHtml")
    assert "const limitBlock = agentLimitBlockTitle(task.repoName);" in row
    assert re.search(r"else if \(limitBlock\) \{\s*disabledAttr = `disabled title=\"\$\{escapeHtml\(limitBlock\)\}\"`;", row)
    assert row.find("const limitBlock") < row.find("const launchAttr")

    modal = _function_body(app_js, "updateModalViewByStatus")
    assert "agentLimitBlockTitle(currentTask.repoName)" in modal
    assert re.search(r"else if \(modalLimitBlock\) \{\s*btnLaunchAgent\.disabled = true;\s*btnLaunchAgent\.title = modalLimitBlock;", modal)
    assert "agentLimitBlockTitle(repoName)" in _function_body(app_js, "restoreModalLaunchButton")
    assert "repo.agent_slots" in _function_body(app_js, "renderTasksAccordion"), "zmiana miejsc musi przebudować listę"
    assert "git_locked: 'repozytorium zajęte'" in app_js


# --- AGP-080: „Uruchom agenta ponownie” dla zadania w realizacji bez działającego agenta ---------------------


def test_agp080_e_relaunch_button_only_for_in_progress_without_agent(app_js: str) -> None:
    """(e) przycisk tylko dla `relaunchCandidate` (AGP-140: `IN_PROGRESS`, `QA_FAILED`) bez wpisu w `/api/terminal/agents`; lista nieznana ⇒ ukryty."""
    refresh = _function_body(app_js, "refreshRelaunchButton")
    assert re.search(
        r"if \(!task \|\| !TaskModalView\.taskModalView\(task\)\.relaunchCandidate\) \{\s*btn\.classList\.add\('hidden'\);\s*return;",
        refresh,
    )
    assert "const runningNames = await fetchRunningAgentNames();" in refresh
    assert "runningNames === null || runningNames.has(String(task.ticket).toUpperCase())" in refresh
    assert "btn.classList.toggle('hidden', hasAgent);" in refresh
    fetch_names = _function_body(app_js, "fetchRunningAgentNames")
    assert "fetch('/api/terminal/agents')" in fetch_names and "return null;" in fetch_names
    assert "refreshRelaunchButton(currentTask);" in _function_body(app_js, "updateModalViewByStatus")
    assert "refreshRelaunchButton(currentTask);" in _function_body(app_js, "restoreModalLaunchButton")
    assert "const RELAUNCH_IDLE_LABEL = '🔁 Uruchom agenta ponownie';" in app_js


def test_agp080_e_relaunch_confirms_before_same_launch_request(app_js: str) -> None:
    """(e) potwierdzenie przed startem; start idzie tą samą `launchAgentForTask` co „Realizuj” (ten sam POST i ustawienia)."""
    relaunch = _function_body(app_js, "relaunchAgentFromModal")
    guard = relaunch.find("if (!confirm(")
    launch = relaunch.find("launchAgentForTask(repoName, ticket);")
    assert -1 < guard < launch, "potwierdzenie musi poprzedzać start"
    assert "fetch(" not in relaunch, "bez osobnego żądania — ten sam launch-agent co „Realizuj”"
    assert "/launch-agent`" in _function_body(app_js, "launchAgentForTask")
    assert "btn.addEventListener('click', relaunchAgentFromModal);" in _function_body(app_js, "ensureRelaunchButton")
    assert "getElementById(RELAUNCH_BUTTON_ID)" in _function_body(app_js, "launchButtonsFor"), "stan „busy” jak przy Realizuj"


def test_agp055_h_supervisor_reset_button_confirms_before_request(app_js: str) -> None:
    """(h) AGP-055: przycisk „Resetuj sesję Zarządcy” obok wyboru AI; potwierdzenie z utratą historii przed POST."""
    index_html = _read("index.html")
    button = re.search(r'<button[^>]*id="btn-supervisor-reset"[^>]*>([^<]*)</button>', index_html)
    assert button is not None and "Resetuj sesję Zarządcy" in button.group(1)
    assert 'onclick="resetSupervisorSession()"' in button.group(0)
    assert index_html.find('id="settings-ai-switch-status"') < index_html.find('id="btn-supervisor-reset"'), "obok wyboru AI"
    reset = _function_body(app_js, "resetSupervisorSession")
    guard = reset.find("if (!confirm(SUPERVISOR_RESET_CONFIRM)) return;")
    request = reset.find("fetch('/api/herdr/supervisor/reset', { method: 'POST'")
    assert -1 < guard < request, "potwierdzenie musi poprzedzać żądanie resetu"
    assert "Historia rozmowy z Zarządcą zostanie utracona" in app_js


def test_agp082_h_scan_warnings_in_repositories_table(app_js: str) -> None:
    """AGP-082 (h): znacznik ⚠ tylko dla niepustego scan_warnings z dymkiem; scan_warnings w sygnaturze renderRepositories."""
    body_render = _function_body(app_js, "renderRepositories")
    assert "repo.scan_warnings" in body_render, "sygnatura renderRepositories musi uwzględniać repo.scan_warnings"

    body_build = _function_body(app_js, "buildRepositoriesHtml")
    assert "repo.scan_warnings" in body_build, "buildRepositoriesHtml musi czytać repo.scan_warnings"
    assert "repo-scan-warning" in body_build, "znacznik ostrzeżeń musi posiadać klasę repo-scan-warning"
    assert "⚠" in body_build, "znacznik ostrzeżeń musi używać symbolu ⚠"
    assert 'title="' in body_build, "dymek ostrzeżeń musi być zaimplementowany przez atrybut title"


def test_agp067_blocked_by_repo_rendering_in_task_row_and_modal(app_js: str) -> None:
    """AGP-067: renderowanie ↗ dla blocked_by_repo na karcie zadania (renderTaskRowHtml) oraz w modalu."""
    row_body = _function_body(app_js, "renderTaskRowHtml")
    assert "task.blocked_by_repo" in row_body
    assert "↗" in row_body
    assert 'title="' in row_body

    modal_body = _function_body(app_js, "openTaskModal")
    assert "currentTask.blocked_by_repo" in modal_body
    assert "↗" in modal_body


# --- AGP-069: Zakładki „🎯 Produkty & Scrum” i „🔧 Repozytoria & Infrastruktura” ----------------


def test_agp069_a_tabs_in_index_html_and_local_scrum_board_no_cdn(index_html: str) -> None:
    """(a) zakładki w index.html, web/scrum_board.js dołączony lokalnie, brak CDN."""
    assert 'id="tab-btn-scrum"' in index_html or "🎯 Produkty & Scrum" in index_html
    assert 'id="tab-btn-infra"' in index_html or "🔧 Repozytoria & Infrastruktura" in index_html
    assert 'id="tab-view-scrum"' in index_html
    assert 'id="tab-view-infra"' in index_html

    assert re.search(r'<script\s+src="scrum_board\.js">\s*</script>', index_html)

    script_srcs = re.findall(r'<script[^>]+src=["\']([^"\']+)["\']', index_html)
    for src in script_srcs:
        assert not src.startswith(("http://", "https://", "//")), f"Wykryto CDN w skrypcie: {src}"
    link_hrefs = re.findall(r'<link[^>]+href=["\']([^"\']+)["\']', index_html)
    for href in link_hrefs:
        assert not href.startswith(("http://", "https://", "//")), f"Wykryto CDN w linku: {href}"


def test_agp069_b_scrum_board_poll_only_via_start_visible_poll_and_when_active(scrum_board_js: str) -> None:
    """(b) odpytywanie tablicy tylko przez startVisiblePoll i tylko przy aktywnej zakładce."""
    assert "startVisiblePoll(" in scrum_board_js

    set_intervals = [m.start() for m in re.finditer(r"\bsetInterval\s*\(", scrum_board_js)]
    assert set_intervals == [], "scrum_board.js nie może używać setInterval bezpośrednio (tylko startVisiblePoll)"

    poll_body = _function_body(scrum_board_js, "pollScrumBoard")
    assert "isScrumTabActive()" in poll_body
    guard_pos = poll_body.find("if (!isScrumTabActive()) return;")
    fetch_pos = poll_body.find("fetchProductsList(")
    assert -1 < guard_pos < fetch_pos, "sprawdzenie aktywnej zakładki musi poprzedzać odpytywanie"


def test_agp069_c_scrum_board_compares_signature_before_inner_html(scrum_board_js: str) -> None:
    """(c) sygnatura danych przed innerHTML w scrum_board.js."""
    body_render = _function_body(scrum_board_js, "renderScrumBoard")
    assert "computeBoardSignature()" in body_render or "signature" in body_render
    assert "renderIfChanged(" in body_render

    helper_body = _function_body(scrum_board_js, "renderIfChanged")
    compare_pos = helper_body.find("renderedSignatures.get(el) === signature")
    assign_pos = helper_body.find(".innerHTML =")
    assert -1 < compare_pos < assign_pos, "porównanie sygnatury musi poprzedzać innerHTML"


def test_agp069_d_columns_strictly_from_column_field_no_js_status_mapping(scrum_board_js: str) -> None:
    """(d) kolumny wyłącznie z pola column, bez mapowania statusów w JS."""
    assert "item.column" in scrum_board_js

    forbidden_mappings = [
        "NEED_FENCE: 'BACKLOG'",
        'NEED_FENCE: "BACKLOG"',
        "FENCED: 'READY'",
        'FENCED: "READY"',
        "status === 'NEED_FENCE'",
        'status === "NEED_FENCE"',
        "status === 'FENCED'",
        'status === "FENCED"',
        "mapStatusToColumn",
        "STATUS_TO_COLUMN",
    ]
    for pattern in forbidden_mappings:
        assert pattern not in scrum_board_js, f"Zabronione mapowanie statusu w JS: {pattern}"

    for col in ("BACKLOG", "READY", "IN_PROGRESS", "REVIEW", "DONE"):
        assert col in scrum_board_js


def test_agp069_e_blocked_by_repo_renders_arrow_symbol(scrum_board_js: str) -> None:
    """(e) ↗ dla blocked_by_repo na karcie tablicy scrum."""
    card_body = _function_body(scrum_board_js, "renderCardHtml")
    assert "item.blocked_by_repo" in card_body
    assert "↗" in card_body
    assert "scrum-cross-repo-badge" in card_body or "title=" in card_body


def test_agp069_f_card_click_invokes_open_task_modal(scrum_board_js: str) -> None:
    """(f) kliknięcie karty wywołuje openTaskModal bez duplikacji modalu."""
    card_body = _function_body(scrum_board_js, "renderCardHtml")
    assert "openCardTask" in card_body
    assert "item.repo" in card_body
    assert "item.ticket" in card_body

    handler_body = _function_body(scrum_board_js, "openCardTask")
    assert "openTaskModal" in handler_body


def test_agp069_g_local_storage_wrapped_in_try_catch(app_js: str, scrum_board_js: str) -> None:
    """(g) localStorage w try/catch we frontendzie."""
    for file_name, source in [("app.js", app_js), ("scrum_board.js", scrum_board_js)]:
        matches = list(re.finditer(r"\blocalStorage\.(getItem|setItem|removeItem)\b", source))
        assert len(matches) > 0, f"{file_name}: brak odwołań do localStorage"
        for m in matches:
            idx = m.start()
            prefix = source[max(0, idx - 400):idx]
            assert "try {" in prefix or "try{" in prefix, f"{file_name}: localStorage poza try/catch w linii {source.count(chr(10), 0, idx) + 1}"


# --- AGP-070: Planista w kontekście produktu ---------------------------------


def test_agp070_f_copy_planning_prompt_button_in_scrum_board(scrum_board_js: str) -> None:
    """(f) przycisk kopiowania promptu planowania w web/scrum_board.js (AGP-070)."""
    banner_body = _function_body(scrum_board_js, "buildBannerHtml")
    assert "Prompt planowania Sprintu" in banner_body
    assert "ScrumBoard.copyPlanningPrompt" in banner_body

    copy_body = _function_body(scrum_board_js, "copyPlanningPrompt")
    assert "/planning-prompt" in copy_body
    assert "navigator.clipboard.writeText" in copy_body
    assert "copyPlanningPrompt" in scrum_board_js


# --- AGP-085: Wizualne rozwiązywanie konfliktów Git (Merge/Rebase) ------------


def test_agp085_f_conflict_button_in_signoff_box(index_html: str, app_js: str) -> None:
    """(f) obecność przycisku #btn-open-conflict-resolver w strukturze #signoff-conflict-box."""
    assert 'id="btn-open-conflict-resolver"' in index_html
    assert "btn-open-conflict-resolver" in app_js
    assert "ConflictResolver.open" in app_js


def test_agp085_g_conflict_resolver_modal_structure(index_html: str) -> None:
    """(g) obecność nadrzędnego kontenera #conflict-resolver-modal w web/index.html z klasą hidden."""
    assert 'id="conflict-resolver-modal"' in index_html
    assert 'id="conflict-resolver-modal" class="modal-overlay hidden"' in index_html
    assert 'id="conflict-file-tabs"' in index_html
    assert 'id="conflict-editor-textarea"' in index_html
    assert 'id="btn-conflict-continue"' in index_html


def test_agp085_h_conflict_resolver_script_included_offline(index_html: str) -> None:
    """(h) dołączenie skryptu conflict_resolver.js w web/index.html bez zewnętrznych CDN."""
    assert '<script src="conflict_resolver.js"></script>' in index_html
    assert "http://" not in _read("conflict_resolver.js")
    assert "https://" not in _read("conflict_resolver.js")


def test_agp085_i_keyboard_shortcut_ctrl_s(conflict_resolver_js: str) -> None:
    """(i) weryfikacja obsługi skrótu klawiszowego Ctrl+S / Cmd+S w conflict_resolver.js."""
    assert "saveCurrentFile" in conflict_resolver_js
    assert "ctrlKey" in conflict_resolver_js
    assert "metaKey" in conflict_resolver_js
    assert "preventDefault" in conflict_resolver_js


# --- AGP-073: Ustawienia Demona i „Nowy pomysł” per projekt -----------------


def test_agp073_a_and_b_planner_subrepo_selector(index_html: str, app_js: str) -> None:
    """(a) i (b) selektor repozytorium ukryty dla pojedynczego repo, widoczny z 'Cały projekt' dla produktu."""
    # (a) i (b) w strukturze HTML
    assert 'id="planner-repo-select"' in index_html
    assert 'id="planner-subrepo-group"' in index_html
    assert 'id="planner-subrepo-select"' in index_html
    assert '<option value="wszystkie">Cały projekt</option>' in index_html

    # (a) i (b) w logice JS
    assert "syncPlannerSubrepoVisibility" in app_js
    body = _function_body(app_js, "syncPlannerSubrepoVisibility")
    # Ukrycie dla pojedynczego repozytorium lub braku produktu
    assert "prod.repos.length > 1" in body
    assert "subrepoGroup.classList.add('hidden')" in body
    # Pokazanie dla wielu repozytoriów z 'Cały projekt' na początku
    assert "subrepoGroup.classList.remove('hidden')" in body
    assert 'value="wszystkie"' in body
    assert "Cały projekt" in body


def test_agp073_g_daemon_settings_groups_and_persistence(app_js: str, styles_css: str) -> None:
    """(g) Ustawienia demona grupują repozytoria w produkty, a zapis zachowuje repositories i products."""
    # Style CSS dla grup produktów i zagnieżdżonych repozytoriów
    assert ".daemon-product-group" in styles_css
    assert ".daemon-product-header" in styles_css
    assert ".daemon-product-wip" in styles_css
    assert ".daemon-repo-child" in styles_css

    # Renderowanie grup produktów w app.js
    render_body = _function_body(app_js, "renderDaemonReposConfigList")
    assert "daemon-product-group" in render_body
    assert "daemon-product-wip" in render_body
    assert "daemon-repo-child" in render_body

    # Zapis ustawień demona przekazuje products i repositories
    save_body = _function_body(app_js, "saveDaemonSettings")
    assert "products: productsConfig" in save_body
    assert "repositories: reposConfig" in save_body
    assert "jsonStringify" in save_body or "JSON.stringify" in save_body


# --- AGP-087: Niezależne działanie przycisków funkcyjnych Web Terminala per przestrzeń Herdr Spaces ---


def test_agp087_spaces_bar_in_terminal_html_and_styles(terminal_html: str, styles_css: str) -> None:
    """AGP-087 Wyrocznia (e): obecność Spaces Bar w terminal.html i reguł w styles.css."""
    assert 'id="terminal-spaces-bar"' in terminal_html
    assert 'id="spaces-list"' in terminal_html
    assert 'class="spaces-label"' in terminal_html
    assert ".terminal-spaces-bar" in styles_css
    assert ".spaces-list" in styles_css
    assert ".space-pill" in styles_css

    assert "splitStatePerSpace" in terminal_html
    assert "currentActiveWorkspaceId" in terminal_html
    assert "renderSpacesList" in terminal_html
    assert "focusWorkspace" in terminal_html


def test_agp087_terminal_rebalance_per_space_scoping(terminal_html: str) -> None:
    """AGP-087 Wyrocznia (e): brak globalnego zniekształcenia isSplitOpenActive i przekazywanie workspace_id."""
    # Brak globalnego niesprawdzonego agents.some(a => (a.pane_count || 1) > 1)
    assert "agents.some(a => (a.pane_count || 1) > 1);" not in terminal_html

    # Przekazywanie workspace_id w sendLayout i createNewTab
    send_layout_body = _function_body(terminal_html, "sendLayout")
    assert "workspace_id" in send_layout_body

    create_tab_body = _assigned_function_body(terminal_html, "window.createNewTab")
    assert "workspace_id" in create_tab_body


# --- AGP-089: Postęp odbioru na żywo w GUI ---


def test_signoff_progress_dom_elements(index_html: str, styles_css: str, app_js: str) -> None:
    """AGP-089 Wyrocznia: obecność #signoff-progress-box i klas stylów stepper w HTML i CSS."""
    assert 'id="signoff-progress-box"' in index_html
    assert 'id="signoff-stepper"' in index_html
    assert 'id="signoff-total-time"' in index_html
    assert 'id="signoff-sb-warning"' in index_html

    assert ".signoff-progress-box" in styles_css
    assert ".signoff-stepper" in styles_css
    assert ".stepper-item" in styles_css
    assert ".stepper-pending" in styles_css
    assert ".stepper-running" in styles_css
    assert ".stepper-done" in styles_css
    assert ".stepper-failed" in styles_css
    assert ".stepper-icon" in styles_css
    assert ".stepper-label" in styles_css
    assert ".stepper-time" in styles_css

    assert "renderSignoffStepper" in app_js
    assert "signoff-progress" in app_js
    assert "SIGNOFF_STEPS" in app_js


# --- AGP-090: Naprawa dolnego ucięcia terminala, przewijania panelu i konfiguracja UI ---


def test_agp090_terminal_layout_and_config_elements(terminal_html: str, styles_css: str) -> None:
    """AGP-090 Wyrocznia (c): obecność reguł CSS i kontrolek DOM zapobiegających ucinaniu terminala."""
    # 1. Reguły Flex i wymiarów w styles.css / terminal.html
    assert "min-height: 0" in styles_css
    assert ".terminal-main-container" in styles_css
    assert ".terminal-status-bar" in styles_css
    assert "flex-shrink: 0" in styles_css

    # Brak sztywnego height: 40px na .terminal-status-bar (zastąpione przez min-height: 40px; height: auto)
    assert not re.search(r"\.terminal-status-bar\s*\{[^}]*(?<!-)height:\s*40px;", styles_css)
    assert re.search(r"\.terminal-status-bar\s*\{[^}]*min-height:\s*40px;", styles_css)

    # flex-shrink: 0 na kontenerach pasków i panelu bocznego
    for selector in (".terminal-spaces-bar", ".terminal-tabs-bar", ".terminal-quick-actions-bar"):
        assert selector in terminal_html
        assert "flex-shrink: 0" in terminal_html

    assert "drawer-collapsible" in terminal_html
    assert "scrollbar-gutter: stable" in terminal_html

    # 2. Kontrolki DOM sekcji „Konfiguracja dodatkowa” i modala
    assert 'id="drawer-section-extra-config"' in terminal_html
    assert 'id="chk-hide-spaces-bar"' in terminal_html
    assert 'id="btn-open-bottom-buttons-modal"' in terminal_html
    assert 'id="bottom-actions-list"' in terminal_html
    assert 'id="bottom-buttons-modal"' in terminal_html

    # 3. Rozdzielenie odpowiedzialności: ResizeObserver, refitTerminal, updateGeometry
    assert "ResizeObserver" in terminal_html
    assert "function refitTerminal()" in terminal_html
    assert "function updateGeometry()" in terminal_html
    # updateGeometry nie wywołuje bezpośrednio fitAddon.fit (rozdzielenie ról)
    geom_body = _function_body(terminal_html, "updateGeometry")
    assert "fitAddon.fit" not in geom_body

    # Wspólna funkcja restartu sesji PTY
    assert "window.restartPtySession" in terminal_html

    # Delegacja na bottom-actions-list z respektowaniem data-enter
    assert "bottom-actions-list" in terminal_html
    assert "data-enter" in terminal_html


def test_agp090_bottom_actions_built_via_dataset_not_html_string(terminal_html: str) -> None:
    """AGP-090 runda 2 (P1): polecenie z `"`/`'` nie może trafić do atrybutów przez sklejanie HTML."""
    body = _function_body(terminal_html, "renderBottomActions")
    assert "document.createElement('button')" in body
    for field in ("dataset.cmd", "dataset.enter", "dataset.kind", "btn.title", "btn.textContent"):
        assert field in body
    assert "innerHTML" not in body
    assert "data-cmd=" not in body
    assert "escapeHtml" not in body


def test_agp090_restart_pty_has_single_trigger_path(terminal_html: str) -> None:
    """AGP-090 runda 2 (P2): restart PTY wyłącznie przez delegację `data-kind`, bez drugiego listenera."""
    assert "btnRestart" not in terminal_html
    assert 'id="btn-restart"' not in terminal_html
    assert "addEventListener('click', window.restartPtySession)" not in terminal_html
    assert "btn.id === 'btn-restart'" not in terminal_html
    assert "kind === 'restart_pty'" in terminal_html


# --- AGP-052: GUI potoku ról — stany QA, stan nadzoru recenzenta i przycisk weryfikacji ----------------------

TOP_LEVEL_NAME = re.compile(r"^(?:async\s+)?(?:function\*?|const|let|var|class)\s+([A-Za-z_$][\w$]*)", re.M)
QA_REFRESH_FORBIDDEN = ("openTaskModal(", "updateModalViewByStatus(", "closeTaskModal(", "setVal(", ".value =", ".innerHTML")


@pytest.fixture(scope="module")
def qa_pipeline_js() -> str:
    return _read("qa_pipeline.js")


def test_agp052_index_loads_qa_pipeline_before_app(index_html: str) -> None:
    qa = index_html.find('<script src="qa_pipeline.js"></script>')
    app = index_html.find('<script src="app.js"></script>')
    assert -1 < qa < app, "qa_pipeline.js musi być załadowany przed app.js"


def test_agp052_status_labels_only_in_qa_pipeline(app_js: str, qa_pipeline_js: str) -> None:
    assert "DO ZAPLANOWANIA" not in app_js, "etykietę stanu definiuje wyłącznie web/qa_pipeline.js"
    assert "DO ZAPLANOWANIA" in qa_pipeline_js
    assert "STATUS_LABELS" not in app_js
    assert "QaPipeline.taskStatusPresentation(" in _function_body(app_js, "statusLabel")
    assert "QaPipeline.taskStatusPresentation(task)" in _function_body(app_js, "renderTaskRowHtml")
    assert "QaPipeline.taskStatusPresentation({ ...currentTask, status })" in _function_body(app_js, "openTaskModal")


def test_agp052_qa_filter_selects_verification_and_qa_failed(index_html: str, app_js: str, qa_pipeline_js: str) -> None:
    assert re.search(r'data-filter="QA_VERIFICATION"[^>]*>🟣 Weryfikacja QA</button>', index_html)
    assert "const QA_STATUS_FILTER = 'QA_VERIFICATION';" in app_js
    body = _function_body(app_js, "matchesTaskStatusFilter")
    assert re.search(r"if \(filter === QA_STATUS_FILTER\) \{\s*return QaPipeline\.isQaStatus\(task\.status\);", body)
    assert "QA_STATUSES = { IN_VERIFICATION: true, QA_FAILED: true }" in qa_pipeline_js


@pytest.mark.parametrize("needle", ["qaDispatchText(", "qa_dispatch.last_error"])
def test_agp052_api_text_escaped_or_text_content(app_js: str, needle: str) -> None:
    for line in (ln for ln in app_js.split("\n") if needle in ln):
        before = line[: line.find(needle)]
        assert "escapeHtml(" in before or ".textContent = " in before, f"tekst z API bez kodowania: {line.strip()}"


def test_agp052_qa_pipeline_returns_plain_text_only(qa_pipeline_js: str) -> None:
    assert "innerHTML" not in qa_pipeline_js
    assert "insertAdjacentHTML" not in qa_pipeline_js and "document.write" not in qa_pipeline_js


def test_agp052_modal_qa_panel_refreshed_by_pulse_without_rebuild(app_js: str) -> None:
    apply_body = _function_body(app_js, "applyPulseData")
    assert "refreshModalQaPanel(modalPulseTask(data.repositories || []))" in apply_body
    assert "settleQaVerifyRequests(data.repositories || [])" in apply_body
    for name in ("refreshModalQaPanel", "modalPulseTask", "settleQaVerifyRequests"):
        body = _function_body(app_js, name)
        for forbidden in QA_REFRESH_FORBIDDEN:
            assert forbidden not in body, f"{name}: cichy puls nie może wywoływać {forbidden}"
        for field_id in SIGNOFF_FIELD_IDS:
            assert field_id not in body, f"{name}: dotyka pola Odbioru {field_id}"
    refresh = _function_body(app_js, "refreshModalQaPanel")
    assert "QaPipeline.verifyButtonState(task)" in refresh and "btn.classList.toggle('hidden', !state.visible)" in refresh


def test_agp052_no_shared_top_level_names(app_js: str, qa_pipeline_js: str) -> None:
    assert TOP_LEVEL_NAME.findall(qa_pipeline_js) == [], "web/qa_pipeline.js deklaruje nazwy poza IIFE"
    iife_names = set(re.findall(r"^  (?:async\s+)?(?:function|var|const|let|class)\s+([A-Za-z_$][\w$]*)", qa_pipeline_js, re.M))
    shared = set(TOP_LEVEL_NAME.findall(app_js)) & iife_names
    assert not shared, f"wspólne nazwy web/qa_pipeline.js i web/app.js: {sorted(shared)}"
    assert "root.QaPipeline = api" in qa_pipeline_js and "window.QaPipeline =" not in app_js


def test_agp140_task_modal_view_loaded_before_qa_pipeline_without_shared_names(app_js: str, index_html: str) -> None:
    """AGP-140: `task_modal_view.js` przed `qa_pipeline.js` (grupa `app` dalej bezpośrednio po nim), jedyna nazwa globalna."""
    assets = local_assets("index.html")
    assert "task_modal_view.js" in assets, "index.html nie ładuje web/task_modal_view.js"
    assert assets.index("task_modal_view.js") < assets.index("qa_pipeline.js")
    view_js = _read("task_modal_view.js")
    assert TOP_LEVEL_NAME.findall(view_js) == [], "web/task_modal_view.js deklaruje nazwy poza IIFE"
    iife_names = set(re.findall(r"^  (?:async\s+)?(?:function|var|const|let|class)\s+([A-Za-z_$][\w$]*)", view_js, re.M))
    shared = set(TOP_LEVEL_NAME.findall(app_js)) & iife_names
    assert not shared, f"wspólne nazwy web/task_modal_view.js i grupy app: {sorted(shared)}"
    assert "root.TaskModalView = api" in view_js and "window.TaskModalView =" not in app_js
    for element_id in ("modal-state-note", "btn-modal-fence-preview", "signoff-section-title"):
        assert f'id="{element_id}"' in index_html
    assert index_html.find('id="modal-state-note"') < index_html.find('id="modal-agent-actions"'), "nota nad paskiem akcji"
    signoff = index_html[index_html.index('id="signoff-section"'): index_html.index('id="closed-task-section"')]
    assert 'id="modal-state-note"' not in signoff, "nota stanu poza sekcją odbioru"


def test_agp052_modal_qa_stage_hides_signoff_and_planner(app_js: str, index_html: str) -> None:
    modal = _function_body(app_js, "updateModalViewByStatus")
    # AGP-140: odbiór ukryty według tabeli `TaskModalView` — dla stanów QA `signoff: hidden` i `qaPipeline: true`.
    assert "const view = TaskModalView.taskModalView(task);" in modal
    assert "const isReadyForReview = view.signoff === 'edit';" in modal
    assert "const isQaStage = view.qaPipeline;" in modal
    assert "applySignoffSectionView(view.signoff);" in modal
    section = _function_body(app_js, "applySignoffSectionView")
    assert "section.classList.toggle('hidden', signoff === 'hidden');" in section
    assert "el.disabled = signoff !== 'edit';" in section
    assert "applySignoffIdentityGuard(isReadyForReview);" in modal
    qa_branch = modal[modal.find("} else if (isQaStage) {"):]
    assert "btnLaunchPlanner.classList.add('hidden')" in qa_branch[: qa_branch.find("} else {")]
    assert "renderModalQaPipeline(currentTask, isQaStage);" in modal and "refreshModalQaPanel(currentTask);" in modal
    assert 'id="btn-modal-verify-qa"' in index_html and 'onclick="verifyQaFromModal()"' in index_html
    assert "const QA_VERIFY_BUTTON_ID = 'btn-modal-verify-qa';" in app_js
    for element_id in ("modal-qa-pipeline", "modal-qa-stages", "modal-qa-dispatch-text"):
        assert f'id="{element_id}"' in index_html
    assert ".innerHTML" not in _function_body(app_js, "renderModalQaPipeline")


def test_agp052_verify_button_from_shared_rules_and_busy_until_pulse(app_js: str) -> None:
    row_button = _function_body(app_js, "buildQaVerifyButtonHtml")
    assert "QaPipeline.verifyButtonState(task)" in row_button
    assert 'data-qa-verify-ticket="${escapeHtml(task.ticket)}"' in row_button
    assert "startQaVerificationFromButton(this)" in row_button, "ticket z API nie trafia do literału JS w onclick"
    start = _function_body(app_js, "startQaVerification")
    confirm_at = start.find("if (state.force && !confirm(QaPipeline.verifyConfirmText(task))) return;")
    busy_at = start.find("setQaVerifyButtonsBusy(repoName, ticket, true);")
    request_at = start.find("await QaPipeline.verifyTask(repoName, ticket, state.force)")
    assert -1 < confirm_at < busy_at < request_at, "potwierdzenie ⇒ blokada przycisku ⇒ żądanie"
    assert re.search(r"if \(!result\.ok\) \{\s*qaVerifyPending\.delete\(key\);", start), "po 202 blokada trwa do pulsu"
    settle = _function_body(app_js, "settleQaVerifyRequests")
    assert "if (!QaPipeline.verifyButtonState(tasks.get(key)).visible) qaVerifyPending.delete(key);" in settle
    assert "qaVerifying" in _function_body(app_js, "renderTasksAccordion")


def test_agp052_styles_for_qa_states(styles_css: str) -> None:
    for selector in (".pill-verification", ".pill-qa-failed", ".pill-unknown", ".qa-pipeline"):
        assert re.search(rf"^{re.escape(selector)}\s*\{{", styles_css, re.M), f"brak reguły {selector}"


# AGP-096 / AGP-118: podział web/terminal.html i web/styles.css — pliki w kolejności kaskady i w limicie modułu
STYLES_CSS = (
    "styles.css",
    "styles_pills.css",
    "styles_modal.css",
    "styles_signoff.css",
    "styles_ideas.css",
    "styles_settings.css",
    "styles_preview.css",
    "styles_actions_daemon.css",
    "styles_shell.css",
    "styles_scrum.css",
    "styles_scrum_cards.css",
    "styles_conflict.css",
    "styles_terminal.css",
)
TERMINAL_CSS = ("terminal_drawer.css", "terminal_decision_hub.css", "terminal_tabs.css", "terminal_actions.css")
TERMINAL_JS = (
    "terminal_xterm.js",
    "terminal_connection.js",
    "terminal_spaces.js",
    "terminal_drawer.js",
    "terminal_bottom_config.js",
    "terminal_quick_actions.js",
    "terminal_agents.js",
    "terminal_pane_actions.js",
    "terminal_decision_hub.js",
    "terminal_questions.js",
    "terminal_escalations.js",
    "terminal_init.js",
)
MODULE_LINE_LIMIT = 400
# AGP-104 (D-19): powrót do logowania po 401 — pierwszy skrypt obu stron, przed vendor/ i resztą kodu
AUTH_GUARD_JS = "auth_guard.js"


def test_agp096_terminal_page_without_inline_code() -> None:
    html = _read("terminal.html")
    assert not re.search(r"<style\b", html), "web/terminal.html ma wklejony blok <style>"
    inline = [tag for tag in re.findall(r"<script\b[^>]*>", html) if not re.search(r"\bsrc\s*=", tag)]
    assert inline == [], f"web/terminal.html ma <script> bez src: {inline}"
    assert local_assets("terminal.html", exclude=()) == [*STYLES_CSS, *TERMINAL_CSS, AUTH_GUARD_JS, *TERMINAL_JS]
    for name in (*TERMINAL_CSS, *TERMINAL_JS):
        count = _read(name).count("\n")
        assert count <= MODULE_LINE_LIMIT, f"{name}: {count} linii > {MODULE_LINE_LIMIT}"


# AGP-117: podział web/app.js — grupa skryptów `app` w kolejności płotu, zaraz po qa_pipeline.js, każdy plik w limicie
APP_JS = (
    "app.js",
    "app_pulse.js",
    "app_tasks.js",
    "app_task_preview.js",
    "app_task_modal.js",
    "app_signoff.js",
    "app_signoff_draft.js",
    "app_merge_gate.js",
    "app_settings_general.js",
    "app_settings_daemon.js",
    "app_models.js",
    "app_planner_ideas.js",
    "app_ideas_list.js",
    "app_launch.js",
    "app_init.js",
)


def test_agp117_index_app_modules_in_order_and_limits() -> None:
    assets = local_assets("index.html")
    group = [ref for ref in assets if ref == "app.js" or ref.startswith("app_")]
    assert group == list(APP_JS), f"skrypty grupy app w index.html: {group}"
    start = assets.index("qa_pipeline.js") + 1
    assert assets[start: start + len(APP_JS)] == list(APP_JS), "grupa app musi stać bezpośrednio po qa_pipeline.js"
    for name in APP_JS:
        count = _read(name).count("\n")
        assert count <= MODULE_LINE_LIMIT, f"{name}: {count} linii > {MODULE_LINE_LIMIT}"
    assert "const API_ENDPOINT = '/api/pulse';" in _read("app.js"), "app.js zostaje wejściem konsumenta pulse-api"


def _stylesheet_hrefs(html_name: str) -> list[str]:
    """Pełna lista `<link rel="stylesheet" href>` ze strony `web/<html_name>` w kolejności dokumentu (także `vendor/`)."""
    refs: list[str] = []

    class _StylesheetCollector(HTMLParser):
        def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
            values = {name: value or "" for name, value in attrs}
            if tag == "link" and values.get("rel", "").lower() == "stylesheet" and values.get("href"):
                refs.append(values["href"])

    parser = _StylesheetCollector()
    parser.feed(_read(html_name))
    parser.close()
    return refs


def test_agp118_styles_group_same_order_in_both_pages() -> None:
    index_sheets = _stylesheet_hrefs("index.html")
    terminal_sheets = _stylesheet_hrefs("terminal.html")
    assert index_sheets == list(STYLES_CSS)
    assert terminal_sheets == ["vendor/xterm/xterm.css", *STYLES_CSS, *TERMINAL_CSS]
    for page_sheets in (index_sheets, terminal_sheets):
        group = [ref for ref in page_sheets if ref == "styles.css" or ref.startswith("styles_")]
        assert group == list(STYLES_CSS)
    for name in STYLES_CSS:
        count = _read(name).count("\n")
        assert count <= MODULE_LINE_LIMIT, f"{name}: {count} linii > {MODULE_LINE_LIMIT}"


# --- AGP-104 (D-19): strona logowania i powrót do logowania po 401 -------------------------------------------------


def _script_srcs(html_name: str) -> list[str]:
    return re.findall(r'<script\b[^>]*\bsrc=["\']([^"\']+)["\']', _read(html_name))


def test_agp104_auth_guard_is_first_script_of_both_pages() -> None:
    for page in ("index.html", "terminal.html"):
        srcs = _script_srcs(page)
        assert srcs[0] == AUTH_GUARD_JS, f"{page}: pierwszy skrypt {srcs[0]}"
        assert srcs.count(AUTH_GUARD_JS) == 1
    guard = _read(AUTH_GUARD_JS)
    assert "window.fetch = function" in guard and "response.status === 401" in guard
    assert "/login.html" in guard and "encodeURIComponent(back)" in guard
    assert "window.location.pathname + window.location.search" in guard
    assert guard.count("\n") <= MODULE_LINE_LIMIT


def test_agp134_runtime_guard_gui_assets_and_limits(app_js: str, index_html: str) -> None:
    """AGP-134 (Wyrocznia f): `runtime_guard.js` przed `qa_pipeline.js`, elementy w `index.html`, limity linii i brak XSS."""
    assets = local_assets("index.html")
    assert "runtime_guard.js" in assets
    assert assets.index("runtime_guard.js") < assets.index("qa_pipeline.js")

    rg_js = _read("runtime_guard.js")
    assert TOP_LEVEL_NAME.findall(rg_js) == [], "web/runtime_guard.js deklaruje nazwy poza IIFE"
    iife_names = set(re.findall(r"^  (?:async\s+)?(?:function|var|const|let|class)\s+([A-Za-z_$][\w$]*)", rg_js, re.M))
    shared = set(TOP_LEVEL_NAME.findall(app_js)) & iife_names
    assert not shared, f"wspólne nazwy web/runtime_guard.js i grupy app: {sorted(shared)}"
    assert "root.RuntimeGuard = api" in rg_js
    assert rg_js.count("\n") <= 280

    for name in ("runtime_guard.js", "app_pulse.js", "app_settings_daemon.js", "styles_shell.css", "styles_settings.css"):
        count = _read(name).count("\n")
        assert count <= MODULE_LINE_LIMIT, f"{name}: {count} linii > {MODULE_LINE_LIMIT}"

    for el_id in ("runtime-health-pill", "runtime-health-banner", "daemon-concurrency-estimate"):
        assert f'id="{el_id}"' in index_html, f"brak #{el_id} w web/index.html"
    assert index_html.index('id="runtime-health-pill"') < index_html.index('id="system-status"')
    assert index_html.index('<main class="main-container">') < index_html.index('id="runtime-health-banner"') < index_html.index('id="tab-view-scrum"')
    assert index_html.index('id="daemon-repos-config-list"') < index_html.index('id="daemon-concurrency-estimate"') < index_html.index('id="daemon-settings-feedback"')

    assert "RuntimeGuard.renderHealth" in _read("app_pulse.js")
    assert "RuntimeGuard.renderConcurrencyEstimate" in _read("app_settings_daemon.js")
    assert "data-guard-copy" in rg_js and "textContent" in rg_js and "esc(" in rg_js


def test_agp104_login_page_without_inline_code_and_posts_json_session() -> None:
    html = _read("login.html")
    assert not re.search(r"<style\b", html) and "style=" not in html
    inline = [tag for tag in re.findall(r"<script\b[^>]*>", html) if not re.search(r"\bsrc\s*=", tag)]
    assert inline == [] and _script_srcs("login.html") == ["login.js"]
    assert 'id="login-token"' in html and 'type="password"' in html and 'id="login-message"' in html
    login = _read("login.js")
    assert login.count("\n") <= MODULE_LINE_LIMIT
    assert "'/api/session'" in login and "'Content-Type': 'application/json'" in login
    assert "JSON.stringify({ token })" in login and "res.status === 401" in login
    assert "window.location.assign(safeNextTarget(params.get('next')))" in login


# --- AGP-166 (Wyrocznia g): pola trybu aktywności i bezczynności w Ustawieniach Demona ---


def test_agp166_g_daemon_idle_settings_html_and_js() -> None:
    """Wyrocznia (g): nowe pola i etykiety w `web/index.html`, wypełnianie i zapis z zachowaniem `0` w `app_settings_daemon.js`."""
    html = _read("index.html")
    assert "Odświeżanie podczas pracy (sekundy)" in html
    assert "Odstęp cykli, gdy agent pracuje albo czeka w karcie, trwa start, odbiór lub QA (1–300 s, domyślnie 5 s)" in html
    assert "Odświeżanie przy bezczynności (sekundy)" in html
    assert "Odstęp pełnych cykli, gdy nic się nie dzieje; demon i tak co «podczas pracy» sprawdza, czy agent zaczął pracę" in html
    assert "Przejście w bezczynność po (sekundy)" in html
    assert "Ile sekund po ostatniej aktywności AgentPulse jeszcze odświeża jak podczas pracy" in html
    assert "Przy bezczynności repozytorium bez zmian skanowane jest najwyżej co 10 minut" in html

    assert re.search(r'id="daemon-idle-poll-interval-slider"[^>]*min="5"[^>]*max="600"[^>]*value="30"', html)
    assert re.search(r'id="daemon-idle-poll-interval"[^>]*min="5"[^>]*max="600"[^>]*value="30"', html)
    assert re.search(r'id="daemon-idle-after-slider"[^>]*min="0"[^>]*max="3600"[^>]*value="120"', html)
    assert re.search(r'id="daemon-idle-after"[^>]*min="0"[^>]*max="3600"[^>]*value="120"', html)

    js = _read("app_settings_daemon.js")
    pop_body = _function_body(js, "populateDaemonSettingsForm")
    save_body = _function_body(js, "saveDaemonSettings")
    for field in ("daemon-idle-poll-interval", "daemon-idle-after"):
        assert field in pop_body and field in save_body
    for key in ("idle_poll_interval_sec", "idle_after_sec"):
        assert key in pop_body and key in save_body

    # Wartość 0 dla idle_after_sec nie może być nadpisywana wzorcem `|| <domyślna>`.
    assert not re.search(r"idle_after_sec\s*\|\|", pop_body)
    assert not re.search(r"daemon-idle-after[^\n]*\|\|", save_body)
    assert "Number.isFinite" in js and "??" in js


# --- AGP-161 (Wyrocznia d): niezmienniki statyczne `web/server_reload.js`, `index.html` i spięcia GUI ---


def test_agp161_server_reload_gui_assets_limits_and_security(app_js: str, index_html: str) -> None:
    """AGP-161 (Wyrocznia d): IIFE przed `qa_pipeline.js`, zero `innerHTML`/`setInterval`, ID w HTML i limity linii."""
    assets = local_assets("index.html")
    assert "server_reload.js" in assets
    assert assets.index("runtime_guard.js") < assets.index("server_reload.js") < assets.index("qa_pipeline.js")

    sr_js = _read("server_reload.js")
    assert TOP_LEVEL_NAME.findall(sr_js) == [], "web/server_reload.js deklaruje nazwy poza IIFE"
    iife_names = set(re.findall(r"^  (?:async\s+)?(?:function|var|const|let|class)\s+([A-Za-z_$][\w$]*)", sr_js, re.M))
    shared = set(TOP_LEVEL_NAME.findall(app_js)) & iife_names
    assert not shared, f"wspólne nazwy web/server_reload.js i grupy app: {sorted(shared)}"
    assert "innerHTML" not in sr_js, "web/server_reload.js nie może używać innerHTML"
    assert "setInterval" not in sr_js, "web/server_reload.js nie może używać setInterval"
    assert sr_js.count("\n") <= 360, f"web/server_reload.js: {sr_js.count(chr(10))} linii > 360"

    for name in ("server_reload.js", "app_init.js", "app_pulse.js", "app_signoff.js", "styles_shell.css"):
        count = _read(name).count("\n")
        assert count <= MODULE_LINE_LIMIT, f"{name}: {count} linii > {MODULE_LINE_LIMIT}"

    for el_id in ("btn-header-reload", "server-restarts-banner", "server-src-changed-banner", "server-reload-feedback"):
        assert f'id="{el_id}"' in index_html, f"brak #{el_id} w web/index.html"
    assert index_html.index('id="btn-header-reload"') < index_html.index('id="refresh-btn"')
    main_pos = index_html.index('<main class="main-container">')
    guard_pos = index_html.index('id="runtime-health-banner"')
    for banner_id in ("server-restarts-banner", "server-src-changed-banner", "server-reload-feedback"):
        assert main_pos < index_html.index(f'id="{banner_id}"') < guard_pos

    assert re.search(r"startVisiblePoll\(\s*fetchServerRestarts\s*,\s*SERVER_RESTARTS_POLL_MS\s*\)", _read("app_init.js"))
    pulse_js = _read("app_pulse.js")
    assert "ServerReload.showServerDown" in pulse_js and "ServerReload.refreshRestarts" in pulse_js
    assert "ServerReload.refreshRestarts" in _read("app_signoff.js")

    shell_css = _read("styles_shell.css")
    for selector in (".btn-reload-needed", ".server-restarts-banner", ".server-src-changed-banner",
                     ".server-reload-feedback", ".server-restarts-details"):
        assert selector in shell_css, f"brak stylu {selector} w web/styles_shell.css"
