"""Testy `web/merge_gate_view.js` w `node` (AGP-239, Wyrocznia b).

Reguły panelu bramki scalenia są czyste, więc test ładuje plik przez `require` i porównuje wyniki z punktem 2
„Zachowania po zmianie” płotu AGP-239. Listy werdyktów, statusów bramek i powodów błędów pochodzą ze schematu
`contracts/pulse-api.schema.json` (`$defs/merge_gate_response`, `$defs/merge_gate_error_response`), nie z modułu.
Brak `node` ⇒ `pytest.skip` (pomiar powtarzany w Docker Appliance).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
VIEW_JS = ROOT / "web" / "merge_gate_view.js"
SCHEMA = ROOT / "contracts" / "pulse-api.schema.json"
NODE = shutil.which("node")
NODE_TIMEOUT_S = 30

pytestmark = pytest.mark.skipif(NODE is None, reason="brak node — pomiar AGP-239 powtórzyć w Docker Appliance")

DEFS = json.loads(SCHEMA.read_text(encoding="utf-8"))["$defs"]
VERDICTS = DEFS["merge_gate_response"]["properties"]["verdict"]["enum"]
ERROR_REASONS = DEFS["merge_gate_error_response"]["properties"]["reason"]["enum"]
EXPECTED_VERDICT_CLASS = {
    "off": "merge-gate-muted", "not_applicable": "merge-gate-muted", "missing": "merge-gate-warning",
    "queued": "merge-gate-progress", "running": "merge-gate-progress", "stale": "merge-gate-warning",
    "fail": "merge-gate-fail", "needs_confirmation": "merge-gate-warning", "pass": "merge-gate-pass",
    "confirmed": "merge-gate-pass",
}
HEAD = "1111111111111111111111111111111111111111"
MAIN = "2222222222222222222222222222222222222222"
XSS = '<img src=x onerror="window.__xss=1">'


def _gate(gate_id: str, status: str = "pass", duration_ms: int = 15, summary: str = "", log_tail: str = "") -> dict:
    return {"gate_id": gate_id, "sha": HEAD, "status": status, "exit_code": 0 if status == "pass" else 1,
            "duration_ms": duration_ms, "summary": summary, "log_tail": log_tail, "tool_versions": {}}


def _response(verdict: str, gates: list[dict] | None = None, **changes: Any) -> dict:
    response = {"status": "ok", "repo": "AgentPulse", "ticket": "AGP-239", "mode": "block", "verdict": verdict,
                "branch": "feat/AGP-239", "head": HEAD, "run_head": HEAD, "main_sha": MAIN, "tree_hash": "a" * 64,
                "summary": "", "started_at": None, "finished_at": None, "updated_at": None,
                "gates": gates or [], "fence_diff": "", "confirmation": None}
    response.update(changes)
    return response


def _run_node(script: str) -> Any:
    prelude = f"const MG = require({json.dumps(str(VIEW_JS))});\n"
    env = {**os.environ, "TZ": "UTC"}
    proc = subprocess.run([NODE, "-e", prelude + script], capture_output=True, text=True,
                          timeout=NODE_TIMEOUT_S, check=False, cwd=ROOT, env=env)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _call(function: str, *args: object) -> Any:
    encoded = ", ".join(json.dumps(a) for a in args)
    return _run_node(f"console.log(JSON.stringify(MG.{function}({encoded})));")


def _map(function: str, inputs: list[Any]) -> list[Any]:
    """Wywołuje `MG.<function>` dla każdego wejścia w jednym procesie `node`."""
    return _run_node(f"console.log(JSON.stringify({json.dumps(inputs)}.map(function (x) {{ return MG.{function}(x); }})));")


def test_every_contract_verdict_has_polish_label_and_class() -> None:
    assert set(VERDICTS) == set(EXPECTED_VERDICT_CLASS)
    views = _map("verdictView", VERDICTS)
    labels = [v["label"] for v in views]
    for verdict, view in zip(VERDICTS, views):
        assert view["cls"] == EXPECTED_VERDICT_CLASS[verdict], verdict
        assert view["label"] and view["label"] != verdict, f"{verdict}: brak polskiej etykiety"
    assert len(set(labels)) == len(labels), f"etykiety werdyktów się powtarzają: {labels}"


def test_should_poll_only_queued_and_running() -> None:
    assert dict(zip(VERDICTS, _map("shouldPoll", VERDICTS))) == {v: v in ("queued", "running") for v in VERDICTS}


def test_gate_rows_keep_order_with_time_and_tests_summary_visible() -> None:
    gates = [_gate("tests", "fail", 563_000, "passed=10, failed=2", "FAILED tests/test_a.py::test_x"),
             _gate("refs", "pass", 850, "OK"), _gate("range", "error", 12_300), _gate("main-drift", "unavailable")]
    rows = _call("gateRows", _response("fail", gates))
    assert [r["gateId"] for r in rows] == ["tests", "refs", "range", "main-drift"]
    assert [r["durationText"] for r in rows] == ["9 min 23 s", "850 ms", "12,3 s", "15 ms"]
    assert [r["isSummaryVisible"] for r in rows] == [True, False, False, False]
    assert [r["cls"] for r in rows] == ["merge-gate-fail", "merge-gate-pass", "merge-gate-fail", "merge-gate-warning"]
    assert rows[0]["summary"] == "passed=10, failed=2"
    assert rows[0]["logTail"] == "FAILED tests/test_a.py::test_x"


def test_server_text_passes_through_as_plain_text() -> None:
    rows = _call("gateRows", _response("fail", [_gate("tests", "fail", summary=XSS, log_tail=XSS)]))
    assert rows[0]["summary"] == XSS and rows[0]["logTail"] == XSS


def test_progress_counts_finished_gates_of_default_four() -> None:
    assert _run_node("console.log(JSON.stringify(MG.DEFAULT_GATE_COUNT));") == 4
    two = [_gate("refs"), _gate("main-drift")]
    assert _call("progress", _response("running", two)) == {"done": 2, "total": 4, "text": "2 z 4"}
    assert _call("progress", _response("queued")) == {"done": 0, "total": 4, "text": "0 z 4"}
    five = [_gate(f"g{i}") for i in range(5)]
    assert _call("progress", _response("running", five))["text"] == "5 z 5"
    others = [v for v in VERDICTS if v not in ("queued", "running")]
    assert _map("progress", [_response(v, two) for v in others]) == [None] * len(others)


@pytest.mark.parametrize(("verdict", "reason", "is_ok"), [
    ("fail", "123456789", False),
    ("fail", "   123456789   ", False),
    ("fail", "1234567890", True),
    ("fail", "", False),
    ("needs_confirmation", "", True),
    ("needs_confirmation", "krótki", True),
    ("pass", "powód dłuższy niż dziesięć", False),
    ("confirmed", "powód dłuższy niż dziesięć", False),
    ("running", "powód dłuższy niż dziesięć", False),
    ("off", "powód dłuższy niż dziesięć", False),
])
def test_confirm_reason_rules(verdict: str, reason: str, is_ok: bool) -> None:
    check = _call("confirmCheck", verdict, reason)
    assert check["ok"] is is_ok
    assert (check["message"] == "") is is_ok


def test_can_confirm_only_fail_and_needs_confirmation() -> None:
    assert dict(zip(VERDICTS, _map("canConfirm", VERDICTS))) == {
        v: v in ("fail", "needs_confirmation") for v in VERDICTS}


def test_nine_error_reasons_have_distinct_messages() -> None:
    assert len(ERROR_REASONS) == 9
    texts = _map("errorText", [{"status": "error", "reason": r, "message": "tekst serwera"} for r in ERROR_REASONS])
    for reason, text in zip(ERROR_REASONS, texts):
        assert text and text != "tekst serwera" and reason not in text, reason
    assert len(set(texts)) == len(texts)
    assert _call("errorText", {"status": "error", "reason": "inny", "message": "Wiadomość serwera"}, 500) == "Wiadomość serwera"
    assert _call("errorText", None, 502) == "HTTP 502"


def test_panel_view_off_is_one_line_without_actions() -> None:
    view = _call("panelView", _response("off", mode="off"))
    assert view["isOff"] is True and view["offText"] == "Bramka scalenia wyłączona dla tego repozytorium"
    assert view["showRun"] is False and view["showConfirm"] is False and view["gates"] == []


def test_panel_view_running_hides_run_and_shows_progress() -> None:
    view = _call("panelView", _response("running", [_gate("refs"), _gate("main-drift")], started_at=0))
    assert view["showRun"] is False and view["showConfirm"] is False
    assert view["progress"]["text"] == "2 z 4"
    assert view["timeText"] == "Rozpoczęto 1970-01-01 00:00:00"
    assert view["shaText"] == f"HEAD {HEAD[:7]} · main {MAIN[:7]}"


def test_panel_view_fail_and_needs_confirmation() -> None:
    fail = _call("panelView", _response("fail", [_gate("tests", "fail")], finished_at=60))
    assert fail["showRun"] is True and fail["showConfirm"] is True and fail["isReasonOptional"] is False
    assert fail["timeText"] == "Zakończono 1970-01-01 00:01:00" and fail["fenceDiff"] == ""
    needs = _call("panelView", _response("needs_confirmation", fence_diff="- `a`\n+ `b`"))
    assert needs["showConfirm"] is True and needs["isReasonOptional"] is True
    assert needs["fenceDiff"] == "- `a`\n+ `b`"


def test_panel_view_confirmed_shows_time_and_reason() -> None:
    confirmation = {"confirmed_at": 120, "reason": "Znany flaky test", "session_hash": "s", "tree_hash": "t"}
    view = _call("panelView", _response("confirmed", confirmation=confirmation))
    assert view["confirmationText"] == "Potwierdzono 1970-01-01 00:02:00 — powód: Znany flaky test"
    assert view["showConfirm"] is False and view["showRun"] is True


def test_gate_signoff_reason_detection() -> None:
    reasons = ["merge_gate_failed", "merge_gate_missing", "merge_gate_running", "git_locked", "", None]
    assert _map("isGateSignoffReason", reasons) == [True, True, True, False, False, False]
