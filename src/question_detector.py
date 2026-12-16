"""Detektor pytań workera na zrzucie ekranu terminala Herdr (AGP-058).

Ekran karty to mieszanina treści agenta i elementów interfejsu CLI (ramki pola wejścia, linia wejścia `❯`,
stopki i linie statusu `claude` / `agy`, nakładki Herdr). Detektor najpierw usuwa te elementy, a potem szuka
pytania **na dole** pozostałej treści: linii zakończonej „?”, monitu `[y/n]`-podobnego albo listy ≥ 2 opcji
numerowanych z linią nagłówka. Brak dopasowania ⇒ `None` — nigdy „ostatnia linia ekranu”, bo każdy ekran
bezczynnego CLI kończy się stopką, która nie jest pytaniem.

Okno narzędzia pytania (`AskUserQuestion` `claude`, narzędzie pytania `agy`, AGP-187) rozpoznawane jest najpierw, po
stopce nawigacji, niezależnie od `cli_tool`: wynik to linia nagłówka nad opcją `1.` i wszystkie opcje bez kursora i bez
linii opisu. Pod stopką mogą stać wyłącznie linie interfejsu (`esc to cancel …`); inna treść ⇒ okno nieaktualne.

Scraping ekranu jest rozwiązaniem zapasowym; docelowo pytania przez MCP `ask_owner` (AGP-043).
"""
from __future__ import annotations

import logging
import re

from src.domain.question_windows import YES_NO_RE

logger = logging.getLogger("agentpulse.question_detector")

ANSI_ESCAPE_RE = re.compile(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])")

# Wzorce elementów interfejsu pogrupowane per źródło. Grupa `herdr` to nakładki wklejane przez Herdr w środek
# linii (wycinane z tekstu); grupy narzędzi CLI opisują całe linie interfejsu (linia pasująca jest usuwana).
UI_NOISE_PATTERNS: dict[str, tuple[re.Pattern[str], ...]] = {
    "herdr": (
        re.compile(r"Jump to bottom \(ctrl\+End\)\s*↓?"),
    ),
    "claude": (
        re.compile(r"^[⏵⏸]+\s.*\bmode on\b"),
        re.compile(r"shift\+tab to cycle"),
        re.compile(r"esc to interrupt", re.IGNORECASE),
        re.compile(r"install gh for PR status"),
        re.compile(r"^\?\s+for shortcuts"),
        re.compile(r"^Esc to cancel\b"),
        re.compile(r"^[*✻✽✶✳✢·]\s+\S+…"),
        re.compile(r"^⎿\s*Tip:"),
    ),
    "agy": (
        re.compile(r"^>\s+Type your message\b"),
        re.compile(r"^[~/]\S*\s+\([^()\s]+\)$"),
        re.compile(
            r"^[A-Z][\w.\-]*(?:\s[\w.\-()]+)*\s·\s(?:minimal|low|medium|high|xhigh|max)\b[^?]*$",
            re.IGNORECASE,
        ),
    ),
}

FRAME_LINE_RE = re.compile(r"^[\s─━│┃═║╭╮╰╯┌┐└┘├┤┬┴┼╞╡\-_]+$")
FRAME_EDGE_RE = re.compile(r"^[│┃║]\s?|\s?[│┃║]$")
CURSOR = "❯"
OPTION_LINE_RE = re.compile(rf"^\s*(?:{CURSOR}\s*)?\d+\.\s+\S")
BULLET_PREFIX_RE = re.compile(r"^[●•]\s+")
MIN_OPTIONS = 2

TOOL_WINDOW_FOOTER_RE = re.compile(r"^(?:Enter to select\b|↑/↓ Navigate · enter Select\b)")
TOOL_WINDOW_TRAILER_RE = re.compile(r"^esc to cancel\b", re.IGNORECASE)
TOOL_WINDOW_EDITING_MARKER = "ctrl+g to edit in"
TOOL_OPTION_RE = re.compile(r"^(?:[❯>]\s*)?(\d+)\.\s+\S")
TOOL_CURSOR_RE = re.compile(r"^[❯>]\s*")
QUESTION_PREFIX_RE = re.compile(r"^Question\s+\d+/\d+:\s+")


def _tool_groups(cli_tool: str | None) -> list[str]:
    """Grupy wzorców linii dla narzędzia; nieznane lub brak narzędzia ⇒ wszystkie grupy CLI."""
    cli_groups = [g for g in UI_NOISE_PATTERNS if g != "herdr"]
    tool = (cli_tool or "").strip().lower()
    return [tool] if tool in cli_groups else cli_groups


def _is_ui_line(line: str, groups: list[str]) -> bool:
    return any(p.search(line) for g in groups for p in UI_NOISE_PATTERNS[g])


def _normalize(raw_line: str) -> str:
    text = ANSI_ESCAPE_RE.sub("", raw_line).replace("\xa0", " ")
    for pattern in UI_NOISE_PATTERNS["herdr"]:
        text = pattern.sub("", text)
    text = text.strip()
    if FRAME_LINE_RE.match(text):
        return ""
    return FRAME_EDGE_RE.sub("", text).strip()


def _is_input_line(line: str) -> bool:
    """Linia wejścia `❯ <tekst>` pola edycji CLI (kursor bez numeru opcji)."""
    return line.startswith(CURSOR) and not OPTION_LINE_RE.match(line)


def clean_screen_lines(screen: str, cli_tool: str | None = None) -> list[str]:
    """Niepuste linie treści ekranu bez ANSI, nakładek Herdr, ramek, linii wejścia i linii statusu CLI."""
    groups = _tool_groups(cli_tool)
    lines: list[str] = []
    for raw_line in (screen or "").splitlines():
        line = _normalize(raw_line)
        if not line or _is_input_line(line) or _is_ui_line(line, groups):
            continue
        lines.append(line)
    return lines


def _strip_cursor(line: str) -> str:
    return line.lstrip().removeprefix(CURSOR).strip()


def _option_block(lines: list[str]) -> str | None:
    """Lista ≥ 2 opcji na dole treści wraz z linią nagłówka nad nią."""
    start = len(lines)
    while start > 0 and OPTION_LINE_RE.match(lines[start - 1]):
        start -= 1
    options = [_strip_cursor(line) for line in lines[start:]]
    if len(options) < MIN_OPTIONS:
        return None
    header = [lines[start - 1]] if start > 0 else []
    return "\n".join(header + options)


def _tool_window_footer(lines: list[str]) -> int | None:
    """Indeks ostatniej stopki okna narzędzia pytania, pod którą stoją wyłącznie linie interfejsu; inaczej None."""
    for idx in range(len(lines) - 1, -1, -1):
        if TOOL_WINDOW_FOOTER_RE.match(lines[idx]):
            return idx
        if not TOOL_WINDOW_TRAILER_RE.match(lines[idx]):
            return None
    return None


def _tool_window_options(lines: list[str], footer: int) -> tuple[int, list[str]] | None:
    """`(indeks opcji 1., opcje bez kursora w kolejności)` nad stopką; linie opisu między opcjami pomijane."""
    options: list[str] = []
    for idx in range(footer - 1, -1, -1):
        match = TOOL_OPTION_RE.match(lines[idx])
        if match is None:
            continue
        options.insert(0, TOOL_CURSOR_RE.sub("", lines[idx]))
        if match.group(1) == "1":
            return (idx, options) if len(options) >= MIN_OPTIONS else None
    return None


def _inspect_tool_window(screen: str) -> tuple[bool, str | None]:
    """`(czy_zakończyć_od_razu, wykryte_pytanie)` dla aktywnego okna narzędzia pytania (`claude` / `agy`)."""
    lines = [line for line in (_normalize(raw) for raw in (screen or "").splitlines()) if line]
    footer = _tool_window_footer(lines)
    if footer is None:
        return False, None
    if TOOL_WINDOW_EDITING_MARKER in lines[footer].lower():
        logger.debug("Ekran odrzucony: aktywna stopka okna pytania w trybie edycji (%r)", lines[footer][:80])
        return True, None
    found = _tool_window_options(lines, footer)
    if found is None:
        return False, None
    first, options = found
    header = [QUESTION_PREFIX_RE.sub("", lines[first - 1])] if first > 0 else []
    return True, "\n".join(header + options)


def detect_question(screen: str, cli_tool: str | None = None) -> str | None:
    """Pytanie workera z dołu ekranu albo `None`, gdy ekran zawiera tylko treść niebędącą pytaniem.

    `cli_tool` (`claude` / `agy`) zawęża wzorce linii statusu; `None` stosuje wzorce wszystkich narzędzi.
    """
    handled, tool_window = _inspect_tool_window(screen)
    if handled:
        return tool_window

    lines = clean_screen_lines(screen, cli_tool)
    if not lines:
        logger.debug("Ekran odrzucony: same elementy interfejsu CLI (status, ramki, linia wejścia)")
        return None

    options = _option_block(lines)
    if options:
        return options

    last = BULLET_PREFIX_RE.sub("", lines[-1])
    if last.endswith("?") or YES_NO_RE.search(last):
        return last

    logger.debug("Ekran odrzucony: brak pytania w ostatniej linii treści (%r)", last[:80])
    return None
