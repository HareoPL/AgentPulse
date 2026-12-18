"""Testy cyklu życia pytań workerów: wycofywanie `STALE`, atomowa odpowiedź Właściciela, restart, ekran edycji i retencja (AGP-188).

Wyrocznia: specyfikacja D1–D3 w `docs/tasks/AGP-188.md`, pomiary `agp223-wyrocznia-g.md` i `dz46-pytania-agy.md`,
kontrakt `contracts/pulse-api.json` 1.52.0.
"""
from __future__ import annotations

import ast
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.api.questions import routes as question_routes
from src.api.questions.stale_cycle import StaleQuestionCycle
from src.api.server.background_scanner import build_question_cycle
from src.domain.question_lifecycle import (
    CHANNEL_ERROR_MESSAGE,
    INTERRUPTED_ANSWER_REASON,
    INTERRUPTED_CONSULTING_REASON,
    INTERRUPTED_HUMAN_ANSWER_REASON,
    MAX_CHECK_GAP_S,
    REASON_QUESTION_NOT_FOUND,
    REASON_QUESTION_NOT_PENDING,
    STALE_AFTER_S,
    StaleCheckMemory,
    evaluate_stale_questions,
)
from src.herdr_agents import AgentResult
from src.question_buffer import (
    ESCALATION_PREFIX,
    QuestionBuffer,
    get_question_buffer,
    reset_global_question_buffer,
)
from src.question_detector import detect_question
from src.question_store import (
    STATE_ACTIVE_STATES,
    STATE_CONSULTING,
    STATE_HUMAN_ANSWERING,
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_PENDING_SUPERVISOR,
    STATE_RESOLVED_BY_HUMAN,
    STATE_RESOLVED_BY_PLANNER,
    STATE_RESOLVED_BY_SUPERVISOR,
    STATE_STALE,
    STATE_SUPERVISOR_ANSWERING,
    QuestionItem,
    QuestionStore,
)

ROOT = Path(__file__).resolve().parents[1]
EDITING_FIXTURE = ROOT / "tests" / "fixtures" / "question_screens" / "claude_ask_user_question_editing_raw.txt"


def _item(
    q_id: str,
    worker: str = "AGP-188",
    question: str = "Czy kontynuować?",
    *,
    created_at: float = 100.0,
    state: str = STATE_PENDING_HUMAN,
) -> QuestionItem:
    return QuestionItem(
        id=q_id,
        ticket=worker,
        worker_name=worker,
        question=question,
        state=state,
        created_at=created_at,
        updated_at=created_at,
    )


class _FakeHandler:
    def __init__(self, body: Any, db_path: Path | None = None) -> None:
        self._body = body
        self.db_path = db_path
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> Any:
        return self._body

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


class _Clock:
    def __init__(self, start: float = 1000.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


# --- (i) Reguła czysta: wycofywanie pytań nieaktualnych (D1) --------------------------------------------------------

def test_i_stale_rule_reasons_thresholds_and_edge_cases() -> None:
    missing = _item("q-missing", worker="W-MISSING", question="Q1?")
    idle = _item("q-idle", worker="W-IDLE", question="Q2?")
    working = _item("q-work", worker="W-WORK", question="Q3?")
    other_q = _item("q-other", worker="W-OTHER", question="Stare?")
    dup_old = _item("q-dup-old", worker="W-DUP", question="Powtórzone?", created_at=10.0)
    dup_new = _item("q-dup-new", worker="W-DUP", question="Powtórzone?", created_at=20.0)
    waiting_same = _item("q-same", worker="W-SAME", question="Czeka?")
    waiting_unknown = _item("q-unk", worker="W-UNK", question="Nieznany tekst?")

    pending = [missing, idle, working, other_q, dup_old, dup_new, waiting_same, waiting_unknown]
    blocked = {"W-OTHER", "W-DUP", "W-SAME", "W-UNK"}
    last_texts = {
        "W-OTHER": "Nowe?",
        "W-DUP": "Powtórzone?",
        "W-SAME": "Czeka?",
        # W-UNK celowo nieobecny (tekst nieznany)
    }

    # Pierwsze sprawdzenie w t=1000 (mimo created_at=100, tj. 900 s wcześniej) ⇒ nic nie wycofuje.
    retire_1, mem_1 = evaluate_stale_questions(pending, blocked, last_texts, StaleCheckMemory(), now=1000.0)
    assert retire_1 == []

    # 59 s później ⇒ nadal zostają.
    retire_59, mem_59 = evaluate_stale_questions(pending, blocked, last_texts, mem_1, now=1059.0)
    assert retire_59 == []

    # 60 s później i kolejne sprawdzenie ⇒ nieczekające trafiają do STALE; czekające i najnowszy duplikat zostają.
    retire_60, _ = evaluate_stale_questions(pending, blocked, last_texts, mem_59, now=1060.0)
    assert set(retire_60) == {"q-missing", "q-idle", "q-work", "q-other", "q-dup-old"}
    assert "q-dup-new" not in retire_60
    assert "q-same" not in retire_60
    assert "q-unk" not in retire_60


def test_i_single_check_after_600s_never_retires() -> None:
    q = _item("q-old", worker="W-GONE", created_at=0.0)
    retire, mem = evaluate_stale_questions([q], set(), {}, StaleCheckMemory(), now=600.0)
    assert retire == []
    assert mem.first_unwaited_at == {"q-old": 600.0}


def test_i_return_to_blocked_resets_timer() -> None:
    q = _item("q-flap", worker="W-FLAP", question="Q?")
    r1, mem = evaluate_stale_questions([q], set(), {}, StaleCheckMemory(), now=0.0)
    assert r1 == []
    # Powrót do blocked w t=30 zeruje pamięć dla q-flap.
    r2, mem = evaluate_stale_questions([q], {"W-FLAP"}, {"W-FLAP": "Q?"}, mem, now=30.0)
    assert r2 == [] and "q-flap" not in mem.first_unwaited_at
    # Ponowne opuszczenie blocked w t=70 (70 - 0 >= 60, ale czas startuje od nowa).
    r3, mem = evaluate_stale_questions([q], set(), {}, mem, now=70.0)
    assert r3 == [] and mem.first_unwaited_at["q-flap"] == 70.0
    # Dopiero po kolejnych 60 s (t=130) następuje wycofanie.
    r4, _ = evaluate_stale_questions([q], set(), {}, mem, now=130.0)
    assert r4 == ["q-flap"]


def test_i_gap_over_max_check_gap_resets_memory() -> None:
    q = _item("q-gap", worker="W-GAP", question="Q?")
    r1, mem = evaluate_stale_questions([q], set(), {}, StaleCheckMemory(), now=0.0)
    assert r1 == []
    # Przerwa 600 s (> MAX_CHECK_GAP_S = 120 s) resetuje pamięć i nie wycofuje w drugim sprawdzeniu.
    assert 600.0 > MAX_CHECK_GAP_S
    r2, mem = evaluate_stale_questions([q], set(), {}, mem, now=600.0)
    assert r2 == [] and mem.first_unwaited_at["q-gap"] == 600.0
    # Kolejne sprawdzenie po 60 s wycofuje.
    r3, _ = evaluate_stale_questions([q], set(), {}, mem, now=600.0 + STALE_AFTER_S)
    assert r3 == ["q-gap"]


# --- (ii) Krok demona i przypadek z pomiaru (11 martwych pytań + supervisor) ---------------------------------------

def test_ii_stale_cycle_empty_list_resets_memory_and_calls_herdr_once() -> None:
    buf = QuestionBuffer(store=QuestionStore(db_path=":memory:"))
    q = buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_PENDING_HUMAN)
    clock = _Clock(100.0)
    calls = 0
    responses: list[list[dict[str, Any]]] = [
        [{"name": "supervisor", "state": "idle"}],
        [],
        [{"name": "supervisor", "state": "idle"}],
        [{"name": "supervisor", "state": "idle"}],
    ]

    class FakeHerdr:
        def list_terminals(self) -> list[dict[str, Any]]:
            nonlocal calls
            idx = calls
            calls += 1
            return responses[idx]

    cycle = StaleQuestionCycle(clock=clock)
    hc = FakeHerdr()

    assert cycle.step(hc, buf) == 0 and calls == 1
    assert q.id in cycle.memory.first_unwaited_at

    # Pusta lista po 60 s: nic nie wycofuje i zeruje pamięć.
    clock.advance(60.0)
    assert cycle.step(hc, buf) == 0 and calls == 2
    assert buf.get_item(q.id).state == STATE_PENDING_HUMAN
    assert cycle.memory.first_unwaited_at == {}
    assert cycle.memory.last_check_at is None

    # Pierwsze sprawdzenie po pustej liście zaczyna od zera.
    clock.advance(10.0)
    assert cycle.step(hc, buf) == 0 and calls == 3
    assert buf.get_item(q.id).state == STATE_PENDING_HUMAN

    # Po 60 s od odbudowanej pamięci wycofuje.
    clock.advance(60.0)
    assert cycle.step(hc, buf) == 1 and calls == 4
    assert buf.get_item(q.id).state == STATE_STALE


def test_ii_stale_cycle_skips_herdr_without_pending_human() -> None:
    buf = QuestionBuffer(store=QuestionStore(db_path=":memory:"))
    buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_PENDING_PLANNER)

    class FailHerdr:
        def list_terminals(self) -> list[dict[str, Any]]:
            raise AssertionError("list_terminals nie może być wołane bez pytań PENDING_HUMAN")

    assert StaleQuestionCycle().step(FailHerdr(), buf) == 0


def test_ii_build_question_cycle_exception_logs_warning_and_preserves_result(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reset_global_question_buffer()
    db_file = tmp_path / "stale_exc.db"
    try:
        buf = get_question_buffer(db_path=db_file)
        buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_PENDING_HUMAN)

        class BrokenHerdr:
            def is_socket_available(self) -> bool:
                return True

            def list_terminals(self) -> list[dict[str, Any]]:
                raise RuntimeError("gniazdo Herdr zerwane")

        monkeypatch.setattr("src.herdr_client.HerdrClient", BrokenHerdr)
        monkeypatch.setattr("src.api.supervisor.inbox_cycle.run_question_cycle", lambda _hc, _buf: 7)

        run_cycle = build_question_cycle(db_file)
        with caplog.at_level(logging.WARNING, logger="agentpulse.questions.stale_cycle"):
            assert run_cycle() == 7
        assert any(rec.levelno == logging.WARNING and "nieaktualnych pytań" in rec.message for rec in caplog.records)
    finally:
        reset_global_question_buffer()


def test_ii_eleven_dead_card_questions_with_only_supervisor_become_stale(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db_file = tmp_path / "measurement_11.db"
    buf = QuestionBuffer(db_path=db_file)
    tickets = [
        ("TST-001", "Q1?"),
        ("TST-010", "Q2?"),
        ("TST-011", "Q3?"),
        ("INF-005", "Q4?"),
        ("INF-009", "Q5?"),
        ("INF-009", "Q6?"),
        ("AGP-226", "Q7?"),
        ("AGP-226", "Q8?"),
        ("AGP-226", "Q9?"),
        ("AGP-226", "Q10?"),
        ("AGP-226", "Q11?"),
    ]
    created_ids: list[str] = []
    for ticket, text in tickets:
        item = buf.add_or_update(ticket, ticket, text, initial_state=STATE_PENDING_HUMAN)
        item.planner_answer = "[Eskalacja]: brak faktu"
        item.human_answer = "stara próba"
        buf.store.save_question(item)
        created_ids.append(item.id)

    clock = _Clock(500.0)

    class OnlySupervisorHerdr:
        def list_terminals(self) -> list[dict[str, Any]]:
            return [{"name": "supervisor", "state": "idle"}]

    cycle = StaleQuestionCycle(clock=clock)
    with caplog.at_level(logging.INFO, logger="agentpulse.question_buffer"):
        assert cycle.step(OnlySupervisorHerdr(), buf) == 0
        clock.advance(60.0)
        assert cycle.step(OnlySupervisorHerdr(), buf) == 11

    summary = buf.get_grouped_summary()
    assert summary["pending_human"] == {}
    assert summary["total_pending_human_count"] == 0
    for q_id in created_ids:
        stored = buf.store.get_question(q_id)
        assert stored is not None and stored.state == STATE_STALE
        assert stored.planner_answer == "[Eskalacja]: brak faktu"
        assert stored.human_answer == "stara próba"
        assert any(
            q_id in rec.message and stored.worker_name in rec.message and "worker już nie czeka na to pytanie" in rec.message
            for rec in caplog.records
        )
    # retire_stale poza PENDING_HUMAN zwraca False.
    assert buf.retire_stale(created_ids[0]) is False


# --- (iii) Powrót tego samego pytania po STALE (pamięć, restart i wariant RESOLVED_BY_HUMAN → STALE) ---------------

def test_iii_same_question_after_stale_creates_new_entry_in_memory_and_after_reload(tmp_path: Path) -> None:
    db_file = tmp_path / "stale_reregister.db"
    buf = QuestionBuffer(db_path=db_file)
    q1 = buf.add_or_update("AGP-188", "AGP-188", "Czy wykonać krok?", initial_state=STATE_PENDING_HUMAN)
    assert buf.retire_stale(q1.id) is True

    # W pamięci (nawet bez release_workers_except): _find_existing musi pominąć STALE i utworzyć nowy wpis.
    q2 = buf.add_or_update("AGP-188", "AGP-188", "Czy wykonać krok?")
    assert q2.id != q1.id and q2.state == STATE_PENDING_PLANNER

    # Po ponownym utworzeniu bufora z tej samej bazy, gdy najnowszy wpis był STALE:
    assert buf.retire_stale(buf.add_or_update("AGP-188", "W2", "Drugie?", initial_state=STATE_PENDING_HUMAN).id) is True
    reloaded = QuestionBuffer(db_path=db_file)
    q_re = reloaded.add_or_update("AGP-188", "W2", "Drugie?")
    assert q_re.state == STATE_PENDING_PLANNER
    assert len([i for i in reloaded.store.list_questions() if i.worker_name == "W2"]) == 2


def test_iii_resolved_then_stale_then_reload_creates_new_entry(tmp_path: Path) -> None:
    db_file = tmp_path / "resolved_then_stale.db"
    store = QuestionStore(db_path=db_file)
    store.save_question(QuestionItem(
        id="q-AGP-188-000001",
        ticket="AGP-188",
        worker_name="AGP-188",
        question="Powtórzone?",
        state=STATE_RESOLVED_BY_HUMAN,
        human_answer="tak",
        created_at=100.0,
        updated_at=100.0,
    ))
    store.save_question(QuestionItem(
        id="q-AGP-188-000002",
        ticket="AGP-188",
        worker_name="AGP-188",
        question="Powtórzone?",
        state=STATE_STALE,
        created_at=200.0,
        updated_at=260.0,
    ))

    buf = QuestionBuffer(db_path=db_file)
    q3 = buf.add_or_update("AGP-188", "AGP-188", "Powtórzone?")
    assert q3.id not in ("q-AGP-188-000001", "q-AGP-188-000002")
    assert q3.state == STATE_PENDING_PLANNER


def test_iii_add_or_update_refreshes_last_question_fingerprint_on_existing_item() -> None:
    buf = QuestionBuffer(store=QuestionStore(db_path=":memory:"))
    q1 = buf.add_or_update("AGP-188", "W1", "Pierwsze?", initial_state=STATE_PENDING_HUMAN)
    buf.release_workers_except(set())
    assert buf.last_questions_by_worker() == {}
    same = buf.add_or_update("AGP-188", "W1", "Pierwsze?")
    assert same.id == q1.id
    assert buf.last_questions_by_worker() == {"W1": "Pierwsze?"}


# --- (iv) Jedna odpowiedź Właściciela: stany, 404/409, współbieżność, logi i wyjątek kanału ------------------------

@pytest.mark.parametrize(
    "state",
    [
        STATE_PENDING_PLANNER,
        STATE_CONSULTING,
        STATE_SUPERVISOR_ANSWERING,
        STATE_HUMAN_ANSWERING,
        STATE_RESOLVED_BY_HUMAN,
        STATE_RESOLVED_BY_PLANNER,
        STATE_RESOLVED_BY_SUPERVISOR,
        STATE_STALE,
    ],
)
def test_iv_answer_rejects_non_pending_states_with_409_and_zero_herdr_calls(
    state: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_global_question_buffer()
    db_file = tmp_path / f"state_{state}.db"
    herdr_calls = 0

    class BoomHerdr:
        def __init__(self) -> None:
            nonlocal herdr_calls
            herdr_calls += 1

    monkeypatch.setattr("src.herdr_client.HerdrClient", BoomHerdr)
    try:
        buf = get_question_buffer(db_path=db_file)
        item = buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=state)
        handler = _FakeHandler({"ticket": "AGP-188", "question_id": item.id, "answer": "tak"}, db_path=db_file)
        question_routes._handle_herdr_questions_answer(handler)
        assert len(handler.sent) == 1
        code, payload = handler.sent[0]
        assert code == 409
        assert payload["status"] == "error"
        assert payload["reason"] == REASON_QUESTION_NOT_PENDING
        assert payload["message"]
        assert herdr_calls == 0
        assert buf.get_item(item.id).state == state
    finally:
        reset_global_question_buffer()


def test_iv_answer_unknown_question_id_returns_404_and_zero_herdr_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_global_question_buffer()
    db_file = tmp_path / "unknown_qid.db"
    herdr_calls = 0

    class BoomHerdr:
        def __init__(self) -> None:
            nonlocal herdr_calls
            herdr_calls += 1

    monkeypatch.setattr("src.herdr_client.HerdrClient", BoomHerdr)
    try:
        get_question_buffer(db_path=db_file)
        handler = _FakeHandler({"ticket": "AGP-188", "question_id": "q-AGP-188-ffffff", "answer": "tak"}, db_path=db_file)
        question_routes._handle_herdr_questions_answer(handler)
        code, payload = handler.sent[0]
        assert code == 404
        assert payload["status"] == "error"
        assert payload["reason"] == REASON_QUESTION_NOT_FOUND
        assert payload["message"]
        assert herdr_calls == 0
    finally:
        reset_global_question_buffer()


def test_iv_concurrent_answers_deliver_once_and_second_gets_409(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_global_question_buffer()
    db_file = tmp_path / "concurrent.db"
    entered_reply = threading.Event()
    release_reply = threading.Event()
    deliveries = 0
    lock = threading.Lock()

    class StubHerdr:
        def resolve_pane_id(self, _ticket: str) -> str:
            return "w1:p1"

    class BlockingChannel:
        def __init__(self, _hc: Any) -> None:
            pass

        def reply(self, _pane: str, _ans: str, allow_option: bool = False) -> AgentResult:
            nonlocal deliveries
            assert allow_option is True
            with lock:
                deliveries += 1
            entered_reply.set()
            release_reply.wait(timeout=5.0)
            return AgentResult(status="sent")

    monkeypatch.setattr("src.herdr_client.HerdrClient", StubHerdr)
    monkeypatch.setattr("src.herdr_agents.HerdrAgentChannel", BlockingChannel)
    try:
        buf = get_question_buffer(db_path=db_file)
        item = buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_PENDING_HUMAN)
        h1 = _FakeHandler({"ticket": "AGP-188", "question_id": item.id, "answer": "tak"}, db_path=db_file)
        h2 = _FakeHandler({"ticket": "AGP-188", "question_id": item.id, "answer": "nie"}, db_path=db_file)

        t1 = threading.Thread(target=question_routes._handle_herdr_questions_answer, args=(h1,))
        t1.start()
        assert entered_reply.wait(timeout=3.0)
        # Podczas dostarczania stan jest HUMAN_ANSWERING (aktywny, ale poza zestawieniem GUI).
        assert buf.get_item(item.id).state == STATE_HUMAN_ANSWERING
        assert STATE_HUMAN_ANSWERING in STATE_ACTIVE_STATES
        assert buf.get_grouped_summary()["total_pending_human_count"] == 0

        # Drugie równoległe żądanie dostaje 409 bez wywołania kanału.
        question_routes._handle_herdr_questions_answer(h2)
        release_reply.set()
        t1.join(timeout=3.0)

        assert deliveries == 1
        assert h1.sent[0][0] == 200 and h1.sent[0][1]["status"] == "ok"
        assert h2.sent[0][0] == 409 and h2.sent[0][1]["reason"] == REASON_QUESTION_NOT_PENDING
        assert buf.get_item(item.id).state == STATE_RESOLVED_BY_HUMAN
    finally:
        reset_global_question_buffer()


def test_iv_log_order_resolved_only_after_delivery_and_absent_on_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reset_global_question_buffer()
    db_file = tmp_path / "log_order.db"
    logged_before_reply_finish: list[bool] = []

    class StubHerdr:
        def resolve_pane_id(self, _ticket: str) -> str:
            return "w1:p2"

    class UndeliveredChannel:
        def __init__(self, _hc: Any) -> None:
            pass

        def reply(self, _pane: str, _ans: str, allow_option: bool = False) -> AgentResult:
            return AgentResult(status="not_blocked")

    class DeliveredChannel:
        def __init__(self, _hc: Any) -> None:
            pass

        def reply(self, _pane: str, _ans: str, allow_option: bool = False) -> AgentResult:
            logged_before_reply_finish.append(
                any("rozwiązane przez człowieka" in r.message for r in caplog.records)
            )
            return AgentResult(status="sent")

    monkeypatch.setattr("src.herdr_client.HerdrClient", StubHerdr)
    try:
        buf = get_question_buffer(db_path=db_file)
        item = buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_PENDING_HUMAN)

        # 1. Niedostarczenie ⇒ brak wpisu „rozwiązane przez człowieka”.
        monkeypatch.setattr("src.herdr_agents.HerdrAgentChannel", UndeliveredChannel)
        h_fail = _FakeHandler({"ticket": "AGP-188", "question_id": item.id, "answer": "1"}, db_path=db_file)
        with caplog.at_level(logging.INFO, logger="agentpulse.question_buffer"):
            question_routes._handle_herdr_questions_answer(h_fail)
        assert h_fail.sent[0][0] == 200 and h_fail.sent[0][1]["status"] == "warning"
        assert not any("rozwiązane przez człowieka" in r.message for r in caplog.records)
        assert buf.get_item(item.id).state == STATE_PENDING_HUMAN
        assert buf.get_item(item.id).human_answer == "1"

        # 2. Dostarczenie ⇒ brak wpisu w trakcie reply(), wpis dopiero po dostarczeniu.
        caplog.clear()
        monkeypatch.setattr("src.herdr_agents.HerdrAgentChannel", DeliveredChannel)
        h_ok = _FakeHandler({"ticket": "AGP-188", "question_id": item.id, "answer": "2"}, db_path=db_file)
        with caplog.at_level(logging.INFO, logger="agentpulse.question_buffer"):
            question_routes._handle_herdr_questions_answer(h_ok)
        assert logged_before_reply_finish == [False]
        assert any("rozwiązane przez człowieka" in r.message for r in caplog.records)
        assert buf.get_item(item.id).state == STATE_RESOLVED_BY_HUMAN
    finally:
        reset_global_question_buffer()


def test_iv_channel_exception_restores_pending_human_with_message(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    reset_global_question_buffer()
    db_file = tmp_path / "channel_exc.db"

    class ExplodingHerdr:
        def resolve_pane_id(self, _ticket: str) -> str:
            raise OSError("broken pipe")

    monkeypatch.setattr("src.herdr_client.HerdrClient", ExplodingHerdr)
    try:
        buf = get_question_buffer(db_path=db_file)
        item = buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_PENDING_HUMAN)
        handler = _FakeHandler({"ticket": "AGP-188", "question_id": item.id, "answer": "alfa"}, db_path=db_file)
        with caplog.at_level(logging.INFO):
            question_routes._handle_herdr_questions_answer(handler)

        code, payload = handler.sent[0]
        assert code == 200
        assert payload["status"] == "warning"
        assert payload["sent_to_terminal"] is False
        assert payload["message"] == CHANNEL_ERROR_MESSAGE
        stored = buf.store.get_question(item.id)
        assert stored is not None
        assert stored.state == STATE_PENDING_HUMAN
        assert stored.human_answer == "alfa"
        assert stored.planner_answer == ESCALATION_PREFIX + CHANNEL_ERROR_MESSAGE
        assert not any("rozwiązane przez człowieka" in r.message for r in caplog.records)
    finally:
        reset_global_question_buffer()


# --- (v) Restart serwera: CONSULTING, HUMAN_ANSWERING i SUPERVISOR_ANSWERING → PENDING_HUMAN -----------------------

def test_v_restart_recovers_consulting_human_and_supervisor_answering_in_sqlite(tmp_path: Path) -> None:
    db_file = tmp_path / "restart_recovery.db"
    store = QuestionStore(db_path=db_file)
    cases = [
        ("q-AGP-188-c00001", STATE_CONSULTING, INTERRUPTED_CONSULTING_REASON),
        ("q-AGP-188-h00001", STATE_HUMAN_ANSWERING, INTERRUPTED_HUMAN_ANSWER_REASON),
        ("q-AGP-188-s00001", STATE_SUPERVISOR_ANSWERING, INTERRUPTED_ANSWER_REASON),
    ]
    for q_id, state, _ in cases:
        store.save_question(QuestionItem(id=q_id, ticket="AGP-188", worker_name="AGP-188", question="Q?", state=state))

    buf = QuestionBuffer(db_path=db_file)
    for q_id, _, expected_reason in cases:
        mem_item = buf.get_item(q_id)
        db_item = QuestionStore(db_path=db_file).get_question(q_id)
        assert mem_item is not None and mem_item.state == STATE_PENDING_HUMAN
        assert mem_item.planner_answer == ESCALATION_PREFIX + expected_reason
        assert db_item is not None and db_item.state == STATE_PENDING_HUMAN
        assert db_item.planner_answer == ESCALATION_PREFIX + expected_reason


# --- (vi) Detektor: surowy ekran edycji `claude` z pomiaru AGP-223 -------------------------------------------------

@pytest.mark.parametrize("cli_tool", [None, "claude"])
def test_vi_editing_window_returns_none_and_without_marker_returns_question(cli_tool: str | None) -> None:
    raw = EDITING_FIXTURE.read_text(encoding="utf-8")
    assert detect_question(raw, cli_tool) is None

    # Bez `ctrl+g to edit in nano · ` ten sam ekran jest normalnym oknem pytania.
    non_editing = raw.replace("ctrl+g to edit in nano · ", "")
    detected = detect_question(non_editing, cli_tool)
    assert detected is not None
    assert detected.startswith("Który moduł próby AGP-223 sprawdzić najpierw?\n1. alfa\n")
    assert "6. Chat about this" in detected


def test_vi_editing_footer_does_not_fall_back_to_question_mark_rule() -> None:
    screen = "Czy kontynuować?\nEnter to select · ↑/↓ to navigate · ctrl+g to edit in vim · Esc to cancel\n"
    assert detect_question(screen, None) is None
    assert detect_question(screen, "claude") is None


# --- (vii) Retencja: purge_resolved_questions usuwa stare STALE, zostawia świeże ------------------------------------

def test_vii_purge_removes_old_stale_and_keeps_recent_stale_and_active() -> None:
    store = QuestionStore(db_path=":memory:")
    now = time.time()
    old_ts = now - 65 * 86400.0
    fresh_ts = now - 5 * 86400.0
    store.save_question(QuestionItem(id="q-stale-old", ticket="T", worker_name="W", question="Q?", state=STATE_STALE, created_at=old_ts, updated_at=old_ts))
    store.save_question(QuestionItem(id="q-stale-fresh", ticket="T", worker_name="W", question="Q?", state=STATE_STALE, created_at=fresh_ts, updated_at=fresh_ts))
    store.save_question(QuestionItem(id="q-active-old", ticket="T", worker_name="W", question="Q?", state=STATE_HUMAN_ANSWERING, created_at=old_ts, updated_at=old_ts))

    deleted = store.purge_resolved_questions(retention_days=60, now=now)
    assert deleted == 1
    assert store.get_question("q-stale-old") is None
    assert store.get_question("q-stale-fresh") is not None
    assert store.get_question("q-active-old") is not None
    assert STATE_STALE not in STATE_ACTIVE_STATES


# --- (viii) Kontrakt pulse-api 1.52.0: parzystość kodów i reason 404/409 oraz optional_fields ----------------------

def test_viii_contract_1_51_0_matches_handler_errors_and_optional_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    contract = json.loads((ROOT / "contracts" / "pulse-api.json").read_text(encoding="utf-8"))
    schema = json.loads((ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
    jsonschema.validate(instance=contract, schema=schema)
    assert contract["version"] == "1.52.0"

    endpoints = {(e["path"], e["method"]): e for e in contract["additional_endpoints"]}
    get_ep = endpoints[("/api/herdr/questions", "GET")]
    assert "STALE" in get_ep["description"]

    ans_ep = endpoints[("/api/herdr/questions/answer", "POST")]
    assert "question_id" in ans_ep["request"].get("optional_fields", [])
    contract_errors = ans_ep["response"]["error_responses"]
    assert set(contract_errors.keys()) == {"404", "409"}

    reset_global_question_buffer()
    db_file = tmp_path / "contract_parity.db"
    monkeypatch.setattr("src.herdr_client.HerdrClient", lambda: (_ for _ in ()).throw(AssertionError("no Herdr")))
    try:
        buf = get_question_buffer(db_path=db_file)
        done = buf.add_or_update("AGP-188", "AGP-188", "Q?", initial_state=STATE_STALE)

        h_404 = _FakeHandler({"ticket": "AGP-188", "question_id": "q-AGP-188-000000", "answer": "tak"}, db_path=db_file)
        question_routes._handle_herdr_questions_answer(h_404)
        h_409 = _FakeHandler({"ticket": "AGP-188", "question_id": done.id, "answer": "tak"}, db_path=db_file)
        question_routes._handle_herdr_questions_answer(h_409)

        handler_map = {
            str(h_404.sent[0][0]): h_404.sent[0][1]["reason"],
            str(h_409.sent[0][0]): h_409.sent[0][1]["reason"],
        }
        contract_map = {code: entry["example"]["reason"] for code, entry in contract_errors.items()}
        assert handler_map == contract_map
    finally:
        reset_global_question_buffer()


# --- Architektura warstw pakietu `src/api/questions/` i `src/domain/question_lifecycle.py` -------------------------

def test_layer_import_boundaries_for_questions_modules() -> None:
    domain_tree = ast.parse((ROOT / "src" / "domain" / "question_lifecycle.py").read_text(encoding="utf-8"))
    for node in ast.walk(domain_tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("src."), f"domain nie może importować {node.module}"
    for path in sorted((ROOT / "src" / "api" / "questions").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert node.module != "src.server"
                assert node.module != "src.api.server.terminal_routes"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in ("src.server", "src.api.server.terminal_routes")
