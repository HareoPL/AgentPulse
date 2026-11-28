"""Testy jednostkowe modułu konsultacji z Planistą Second Brain (src/planner_consultant.py)."""
from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from src.herdr_agents import AgentResult
from src.herdr_client import HerdrClient
from src.planner_consultant import (
    TOKEN_NO_KNOWLEDGE,
    _run_consultation,
    build_planner_consultation_prompt,
    consult_planner_headless,
    parse_planner_response,
    process_pending_questions_cycle,
)
from src.question_buffer import (
    STATE_CONSULTING,
    STATE_PENDING_HUMAN,
    STATE_RESOLVED_BY_PLANNER,
    QuestionBuffer,
)
from src.question_detector import detect_question


def test_build_planner_prompt_anti_hallucination_rules() -> None:
    """Weryfikuje obecność żelaznych reguł zakazu zgadywania i faktów w prompcie."""
    prompt = build_planner_consultation_prompt(
        ticket="AGP-029",
        question="Czy można użyć biblioteki X?",
        context={"repo": "AgentPulse"},
    )
    assert "BEZWZGLĘDNY ZAKAZ ZGADYWANIA I KONFABULACJI" in prompt
    assert TOKEN_NO_KNOWLEDGE in prompt
    assert "Wyrocznią faktów jest repozytorium Second Brain" in prompt
    assert "Czy można użyć biblioteki X?" in prompt


def test_parse_planner_response_known_fact() -> None:
    """Weryfikuje pomyślne parsowanie odpowiedzi, gdy Planista znalazł fakt w Second Brain."""
    text = "Zgodnie z 02_Areas/Python_Web/SQLite_WAL_Concurrency.md należy użyć PRAGMA journal_mode=WAL."
    resolved, answer = parse_planner_response(text)
    assert resolved is True
    assert "journal_mode=WAL" in answer


def test_parse_planner_response_missing_knowledge() -> None:
    """Weryfikuje detekcję braku wiedzy w Second Brain i ekstrakcję powodu eskalacji."""
    text = f"""{TOKEN_NO_KNOWLEDGE}
Powód: Brak decyzji D-NN odnośnie integracji zewnętrznej biblioteki XYZ.
Pytanie do Właściciela: Czy akceptujesz dodanie zależności XYZ?
"""
    resolved, reason = parse_planner_response(text)
    assert resolved is False
    assert "Brak decyzji D-NN" in reason


def _run_now(job: Callable[[], None]) -> None:
    job()


def test_process_pending_questions_cycle_integration() -> None:
    """Weryfikuje cykl przetwarzania zablokowanych terminali i auto-odpowiedź/eskalację."""
    mock_client = MagicMock(spec=HerdrClient)
    mock_client.get_blocked_terminals.return_value = [
        {"name": "AGP-027", "state": "blocked", "cwd": "/workspace/.worktrees/AgentPulse-AGP-027"}
    ]
    mock_client.read_terminal_output.return_value = "Compiling...\nCzy dodać xterm.js do web/vendor? [y/N]"
    mock_client.extract_question_prompt.return_value = "Czy dodać xterm.js do web/vendor? [y/N]"
    mock_client.resolve_pane_id.return_value = "w1:p2"
    mock_client.send_socket_request.side_effect = [
        {"result": {"agent": {"pane_id": "w1:p2", "agent_status": "blocked"}}},
        {"result": {"read": {"text": "Pytanie?\n  1. Tak\n  2. Type something.\n"}}},
        {"result": {"type": "ok"}},
        {"result": {"type": "ok"}},
    ]

    buf = QuestionBuffer()

    # Planista zna odpowiedź z Second Brain; domyślny konsultant wyszukiwany w module w chwili wywołania
    with patch("src.planner_consultant.consult_planner_headless") as mock_consult:
        mock_consult.return_value = (True, "Tak, zgodnie z D-01 offline-first")
        count = process_pending_questions_cycle(mock_client, buffer=buf, spawn=_run_now)
        assert count == 1

        summary = buf.get_grouped_summary()
        assert len(summary["resolved_by_planner"]) == 1
        assert summary["total_pending_human_count"] == 0
        mock_client.resolve_pane_id.assert_called_with("AGP-027")
        assert ("pane.send_input", {"pane_id": "w1:p2", "text": "Tak, zgodnie z D-01 offline-first"}) in [
            c.args for c in mock_client.send_socket_request.call_args_list
        ]
        mock_client.send_terminal_input.assert_not_called()

    # Kolejny cykl dla nowego pytania, którego Planista NIE ZNA
    buf.clear()
    count2 = process_pending_questions_cycle(
        mock_client, buffer=buf, consult=lambda **_: (False, "Brak zapisu w profilu projektu"), spawn=_run_now
    )
    assert count2 == 1

    summary2 = buf.get_grouped_summary()
    assert len(summary2["resolved_by_planner"]) == 0
    assert summary2["total_pending_human_count"] == 1
    assert "AGP-027" in summary2["pending_human"]


THREAD_TIMEOUT_S = 5.0
CYCLE_RETURN_LIMIT_S = 0.5
PERMISSION_SCREEN = (
    "● Bash(git push)\n"
    + "─" * 40
    + "\n Do you want to proceed?\n ❯ 1. Yes\n   2. No\n"
)


class FakeHerdr:
    """Atrapa `HerdrClient`: stała lista kart, ekran per karta i prawdziwy detektor pytań."""

    def __init__(self, terminals: list[dict[str, Any]], screens: dict[str, str]) -> None:
        self.terminals = terminals
        self.screens = screens
        self.sent: list[tuple[str, str]] = []
        self.socket_calls: list[str] = []
        self.read_barrier: threading.Barrier | None = None

    def get_blocked_terminals(self) -> list[dict[str, Any]]:
        return [t for t in self.terminals if t["state"] == "blocked"]

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        if self.read_barrier is not None:
            self.read_barrier.wait(THREAD_TIMEOUT_S)
        return self.screens.get(name, "")

    def extract_question_prompt(self, output: str) -> str | None:
        return detect_question(output)

    def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
        return f"pane:{name_or_id}" if name_or_id else None

    def send_socket_request(
        self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1"
    ) -> dict[str, Any] | None:
        self.socket_calls.append(method)
        handlers = {
            "agent.get": self._agent_get,
            "agent.read": self._agent_read,
            "pane.send_input": self._pane_send_input,
        }
        handler = handlers.get(method)
        if handler is not None:
            return handler(params or {})
        return {"result": {"type": "ok"}} if method == "pane.send_keys" else None

    @staticmethod
    def _target(params: dict[str, Any]) -> str:
        return str(params.get("target") or "").removeprefix("pane:")

    def _agent_get(self, params: dict[str, Any]) -> dict[str, Any]:
        target = self._target(params)
        states = {t["name"]: t["state"] for t in self.terminals}
        return {"result": {"agent": {"pane_id": f"pane:{target}", "agent_status": states.get(target, "unknown")}}}

    def _agent_read(self, params: dict[str, Any]) -> dict[str, Any]:
        return {"result": {"read": {"text": self.screens.get(self._target(params), "")}}}

    def _pane_send_input(self, params: dict[str, Any]) -> dict[str, Any]:
        self.sent.append((str(params.get("pane_id") or "").removeprefix("pane:"), str(params.get("text") or "")))
        return {"result": {"type": "ok"}}


class CountingConsult:
    """Wstrzykiwany konsultant: liczy wywołania, opcjonalnie czeka na zwolnienie `Event`."""

    def __init__(self, result: tuple[bool, str], gate: threading.Event | None = None) -> None:
        self.result = result
        self.gate = gate
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def __call__(self, **kwargs: Any) -> tuple[bool, str]:
        with self._lock:
            self.calls.append(kwargs["question"])
        if self.gate is not None:
            assert self.gate.wait(THREAD_TIMEOUT_S)
        return self.result


class ThreadSpawner:
    """Wstrzykiwany `spawn`: prawdziwe wątki, które test może dołączyć."""

    def __init__(self) -> None:
        self.threads: list[threading.Thread] = []

    def __call__(self, job: Callable[[], None]) -> None:
        thread = threading.Thread(target=job, daemon=True)
        self.threads.append(thread)
        thread.start()

    def join_all(self) -> None:
        for thread in self.threads:
            thread.join(THREAD_TIMEOUT_S)


def test_f_only_blocked_worker_tabs_are_consulted() -> None:
    """(f) `supervisor`, `planner`, `git-0001` i worker `idle` ⇒ zero konsultacji mimo ekranu z pytaniem."""
    names = ["supervisor", "planner", "git-0001"]
    terminals = [{"name": n, "state": "blocked"} for n in names] + [{"name": "AGP-058", "state": "idle"}]
    client = FakeHerdr(terminals, {n: PERMISSION_SCREEN for n in names + ["AGP-058"]})
    consult = CountingConsult((True, "y"))
    buf = QuestionBuffer()

    assert process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=_run_now) == 0  # type: ignore[arg-type]
    assert consult.calls == []
    assert buf.get_grouped_summary()["total_pending_human_count"] == 0

    terminals[-1]["state"] = "blocked"
    assert process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=_run_now) == 1  # type: ignore[arg-type]
    assert len(consult.calls) == 1


def test_g_parallel_cycles_consult_once() -> None:
    """(g) Dwa równoległe cykle dla tego samego pytania ⇒ `consult` wywołane dokładnie raz."""
    client = FakeHerdr([{"name": "AGP-058", "state": "blocked"}], {"AGP-058": PERMISSION_SCREEN})
    client.read_barrier = threading.Barrier(2)
    gate = threading.Event()
    consult = CountingConsult((False, "Brak faktu"), gate)
    spawner = ThreadSpawner()
    buf = QuestionBuffer()
    counts: list[int] = []

    def cycle() -> None:
        counts.append(process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=spawner))  # type: ignore[arg-type]

    cycles = [threading.Thread(target=cycle) for _ in range(2)]
    for t in cycles:
        t.start()
    for t in cycles:
        t.join(THREAD_TIMEOUT_S)
    gate.set()
    spawner.join_all()

    assert sorted(counts) == [0, 1]
    assert len(consult.calls) == 1
    assert buf.get_grouped_summary()["total_pending_human_count"] == 1


def test_h_cycle_returns_without_waiting_for_consultation() -> None:
    """(h) Konsultacja zablokowana ⇒ cykl wraca < 0,5 s, stan `CONSULTING`; okno zgody z „1” eskaluje bez zapisu."""
    client = FakeHerdr([{"name": "AGP-058", "state": "blocked"}], {"AGP-058": PERMISSION_SCREEN})
    gate = threading.Event()
    consult = CountingConsult((True, "1"), gate)
    spawner = ThreadSpawner()
    buf = QuestionBuffer()

    started = time.monotonic()
    count = process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=spawner)  # type: ignore[arg-type]
    elapsed = time.monotonic() - started

    assert count == 1
    assert elapsed < CYCLE_RETURN_LIMIT_S
    (item,) = buf._items.values()
    assert item.state == STATE_CONSULTING
    assert buf.get_grouped_summary()["resolved_by_planner"] == []

    gate.set()
    spawner.join_all()
    assert item.state == STATE_PENDING_HUMAN
    assert "okno zgody" in (item.planner_answer or "") and "1" in (item.planner_answer or "")
    assert client.sent == []
    assert not any(m in ("pane.send_input", "pane.send_keys", "agent.prompt", "agent.send_keys") for m in client.socket_calls)


def test_h_consult_exception_escalates_instead_of_hanging() -> None:
    """Wyjątek konsultanta w wątku tła ⇒ eskalacja do człowieka, pytanie nie zostaje w `CONSULTING`."""
    client = FakeHerdr([{"name": "AGP-058", "state": "blocked"}], {"AGP-058": PERMISSION_SCREEN})
    buf = QuestionBuffer()

    def broken(**_: Any) -> tuple[bool, str]:
        raise RuntimeError("timeout claude -p")

    process_pending_questions_cycle(client, buffer=buf, consult=broken, spawn=_run_now)  # type: ignore[arg-type]
    (item,) = buf._items.values()
    assert item.state == STATE_PENDING_HUMAN
    assert "timeout claude -p" in (item.planner_answer or "")


def test_i_resolved_question_not_reregistered_until_card_leaves_blocked() -> None:
    """(i) Po odpowiedzi człowieka ten sam ekran ⇒ brak nowego pytania; wyjście z `blocked` i powrót ⇒ nowe."""
    terminals = [{"name": "AGP-058", "state": "blocked"}]
    client = FakeHerdr(terminals, {"AGP-058": PERMISSION_SCREEN})
    consult = CountingConsult((False, "Brak faktu"))
    buf = QuestionBuffer()

    assert process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=_run_now) == 1  # type: ignore[arg-type]
    (first,) = buf._items.values()
    buf.mark_resolved_by_human(first.id, "1")

    assert process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=_run_now) == 0  # type: ignore[arg-type]
    assert len(buf._items) == 1
    assert len(consult.calls) == 1

    terminals[0]["state"] = "working"
    assert process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=_run_now) == 0  # type: ignore[arg-type]
    terminals[0]["state"] = "blocked"
    assert process_pending_questions_cycle(client, buffer=buf, consult=consult, spawn=_run_now) == 1  # type: ignore[arg-type]
    assert len(buf._items) == 2
    assert len(consult.calls) == 2


def test_consultation_counter_logged(caplog: pytest.LogCaptureFixture) -> None:
    """Każda konsultacja loguje `INFO` z numerem kolejnym, id pytania, ticketem i czasem trwania."""
    client = FakeHerdr([{"name": "AGP-058", "state": "blocked"}], {"AGP-058": PERMISSION_SCREEN})
    buf = QuestionBuffer()
    with caplog.at_level(logging.INFO, logger="agentpulse.planner_consultant"):
        process_pending_questions_cycle(client, buffer=buf, consult=CountingConsult((False, "x")), spawn=_run_now)  # type: ignore[arg-type]
    (item,) = buf._items.values()
    messages = [r.getMessage() for r in caplog.records if "Konsultacja Planisty #" in r.getMessage()]
    assert len(messages) == 1
    assert item.id in messages[0] and "(AGP-058)" in messages[0] and " s, wynik: eskalacja" in messages[0]


def test_agp108_busy_agent_escalates_with_planner_answer_without_writing() -> None:
    """Niedostarczenie odpowiedzi (np. agent busy/working) ⇒ eskalacja do człowieka z odpowiedzią Planisty."""
    mock_client = MagicMock(spec=HerdrClient)
    mock_client.get_blocked_terminals.return_value = [{"name": "AGP-108", "state": "blocked", "cwd": "/wt"}]
    mock_client.read_terminal_output.return_value = "Czy kontynuować? [y/N]"
    mock_client.extract_question_prompt.return_value = "Czy kontynuować? [y/N]"
    mock_client.resolve_pane_id.return_value = "w1:p9"
    mock_client.send_socket_request.return_value = {"result": {"agent": {"pane_id": "w1:p9", "agent_status": "working"}}}

    buf = QuestionBuffer()
    process_pending_questions_cycle(mock_client, buffer=buf, consult=lambda **_: (True, "Tak, D-15"), spawn=_run_now)
    summary = buf.get_grouped_summary()
    assert summary["resolved_by_planner"] == []
    assert summary["total_pending_human_count"] == 1
    escalated = summary["pending_human"]["AGP-108"][0]
    assert "agent zajęty — odpowiedź niedostarczona: Tak, D-15" in escalated["planner_answer"]
    assert [c.args[0] for c in mock_client.send_socket_request.call_args_list] == ["agent.get"]


def test_agp108_run_consultation_injects_channel() -> None:
    buf = QuestionBuffer()
    item = buf.add_or_update("AGP-108", "AGP-108", "Pytanie?")
    assert buf.claim_for_consultation(item.id)
    fake_client = MagicMock(spec=HerdrClient)
    fake_client.resolve_pane_id.return_value = "w1:p4"
    fake_ch = MagicMock()
    fake_ch.reply.return_value = AgentResult("sent")
    _run_consultation(fake_client, buf, item, "/wt", lambda **_: (True, "Odpowiedź"), None, channel=fake_ch)
    fake_ch.reply.assert_called_once_with("w1:p4", "Odpowiedź", allow_option=False)
    assert item.state == STATE_RESOLVED_BY_PLANNER

    item2 = buf.add_or_update("AGP-108", "AGP-108", "Zgoda?")
    assert buf.claim_for_consultation(item2.id)
    fake_ch.reset_mock()
    fake_ch.reply.return_value = AgentResult("needs_human", error="okno zgody")
    _run_consultation(fake_client, buf, item2, "/wt", lambda **_: (True, "1"), None, channel=fake_ch)
    fake_ch.reply.assert_called_once_with("w1:p4", "1", allow_option=False)
    assert item2.state == STATE_PENDING_HUMAN
    assert "okno zgody" in (item2.planner_answer or "") and "propozycja Planisty: 1" in (item2.planner_answer or "")
