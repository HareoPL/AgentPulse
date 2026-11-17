"""Testy jednostkowe portu orkiestracji agentów w kartach Herdr (src/herdr_agents.py, AGP-083, D-15)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from src.herdr_agents import AgentChannel, AgentInfo, AgentResult, HerdrAgentChannel, _classify_blocked_screen


class FakeSocketClient:
    """Atrapa gniazda Herdr do testów jednostkowych."""

    def __init__(self, responses: dict[str, Any] | None = None) -> None:
        self.calls: list[tuple[str, dict[str, Any] | None]] = []
        self.responses = responses or {}
        self.sequence_responses: dict[str, list[Any]] = {}

    def set_sequence(self, method: str, resps: list[Any]) -> None:
        self.sequence_responses[method] = list(resps)

    def send_socket_request(
        self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1"
    ) -> dict[str, Any] | None:
        self.calls.append((method, params))
        if method in self.sequence_responses and self.sequence_responses[method]:
            return self.sequence_responses[method].pop(0)
        return self.responses.get(method)


class SimulatedClock:
    """Symulator zegara i sleep do testów bez upływu czasu rzeczywistego."""

    def __init__(self, start: float = 0.0) -> None:
        self.current_time = start

    def clock(self) -> float:
        return self.current_time

    def sleep(self, duration: float) -> None:
        self.current_time += duration


def test_oracle_a_delegate_success() -> None:
    """(a) delegate wysyła tekst do celu, czeka na done i zwraca output z read; domyślne until zawiera done, idle, blocked."""
    client = FakeSocketClient({
        "agent.prompt": {"result": {"type": "agent_prompted"}},
        "agent.read": {"result": {"read": {"text": "Zadanie zrealizowane poprawnie."}}},
    })
    client.set_sequence("agent.get", [
        {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 1}}},
        {"result": {"agent": {"pane_id": "p1", "agent_status": "working", "state_change_seq": 2}}},
        {"result": {"agent": {"pane_id": "p1", "agent_status": "done", "state_change_seq": 3}}},
    ])

    sim = SimulatedClock(10.0)
    channel = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep, poll_interval=0.2)
    res = channel.delegate("reviewer", "przetestuj kod")

    assert res.status == "done"
    assert res.output == "Zadanie zrealizowane poprawnie."
    assert res.error is None
    assert res.elapsed_s > 0.0
    prompt_call = next(c for c in client.calls if c[0] == "agent.prompt")
    assert prompt_call[1] == {"target": "reviewer", "text": "przetestuj kod"}


def test_oracle_b_delegate_blocked() -> None:
    """(b) agent przechodzi w blocked => delegate zwraca status='blocked' z treścią pytania w output."""
    client = FakeSocketClient({
        "agent.prompt": {"result": {"type": "agent_prompted"}},
        "agent.read": {"result": {"read": {"text": "Czy zatwierdzić usunięcie plików? [y/N]"}}},
    })
    client.set_sequence("agent.get", [
        {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 1}}},
        {"result": {"agent": {"pane_id": "p1", "agent_status": "blocked", "state_change_seq": 2}}},
    ])

    sim = SimulatedClock(0.0)
    channel = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep)
    res = channel.delegate("worker-1", "rm -rf /tmp/test")

    assert res.status == "blocked"
    assert "Czy zatwierdzić usunięcie" in res.output
    assert res.error is None


def test_oracle_c_timeout_without_exception() -> None:
    """(c) brak stanu końcowego w limicie czasu (wstrzyknięty clock/sleep) => status='timeout', bez wyjątku; elapsed_s = limit."""
    client = FakeSocketClient({
        "agent.prompt": {"result": {"type": "agent_prompted"}},
        "agent.get": {"result": {"agent": {"pane_id": "p1", "agent_status": "working", "state_change_seq": 2}}},
        "agent.read": {"result": {"read": {"text": "w toku..."}}},
    })
    client.set_sequence("agent.get", [
        {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 1}}},
    ])

    sim = SimulatedClock(50.0)
    channel = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep, poll_interval=1.0)
    res = channel.delegate("worker-1", "długie zadanie", timeout_s=5.0)

    assert res.status == "timeout"
    assert res.elapsed_s == 5.0
    assert res.output == "w toku..."
    assert res.error == "Timeout waiting for state"


def test_oracle_d_socket_errors_mapping() -> None:
    """(d) błąd gniazda agent_not_found / agent_not_ready / inny z agent.prompt => błąd bez pane.send_input."""
    sim = SimulatedClock(0.0)

    # 1. agent_not_found z prompt
    c1 = FakeSocketClient({
        "agent.get": {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 1}}},
        "agent.prompt": {"error": {"code": "agent_not_found", "message": "agent reviewer nie istnieje"}},
    })
    ch1 = HerdrAgentChannel(c1, clock=sim.clock, sleep=sim.sleep)
    r1 = ch1.delegate("reviewer", "test")
    assert r1.status == "not_found"
    assert "nie istnieje" in (r1.error or "")

    # 2. agent_not_ready z prompt
    c2 = FakeSocketClient({
        "agent.get": {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 1}}},
        "agent.prompt": {"error": {"code": "agent_not_ready", "message": "agent blocked during startup"}},
    })
    ch2 = HerdrAgentChannel(c2, clock=sim.clock, sleep=sim.sleep)
    r2 = ch2.delegate("reviewer", "test")
    assert r2.status == "not_ready"
    assert "during startup" in (r2.error or "")

    # 3. inny błąd (np. agent_prompt_stalled) — bez zapasowego pane.send_input
    c3 = FakeSocketClient({
        "agent.get": {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 1}}},
        "agent.prompt": {"error": {"code": "agent_prompt_stalled", "message": "agent did not produce activity"}},
    })
    ch3 = HerdrAgentChannel(c3, clock=sim.clock, sleep=sim.sleep)
    r3 = ch3.delegate("reviewer", "test")
    assert r3.status == "error"
    assert "did not produce activity" in (r3.error or "")
    assert "pane.send_input" not in [m for m, _ in c3.calls]


def test_oracle_e_answer_normalizes_keys() -> None:
    """(e) answer(target, ['Down', 'Enter']) wysyła 'down', 'enter'."""
    client = FakeSocketClient({"agent.send_keys": {"type": "ok"}})
    channel = HerdrAgentChannel(client)

    ok = channel.answer("worker-1", ["Down", "Enter"])
    assert ok is True
    send_call = next(c for c in client.calls if c[0] == "agent.send_keys")
    assert send_call[1] == {"target": "worker-1", "keys": ["down", "enter"]}


def test_oracle_f_implements_agent_channel_protocol() -> None:
    """(f) HerdrAgentChannel spełnia AgentChannel (isinstance z runtime_checkable)."""
    channel = HerdrAgentChannel(FakeSocketClient())
    assert isinstance(channel, AgentChannel)


def test_oracle_g_idle_before_delegate_requires_state_change() -> None:
    """(g) agent idle przed zleceniem => delegate nie kończy się przed zmianą stanu po zleceniu (przejście przez working)."""
    client = FakeSocketClient({
        "agent.prompt": {"result": {"type": "agent_prompted"}},
        "agent.read": {"result": {"read": {"text": "nowy wynik po przejściu working"}}},
    })
    client.set_sequence("agent.get", [
        # Odczyt początkowy przed promptem: idle, seq=10
        {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 10}}},
        # Iteracja 1 po prompcie: nadal idle, seq=10 (nie wolno zakończyć!)
        {"result": {"agent": {"pane_id": "p1", "agent_status": "idle", "state_change_seq": 10}}},
        # Iteracja 2 po prompcie: working, seq=11
        {"result": {"agent": {"pane_id": "p1", "agent_status": "working", "state_change_seq": 11}}},
        # Iteracja 3 po prompcie: done, seq=12 (teraz kończymy)
        {"result": {"agent": {"pane_id": "p1", "agent_status": "done", "state_change_seq": 12}}},
    ])

    sim = SimulatedClock(0.0)
    channel = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep, poll_interval=0.1)
    res = channel.delegate("reviewer", "wykonaj")

    assert res.status == "done"
    assert res.output == "nowy wynik po przejściu working"
    get_calls = [c for c in client.calls if c[0] == "agent.get"]
    assert len(get_calls) == 4


def test_await_state_direct() -> None:
    """Weryfikuje await_state bezpośrednio bez zlecenia promptu."""
    client = FakeSocketClient({"agent.read": {"result": {"read": {"text": "gotowy"}}}})
    client.set_sequence("agent.get", [
        {"result": {"agent": {"pane_id": "p1", "agent_status": "working", "state_change_seq": 5}}},
        {"result": {"agent": {"pane_id": "p1", "agent_status": "done", "state_change_seq": 6}}},
    ])

    sim = SimulatedClock(0.0)
    channel = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep, poll_interval=0.2)
    res = channel.await_state("p1", until=("done",), timeout_s=5.0)

    assert res.status == "done"
    assert res.output == "gotowy"
    assert res.error is None


def test_read_and_answer_fallbacks() -> None:
    """Weryfikuje fallback do pane.read i pane.send_keys gdy metody agent.* nie zwracają wyniku."""
    client = FakeSocketClient({
        "agent.read": {"error": {"code": "unknown_method"}},
        "pane.read": {"result": {"read": {"text": "wyjście z pane.read"}}},
        "agent.send_keys": {"error": {"code": "unknown_method"}},
        "pane.send_keys": {"type": "ok"},
    })

    channel = HerdrAgentChannel(client)
    txt = channel.read("p1", lines=20)
    assert txt == "wyjście z pane.read"

    ok = channel.answer("p1", ["ESC"])
    assert ok is True
    assert ("pane.send_keys", {"pane_id": "p1", "keys": ["esc"]}) in client.calls


def test_list_agents_parsing() -> None:
    """Weryfikuje parsowanie listy agentów z agent.list."""
    raw_agents = [
        {
            "pane_id": "w1:p1",
            "agent_status": "idle",
            "name": "reviewer",
            "agent": "claude",
            "tab_id": "w1:t1",
            "workspace_id": "w1",
            "terminal_id": "term-1",
            "state_change_seq": 4,
        },
        {
            "pane_id": "w1:p2",
            "agent_status": "blocked",
            "name": "worker",
            "agent": "agy",
            "tab_id": "w1:t2",
            "workspace_id": "w1",
            "terminal_id": "term-2",
            "state_change_seq": 2,
        },
    ]
    client = FakeSocketClient({"agent.list": {"result": {"type": "agent_list", "agents": raw_agents}}})
    channel = HerdrAgentChannel(client)
    agents = channel.list_agents()

    assert len(agents) == 2
    assert isinstance(agents[0], AgentInfo)
    assert agents[0].name == "reviewer"
    assert agents[0].status == "idle"
    assert agents[1].name == "worker"
    assert agents[1].status == "blocked"


def test_agp092_get_returns_agent_info_with_cwd_and_terminal_id() -> None:
    """(f) `AgentChannel.get(pane_id)` niesie `cwd` (a bez niego `foreground_cwd`) i `terminal_id`; zapytanie po `target`."""
    client = FakeSocketClient({"agent.get": {"result": {"agent": {
        "pane_id": "w4:p2", "agent_status": "WORKING", "agent": "claude", "terminal_id": "term-7",
        "cwd": "/workspace/.worktrees/AgentPulse-AGP-090", "foreground_cwd": "/inne",
    }}}})
    channel = HerdrAgentChannel(client)
    info = channel.get("w4:p2")
    assert info is not None and info.status == "working" and info.terminal_id == "term-7"
    assert info.cwd == "/workspace/.worktrees/AgentPulse-AGP-090" and info.agent == "claude"
    assert client.calls == [("agent.get", {"target": "w4:p2"})]

    fallback = HerdrAgentChannel(FakeSocketClient({"agent.get": {"result": {"agent": {"pane_id": "p", "foreground_cwd": "/fg"}}}}))
    assert fallback.get("p").cwd == "/fg"


@pytest.mark.parametrize("response", [
    {"error": {"code": "agent_not_found", "message": "brak"}}, None, {"result": {}}, {"error": {"code": "internal"}},
])
def test_agp092_get_gives_none_for_not_found_or_socket_failure(response: Any) -> None:
    assert HerdrAgentChannel(FakeSocketClient({"agent.get": response})).get("AGP-090-qa") is None


def test_agp092_get_swallows_client_exception() -> None:
    class Broken:
        def send_socket_request(self, *_a: Any, **_k: Any) -> Any:
            raise OSError("gniazdo zamknięte")

    assert HerdrAgentChannel(Broken()).get("p") is None


def test_agp092_port_declares_get_for_protocol_conformance() -> None:
    assert callable(getattr(AgentChannel, "get", None))
    assert callable(getattr(AgentChannel, "reply", None))
    assert isinstance(HerdrAgentChannel(FakeSocketClient()), AgentChannel)


def test_agp108_agent_info_parses_completion_seq_session_and_focused() -> None:
    info = AgentInfo.from_dict({
        "pane_id": "p1", "agent_status": "idle", "completion_seq": 0, "focused": True,
        "agent_session": {"source": "claude", "agent": "claude", "kind": "id", "value": "sess-1"},
    })
    assert info.completion_seq == 0 and info.session_id == "sess-1" and info.focused is True
    empty = AgentInfo.from_dict({"pane_id": "p1", "agent_status": "idle", "completion_seq": None, "agent_session": None})
    assert empty.completion_seq is None and empty.session_id is None and empty.focused is False


def _ag(status: str = "idle", **extra: Any) -> dict[str, Any]:
    return {"result": {"agent": {"pane_id": "p1", "agent_status": status, **extra}}}


def test_agp108_idle_with_new_completion_seq_is_done_and_unchanged_keeps_waiting() -> None:
    client = FakeSocketClient({"agent.prompt": {"result": {"type": "agent_prompted"}}, "agent.read": {"result": {"read": {"text": "WERDYKT: PASS"}}}})
    client.set_sequence("agent.get", [
        _ag("idle", completion_seq=3, focused=True),
        _ag("idle", completion_seq=3, focused=True),
        _ag("idle", completion_seq=5, focused=True),
    ])
    sim = SimulatedClock(0.0)
    res = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep, poll_interval=0.1).delegate("p1", "x", until=("done", "blocked"))
    assert res.status == "done" and len([c for c in client.calls if c[0] == "agent.get"]) == 3

    c2 = FakeSocketClient({"agent.read": {"result": {"read": {"text": "ok"}}}})
    c2.set_sequence("agent.get", [_ag("working", completion_seq=None), _ag("idle", completion_seq=4, focused=True)])
    assert HerdrAgentChannel(c2, clock=sim.clock, sleep=sim.sleep).await_state("p1", until=("done", "blocked")).status == "done"


@pytest.mark.parametrize("status", ["working", "blocked", "unknown"])
def test_agp108_delegate_busy_never_writes_prompt_or_input(status: str) -> None:
    client = FakeSocketClient({"agent.get": _ag(status)})
    sim = SimulatedClock(0.0)
    res = HerdrAgentChannel(client, clock=sim.clock, sleep=sim.sleep).delegate("p1", "zlecenie")
    assert res.status == "busy"
    assert [m for m, _ in client.calls] == ["agent.get"]


def test_agp108_poll_replaced_on_session_change_or_not_found_and_null_session_ok() -> None:
    sim = SimulatedClock(0.0)
    s1 = {"source": "c", "agent": "c", "kind": "id", "value": "s1"}
    s2 = {"source": "c", "agent": "c", "kind": "id", "value": "s2"}
    c1 = FakeSocketClient({"agent.prompt": {"result": {"type": "agent_prompted"}}})
    c1.set_sequence("agent.get", [_ag("idle", agent_session=s1), _ag("working", agent_session=s2)])
    assert HerdrAgentChannel(c1, clock=sim.clock, sleep=sim.sleep).delegate("p1", "go").status == "replaced"

    c2 = FakeSocketClient({"agent.prompt": {"result": {"type": "agent_prompted"}}})
    c2.set_sequence("agent.get", [_ag("idle"), {"error": {"code": "agent_not_found", "message": "exited"}}])
    assert HerdrAgentChannel(c2, clock=sim.clock, sleep=sim.sleep).delegate("p1", "go").status == "replaced"

    c3 = FakeSocketClient({"agent.prompt": {"result": {"type": "agent_prompted"}}, "agent.read": {"result": {"read": {"text": "ok"}}}})
    c3.set_sequence("agent.get", [_ag("idle", agent_session=s1), _ag("working", agent_session=None), _ag("done", agent_session=None)])
    assert HerdrAgentChannel(c3, clock=sim.clock, sleep=sim.sleep).delegate("p1", "go").status == "done"

    c4 = FakeSocketClient()
    c4.set_sequence("agent.get", [_ag("working", agent_session=s1), _ag("working", agent_session=s2)])
    assert HerdrAgentChannel(c4, clock=sim.clock, sleep=sim.sleep).await_state("p1").status == "replaced"


@pytest.mark.parametrize("status", ["working", "unknown"])
def test_agp108_reply_busy_has_no_write_calls(status: str) -> None:
    client = FakeSocketClient({"agent.get": _ag(status)})
    res = HerdrAgentChannel(client).reply("p1", "odp")
    assert res.status == "busy"
    assert [m for m, _ in client.calls] == ["agent.get"]


def test_agp108_reply_blocked_uses_pane_send_input_and_enter_without_prompt() -> None:
    client = FakeSocketClient({
        "agent.get": _ag("blocked"),
        "agent.read": {"result": {"read": {"text": M7_QUESTION_SCREEN}}},
        "pane.send_input": {"result": {"type": "ok"}},
        "pane.send_keys": {"result": {"type": "ok"}},
    })
    res = HerdrAgentChannel(client).reply("p1", "Green\n")
    assert res.status == "sent"
    assert client.calls == [
        ("agent.get", {"target": "p1"}),
        ("agent.read", {"target": "p1", "source": "visible", "lines": 25}),
        ("pane.send_input", {"pane_id": "p1", "text": "Green"}),
        ("pane.send_keys", {"pane_id": "p1", "keys": ["enter"]}),
    ]


def test_agp108_reply_idle_uses_agent_prompt_and_not_found_does_not_write() -> None:
    c_idle = FakeSocketClient({"agent.get": _ag("idle"), "agent.prompt": {"result": {"type": "agent_prompted"}}})
    assert HerdrAgentChannel(c_idle).reply("p1", "tak").status == "sent"
    assert [m for m, _ in c_idle.calls] == ["agent.get", "agent.prompt"]

    c_miss = FakeSocketClient({"agent.get": {"error": {"code": "agent_not_found", "message": "brak"}}})
    assert HerdrAgentChannel(c_miss).reply("p1", "tak").status == "not_found"
    assert [m for m, _ in c_miss.calls] == ["agent.get"]


M7_QUESTION_SCREEN = (
    "\n ▐▛███▛█   Claude Code v2.1.319\n▝▜██████▀  Haiku 5.5 · Claude Pro\n ▝▝   ▝▝   /workspace/secound-brain\n\n\n"
    "❯ Use the AskUserQuestion tool right now to ask me what color I prefer with two options: Red and Blue. Do not answer without asking.\n"
    + "─" * 151
    + "\n ☐ Color\n\nWhich color do you prefer?\n\n❯ 1. Red\n     Choose red as your preferred color.\n"
    "  2. Blue\n     Choose blue as your preferred color.\n  3. Type something.\n"
    + "─" * 151
    + "\n  4. Chat about this\n\nEnter to select · ↑/↓ to navigate · Esc to cancel\n"
)
M7_PERMISSION_SCREEN = (
    "\n ▐▛███▛█   Claude Code v2.1.319\n▝▜██████▀  Haiku 5.5 · Claude Pro\n ▝▝   ▝▝   /workspace/secound-brain\n\n\n"
    "❯ Run the bash command touch /tmp/agp108-perm-test2.txt right now.\n\n  Creating test file at /tmp/agp108-perm-test2.txt\n"
    "  ⎿  $ touch /tmp/agp108-perm-test2.txt\n\n"
    + "─" * 151
    + "\n Bash command\n Tip: auto mode handles these prompts for you — choose \"switch to auto mode\" below\n"
    " Create test file at /tmp/agp108-perm-test2.txt\n"
    + "╌" * 151 + "\n touch /tmp/agp108-perm-test2.txt\n" + "╌" * 151
    + "\n Do you want to proceed?\n ❯ 1. Yes\n   2. Yes, and always allow access to /tmp from this project\n"
    "   3. Yes, and switch to auto mode · auto mode handles these prompts for you\n   4. No\n\n Esc to cancel · Tab to amend\n"
)
M7_EDGE_TWO_OPTIONS = "  3. Type something.\n" + "─" * 40 + "\n  1. Yes\n  2. No\n"
M7_DESC_INSTEAD_OF_SEP = M7_QUESTION_SCREEN.replace("─" * 151 + "\n  4. Chat about this", "     Wpisz własny kolor\n  4. Chat about this")
_FIXTURE_PERM = Path(__file__).resolve().parent / "fixtures" / "question_screens" / "claude_permission_dialog.txt"


def test_agp108_m7_window_classification_and_edge_cases() -> None:
    assert _classify_blocked_screen(M7_QUESTION_SCREEN) == "free_text"
    assert _classify_blocked_screen(M7_PERMISSION_SCREEN) == "options"
    assert _classify_blocked_screen(f"{M7_QUESTION_SCREEN}\n{M7_PERMISSION_SCREEN}") == "options"
    assert _classify_blocked_screen(M7_EDGE_TWO_OPTIONS) == "options"
    assert _classify_blocked_screen(M7_DESC_INSTEAD_OF_SEP) == "options"
    wrapped = M7_QUESTION_SCREEN.replace("─" * 151 + "\n  4. Chat about this", "─" * 40 + "\n" + "─" * 40 + "\n  4. Chat about this")
    assert _classify_blocked_screen(wrapped) == "free_text"
    assert _classify_blocked_screen("") == "none"


@pytest.mark.parametrize("screen", [
    M7_PERMISSION_SCREEN,
    _FIXTURE_PERM.read_text(encoding="utf-8"),
    f"{M7_QUESTION_SCREEN}\n{M7_PERMISSION_SCREEN}",
    M7_EDGE_TWO_OPTIONS,
    M7_DESC_INSTEAD_OF_SEP,
    "",
])
@pytest.mark.parametrize("allow_option", [False, True])
def test_agp108_reply_rejects_verbal_text_outside_free_text_window(screen: str, allow_option: bool) -> None:
    c = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": screen}}}})
    res = HerdrAgentChannel(c).reply("p1", "tak", allow_option=allow_option)
    assert res.status == "needs_human"
    assert not any(m in ("pane.send_input", "pane.send_keys", "agent.prompt", "agent.send_keys") for m, _ in c.calls)


def test_agp108_reply_option_digit_rules() -> None:
    c_no = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": M7_PERMISSION_SCREEN}}}})
    assert HerdrAgentChannel(c_no).reply("p1", "4", allow_option=False).status == "needs_human"
    for bad in ("12", "1."):
        assert HerdrAgentChannel(c_no).reply("p1", bad, allow_option=True).status == "needs_human"
    assert not any(m in ("pane.send_input", "pane.send_keys", "agent.prompt", "agent.send_keys") for m, _ in c_no.calls)

    c_empty = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": ""}}}})
    assert HerdrAgentChannel(c_empty).reply("p1", "1", allow_option=True).status == "needs_human"

    c_ok = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": M7_PERMISSION_SCREEN}}}, "pane.send_keys": {"result": {"type": "ok"}}})
    assert HerdrAgentChannel(c_ok).reply("p1", " 4 ", allow_option=True).status == "sent"
    assert c_ok.calls == [
        ("agent.get", {"target": "p1"}),
        ("agent.read", {"target": "p1", "source": "visible", "lines": 25}),
        ("pane.send_keys", {"pane_id": "p1", "keys": ["4"]}),
    ]

    c_q_digit = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": M7_QUESTION_SCREEN}}}, "pane.send_keys": {"result": {"type": "ok"}}})
    assert HerdrAgentChannel(c_q_digit).reply("p1", "2", allow_option=False).status == "sent"
    assert c_q_digit.calls == [
        ("agent.get", {"target": "p1"}),
        ("agent.read", {"target": "p1", "source": "visible", "lines": 25}),
        ("pane.send_keys", {"pane_id": "p1", "keys": ["2"]}),
    ]
