"""Pytanie workera z całego ekranu karty, okno `agy` z pustymi wierszami i prawdziwy powód odmowy (AGP-202).

Surowe ekrany z pomiaru Planisty 2026-11-29 na żywym Herdr (`claude` 2.1.319, `agy` 1.5.9, panel 165×34;
źródło: `secound-brain/01_Projects/ekosystem/pomiary/agp202-surowe-ekrany.md`).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.api.server.terminal_routes import _deliver_human_answer
from src.domain.question_windows import SCREEN_READ_LINES, classify_blocked_screen, write_in_option
from src.herdr_agents import AgentResult, HerdrAgentChannel
from src.planner_consultant import process_pending_questions_cycle
from src.question_buffer import STATE_CONSULTING, STATE_PENDING_HUMAN, QuestionBuffer
from src.question_detector import detect_question

_SCREENS = Path(__file__).resolve().parent / "fixtures" / "question_screens"
CLAUDE_RAW = (_SCREENS / "claude_ask_user_question_raw.txt").read_text(encoding="utf-8")
CLAUDE_LONG_RAW = (_SCREENS / "claude_ask_user_question_long_raw.txt").read_text(encoding="utf-8")
CLAUDE_PERM_RAW = (_SCREENS / "claude_permission_raw.txt").read_text(encoding="utf-8")
AGY_RAW = (_SCREENS / "agy_question_tool_raw.txt").read_text(encoding="utf-8")
AGY_LONG_RAW = (_SCREENS / "agy_question_tool_long_raw.txt").read_text(encoding="utf-8")
AGY_LONG_CYCLE_RAW = (_SCREENS / "agy_question_tool_long_cycle_raw.txt").read_text(encoding="utf-8")
AGY_TRUST_RAW = (_SCREENS / "agy_trust_folder_raw.txt").read_text(encoding="utf-8")

CLAUDE_EXPECTED = "Jaki kolor wolisz?\n1. Czerwony\n2. Niebieski\n3. Zielony\n4. Type something.\n5. Chat about this"
CLAUDE_LONG_EXPECTED = "Jakie zwierzę wolisz?\n1. Kot\n2. Pies\n3. Ryba\n4. Type something.\n5. Chat about this"
CLAUDE_PERM_EXPECTED = (
    "Do you want to create perm.txt?\n"
    "1. Yes\n"
    "2. Yes, and switch to accept edits (auto-approve file edits and common file commands) for this session (shift+tab)\n"
    "3. No"
)
AGY_EXPECTED = "Jaki owoc wolisz?\n1. Jablko\n2. Banan\n3. Sliwka\n4. Write-in..."
AGY_LONG_EXPECTED = "Jaki ksztalt wolisz?\n1. Kolo\n2. Kwadrat\n3. Trojkat\n4. Write-in..."


def herdr_rows(screen: str, height: int, lines: int) -> str:
    """Model odczytu Herdr (`pane.read` / `agent.read`): dopełnienie pustymi wierszami do `height`, ostatnie `lines` wierszy."""
    rows = screen.splitlines()
    if len(rows) < height:
        rows = rows + [""] * (height - len(rows))
    tail = rows[-lines:] if lines > 0 else []
    while tail and not tail[-1]:
        tail.pop()
    return "\n".join(tail)


# --- (a) model odczytu Herdr ----------------------------------------------------------------------------------------
def test_a_herdr_rows_model_reproduces_truncation_on_taller_panel() -> None:
    assert SCREEN_READ_LINES == 200
    at_34 = herdr_rows(CLAUDE_RAW, height=34, lines=25)
    assert len(at_34.splitlines()) == 15
    assert detect_question(at_34) == CLAUDE_EXPECTED

    at_39 = herdr_rows(CLAUDE_RAW, height=39, lines=25)
    assert len(at_39.splitlines()) == 10
    assert at_39.splitlines()[0].strip() == "Kolor czerwony"
    assert detect_question(at_39) is None


# --- (b) i (b') cykl pytań ------------------------------------------------------------------------------------------
class _PanelHeightHerdrClient:
    """Atrapa `HerdrClient` zwracająca odczyt wg modelu wysokości panelu."""

    def __init__(self, screen: str, height: int | None) -> None:
        self._screen = screen
        self._height = height
        self.read_calls: list[tuple[str, int]] = []

    def get_blocked_terminals(self) -> list[dict[str, str]]:
        return [{"name": "AGP-202", "state": "blocked", "cwd": "/wt"}]

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        self.read_calls.append((name, lines))
        return self._screen if self._height is None else herdr_rows(self._screen, self._height, lines)

    def extract_question_prompt(self, raw_output: str) -> str | None:
        return detect_question(raw_output)


@pytest.mark.parametrize("height", [34, 39, 50, 70])
def test_b_cycle_reads_full_screen_across_panel_heights(height: int) -> None:
    client = _PanelHeightHerdrClient(CLAUDE_RAW, height)
    buf = QuestionBuffer()
    started = process_pending_questions_cycle(
        client,  # type: ignore[arg-type]
        buffer=buf,
        consult=lambda **_: (True, "1"),
        spawn=lambda _job: None,
    )
    assert started == 1
    assert client.read_calls == [("AGP-202", SCREEN_READ_LINES)]
    consulting = buf.items_in_state(STATE_CONSULTING)
    assert [(it.worker_name, it.question) for it in consulting] == [("AGP-202", CLAUDE_EXPECTED)]


def test_b_prime_cycle_with_long_agy_scrollback_takes_current_question() -> None:
    assert "Jaki owoc wolisz?" in AGY_LONG_CYCLE_RAW
    client = _PanelHeightHerdrClient(AGY_LONG_CYCLE_RAW, height=None)
    buf = QuestionBuffer()
    started = process_pending_questions_cycle(
        client,  # type: ignore[arg-type]
        buffer=buf,
        consult=lambda **_: (True, "1"),
        spawn=lambda _job: None,
    )
    assert started == 1
    assert client.read_calls == [("AGP-202", SCREEN_READ_LINES)]
    consulting = buf.items_in_state(STATE_CONSULTING)
    assert len(consulting) == 1
    assert consulting[0].question == AGY_LONG_EXPECTED
    assert "Jaki owoc wolisz?" not in consulting[0].question


# --- (c) klasyfikacja surowych ekranów ------------------------------------------------------------------------------
@pytest.mark.parametrize(("screen", "expected_kind", "expected_write_in"), [
    pytest.param(AGY_RAW, "question_tool", "4", id="agy"),
    pytest.param(AGY_LONG_RAW, "question_tool", "4", id="agy_long"),
    pytest.param(AGY_TRUST_RAW, "none", None, id="agy_trust"),
    pytest.param(CLAUDE_RAW, "free_text", None, id="claude"),
    pytest.param(CLAUDE_LONG_RAW, "free_text", None, id="claude_long"),
    pytest.param(CLAUDE_PERM_RAW, "options", None, id="claude_perm"),
])
def test_c_classify_raw_screens(screen: str, expected_kind: str, expected_write_in: str | None) -> None:
    assert classify_blocked_screen(screen) == expected_kind
    assert write_in_option(screen) == expected_write_in


def test_c_non_blank_line_between_agy_header_and_options_rejects_question_tool() -> None:
    injected = AGY_RAW.replace(
        "Question 1/1: Jaki owoc wolisz?\n\n> 1. Jablko",
        "Question 1/1: Jaki owoc wolisz?\nDodatkowy opis niebędący pustą linią\n> 1. Jablko",
    )
    assert write_in_option(injected) is None
    assert classify_blocked_screen(injected) == "options"


# --- (d) detektor na surowych ekranach ------------------------------------------------------------------------------
@pytest.mark.parametrize(("screen", "expected"), [
    pytest.param(CLAUDE_RAW, CLAUDE_EXPECTED, id="claude"),
    pytest.param(CLAUDE_LONG_RAW, CLAUDE_LONG_EXPECTED, id="claude_long"),
    pytest.param(CLAUDE_PERM_RAW, CLAUDE_PERM_EXPECTED, id="claude_perm"),
    pytest.param(AGY_RAW, AGY_EXPECTED, id="agy"),
    pytest.param(AGY_LONG_RAW, AGY_LONG_EXPECTED, id="agy_long"),
    pytest.param(AGY_TRUST_RAW, None, id="agy_trust"),
])
def test_d_detect_question_on_raw_screens(screen: str, expected: str | None) -> None:
    assert detect_question(screen) == expected


# --- (e) odpowiedź `reply` do surowego okna `agy` przy panelu 34 i 70 -----------------------------------------------
class _HeightAwareSocketClient:
    """Atrapa gniazda Herdr obcinająca `agent.read` wg modelu `herdr_rows(screen, height, lines)`."""

    def __init__(self, screen: str, height: int) -> None:
        self._screen = screen
        self._height = height
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
        return "w9:p1"

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        payload = dict(params or {})
        self.calls.append((method, payload))
        if method == "agent.get":
            return {"result": {"agent": {"pane_id": "w9:p1", "agent_status": "blocked"}}}
        if method == "agent.read":
            text = herdr_rows(self._screen, self._height, int(payload.get("lines", 25)))
            return {"result": {"read": {"text": text}}}
        return {"result": {"type": "ok"}}


@pytest.mark.parametrize("height", [34, 70])
@pytest.mark.parametrize("allow_option", [False, True])
def test_e_reply_digit_to_raw_agy_window(height: int, allow_option: bool) -> None:
    client = _HeightAwareSocketClient(AGY_RAW, height)
    res = HerdrAgentChannel(client).reply("w9:p1", "2", allow_option=allow_option)
    assert res.status == "sent"
    assert client.calls == [
        ("agent.get", {"target": "w9:p1"}),
        ("agent.read", {"target": "w9:p1", "source": "visible", "lines": SCREEN_READ_LINES}),
        ("pane.send_keys", {"pane_id": "w9:p1", "keys": ["2"]}),
    ]


@pytest.mark.parametrize("height", [34, 70])
@pytest.mark.parametrize("allow_option", [False, True])
def test_e_reply_text_to_raw_agy_window_via_write_in(height: int, allow_option: bool) -> None:
    client = _HeightAwareSocketClient(AGY_RAW, height)
    res = HerdrAgentChannel(client).reply("w9:p1", "szesciokat", allow_option=allow_option)
    assert res.status == "sent"
    assert client.calls == [
        ("agent.get", {"target": "w9:p1"}),
        ("agent.read", {"target": "w9:p1", "source": "visible", "lines": SCREEN_READ_LINES}),
        ("pane.send_keys", {"pane_id": "w9:p1", "keys": ["4"]}),
        ("pane.send_input", {"pane_id": "w9:p1", "text": "szesciokat"}),
        ("pane.send_keys", {"pane_id": "w9:p1", "keys": ["enter"]}),
    ]


# --- (f) prawdziwy powód odmowy w `_deliver_human_answer` -----------------------------------------------------------
def test_f_deliver_human_answer_reports_real_agy_rejection_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _HeightAwareSocketClient(AGY_RAW, height=34)
    monkeypatch.setattr("src.herdr_client.HerdrClient", lambda: client)
    buf = QuestionBuffer()
    item = buf.add_or_update("AGP-202", "AGP-202", AGY_EXPECTED, initial_state=STATE_PENDING_HUMAN)
    buf.mark_resolved_by_human(item.id, "pierwsza\ndruga")

    out = _deliver_human_answer("AGP-202", "pierwsza\ndruga", buf, item.id)
    assert out["status"] == "warning"
    assert out["sent_to_terminal"] is False
    assert "okno pytania agy" in out["message"]
    assert "Okno zgody" not in out["message"]
    assert out["message"].startswith("Worker AGP-202: ")
    assert out["message"].endswith(" — nic nie wpisano.")
    assert item.state == STATE_PENDING_HUMAN
    assert item.planner_answer == f"[Eskalacja]: {out['message']}"


def test_f_deliver_human_answer_keeps_permission_fallback_when_error_empty(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.herdr_client.HerdrClient", lambda: _HeightAwareSocketClient(AGY_RAW, height=34))
    monkeypatch.setattr(HerdrAgentChannel, "reply", lambda *_a, **_k: AgentResult(status="needs_human", error=None))
    buf = QuestionBuffer()
    out = _deliver_human_answer("AGP-202", "tak", buf, "")
    assert out["sent_to_terminal"] is False
    assert "Okno zgody na narzędzie workera AGP-202" in out["message"]
