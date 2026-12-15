"""Testy zdarzenia `QA_FAILED`, diagnozy Zarządcy i opcji A (AGP-222): przypadki (a)–(l) punktu 14 płotu."""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import src.adapters.escalation_store as store_mod
import src.domain.supervisor_escalation as dom
from src.adapters.escalation_store import EscalationStore, get_escalation_store
from src.api.supervisor import routes
from src.domain.supervisor_agy import gate_decision
from src.domain.supervisor_session import ap_answer_path
from tests.test_ap_answer import FAKE_BEARER, _PostServer

REPO_ROOT = Path(__file__).resolve().parent.parent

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


class _Handler:
    def __init__(self, root: Path, body: Any = None, path: str = "") -> None:
        self.repo_root, self.repo, self.path, self.db_path, self._body = root, root, path, None, body
        self.headers: dict[str, str] = {}
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> Any:
        return self._body

    def _resolve_repo_path(self, repo_id: str) -> Path | None:
        return self.repo if repo_id == self.repo.name else None

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def _ws(tmp_path: Path, level: str) -> Path:
    (tmp_path / ".apcfg").mkdir(exist_ok=True)
    (tmp_path / ".apcfg" / "agentpulse.json").write_text(json.dumps({"supervisor_level": level}), encoding="utf-8")
    return tmp_path


def _post_diag(root: Path, body: Any) -> tuple[int, dict[str, Any]]:
    h = _Handler(root, body)
    assert routes.handle_supervisor(h, "POST", "/api/supervisor/diagnoses") is True
    return h.sent[0]


@pytest.mark.parametrize(("level", "body", "code", "reason"), [
    ("Z1", _diag_body(), 403, "supervisor_level_z1"),
    ("Z2", {"event_id": EID}, 400, "invalid_request"),
    ("Z2", _diag_body(option="D"), 400, "invalid_diagnosis"),
    ("Z2", _diag_body(event_id="e-AGP-999-a1b2c3"), 404, "escalation_not_found"),
    ("Z2", _diag_body(event_id=EID_B), 409, "escalation_closed"),
])
def test_c_diagnoses_refusals_and_ok(tmp_path: Path, level: str, body: Any, code: int, reason: str) -> None:
    st = get_escalation_store()
    st.record_escalated("AgentPulse", "AGP-900", 2, "abc1234", 10.0, EID)
    st.record_escalated("AgentPulse", "AGP-901", 2, "bbb2222", 10.0, EID_B)
    st.close("AgentPulse", "AGP-901", 11.0)
    before = [st.get(EID), st.get(EID_B)]
    got_code, payload = _post_diag(_ws(tmp_path, level), body)
    assert (got_code, payload["status"], payload["reason"]) == (code, "error", reason)
    assert [st.get(EID), st.get(EID_B)] == before


def test_c_diagnoses_ok_saves_and_overwrites(tmp_path: Path) -> None:
    st = get_escalation_store()
    st.record_escalated("AgentPulse", "AGP-900", 2, "abc1234", 10.0, EID)
    code, payload = _post_diag(_ws(tmp_path, "Z2"), _diag_body(cause="linia 1\\nlinia 2"))
    assert (code, payload) == (200, {"status": "ok", "event_id": EID, "ticket": "AGP-900", "option": "A"})
    assert st.get(EID)["state"] == "DIAGNOSED"
    assert _post_diag(_ws(tmp_path, "Z2"), _diag_body(option="B", cause="nowa"))[0] == 200
    assert json.loads(st.get(EID)["diagnosis_json"])["option"] == "B"


def _run_ap_answer(tmp_path: Path, base_url: str, args: str) -> subprocess.CompletedProcess[str]:
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True, exist_ok=True)
    (ws / ".apcfg" / "instance_token").write_text(f"{FAKE_BEARER}\n", encoding="utf-8")
    code = f"import sys; from src.api import ap_answer; sys.exit(ap_answer.main(sys.argv[1:], base_url={base_url!r}))"
    env = {**os.environ, "AGENTPULSE_WORKSPACE_ROOT": str(ws), "PYTHONPATH": str(REPO_ROOT)}
    return subprocess.run(["sh", "-c", f"{shlex.quote(sys.executable)} -c {shlex.quote(code)} {args}"],
                          env=env, capture_output=True, text=True, timeout=60, check=False, cwd=REPO_ROOT)


def test_d_ap_answer_diagnose_subprocess(tmp_path: Path) -> None:
    with _PostServer(200, {"status": "ok", "event_id": EID, "ticket": "AGP-900", "option": "A"}) as srv:
        proc = _run_ap_answer(tmp_path, srv.base_url, f"diagnose {EID} A 'a `x` $y' 'b'\\''c'")
    assert (proc.returncode, proc.stdout, proc.stderr) == (0, "Diagnoza zapisana dla AGP-900 (opcja A).\n", "")
    assert [r["path"] for r in srv.requests] == ["/api/supervisor/diagnoses"]
    assert srv.requests[0]["body"] == {"event_id": EID, "option": "A", "cause": "a `x` $y", "rationale": "b'c"}
    for bad in (f"diagnose {EID} A 'c'", "diagnose r-AGP-900-a1b2c3 A 'c' 'r'", f"diagnose {EID} D 'c' 'r'"):
        with _PostServer(200, {"status": "ok"}) as srv:
            bad_proc = _run_ap_answer(tmp_path, srv.base_url, bad)
        assert (bad_proc.returncode, srv.requests, "ap-answer diagnose" in bad_proc.stderr) == (2, [], True)


def test_e_gate_decision_diagnose_z2_allow_z1_deny() -> None:
    cmd = f"{ap_answer_path('/ws')} diagnose e-AGP-1-abcdef A 'a `x` $y' 'b'\\''c'"
    payload = {"toolCall": {"name": "run_command", "args": {"CommandLine": cmd}}}
    assert gate_decision(payload, "/ws", "Z2")["decision"] == "allow"
    assert gate_decision(payload, "/ws", "Z1")["decision"] == "deny"
