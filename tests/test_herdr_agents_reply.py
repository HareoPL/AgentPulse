"""Odpowiedzi `HerdrAgentChannel.reply`, okno tekstu wolnego (M7) i `get` (AGP-092, AGP-108; AGP-098: podział `tests/test_herdr_agents.py`).

Atrapy, ekrany M7 i pomocniki zostają w `tests/test_herdr_agents.py`.
"""
from __future__ import annotations

from typing import Any

import pytest

from src.herdr_agents import _classify_blocked_screen, AgentChannel, HerdrAgentChannel
from tests.test_herdr_agents import (
    _ag,
    _FIXTURE_PERM,
    FakeSocketClient,
    M7_DESC_INSTEAD_OF_SEP,
    M7_EDGE_TWO_OPTIONS,
    M7_PERMISSION_SCREEN,
    M7_QUESTION_SCREEN,
)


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
        ("agent.read", {"target": "p1", "source": "visible", "lines": 200}),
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
        ("agent.read", {"target": "p1", "source": "visible", "lines": 200}),
        ("pane.send_keys", {"pane_id": "p1", "keys": ["4"]}),
    ]

    c_q_digit = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": M7_QUESTION_SCREEN}}}, "pane.send_keys": {"result": {"type": "ok"}}})
    assert HerdrAgentChannel(c_q_digit).reply("p1", "2", allow_option=False).status == "sent"
    assert c_q_digit.calls == [
        ("agent.get", {"target": "p1"}),
        ("agent.read", {"target": "p1", "source": "visible", "lines": 200}),
        ("pane.send_keys", {"pane_id": "p1", "keys": ["2"]}),
    ]
