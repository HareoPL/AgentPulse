"""Testy AGP-185 (Wyrocznia a, c): odpowiedź Zarządcy z cytatem albo eskalacja — domena, cytat, magazyn, serwis, kontrakt.

Wyrocznia: płot `docs/tasks/AGP-185.md` („Zachowanie po zmianie” pkt 1–4 i 8), kontrakt `contracts/pulse-api.json`
`1.43.0` walidowany `jsonschema`, prawdziwy `QuestionStore` (SQLite w katalogu tymczasowym) i prawdziwy `option_reply`
Planisty; Herdr i kanał odpowiedzi to atrapy zapisujące wywołania.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.adapters.citation_files import MAX_CITATION_FILE_BYTES, check_citation
from src.api.supervisor import answers, routes
from src.api.supervisor.answers import ANSWER_REASONS, AnswerService
from src.domain import supervisor_answers as dom
from src.domain.question_windows import question_option_numbers
from src.domain.supervisor_inbox import render_inbox
from src.planner_consultant import option_reply
from src.question_buffer import QuestionBuffer
from src.question_store import (
    STATE_PENDING_HUMAN, STATE_PENDING_SUPERVISOR, STATE_RESOLVED_BY_HUMAN, STATE_RESOLVED_BY_SUPERVISOR,
    STATE_SUPERVISOR_ANSWERING, QuestionItem, QuestionStore,
)

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = json.loads((ROOT / "contracts" / "pulse-api.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
QID = "q-AGP-900-a1b2c3"
DOC = "repo/docs/plan.md"
CIT = f"{DOC}#Zakres"


def _def(name: str) -> dict[str, Any]:
    return {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]}


def _ans(**kw: Any) -> dict[str, Any]:
    return {"action": "answer", "question_id": QID, "citation": CIT, "answer": "Tak, także manual.", **kw}


def _esc(**kw: Any) -> dict[str, Any]:
    return {"action": "escalate", "question_id": QID, "recommended": "B", "options": ["A) Tak", "B) Nie"], **kw}


# --- domena: kształt ciała --------------------------------------------------------------------------------------


@pytest.mark.parametrize(("body", "reason"), [
    ([], "invalid_request"), (_ans(question_id="q-agp-1-abc"), "invalid_request"), (_ans(action="x"), "invalid_request"),
    (_ans(citation=None), "citation_missing"), (_ans(citation="plik.md"), "citation_missing"),
    (_ans(citation="plik.md#  "), "citation_missing"), (_ans(citation="#Zakres"), "citation_missing"),
    (_ans(answer="  "), "invalid_answer"), (_ans(answer="x" * 4001), "invalid_answer"),
    (_ans(answer="a\nb"), "invalid_answer"), (_ans(answer="a\tb"), "invalid_answer"),
    (_ans(answer="a\x1b[2Jb"), "invalid_answer"), (_ans(citation="p.md#Za\x07kres"), "invalid_answer"),
    (_ans(answer="/clear"), "invalid_answer"), (_ans(answer="!ls"), "invalid_answer"),
    (_esc(options=["A) Tak"]), "invalid_options"), (_esc(options=["A) a", "B) b", "C) c", "D) d"]), "invalid_options"),
    (_esc(options=["B) Tak", "A) Nie"]), "invalid_options"), (_esc(options=["A) Tak", "Nie"]), "invalid_options"),
    (_esc(recommended="C"), "invalid_options"), (_esc(options=["A) Tak", "B) /clear"]), "invalid_answer"),
    (_esc(options=["A) !ls", "B) Nie"]), "invalid_answer"), (_esc(options=["A) ", "B) Nie"]), "invalid_answer"),
    (_esc(options=["A) Tak\n", "B) Nie"]), "invalid_answer"),
])
def test_a_parse_rejects_with_reason(body: Any, reason: str) -> None:
    assert dom.parse_answer_request(body) == reason


def test_a_parse_accepts_answer_and_escalation() -> None:
    parsed = dom.parse_answer_request(_ans(answer="  Tak  ", citation=" repo/a.md#Nagłówek z # "))
    assert parsed == dom.SupervisorAnswer(QID, "repo/a.md", "Nagłówek z #", "Tak")
    assert dom.parse_answer_request(_ans(answer="#zapamiętaj")) == dom.SupervisorAnswer(QID, DOC, "Zakres", "#zapamiętaj")
    assert dom.parse_answer_request(_ans(answer="@plik")) == dom.SupervisorAnswer(QID, DOC, "Zakres", "@plik")
    esc = dom.parse_answer_request(_esc(options=["A) Tak", "B) Nie", "C) Później"], recommended="C"))
    assert esc == dom.SupervisorEscalation(QID, "C", ("A) Tak", "B) Nie", "C) Później"))


def test_a_request_from_argv_shapes() -> None:
    assert dom.request_from_argv(["answer", QID, CIT, "Tak"]) == _ans(answer="Tak")
    assert dom.request_from_argv(["escalate", QID, "B", "A) Tak", "B) Nie"]) == _esc()
    for bad in (["answer", QID, CIT], ["answer", QID, CIT, "Tak", "&&", "ls"], ["escalate", QID, "D", "A) a", "B) b"],
                ["escalate", QID, "A", "A) a"], ["escalate", QID, "A", "A) a", "B) b", "C) c", "D) d"], [], ["ls"]):
        assert dom.request_from_argv(bad) is None, bad


def test_a_delivery_text_option_number_or_source() -> None:
    question = "Który tryb?\n1. Auto\n2. Manual"
    nums = question_option_numbers(question)
    assert dom.delivery_text("2", CIT, option_reply(question, "2"), nums) == "2"
    assert dom.delivery_text("Manual", CIT, option_reply(question, "Manual"), nums) == f"Manual (Źródło: {CIT})"
    assert dom.delivery_text("2 sztuki", CIT, option_reply(question, "2 sztuki"), nums) == f"2 sztuki (Źródło: {CIT})"


def test_a_payload_round_trip_and_corrupted() -> None:
    assert dom.unpack_payload(dom.answer_payload(CIT)) == {
        "citation": CIT, "options": None, "recommended": None, "supervisor_answer": None}
    assert dom.unpack_payload(dom.answer_payload(CIT, "Tak"))["supervisor_answer"] == "Tak"
    esc = dom.unpack_payload(dom.escalation_payload(["A) a", "B) b"], "A"))
    assert esc["options"] == ["A) a", "B) b"] and esc["recommended"] == "A"
    for raw in (None, "", "{zepsute", "[1]"):
        assert dom.unpack_payload(raw) == dict.fromkeys(dom.PAYLOAD_FIELDS)


def test_a_render_inbox_last_line_points_to_ap_answer() -> None:
    event = {"id": QID, "kind": "QUESTION", "ticket": "AGP-900", "worker_name": "AGP-900", "question": "P?",
             "waiting_s": 5}
    last = render_inbox({"level": "Z2", "events": [event]}).rstrip("\n").split("\n")[-1]
    assert "ap-answer answer <id> <ścieżka#Nagłówek H2>" in last and "ap-answer escalate <id> <A|B|C>" in last


# --- adapter cytatu --------------------------------------------------------------------------------------------


@pytest.fixture()
def ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / "repo" / "docs").mkdir(parents=True)
    (ws / "repo" / "docs" / "plan.md").write_text("# Plan\n## Zakres  \n### Szczegóły\n", encoding="utf-8")
    (ws / "other").mkdir()
    (ws / "other" / "x.md").write_text("## Zakres\n", encoding="utf-8")
    (tmp_path / "outside.md").write_text("## Zakres\n", encoding="utf-8")
    os.symlink(tmp_path / "outside.md", ws / "repo" / "link.md")
    return ws


@pytest.mark.parametrize(("rel", "heading", "expected"), [
    (DOC, "Zakres", None), (DOC, "Szczegóły", "citation_heading_not_found"), (DOC, "Brak", "citation_heading_not_found"),
    ("/etc/plan.md", "Zakres", "citation_path_invalid"), ("repo/../other/x.md", "Zakres", "citation_path_invalid"),
    ("~/plan.md", "Zakres", "citation_path_invalid"), ("repo/docs/plan.txt", "Zakres", "citation_path_invalid"),
    ("other/x.md", "Zakres", "citation_path_invalid"), ("repo/link.md", "Zakres", "citation_path_invalid"),
    ("repo/brak.md", "Zakres", "citation_file_not_found"),
])
def test_a_check_citation(ws: Path, rel: str, heading: str, expected: str | None) -> None:
    assert check_citation(ws, rel, heading, [ws / "repo"]) == expected


def test_a_check_citation_file_over_2mb(ws: Path) -> None:
    (ws / "repo" / "big.md").write_text("## Zakres\n" + "x" * MAX_CITATION_FILE_BYTES, encoding="utf-8")
    assert check_citation(ws, "repo/big.md", "Zakres", [ws / "repo"]) == "citation_file_not_found"


# --- magazyn i bufor -------------------------------------------------------------------------------------------


def test_a_migration_of_old_db_and_to_dict_without_raw_column(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE questions (id TEXT PRIMARY KEY, ticket TEXT NOT NULL, worker_name TEXT NOT NULL, "
                     "question TEXT NOT NULL, raw_output TEXT NOT NULL DEFAULT '', state TEXT NOT NULL, planner_answer TEXT, "
                     "human_answer TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL)")
        conn.execute("INSERT INTO questions VALUES ('q-AGP-1-abcdef','AGP-1','AGP-1','P?','', 'PENDING_HUMAN', NULL, NULL, 1, 1)")
    store = QuestionStore(db_path=db)
    item = store.get_question("q-AGP-1-abcdef")
    assert item is not None and item.supervisor_payload is None
    data = item.to_dict()
    assert "supervisor_payload" not in data and data["citation"] is None and data["options"] is None
    assert store.set_supervisor_outcome(item.id, STATE_PENDING_HUMAN, dom.escalation_payload(["A) a", "B) b"], "A"))
    assert store.list_questions()[0].to_dict()["recommended"] == "A"


def test_a_retention_removes_resolved_by_supervisor(tmp_path: Path) -> None:
    store = QuestionStore(db_path=tmp_path / "q.db")
    buf = QuestionBuffer(store=store)
    item = buf.add_or_update("AGP-1", "AGP-1", "P?", initial_state=STATE_PENDING_SUPERVISOR)
    store.set_supervisor_outcome(item.id, STATE_RESOLVED_BY_SUPERVISOR, None)
    assert store.purge_resolved_questions(retention_days=1, now=time.time() + 3 * 86400) == 1


def test_a_restart_recovers_supervisor_answering(tmp_path: Path) -> None:
    store = QuestionStore(db_path=tmp_path / "q.db")
    buf = QuestionBuffer(store=store)
    ids = [buf.add_or_update(f"AGP-{n}", f"AGP-{n}", "P?", initial_state=STATE_SUPERVISOR_ANSWERING).id for n in (1, 2)]
    original = store.update_answer

    def flaky(question_id: str, answer: str, by: str = "HUMAN") -> bool:
        if question_id == ids[0]:
            raise sqlite3.OperationalError("database is locked")
        return original(question_id, answer, by)

    store.update_answer = flaky  # type: ignore[method-assign]
    QuestionBuffer(store=store)
    recovered = store.get_question(ids[1])
    assert recovered is not None and recovered.state == STATE_PENDING_HUMAN
    assert "przerwane restartem" in (recovered.planner_answer or "")


def test_a_record_outcome_only_from_expected_state() -> None:
    buf = QuestionBuffer()
    item = buf.add_or_update("AGP-1", "AGP-1", "P?", initial_state=STATE_PENDING_SUPERVISOR)
    assert not buf.record_supervisor_outcome(item.id, STATE_SUPERVISOR_ANSWERING, STATE_RESOLVED_BY_SUPERVISOR, None)
    assert buf.get_item(item.id).state == STATE_PENDING_SUPERVISOR  # type: ignore[union-attr]


# --- serwis POST /api/supervisor/answers ------------------------------------------------------------------------


class _Herdr:
    def __init__(self, blocked: list[str]) -> None:
        self.blocked = blocked

    def get_blocked_terminals(self) -> list[dict[str, Any]]:
        return [{"name": name, "state": "blocked"} for name in self.blocked]

    def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
        return f"pane-{name_or_id}"


class _Result:
    def __init__(self, status: str, error: str | None = None) -> None:
        self.status, self.error = status, error


class _Channel:
    def __init__(self, on_reply: Any = None) -> None:
        self.calls: list[tuple[str, str, bool, bool]] = []
        self.on_reply = on_reply

    def reply(self, target: str, text: str, *, allow_option: bool = False, require_blocked: bool = False) -> _Result:
        self.calls.append((target, text, allow_option, require_blocked))
        if self.on_reply:
            self.on_reply()
        return _Result("sent")


def _service(ws: Path, buf: QuestionBuffer, *, level: str = "Z2", blocked: tuple[str, ...] = ("AGP-900",),
             channel: _Channel | None = None) -> AnswerService:
    return AnswerService(buf, level, ws, lambda: [ws / "repo"], _Herdr(list(blocked)), channel or _Channel(), option_reply)


def _buf_with(question: str = "Czy także manual?") -> tuple[QuestionBuffer, str]:
    store = QuestionStore(db_path=":memory:")
    store.save_question(QuestionItem(id=QID, ticket="AGP-900", worker_name="AGP-900", question=question,
                                     state=STATE_PENDING_SUPERVISOR, created_at=1000.0, updated_at=1000.0))
    return QuestionBuffer(store=store), QID


def _state(buf: QuestionBuffer) -> str:
    return buf.get_item(QID).state  # type: ignore[union-attr]


@pytest.mark.parametrize(("level", "body", "code", "reason"), [
    ("Z1", _ans(), 403, "supervisor_level_z1"), ("Z2", _ans(answer="!ls"), 400, "invalid_answer"),
    ("Z2", _ans(question_id="q-AGP-900-ffffff"), 404, "question_not_found"),
    ("Z2", _ans(citation=f"{DOC}#Brak"), 400, "citation_heading_not_found"),
    ("Z2", _ans(citation="repo/link.md#Zakres"), 400, "citation_path_invalid"),
])
def test_a_refusals_without_state_change_or_delivery(ws: Path, level: str, body: dict[str, Any], code: int,
                                                     reason: str) -> None:
    buf, _ = _buf_with()
    channel = _Channel()
    status, payload = _service(ws, buf, level=level, channel=channel).handle(body)
    assert (status, payload["reason"]) == (code, reason) and channel.calls == []
    assert _state(buf) == STATE_PENDING_SUPERVISOR
    jsonschema.validate(payload, _def("supervisor_answer_response"))


def test_a_not_pending_and_lost_claim_give_409(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buf, _ = _buf_with()
    monkeypatch.setattr(buf, "claim_for_consultation", lambda *a, **k: False)
    channel = _Channel()
    assert _service(ws, buf, channel=channel).handle(_ans())[0] == 409 and channel.calls == []
    buf.mark_escalated_to_human(QID, "x")
    assert _service(ws, buf, channel=channel).handle(_esc())[1]["reason"] == "question_not_pending"


def test_a_answer_delivered_to_blocked_card_with_source(ws: Path) -> None:
    buf, _ = _buf_with()
    channel = _Channel()
    status, payload = _service(ws, buf, channel=channel).handle(_ans())
    assert (status, payload) == (200, {"status": "ok", "delivered": True})
    assert channel.calls == [("pane-AGP-900", f"Tak, także manual. (Źródło: {CIT})", False, True)]
    data = buf.get_item(QID).to_dict()  # type: ignore[union-attr]
    assert data["state"] == STATE_RESOLVED_BY_SUPERVISOR and data["citation"] == CIT
    assert data["supervisor_answer"] == "Tak, także manual."
    summary = buf.get_grouped_summary()
    assert summary["total_resolved_by_supervisor_count"] == 1 and summary["resolved_by_supervisor"][0]["id"] == QID


def test_a_option_number_delivered_alone(ws: Path) -> None:
    buf, _ = _buf_with("Który tryb?\n1. Auto\n2. Manual")
    channel = _Channel()
    _service(ws, buf, channel=channel).handle(_ans(answer="2"))
    assert channel.calls == [("pane-AGP-900", "2", False, True)]


@pytest.mark.parametrize("case", ["not_blocked", "newer_question"])
def test_a_undelivered_goes_to_owner_with_proposal(ws: Path, case: str) -> None:
    buf, _ = _buf_with()
    if case == "newer_question":
        buf.add_or_update("AGP-900", "AGP-900", "Nowsze pytanie?", initial_state=STATE_PENDING_HUMAN)
    channel = _Channel()
    status, payload = _service(ws, buf, blocked=() if case == "not_blocked" else ("AGP-900",), channel=channel).handle(_ans())
    assert status == 200 and payload["status"] == "warning" and payload["delivered"] is False
    assert channel.calls == []
    item = buf.get_item(QID)
    assert item is not None and item.state == STATE_PENDING_HUMAN
    assert "propozycja Zarządcy: Tak, także manual." in (item.planner_answer or "")
    assert item.to_dict()["citation"] == CIT and item.to_dict()["supervisor_answer"] is None


def test_a_owner_answer_during_delivery_not_overwritten(ws: Path) -> None:
    buf, _ = _buf_with()
    channel = _Channel(on_reply=lambda: buf.mark_resolved_by_human(QID, "Odpowiedź Właściciela"))
    status, payload = _service(ws, buf, channel=channel).handle(_ans())
    assert status == 200 and payload["delivered"] is True and "Właściciel" in payload["message"]
    item = buf.get_item(QID)
    assert item is not None and item.state == STATE_RESOLVED_BY_HUMAN and item.supervisor_payload is None


def test_a_escalation_to_owner_with_options(ws: Path) -> None:
    buf, _ = _buf_with()
    channel = _Channel()
    assert _service(ws, buf, channel=channel).handle(_esc()) == (200, {"status": "ok", "escalated": True})
    data = buf.get_item(QID).to_dict()  # type: ignore[union-attr]
    assert data["state"] == STATE_PENDING_HUMAN and data["options"] == ["A) Tak", "B) Nie"]
    assert data["recommended"] == "B" and channel.calls == []
    assert buf.get_grouped_summary()["pending_human"]["AGP-900"][0]["options"] == ["A) Tak", "B) Nie"]


# --- trasa i kontrakt ------------------------------------------------------------------------------------------


class _Handler:
    def __init__(self, root: Path, body: Any) -> None:
        self.repo_root, self.db_path, self.body = root, None, body
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> Any:
        return self.body

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def test_a_post_route_dispatches_answers(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[Any] = []
    monkeypatch.setattr(routes, "handle_answers_post", calls.append)
    handler = _Handler(tmp_path, _ans())
    assert routes.handle_supervisor(handler, "POST", "/api/supervisor/answers") is True
    assert routes.handle_supervisor(handler, "POST", "/api/supervisor/answers/") is True
    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/answers") is False
    assert calls == [handler, handler]


def test_a_answers_post_reads_level_from_repo_root(tmp_path: Path) -> None:
    handler = _Handler(tmp_path, _ans())
    answers.handle_answers_post(handler)
    assert handler.sent == [(403, {"status": "error", "reason": "supervisor_level_z1",
                                   "message": answers.REASON_MESSAGES["supervisor_level_z1"]})]


def _answers_endpoint() -> dict[str, Any]:
    return next(e for e in CONTRACT["additional_endpoints"]
                if (e["path"], e["method"]) == ("/api/supervisor/answers", "POST"))


def test_a_contract_examples_and_request_schema() -> None:
    assert CONTRACT["version"] == "1.44.2"
    ep = _answers_endpoint()
    jsonschema.validate(ep["request"]["example"], _def("supervisor_answer_request"))
    jsonschema.validate(ep["response"]["example"], _def("supervisor_answer_response"))
    for err in ep["response"]["error_responses"].values():
        jsonschema.validate(err["example"], _def("supervisor_answer_response"))
    jsonschema.validate(_esc(), _def("supervisor_answer_request"))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**_ans(), "extra": 1}, _def("supervisor_answer_request"))
    desc = next(e for e in CONTRACT["additional_endpoints"] if e["path"] == "/api/herdr/questions")["description"]
    for name in ("resolved_by_supervisor", "total_resolved_by_supervisor_count", *dom.PAYLOAD_FIELDS):
        assert name in desc


def test_a_contract_reasons_match_code() -> None:
    errors = _answers_endpoint()["response"]["error_responses"]
    listed = [r for err in errors.values() for r in err["reasons"]]
    enum = SCHEMA["$defs"]["supervisor_answer_response"]["properties"]["reason"]["enum"]
    assert sorted(enum) == sorted(ANSWER_REASONS) == sorted(listed) and len(enum) == 10
    assert set(answers.REASON_MESSAGES) == set(ANSWER_REASONS)
    assert set(errors) == {"400", "403", "404", "409"}
    assert {r: answers.REASON_HTTP_STATUS[r] for r in listed} == {r: int(c) for c, e in errors.items() for r in e["reasons"]}
