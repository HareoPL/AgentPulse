"""Testy zdarzenia `QA_FAILED`, diagnozy Zarządcy i opcji A (AGP-222): przypadki (a)–(l) punktu 14 płotu."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import src.adapters.escalation_store as store_mod
import src.domain.supervisor_escalation as dom
from src.adapters.escalation_store import EscalationStore, get_escalation_store

EID, EID2, EID_B = "e-AGP-900-a1b2c3", "e-AGP-900-d4e5f6", "e-AGP-901-a1b2c3"
DIAG = {"option": "A", "cause": "Brak testu dla przypadku X.", "rationale": "Raport FAIL rundy 2 wskazuje test_x."}


def _diag_body(**overrides: Any) -> dict[str, Any]:
    return {"event_id": EID, **DIAG, **overrides}


@pytest.mark.parametrize(("body", "reason"), [
    (None, "invalid_request"), ({"event_id": EID, "option": "A"}, "invalid_request"),
    ({**_diag_body(), "extra": 1}, "invalid_request"), (_diag_body(event_id="r-AGP-900-a1b2c3"), "invalid_request"),
    (_diag_body(option="D"), "invalid_diagnosis"), (_diag_body(cause=1), "invalid_diagnosis"),
    (_diag_body(cause="  \\n "), "invalid_diagnosis"), (_diag_body(cause="x" * 4001), "invalid_diagnosis"),
    (_diag_body(cause="a\tb"), "invalid_diagnosis"), (_diag_body(rationale="a\x07b"), "invalid_diagnosis"),
])
def test_a_parse_diagnosis_request_rejects(body: Any, reason: str) -> None:
    assert dom.parse_diagnosis_request(body) == reason


def test_a_domain_parse_argv_events_view_and_fix_order() -> None:
    parsed = dom.parse_diagnosis_request(_diag_body(cause="a\\nb", rationale="x" * 4000))
    assert isinstance(parsed, dom.Diagnosis)
    assert (parsed.cause, len(parsed.rationale)) == ("a\nb", 4000)
    assert dom.diagnosis_request_from_argv(["diagnose", EID, "B", "c", "r"]) == {
        "event_id": EID, "option": "B", "cause": "c", "rationale": "r",
    }
    assert (dom.diagnosis_request_from_argv(["diagnose", EID, "D", "c", "r"]), dom.diagnosis_request_from_argv(["diagnose", EID, "A", "c"])) == (None, None)
    assert (dom.new_escalation_id("AGP-900", "a1b2c3"), dom.is_valid_escalation_id(EID)) == (EID, True)
    assert dom.commit_footers("docs(qa): x\n\nWeryfikacja: FAIL\nRefs: AGP-900\n") == [("Weryfikacja", "FAIL"), ("Refs", "AGP-900")]
    assert (dom.is_fail_verdict("x\nWeryfikacja: FAIL\nRefs: AGP-900", "AGP-900"), dom.is_fail_verdict("x\n> Weryfikacja: FAIL\nRefs: AGP-900", "AGP-900")) == (True, False)
    row = {"id": EID, "repo": "AgentPulse", "ticket": "AGP-900", "round": 2, "head": "abc1234def", "state": "PENDING_SUPERVISOR", "created_at": 10.0}
    evs = dom.build_escalation_events([row], 40.0)
    assert evs == [{"id": EID, "kind": "QA_FAILED", "ticket": "AGP-900", "repo": "AgentPulse", "round": 2, "head": "abc1234def", "created_at": 10.0, "waiting_s": 30}]
    lines = dom.render_escalation_lines(evs[0])
    assert lines[0] == f"- [QA_FAILED] {EID} | AgentPulse/AGP-900 runda 2 @ abc1234 | czeka 30 s"
    assert ("ap-read escalation AgentPulse AGP-900" in lines[1], f"ap-answer diagnose {EID}" in lines[1], '"' not in lines[1]) == (True, True, True)
    assert (dom.escalation_view(row, "abc1234def99", now=40.0)["head_stale"], dom.escalation_view(row, "fff0000")["head_stale"], dom.escalation_view(row, None)["head_stale"]) == (False, True, None)
    order = dom.build_escalation_fix_order("AGP-900", 2, "abc1234", "Raport FAIL", parsed)
    assert order.rel_path == ".agentpulse/prompts/AGP-900-fix-r2-owner.md"
    assert ("## Diagnoza Zarządcy" in order.file_content, "## Raport recenzenta QA (runda 2, commit abc1234)" in order.file_content, "ostatnią przed eskalacją" not in order.file_content, order.rel_path in order.short_prompt) == (True, True, True, True)


def test_b_store_record_diagnose_reserve_and_new_round() -> None:
    st = EscalationStore(":memory:")
    assert (st.last_round("AgentPulse", "AGP-900"), st.record_escalated("AgentPulse", "AGP-900", 2, "abc1234", 10.0, EID)) == (None, EID)
    assert (st.record_escalated("AgentPulse", "AGP-900", 2, "abc1234", 20.0, EID2), st.last_round("AgentPulse", "AGP-900")) == (EID, 2)
    assert (st.reserve_fix(EID, 21.0), st.save_diagnosis(EID, DIAG, 22.0), st.save_diagnosis(EID_B, DIAG, 22.0)) == ("not_diagnosed", "ok", "not_found")
    assert (st.reserve_fix(EID, 23.0), st.reserve_fix(EID, 24.0)) == ("ok", "already")
    st.release_fix(EID)
    assert (st.reserve_fix(EID, 25.0), st.record_escalated("AgentPulse", "AGP-900", 3, "fff9999", 30.0, EID2)) == ("ok", EID2)
    row = st.get(EID2)
    assert (st.get(EID), row["diagnosis_json"], row["fix_sent_at"], row["state"]) == (None, None, None, "PENDING_SUPERVISOR")


def test_b_store_close_reopen_purge_and_parity() -> None:
    st = EscalationStore(":memory:")
    st.record_escalated("AgentPulse", "AGP-900", 3, "fff9999", 10.0, EID2)
    st.close_before_round("AgentPulse", "AGP-900", 3, 11.0)
    assert st.get(EID2)["state"] == "PENDING_SUPERVISOR"
    st.close_before_round("AgentPulse", "AGP-900", 4, 12.0)
    assert (st.get(EID2)["state"], st.save_diagnosis(EID2, DIAG, 13.0)) == ("CLOSED", "closed")
    assert st.record_escalated("AgentPulse", "AGP-900", 3, "fff9999", 14.0, EID) == ""
    assert st.record_escalated("AgentPulse", "AGP-900", 4, "eee8888", 15.0, EID) == EID
    st.close("AgentPulse", "AGP-900", 100.0)
    assert (st.purge(100.0 + 30 * 86400), st.purge(101.0 + 30 * 86400)) == (0, 1)
    assert (store_mod.STATE_PENDING, store_mod.STATE_DIAGNOSED, store_mod.STATE_CLOSED, store_mod.RETENTION_S) == (
        dom.ESCALATION_PENDING, dom.ESCALATION_DIAGNOSED, dom.ESCALATION_CLOSED, dom.ESCALATION_RETENTION_S,
    )


def test_b2_default_store_in_tmp_path(tmp_path: Path) -> None:
    default = get_escalation_store()
    assert (Path(default.db_path).name, "escalation-store-iso" in str(default.db_path)) == ("agentpulse.db", True)
    other = get_escalation_store(db_path=tmp_path / "other.db")
    assert (other is not default, get_escalation_store() is other) == (True, True)
