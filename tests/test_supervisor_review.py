"""Testy zdarzenia `READY_FOR_REVIEW` i szkicu odbioru Zarządcy (AGP-180).

(a) domena `src/domain/supervisor_review.py`; (b) magazyn `src/adapters/review_store.py` na `:memory:`; (b2) izolacja
magazynu fixture'em `tests/conftest.py`. Wartości kontrolne z płotu `docs/tasks/AGP-180.md` („Zachowanie po zmianie”).
"""
from __future__ import annotations

from pathlib import Path

import pytest

import src.adapters.review_store as store_mod
import src.domain.supervisor_review as dom
from src.adapters.review_store import ReviewStore, get_review_store

EID = "r-AGP-900-a1b2c3"
EID2 = "r-AGP-900-d4e5f6"
FIELDS = {"zmieniono": "a", "zmierzono": "b", "nie_uruchomiono": "c", "co_by_to_obaliło": "d"}
DAY = 86400.0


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
