"""Testy zdarzenia `READY_FOR_REVIEW` i szkicu odbioru Zarządcy (AGP-180).

(a) domena `src/domain/supervisor_review.py`; (b) magazyn `src/adapters/review_store.py` na `:memory:`; (b2) izolacja
magazynu fixture'em `tests/conftest.py`; (c) `POST /api/supervisor/reviews`; (d) `ap-answer review` podprocesem na
atrapie serwera; (e) skrzynka z oboma rodzajami zdarzeń; (e2) nowy HEAD między odczytem a szkicem.
Wartości kontrolne z płotu `docs/tasks/AGP-180.md` („Zachowanie po zmianie”) i kontraktu `pulse-api` `1.47.0`.
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import src.adapters.review_store as store_mod
import src.domain.supervisor_review as dom
from src.adapters.review_store import ReviewStore, get_review_store
from src.api.supervisor import routes
from src.domain.supervisor_inbox import render_inbox
from src.question_buffer import QuestionBuffer
from src.question_store import STATE_PENDING_SUPERVISOR
from tests.test_ap_answer import FAKE_BEARER, _PostServer

EID = "r-AGP-900-a1b2c3"
EID2 = "r-AGP-900-d4e5f6"
FIELDS = {"zmieniono": "a", "zmierzono": "b", "nie_uruchomiono": "c", "co_by_to_obaliło": "d"}
DAY = 86400.0
REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA = json.loads((REPO_ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))


# --- (a) domena -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize(("raw", "expected"), [
    ("x\\ny", "x\ny"),
    ("a\\\\nb", "a\\nb"),
    ("`kod` $HOME \\t", "`kod` $HOME \\t"),
    ("  - p\\n- q  ", "- p\n- q"),
])
def test_a_decode_field(raw: str, expected: str) -> None:
    assert dom.decode_field(raw) == expected


def _body(**overrides: object) -> dict[str, object]:
    return {"event_id": EID, "fields": {**FIELDS, **overrides}}


def test_a_parse_review_request_ok_decodes_fields() -> None:
    parsed = dom.parse_review_request(_body(zmieniono="- a\\n- b"))
    assert isinstance(parsed, dom.ReviewDraft)
    assert parsed.event_id == EID and parsed.fields["zmieniono"] == "- a\n- b"
    assert tuple(parsed.fields) == dom.REVIEW_FIELD_KEYS


@pytest.mark.parametrize(("body", "reason"), [
    (None, "invalid_request"),
    ({"fields": FIELDS}, "invalid_request"),
    ({"event_id": "q-AGP-900-a1b2c3", "fields": FIELDS}, "invalid_request"),
    ({"event_id": "r-AGP-900-A1B2C3", "fields": FIELDS}, "invalid_request"),
    ({"event_id": EID}, "invalid_request"),
    ({"event_id": EID, "fields": {k: v for k, v in FIELDS.items() if k != "zmierzono"}}, "invalid_request"),
    ({"event_id": EID, "fields": {**FIELDS, "extra": "x"}}, "invalid_request"),
    (_body(zmieniono=1), "invalid_review"),
    (_body(zmieniono="  \\n "), "invalid_review"),
    (_body(zmieniono="x" * 4001), "invalid_review"),
    (_body(zmieniono="a\tb"), "invalid_review"),
    (_body(zmieniono="a\x07b"), "invalid_review"),
])
def test_a_parse_review_request_rejects(body: object, reason: str) -> None:
    assert dom.parse_review_request(body) == reason


def test_a_parse_review_request_boundary_4000_and_newline_allowed() -> None:
    assert isinstance(dom.parse_review_request(_body(zmieniono="x" * 4000)), dom.ReviewDraft)
    assert isinstance(dom.parse_review_request(_body(zmieniono="a\nb")), dom.ReviewDraft)


def test_a_review_request_from_argv() -> None:
    argv = ["review", EID, "a", "b\\nc", "c", "d"]
    assert dom.review_request_from_argv(argv) == {"event_id": EID, "fields": {**FIELDS, "zmierzono": "b\\nc"}}
    assert dom.review_request_from_argv(argv[:-1]) is None
    assert dom.review_request_from_argv(["answer", *argv[1:]]) is None


@pytest.mark.parametrize(("draft", "branch", "expected"), [
    ("abc1234", "abc1234def5678", False),
    ("abc1234", "fff1234def5678", True),
    ("abc1234def", "ABC1234DEF", False),
    (None, "abc1234", None),
    ("abc1234", "", None),
])
def test_a_is_draft_stale(draft: str | None, branch: str | None, expected: bool | None) -> None:
    assert dom.is_draft_stale(draft, branch) is expected


def test_a_new_review_id_matches_pattern() -> None:
    assert dom.new_review_id("AGP-900", "a1b2c3") == EID and dom.REVIEW_ID_RE.match(EID)


# --- (b) magazyn ------------------------------------------------------------------------------------------------------

@pytest.fixture
def store() -> ReviewStore:
    return ReviewStore(":memory:")


def test_b_record_ready_new_and_same_head_keeps_id(store: ReviewStore) -> None:
    assert store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID) == EID
    assert store.record_ready("AgentPulse", "AGP-900", "abc1234", 20.0, EID2) == EID
    rows = store.pending(30.0)
    assert [(r["id"], r["state"], r["created_at"]) for r in rows] == [(EID, "PENDING_SUPERVISOR", 10.0)]


def test_b_record_ready_new_head_keeps_draft_and_replaces_id(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert store.save_draft(EID, FIELDS, 11.0) == "ok"
    assert store.record_ready("AgentPulse", "AGP-900", "fff9999", 20.0, EID2) == EID2
    assert store.get(EID) is None
    row = store.get(EID2)
    assert row is not None and (row["state"], row["head"], row["created_at"]) == ("PENDING_SUPERVISOR", "fff9999", 20.0)
    draft = store.latest_draft("AgentPulse", "AGP-900")
    assert draft is not None and draft["fields"] == FIELDS and draft["draft_head"] == "abc1234"
    assert store.save_draft(EID, FIELDS, 21.0) == "not_found"


def test_b_record_ready_after_closed_starts_new_row(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    store.close("AgentPulse", "AGP-900", 12.0)
    assert store.record_ready("AgentPulse", "AGP-900", "abc1234", 20.0, EID2) == EID2
    assert store.get(EID) is None and store.get(EID2)["state"] == "PENDING_SUPERVISOR"


def test_b_save_draft_ok_not_found_closed(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert store.save_draft(EID, FIELDS, 11.0) == "ok"
    row = store.get(EID)
    assert row is not None and (row["state"], row["draft_head"], row["drafted_at"]) == ("DRAFTED", "abc1234", 11.0)
    assert store.pending(30.0) == []
    assert store.save_draft("r-AGP-901-a1b2c3", FIELDS, 11.0) == "not_found"
    store.close("AgentPulse", "AGP-900", 12.0)
    assert store.save_draft(EID, {**FIELDS, "zmieniono": "nowe"}, 13.0) == "closed"
    closed = store.get(EID)
    assert closed is not None and closed["state"] == "CLOSED" and closed["closed_at"] == 12.0
    assert store.latest_draft("AgentPulse", "AGP-900") is None


def test_b_purge_removes_closed_older_than_30_days(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 0.0, EID)
    store.record_ready("AgentPulse", "AGP-901", "abc1234", 0.0, "r-AGP-901-a1b2c3")
    store.close("AgentPulse", "AGP-900", 100.0)
    assert store.purge(100.0 + 30 * DAY) == 0
    assert store.purge(101.0 + 30 * DAY) == 1
    assert store.get(EID) is None and store.get("r-AGP-901-a1b2c3") is not None


def test_b_constants_parity_with_domain() -> None:
    assert (store_mod.STATE_PENDING, store_mod.STATE_DRAFTED, store_mod.STATE_CLOSED) == (
        dom.REVIEW_PENDING, dom.REVIEW_DRAFTED, dom.REVIEW_CLOSED,
    )
    assert store_mod.RETENTION_S == dom.REVIEW_RETENTION_S == 30 * 86400


def test_b_build_review_events_oldest_first_pending_only(store: ReviewStore) -> None:
    store.record_ready("AgentPulse", "AGP-901", "bbb2222", 20.0, "r-AGP-901-a1b2c3")
    store.record_ready("AgentPulse", "AGP-900", "abc1234def", 10.0, EID)
    store.record_ready("AgentPulse", "AGP-902", "ccc3333", 5.0, "r-AGP-902-a1b2c3")
    store.save_draft("r-AGP-902-a1b2c3", FIELDS, 6.0)
    events = dom.build_review_events(store.pending(40.0), 40.0)
    assert [e["id"] for e in events] == [EID, "r-AGP-901-a1b2c3"]
    assert events[0] == {"id": EID, "kind": "READY_FOR_REVIEW", "ticket": "AGP-900", "repo": "AgentPulse",
                         "head": "abc1234def", "created_at": 10.0, "waiting_s": 30}
    lines = dom.render_review_lines(events[0])
    assert lines[0] == f"- [READY_FOR_REVIEW] {EID} | AgentPulse/AGP-900 @ abc1234 | czeka 30 s"
    assert "ap-read draft AgentPulse AGP-900" in lines[1] and "docs/tasks/AGP-900.md" in lines[1]
    assert f"ap-answer review {EID} '<zmieniono>'" in lines[1] and '"' not in lines[1]


# --- (b2) izolacja magazynu w testach ---------------------------------------------------------------------------------

def test_b2_default_store_points_to_tmp_and_new_path_replaces(tmp_path: Path) -> None:
    default = get_review_store()
    assert Path(default.db_path).name == "agentpulse.db"
    assert Path(default.db_path).parent != Path.cwd() and "review-store-iso" in str(default.db_path)
    other = get_review_store(db_path=tmp_path / "other.db")
    assert other is not default and other.db_path == tmp_path / "other.db"
    assert get_review_store() is other and get_review_store(db_path=tmp_path / "other.db") is other



# --- (c) POST /api/supervisor/reviews --------------------------------------------------------------------------------

class _Handler:
    def __init__(self, root: Path, body: Any, db_path: Path | None = None) -> None:
        self.repo_root, self.db_path, self._body = root, db_path, body
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> Any:
        return self._body

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def _ws(tmp_path: Path, level: str) -> Path:
    (tmp_path / ".apcfg").mkdir(exist_ok=True)
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(json.dumps({"supervisor_level": level}), encoding="utf-8")
    return tmp_path


def _post(root: Path, body: Any) -> tuple[int, dict[str, Any]]:
    handler = _Handler(root, body)
    assert routes.handle_supervisor(handler, "POST", "/api/supervisor/reviews") is True
    code, payload = handler.sent[0]
    jsonschema.validate(payload, {"$ref": "#/$defs/supervisor_review_response", "$defs": SCHEMA["$defs"]})
    return code, payload


def _snapshot(store: ReviewStore) -> list[dict[str, Any]]:
    return [store.get(EID), store.get("r-AGP-901-a1b2c3")]


@pytest.mark.parametrize(("level", "body", "code", "reason"), [
    ("Z1", _body(), 403, "supervisor_level_z1"),
    ("Z2", {"event_id": EID}, 400, "invalid_request"),
    ("Z2", _body(zmieniono=""), 400, "invalid_review"),
    ("Z2", {"event_id": "r-AGP-999-a1b2c3", "fields": FIELDS}, 404, "review_not_found"),
    ("Z2", {"event_id": "r-AGP-901-a1b2c3", "fields": FIELDS}, 409, "review_closed"),
])
def test_c_reviews_refusals_leave_store_unchanged(
    tmp_path: Path, level: str, body: Any, code: int, reason: str,
) -> None:
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    store.record_ready("AgentPulse", "AGP-901", "bbb2222", 10.0, "r-AGP-901-a1b2c3")
    store.close("AgentPulse", "AGP-901", 11.0)
    before = _snapshot(store)
    got_code, payload = _post(_ws(tmp_path, level), body)
    assert (got_code, payload["status"], payload["reason"]) == (code, "error", reason)
    assert _snapshot(store) == before


def test_c_reviews_ok_overwrites_single_draft(tmp_path: Path) -> None:
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    code, payload = _post(_ws(tmp_path, "Z2"), _body(zmieniono="- `x` $y\\n- z"))
    assert (code, payload) == (200, {"status": "ok", "event_id": EID, "ticket": "AGP-900", "draft_head": "abc1234"})
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="drugi"))[0] == 200
    draft = store.latest_draft("AgentPulse", "AGP-900")
    assert draft is not None and draft["fields"] == {**FIELDS, "zmieniono": "drugi"} and draft["state"] == "DRAFTED"


def test_c_reviews_decodes_markdown_fields(tmp_path: Path) -> None:
    get_review_store().record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="- `x` $y\\n- z"))[0] == 200
    draft = get_review_store().latest_draft("AgentPulse", "AGP-900")
    assert draft is not None and draft["fields"]["zmieniono"] == "- `x` $y\n- z"


# --- (d) ap-answer review podprocesem ----------------------------------------------------------------------------------

def _run_ap_answer(ws: Path, base_url: str, args: str) -> subprocess.CompletedProcess[str]:
    """`ap-answer` jak z karty Zarządcy: argumenty przez `sh -c`, więc apostrofy i `'\\''` rozwija prawdziwa powłoka."""
    code = f"import sys; from src.api import ap_answer; sys.exit(ap_answer.main(sys.argv[1:], base_url={base_url!r}))"
    env = {**os.environ, "AGENTPULSE_WORKSPACE_ROOT": str(ws), "PYTHONPATH": str(REPO_ROOT)}
    return subprocess.run(["sh", "-c", f"{shlex.quote(sys.executable)} -c {shlex.quote(code)} {args}"], env=env,
                          capture_output=True, text=True, timeout=60, check=False, cwd=REPO_ROOT)


def _bearer_ws(tmp_path: Path) -> Path:
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True)
    (ws / ".apcfg" / "instance_token").write_text(f"{FAKE_BEARER}\n", encoding="utf-8")
    return ws


def test_d_ap_answer_review_posts_raw_fields_to_reviews_path(tmp_path: Path) -> None:
    ok = {"status": "ok", "event_id": EID, "ticket": "AGP-900", "draft_head": "abc1234"}
    with _PostServer(200, ok) as srv:
        proc = _run_ap_answer(_bearer_ws(tmp_path), srv.base_url,
                              f"review {EID} '- `kod` $HOME' 'a'\\''b' 'p\\nq' 'd'")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "Szkic odbioru zapisany dla AGP-900.\n", "")
    assert [r["path"] for r in srv.requests] == ["/api/supervisor/reviews"]
    fields = {**FIELDS, "zmieniono": "- `kod` $HOME", "zmierzono": "a'b", "nie_uruchomiono": "p\\nq"}
    assert srv.requests[0]["body"] == {"event_id": EID, "fields": fields}
    jsonschema.validate(srv.requests[0]["body"], {"$ref": "#/$defs/supervisor_review_request", "$defs": SCHEMA["$defs"]})


@pytest.mark.parametrize("args", [f"review {EID} 'a' 'b' 'c'", "review q-AGP-900-a1b2c3 'a' 'b' 'c' 'd'",
                                  "review r-AGP-900-XYZ 'a' 'b' 'c' 'd'"])
def test_d_ap_answer_review_bad_shape_exit_2(tmp_path: Path, args: str) -> None:
    with _PostServer(200, {"status": "ok"}) as srv:
        proc = _run_ap_answer(_bearer_ws(tmp_path), srv.base_url, args)
    assert proc.returncode == 2 and srv.requests == [] and proc.stdout == ""
    assert proc.stderr.startswith("Użycie: ap-answer answer") and "ap-answer review <id>" in proc.stderr


# --- (e) skrzynka z pytaniem i zdarzeniem READY_FOR_REVIEW -----------------------------------------------------------

def test_e_inbox_merges_question_and_review_by_created_at(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buf = QuestionBuffer()
    item = buf.add_or_update("AGP-901", "AGP-901", "Pytanie?", initial_state=STATE_PENDING_SUPERVISOR)
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234def", item.created_at - 5.0, EID)
    store.record_ready("AgentPulse", "AGP-902", "ccc3333", item.created_at - 1.0, "r-AGP-902-a1b2c3")
    monkeypatch.setattr(routes, "get_question_buffer", lambda db_path=None: buf)
    handler = _Handler(_ws(tmp_path, "Z2"), None)
    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/inbox") is True
    code, payload = handler.sent[0]
    jsonschema.validate(payload, {"$ref": "#/$defs/supervisor_inbox_response", "$defs": SCHEMA["$defs"]})
    assert code == 200 and payload["count"] == 3
    assert [e["id"] for e in payload["events"]] == [EID, "r-AGP-902-a1b2c3", item.id]
    lines = render_inbox(payload).rstrip("\n").split("\n")
    assert lines[1].startswith(f"- [READY_FOR_REVIEW] {EID} | AgentPulse/AGP-900 @ abc1234 |")
    assert lines[-2] == dom.REVIEW_INSTRUCTION_LINE and "ap-answer answer <id>" in lines[-1]


def test_e_render_inbox_questions_only_has_no_review_line() -> None:
    event = {"id": "q-AGP-900-a1b2c3", "kind": "QUESTION", "ticket": "AGP-900", "worker_name": "w", "question": "P?"}
    assert dom.REVIEW_INSTRUCTION_LINE not in render_inbox({"level": "Z2", "events": [event]})


# --- (e2) nowy HEAD między odczytem skrzynki a szkicem ----------------------------------------------------------------

def test_e2_new_head_between_read_and_review_gives_404_and_keeps_old_draft_head(tmp_path: Path) -> None:
    store = get_review_store()
    store.record_ready("AgentPulse", "AGP-900", "abc1234", 10.0, EID)
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="pierwszy"))[0] == 200
    store.record_ready("AgentPulse", "AGP-900", "fff9999", 20.0, EID2)
    assert _post(_ws(tmp_path, "Z2"), _body(zmieniono="stary HEAD"))[1]["reason"] == "review_not_found"
    draft = store.latest_draft("AgentPulse", "AGP-900")
    assert draft is not None and draft["draft_head"] == "abc1234" and draft["fields"]["zmieniono"] == "pierwszy"
    assert [e["id"] for e in dom.build_review_events(store.pending(30.0), 30.0)] == [EID2]
