"""Testy zdarzenia `QA_FAILED`, diagnozy Zarządcy i opcji A (AGP-222): przypadki (a)–(l) punktu 14 płotu."""
from __future__ import annotations

from typing import Any

import pytest

import src.domain.supervisor_escalation as dom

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
