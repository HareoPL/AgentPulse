"""Testy zdarzenia `READY_FOR_REVIEW` i szkicu odbioru Zarządcy (AGP-180): przypadki (a)–(i) punktu 12 płotu
`docs/tasks/AGP-180.md` (domena, magazyn, izolacja, `POST /api/supervisor/reviews`, `ap-answer review`, skrzynka, słuchacz
`QA PASS`, odbiór, budzik, `signoff-draft`); wartości kontrolne z płotu i kontraktu `pulse-api` `1.47.0`.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

import src.adapters.review_store as store_mod
import src.domain.supervisor_review as dom
from src.adapters.review_store import ReviewStore, get_review_store
from src.api.server.task_routes import _handle_tasks_get
from src.api.signoff import steps
from src.api.supervisor import review_events, routes
from src.api.supervisor.inbox_cycle import CycleDeps, run_question_cycle
from src.domain.supervisor_inbox import render_inbox
from src.qa_handoff import STATUS_PASS, AttemptOutcome
from src.qa_supervisor import QASupervisor
from src.question_buffer import QuestionBuffer
from src.question_store import STATE_PENDING_SUPERVISOR
from src.server import create_server
from tests.test_ap_answer import FAKE_BEARER, _PostServer
from tests.test_signoff_draft import _git, _repo_with_task_branch
from tests.test_supervisor_inbox_cycle import Env

EID, EID2, EID_B = "r-AGP-900-a1b2c3", "r-AGP-900-d4e5f6", "r-AGP-901-a1b2c3"
FIELDS = {"zmieniono": "a", "zmierzono": "b", "nie_uruchomiono": "c", "co_by_to_obaliło": "d"}
REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((REPO_ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
PASS_ABC = AttemptOutcome(STATUS_PASS, verdict="PASS", commit_hash="abc1234")


def _valid(payload: Any, name: str) -> None:
    jsonschema.validate(payload, {"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


def _raise(*_args: object) -> None:
    raise RuntimeError("magazyn padł")


def _body(**overrides: object) -> dict[str, object]:
    return {"event_id": EID, "fields": {**FIELDS, **overrides}}


# --- (a) domena -------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(("raw", "expected"), [
    ("x\\ny", "x\ny"), ("a\\\\nb", "a\\nb"), ("`kod` $HOME \\t", "`kod` $HOME \\t"), ("  - p\\n- q  ", "- p\n- q"),
])
def test_a_decode_field(raw: str, expected: str) -> None:
    assert dom.decode_field(raw) == expected


def test_a_parse_review_request_ok_boundary_and_newline() -> None:
    parsed = dom.parse_review_request(_body(zmieniono="- a\\n- b"))
    assert isinstance(parsed, dom.ReviewDraft) and parsed.event_id == EID
    assert parsed.fields["zmieniono"] == "- a\n- b" and tuple(parsed.fields) == dom.REVIEW_FIELD_KEYS
    assert isinstance(dom.parse_review_request(_body(zmieniono="x" * 4000)), dom.ReviewDraft)
    assert isinstance(dom.parse_review_request(_body(zmieniono="a\nb")), dom.ReviewDraft)


@pytest.mark.parametrize(("body", "reason"), [
    (None, "invalid_request"), ({"fields": FIELDS}, "invalid_request"), ({"event_id": EID}, "invalid_request"),
    ({"event_id": "q-AGP-900-a1b2c3", "fields": FIELDS}, "invalid_request"),
    ({"event_id": "r-AGP-900-A1B2C3", "fields": FIELDS}, "invalid_request"),
    ({"event_id": EID, "fields": {k: v for k, v in FIELDS.items() if k != "zmierzono"}}, "invalid_request"),
    ({"event_id": EID, "fields": {**FIELDS, "extra": "x"}}, "invalid_request"),
    (_body(zmieniono=1), "invalid_review"), (_body(zmieniono="  \\n "), "invalid_review"),
    (_body(zmieniono="x" * 4001), "invalid_review"), (_body(zmieniono="a\tb"), "invalid_review"),
    (_body(zmieniono="a\x07b"), "invalid_review"),
])
def test_a_parse_review_request_rejects(body: object, reason: str) -> None:
    assert dom.parse_review_request(body) == reason


def test_a_review_request_from_argv_and_id() -> None:
    argv = ["review", EID, "a", "b\\nc", "c", "d"]
    assert dom.review_request_from_argv(argv) == {"event_id": EID, "fields": {**FIELDS, "zmierzono": "b\\nc"}}
    assert dom.review_request_from_argv(argv[:-1]) is None
    assert dom.review_request_from_argv(["answer", *argv[1:]]) is None
    assert dom.new_review_id("AGP-900", "a1b2c3") == EID and dom.REVIEW_ID_RE.match(EID)


@pytest.mark.parametrize(("draft", "branch", "expected"), [
    ("abc1234", "abc1234def5678", False), ("abc1234", "fff1234def5678", True), ("abc1234def", "ABC1234DEF", False),
    (None, "abc1234", None), ("abc1234", "", None),
])
def test_a_is_draft_stale(draft: str | None, branch: str | None, expected: bool | None) -> None:
    assert dom.is_draft_stale(draft, branch) is expected


# --- (b) magazyn ------------------------------------------------------------------------------------------------------
@pytest.fixture
def store() -> ReviewStore:
    return ReviewStore(":memory:")


def test_b_record_ready_new_same_head_and_after_closed(store: ReviewStore) -> None:
    assert store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID) == EID
    assert store.record_ready("AgentPulse", "AGP-900", "abc1234", 20.0, EID2) == EID
    assert [(r["id"], r["state"], r["created_at"]) for r in store.pending(30.0)] == [(EID, "PENDING_SUPERVISOR", 10.0)]
    store.close("AgentPulse", "AGP-900", 31.0)
    assert store.record_ready("AgentPulse", "AGP-900", "abc1234", 40.0, EID2) == EID2
    assert store.get(EID) is None and store.get(EID2)["state"] == "PENDING_SUPERVISOR"


def test_b_record_ready_new_head_keeps_draft_and_replaces_id(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert store.save_draft(EID, FIELDS, 11.0) == "ok"
    assert store.record_ready("AgentPulse", "AGP-900", "fff9999", 20.0, EID2) == EID2
    row = store.get(EID2)
    assert store.get(EID) is None and (row["state"], row["head"], row["created_at"]) == ("PENDING_SUPERVISOR", "fff9999", 20.0)
    draft = store.latest_draft("AgentPulse", "AGP-900")
    assert draft is not None and draft["fields"] == FIELDS and draft["draft_head"] == "abc1234"
    assert store.save_draft(EID, FIELDS, 21.0) == "not_found"


def test_b_save_draft_ok_not_found_closed(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert store.save_draft(EID, FIELDS, 11.0) == "ok"
    row = store.get(EID)
    assert (row["state"], row["draft_head"], row["drafted_at"]) == ("DRAFTED", "abc1234", 11.0) and not store.pending(30.0)
    assert store.save_draft(EID_B, FIELDS, 11.0) == "not_found"
    store.close("AgentPulse", "AGP-900", 12.0)
    assert store.save_draft(EID, {**FIELDS, "zmieniono": "nowe"}, 13.0) == "closed"
    closed = store.get(EID)
    assert (closed["state"], closed["closed_at"]) == ("CLOSED", 12.0)
    assert store.latest_draft("AgentPulse", "AGP-900") is None


def test_b_purge_removes_closed_older_than_30_days(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 0.0, EID)
    store.record_ready("AgentPulse", "AGP-901", "abc1234", 0.0, EID_B)
    store.close("AgentPulse", "AGP-900", 100.0)
    assert store.purge(100.0 + 30 * 86400) == 0 and store.purge(101.0 + 30 * 86400) == 1
    assert store.get(EID) is None and store.get(EID_B) is not None


def test_b_constants_parity_with_domain() -> None:
    assert (store_mod.STATE_PENDING, store_mod.STATE_DRAFTED, store_mod.STATE_CLOSED) == (
        dom.REVIEW_PENDING, dom.REVIEW_DRAFTED, dom.REVIEW_CLOSED)
    assert store_mod.RETENTION_S == dom.REVIEW_RETENTION_S == 30 * 86400


def test_b_build_review_events_oldest_first_pending_only(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-901", "bbb2222", 20.0, EID_B)
    store.record_ready("AgentPulse", "AGP-900", "abc1234def", 10.0, EID)
    store.record_ready("AgentPulse", "AGP-902", "ccc3333", 5.0, "r-AGP-902-a1b2c3")
    store.save_draft("r-AGP-902-a1b2c3", FIELDS, 6.0)
    events = dom.build_review_events(store.pending(40.0), 40.0)
    assert [e["id"] for e in events] == [EID, EID_B]
    assert events[0] == {"id": EID, "kind": "READY_FOR_REVIEW", "ticket": "AGP-900", "repo": "AgentPulse",
                         "head": "abc1234def", "created_at": 10.0, "waiting_s": 30}
    lines = dom.render_review_lines(events[0])
    assert lines[0] == f"- [READY_FOR_REVIEW] {EID} | AgentPulse/AGP-900 @ abc1234 | czeka 30 s"
    assert "ap-read draft AgentPulse AGP-900" in lines[1] and "docs/tasks/AGP-900.md" in lines[1]
    assert f"ap-answer review {EID} '<zmieniono>'" in lines[1] and '"' not in lines[1]


def test_b2_default_store_points_to_tmp_and_new_path_replaces(tmp_path: Path) -> None:
    default = get_review_store()
    assert Path(default.db_path).name == "agentpulse.db"
    assert Path(default.db_path).parent != Path.cwd() and "review-store-iso" in str(default.db_path)
    other = get_review_store(db_path=tmp_path / "other.db")
    assert other is not default and other.db_path == tmp_path / "other.db"
    assert get_review_store() is other and get_review_store(db_path=tmp_path / "other.db") is other


# --- (c) POST /api/supervisor/reviews --------------------------------------------------------------------------------
class _Handler:
    def __init__(self, root: Path, body: Any = None, path: str = "") -> None:
        self.repo_root, self.repo, self.path, self.db_path, self._body = root, root, path, None, body
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> Any:
        return self._body

    def _resolve_repo_path(self, repo_id: str) -> Path:
        return self.repo

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def _ws(tmp_path: Path, level: str) -> Path:
    (tmp_path / ".apcfg").mkdir(exist_ok=True)
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(json.dumps({"supervisor_level": level}), encoding="utf-8")
    return tmp_path


def _post(root: Path, body: Any) -> tuple[int, dict[str, Any]]:
    handler = _Handler(root, body)
    assert routes.handle_supervisor(handler, "POST", "/api/supervisor/reviews") is True
    _valid(handler.sent[0][1], "supervisor_review_response")
    return handler.sent[0]


@pytest.mark.parametrize(("level", "body", "code", "reason"), [
    ("Z1", _body(), 403, "supervisor_level_z1"),
    ("Z2", {"event_id": EID}, 400, "invalid_request"),
    ("Z2", _body(zmieniono=""), 400, "invalid_review"),
    ("Z2", {"event_id": "r-AGP-999-a1b2c3", "fields": FIELDS}, 404, "review_not_found"),
    ("Z2", {"event_id": EID_B, "fields": FIELDS}, 409, "review_closed"),
])
def test_c_reviews_refusals_leave_store_unchanged(tmp_path: Path, level: str, body: Any, code: int, reason: str) -> None:
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    store.record_ready("AgentPulse", "AGP-901", "bbb2222", 10.0, EID_B)
    store.close("AgentPulse", "AGP-901", 11.0)
    before = [store.get(EID), store.get(EID_B)]
    got_code, payload = _post(_ws(tmp_path, level), body)
    assert (got_code, payload["status"], payload["reason"]) == (code, "error", reason)
    assert [store.get(EID), store.get(EID_B)] == before


def test_c_reviews_ok_decodes_and_overwrites_single_draft(tmp_path: Path) -> None:
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    code, payload = _post(_ws(tmp_path, "Z2"), _body(zmieniono="- `x` $y\\n- z"))
    assert (code, payload) == (200, {"status": "ok", "event_id": EID, "ticket": "AGP-900", "draft_head": "abc1234"})
    assert store.latest_draft("AgentPulse", "AGP-900")["fields"]["zmieniono"] == "- `x` $y\n- z"
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="drugi"))[0] == 200
    draft = store.latest_draft("AgentPulse", "AGP-900")
    assert draft["fields"] == {**FIELDS, "zmieniono": "drugi"} and draft["state"] == "DRAFTED"


# --- (d) ap-answer review podprocesem ----------------------------------------------------------------------------------
def _run_ap_answer(tmp_path: Path, base_url: str, args: str) -> subprocess.CompletedProcess[str]:
    """`ap-answer` jak z karty Zarządcy: argumenty przez `sh -c`, więc apostrofy i `'\\''` rozwija prawdziwa powłoka."""
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True, exist_ok=True)
    (ws / ".apcfg" / "instance_token").write_text(f"{FAKE_BEARER}\n", encoding="utf-8")
    code = f"import sys; from src.api import ap_answer; sys.exit(ap_answer.main(sys.argv[1:], base_url={base_url!r}))"
    env = {**os.environ, "AGENTPULSE_WORKSPACE_ROOT": str(ws), "PYTHONPATH": str(REPO_ROOT)}
    return subprocess.run(["sh", "-c", f"{shlex.quote(sys.executable)} -c {shlex.quote(code)} {args}"], env=env,
                          capture_output=True, text=True, timeout=60, check=False, cwd=REPO_ROOT)


def test_d_ap_answer_review_posts_raw_fields_to_reviews_path(tmp_path: Path) -> None:
    with _PostServer(200, {"status": "ok", "event_id": EID, "ticket": "AGP-900", "draft_head": "abc1234"}) as srv:
        proc = _run_ap_answer(tmp_path, srv.base_url, f"review {EID} '- `kod` $HOME' 'a'\\''b' 'p\\nq' 'd'")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "Szkic odbioru zapisany dla AGP-900.\n", "")
    assert [r["path"] for r in srv.requests] == ["/api/supervisor/reviews"]
    fields = {**FIELDS, "zmieniono": "- `kod` $HOME", "zmierzono": "a'b", "nie_uruchomiono": "p\\nq"}
    assert srv.requests[0]["body"] == {"event_id": EID, "fields": fields}
    _valid(srv.requests[0]["body"], "supervisor_review_request")


@pytest.mark.parametrize("args", [f"review {EID} 'a' 'b' 'c'", "review q-AGP-900-a1b2c3 'a' 'b' 'c' 'd'",
                                  "review r-AGP-900-XYZ 'a' 'b' 'c' 'd'"])
def test_d_ap_answer_review_bad_shape_exit_2(tmp_path: Path, args: str) -> None:
    with _PostServer(200, {"status": "ok"}) as srv:
        proc = _run_ap_answer(tmp_path, srv.base_url, args)
    assert proc.returncode == 2 and srv.requests == [] and proc.stdout == ""
    assert proc.stderr.startswith("Użycie: ap-answer answer") and "ap-answer review <id>" in proc.stderr


# --- (e) skrzynka z pytaniem i zdarzeniem READY_FOR_REVIEW; (e2) nowy HEAD między odczytem a szkicem -----------------
def test_e_inbox_merges_question_and_review_by_created_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buf = QuestionBuffer()
    item = buf.add_or_update("AGP-901", "AGP-901", "Pytanie?", initial_state=STATE_PENDING_SUPERVISOR)
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234def", item.created_at - 5.0, EID)
    store.record_ready("AgentPulse", "AGP-902", "ccc3333", item.created_at - 1.0, "r-AGP-902-a1b2c3")
    monkeypatch.setattr(routes, "get_question_buffer", lambda db_path=None: buf)
    handler = _Handler(_ws(tmp_path, "Z2"))
    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/inbox") is True
    code, payload = handler.sent[0]
    _valid(payload, "supervisor_inbox_response")
    assert code == 200 and payload["count"] == 3
    assert [e["id"] for e in payload["events"]] == [EID, "r-AGP-902-a1b2c3", item.id]
    lines = render_inbox(payload).rstrip("\n").split("\n")
    assert lines[1].startswith(f"- [READY_FOR_REVIEW] {EID} | AgentPulse/AGP-900 @ abc1234 |")
    assert lines[-2] == dom.REVIEW_INSTRUCTION_LINE and "ap-answer answer <id>" in lines[-1]
    question_only = {"level": "Z2", "events": [e for e in payload["events"] if e["kind"] == "QUESTION"]}
    assert dom.REVIEW_INSTRUCTION_LINE not in render_inbox(question_only)


def test_e2_new_head_between_read_and_review_gives_404_and_keeps_old_draft_head(tmp_path: Path) -> None:
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="pierwszy"))[0] == 200
    store.record_ready("AgentPulse", "AGP-900", "fff9999", 20.0, EID2)
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="stary HEAD"))[1]["reason"] == "review_not_found"
    draft = store.latest_draft("AgentPulse", "AGP-900")
    assert draft["draft_head"] == "abc1234" and draft["fields"]["zmieniono"] == "pierwszy"
    assert [e["id"] for e in dom.build_review_events(store.pending(30.0), 30.0)] == [EID2]


# --- (f) słuchacz QA PASS w _apply nadzoru QA i kolejność inicjalizacji w create_server ------------------------------
def test_f_apply_pass_calls_ready_listener_and_survives_its_error(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    calls: list[tuple[str, ...]] = []
    qa = QASupervisor(tmp_path / "qa_dispatch.json")
    qa.set_ready_listener(lambda *args: calls.append(args))
    for ticket, outcome in (("AGP-900", PASS_ABC), ("AGP-901", AttemptOutcome(STATUS_PASS, verdict="PASS"))):
        qa.store.update("AgentPulse", ticket, state="running", round=1)
        qa._apply("AgentPulse", {"ticket": ticket}, outcome)
    assert calls == [("AgentPulse", "AGP-900", "abc1234")] and qa.store.get("AgentPulse", "AGP-900") is None
    qa.set_ready_listener(_raise)
    qa.store.update("AgentPulse", "AGP-902", state="running", round=1)
    qa._apply("AgentPulse", {"ticket": "AGP-902"}, PASS_ABC)
    assert qa.store.get("AgentPulse", "AGP-902") is None and "magazyn padł" in caplog.text


def test_f_create_server_installs_store_before_listener(tmp_path: Path) -> None:
    db = tmp_path / "server.db"
    server = create_server("127.0.0.1", 0, db_path=db, repo_root=tmp_path)
    try:
        assert get_review_store().db_path == db
        server.qa_supervisor.store.update("AgentPulse", "AGP-900", state="running", round=1)
        server.qa_supervisor._apply("AgentPulse", {"ticket": "AGP-900"}, PASS_ABC)
    finally:
        server.server_close()
    events = dom.build_review_events(ReviewStore(db).pending(time.time()), time.time())
    assert [(e["repo"], e["ticket"], e["head"]) for e in events] == [("AgentPulse", "AGP-900", "abc1234")]
    assert dom.REVIEW_ID_RE.match(events[0]["id"])


# --- (g) odbiór zamyka zdarzenie -------------------------------------------------------------------------------------
def _finalize(repo: Path) -> list[dict[str, Any]]:
    tracker = SimpleNamespace(finish_signoff=lambda *_a, **_k: None, get_progress=lambda *_a: {"steps": [{"n": 1}]})
    ctx = SimpleNamespace(request=SimpleNamespace(ticket="AGP-900"), tracker=tracker, started_at=time.perf_counter())
    return steps.finalize_signoff(ctx, repo, (), False, "")


def test_g_finalize_signoff_closes_review_event_and_survives_store_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    event_id = review_events.record_ready_for_review("AgentPulse", "AGP-900", "abc1234")
    assert dom.REVIEW_ID_RE.match(event_id)
    assert _finalize(tmp_path / "AgentPulse") == [{"n": 1}]
    assert get_review_store().get(event_id)["state"] == "CLOSED" and get_review_store().pending(time.time() + 1) == []
    monkeypatch.setattr(steps, "close_review_events", _raise)
    assert _finalize(tmp_path / "AgentPulse") == [{"n": 1}]


# --- (h) budzik liczy pytanie i zdarzenie jedną linią ----------------------------------------------------------------
def test_h_wake_counts_question_and_review_in_one_line(tmp_path: Path) -> None:
    (tmp_path / ".apcfg").mkdir()
    env = Env(tmp_path)
    env.set_level("Z2")
    reviews = ReviewStore(":memory:")
    reviews.record_ready("AgentPulse", "AGP-901", "abc1234", env.now - 10.0, EID)
    run_question_cycle(env.hc, env.buf, CycleDeps(ws=tmp_path, clock=lambda: env.now, memory=env.memory,
                                                  consult=lambda **_: (True, "x"), spawn=env.jobs.append, reviews=reviews))
    lines = [p["text"] for m, p in env.hc.wake_requests() if m == "pane.send_input"]
    assert lines == [f"📥 2 nowych zdarzeń — sprawdź: {tmp_path.as_posix()}/AgentPulse/scripts/ap-read inbox"]
    assert env.memory.announced == {EID, env.only_item().id}


# --- (i) GET signoff-draft ze szkicem Zarządcy ----------------------------------------------------------------------
@pytest.fixture
def task_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    _repo_with_task_branch(repo)
    return repo


def _draft(repo: Path, query: str = "") -> dict[str, Any]:
    path = f"/api/tasks/{repo.name}/TST-001/signoff-draft{query}"
    handler = _Handler(repo, path=path)
    assert _handle_tasks_get(handler, path.split("?")[0]) is True
    assert handler.sent[0][0] == 200
    _valid(handler.sent[0][1], "signoff_draft_response")
    return handler.sent[0][1]


def _supervisor_draft(repo: Path) -> None:
    head = _git(repo, "rev-parse", "--short", "feat/TST-001-x")
    get_review_store().record_ready(repo.name, "TST-001", head, 10.0, "r-TST-001-a1b2c3")
    assert get_review_store().save_draft("r-TST-001-a1b2c3", FIELDS, 11.0) == "ok"


def test_i_signoff_draft_sources_current_stale_and_forced_facts(task_repo: Path) -> None:
    without = _draft(task_repo)
    assert (without["source"], without["draft_stale"], without["facts_draft"]) == ("agentpulse", None, None)
    _supervisor_draft(task_repo)
    payload = _draft(task_repo)
    assert (payload["source"], payload["available"], payload["draft"], payload["draft_stale"]) == (
        "supervisor", True, FIELDS, False)
    assert payload["facts_draft"] == without["draft"] and payload["verdict_stale"] is False
    forced = _draft(task_repo, "?source=agentpulse")
    assert (forced["source"], forced["draft"], forced["draft_stale"], forced["facts_draft"]) == (
        "agentpulse", without["draft"], None, None)
    _git(task_repo, "checkout", "feat/TST-001-x")
    _git(task_repo, "commit", "--allow-empty", "-m", "fix(x): poprawka\n\nRefs: TST-001")
    _git(task_repo, "checkout", "main")
    stale = _draft(task_repo)
    assert stale["source"] == "supervisor" and stale["draft_stale"] is True and stale["facts_draft"]
