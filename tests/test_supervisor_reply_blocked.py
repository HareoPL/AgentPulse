"""Testy AGP-217 (Wyrocznia a, pkt 6 f–h) i AGP-223 (Wyrocznia a, pkt 4 i): `reply(require_blocked=True)` i odpowiedź Zarządcy."""
from __future__ import annotations

from pathlib import Path
import pytest

from src.api.supervisor.answers import AnswerService
from src.domain.supervisor_inbox import WORKER_NOT_WAITING_REASON
from src.herdr_agents import AgentResult, HerdrAgentChannel
from src.planner_consultant import option_reply
from src.question_buffer import QuestionBuffer
from src.question_store import STATE_PENDING_HUMAN
from tests.test_herdr_agents import FakeSocketClient, M7_QUESTION_SCREEN, _ag
from tests.test_supervisor_answers import CIT, QID, _Herdr, _buf_with, ws  # noqa: F401


class _StubChannel:
    def __init__(self, result: AgentResult) -> None:
        self.result, self.calls = result, []

    def reply(self, target: str, text: str, *, allow_option: bool = False, require_blocked: bool = False) -> AgentResult:
        self.calls.append((target, text, allow_option, require_blocked))
        return self.result


def _svc(ws: Path, question: str, channel: _StubChannel) -> tuple[AnswerService, QuestionBuffer]:
    buf, _ = _buf_with(question)
    return AnswerService(buf, "Z2", ws, lambda: [ws / "repo"], _Herdr(["AGP-900"]), channel, option_reply), buf


@pytest.mark.parametrize("status", ["idle", "done"])
def test_f_reply_require_blocked_rejects_idle_and_done(status: str) -> None:
    client = FakeSocketClient({"agent.get": _ag(status), "agent.prompt": {"result": {"type": "agent_prompted"}}})
    res = HerdrAgentChannel(client).reply("p1", "Odpowiedź", require_blocked=True)
    assert res.status == "not_blocked" and res.error == f"Agent is {status}"
    assert client.calls == [("agent.get", {"target": "p1"})]


def test_f_reply_default_idle_sends_prompt_and_blocked_checks_digit() -> None:
    c_idle = FakeSocketClient({"agent.get": _ag("idle"), "agent.prompt": {"result": {"type": "agent_prompted"}}})
    assert HerdrAgentChannel(c_idle).reply("p1", "Odpowiedź").status == "sent"
    assert c_idle.calls == [("agent.get", {"target": "p1"}), ("agent.prompt", {"target": "p1", "text": "Odpowiedź"})]
    c_blk = FakeSocketClient({"agent.get": _ag("blocked"), "agent.read": {"result": {"read": {"text": M7_QUESTION_SCREEN}}}})
    res = HerdrAgentChannel(c_blk).reply("p1", "7", require_blocked=True)
    assert res.status == "needs_human" and "spoza listy" in (res.error or "")
    assert [m for m, _ in c_blk.calls] == ["agent.get", "agent.read"]


@pytest.mark.parametrize(("result", "expected"), [
    (AgentResult(status="not_blocked", error="Agent is idle"), WORKER_NOT_WAITING_REASON),
    (AgentResult(status="not_ready", error="agent_not_ready"), "błąd kanału (not_ready)"),
])
def test_g_answer_service_maps_not_blocked_and_keeps_not_ready(ws: Path, result: AgentResult, expected: str) -> None:
    channel = _StubChannel(result)
    service, buf = _svc(ws, "Czy dodać testy?", channel)
    code, payload = service.handle({"action": "answer", "question_id": QID, "citation": CIT, "answer": "Tak"})
    assert code == 200 and payload["status"] == "warning" and payload["delivered"] is False
    assert expected in payload["message"] and channel.calls == [("pane-AGP-900", f"Tak (Źródło: {CIT})", False, True)]
    item = buf.get_item(QID)
    assert item is not None and item.state == STATE_PENDING_HUMAN and expected in (item.planner_answer or "")


def test_h_answer_service_digit_without_option_list_sends_source(ws: Path) -> None:
    channel = _StubChannel(AgentResult(status="sent"))
    service, _buf = _svc(ws, "Ile plików mam utworzyć?", channel)
    code, payload = service.handle({"action": "answer", "question_id": QID, "citation": CIT, "answer": "2"})
    assert (code, payload) == (200, {"status": "ok", "delivered": True})
    assert channel.calls == [("pane-AGP-900", f"2 (Źródło: {CIT})", False, True)]


OPT_QUESTION = "Który moduł?\n1. alfa\n2. beta\n3. gamma\n4. delta\n5. Type something.\n6. Chat about this"


@pytest.mark.parametrize("answer", ["7", "5", " 9 "])
def test_i_answer_service_rejects_option_digit_outside_question_list(ws: Path, answer: str) -> None:
    channel = _StubChannel(AgentResult(status="sent"))
    service, buf = _svc(ws, OPT_QUESTION, channel)
    code, payload = service.handle({"action": "answer", "question_id": QID, "citation": CIT, "answer": answer})
    assert code == 200 and payload["status"] == "warning" and payload["delivered"] is False
    assert "spoza listy" in payload["message"] and channel.calls == []
    item = buf.get_item(QID)
    assert item is not None and item.state == STATE_PENDING_HUMAN and "spoza listy" in (item.planner_answer or "")


@pytest.mark.parametrize(("answer", "expected"), [("2", "2"), ("7 sztuk", f"7 sztuk (Źródło: {CIT})")])
def test_i_answer_service_delivers_valid_option_digit_and_text_starting_with_digit(
    ws: Path, answer: str, expected: str,
) -> None:
    channel = _StubChannel(AgentResult(status="sent"))
    service, _buf = _svc(ws, OPT_QUESTION, channel)
    code, payload = service.handle({"action": "answer", "question_id": QID, "citation": CIT, "answer": answer})
    assert (code, payload) == (200, {"status": "ok", "delivered": True})
    assert channel.calls == [("pane-AGP-900", expected, False, True)]
