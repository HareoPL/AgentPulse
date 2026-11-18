"""Testy `web/qa_pipeline.js` w `node` (AGP-052, Wyrocznia a–c2).

Funkcje prezentacji potoku ról są czyste, więc test ładuje plik przez `require` i porównuje wyniki
z enumami kontraktu (`contracts/pulse-api.schema.json`): status zadania, `$defs/qa_dispatch.state`
i powody `409` z `$defs/task_verify_rejected`. Brak `node` ⇒ `pytest.skip` (pomiar powtarzany w Docker Appliance).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
QA_PIPELINE = ROOT / "web" / "qa_pipeline.js"
SCHEMA = ROOT / "contracts" / "pulse-api.schema.json"
NODE = shutil.which("node")
NODE_TIMEOUT_S = 30

pytestmark = pytest.mark.skipif(NODE is None, reason="brak node — pomiar AGP-052 powtórzyć w Docker Appliance")

VERIFY_VISIBLE_STATES = {None: (False, "🔍 Uruchom weryfikację QA"), "cooldown": (False, "🔍 Uruchom weryfikację QA"),
                         "exhausted": (True, "🔁 Wznów weryfikację QA"), "config_error": (True, "🔁 Wznów weryfikację QA")}


def _schema() -> dict:
    return json.loads(SCHEMA.read_text(encoding="utf-8"))


def _task_status_enum() -> list[str]:
    tasks = _schema()["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]
    return tasks["items"]["properties"]["status"]["enum"]


def _qa_states() -> list[str]:
    return _schema()["$defs"]["qa_dispatch"]["properties"]["state"]["enum"]


def _qa(state: str, **extra) -> dict:
    base = {"state": state, "round": 1, "attempts": 3, "max_attempts": 3, "reviewer_status": None,
            "last_error": "agent_not_found <b>", "next_retry_at": "2026-11-13T14:05:00+00:00",
            "started_at": None, "updated_at": "2026-11-13T14:00:00+00:00"}
    base.update(extra)
    return base


def _run_node(script: str) -> object:
    """Uruchamia `script` w node z `QP` = `require(web/qa_pipeline.js)`; wynik to JSON z `console.log`."""
    prelude = f"const QP = require({json.dumps(str(QA_PIPELINE))});\n"
    proc = subprocess.run([NODE, "-e", prelude + script], capture_output=True, text=True,
                          timeout=NODE_TIMEOUT_S, check=False, cwd=ROOT)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _call(function: str, *args: object) -> object:
    encoded = ", ".join(json.dumps(a) for a in args)
    return _run_node(f"console.log(JSON.stringify(QP.{function}({encoded})));")


# (c2) moduł i brak deklaracji poza IIFE
def test_c2_require_returns_object_with_functions() -> None:
    kinds = _run_node("console.log(JSON.stringify(Object.fromEntries(Object.entries(QP).map(([k, v]) => [k, typeof v]))));")
    for name in ("taskStatusPresentation", "qaDispatchText", "verifyButtonState", "verifyTask", "pipelineStages"):
        assert kinds[name] == "function", f"brak funkcji {name}"
    assert _run_node("console.log(JSON.stringify(typeof globalThis.QaPipeline));") == "undefined", "w node bez globali"


def test_c2_file_declares_nothing_outside_iife() -> None:
    source = QA_PIPELINE.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S).strip()
    assert code.startswith("(function (root) {"), "plik zaczyna się od IIFE"
    assert code.endswith("})(typeof window !== 'undefined' ? window : null);"), "plik kończy się wywołaniem IIFE"
    assert not re.search(r"^(?:async\s+)?(?:function|const|let|var|class)\b", source, re.M)


# (a) etykiety i akcje każdego stanu
@pytest.mark.parametrize("status", _task_status_enum())
def test_a_every_contract_status_has_label_class_and_action(status: str) -> None:
    result = _call("taskStatusPresentation", {"status": status, "verification_round": 1})
    assert result["label"] and result["pillClass"].startswith("pill-") and result["pillClass"] != "pill-unknown"
    is_plan = "Zaplanuj płot" in result["action"]["label"]
    assert is_plan == (status in ("NEED_FENCE", "OPEN")), f"{status}: „Zaplanuj płot” tylko dla NEED_FENCE/OPEN"


def test_a_in_verification_round_label() -> None:
    result = _call("taskStatusPresentation", {"status": "IN_VERIFICATION", "verification_round": 1})
    assert "W WERYFIKACJI QA" in result["label"] and "1/2" in result["label"]
    assert result["pillClass"] == "pill-verification"


def test_a_qa_failed_round_two_escalates() -> None:
    round_two = _call("taskStatusPresentation", {"status": "QA_FAILED", "verification_round": 2})
    assert "ODRZUCONE PRZEZ QA" in round_two["label"] and "2/2" in round_two["label"] and "eskalacja" in round_two["label"]
    assert round_two["pillClass"] == "pill-qa-failed"
    assert "eskalacja" not in _call("taskStatusPresentation", {"status": "QA_FAILED", "verification_round": 1})["label"]


@pytest.mark.parametrize("status", ["WAITING_FOR_GODOT", "", None])
def test_a_unknown_status_never_offers_planner(status: object) -> None:
    result = _call("taskStatusPresentation", {"status": status})
    assert result["pillClass"] == "pill-unknown"
    assert result["label"].startswith("❔")
    assert "Zaplanuj" not in result["action"]["label"] and "Szczegóły" in result["action"]["label"]


# (b) stan nadzoru
@pytest.mark.parametrize("status", ["IN_VERIFICATION", "QA_FAILED"])
def test_b_label_without_round_has_no_undefined(status: str) -> None:
    label = _call("taskStatusPresentation", {"status": status})["label"]
    assert "undefined" not in label and "runda" not in label and "null" not in label


@pytest.mark.parametrize("state", _qa_states())
def test_b_dispatch_text_for_every_state(state: str) -> None:
    text = _call("qaDispatchText", _qa(state))
    assert isinstance(text, str) and text.strip() and "undefined" not in text


def test_b_dispatch_text_null_reviewer_not_started() -> None:
    assert _call("qaDispatchText", None) == "recenzent nie został uruchomiony"


def test_b_exhausted_contains_attempts_and_last_error() -> None:
    text = _call("qaDispatchText", _qa("exhausted", attempts=3, max_attempts=3, last_error="agent_not_found"))
    assert "3/3" in text and "agent_not_found" in text


def test_b_cooldown_shows_retry_clock() -> None:
    assert re.search(r"ponowienie po \d{2}:\d{2}", _call("qaDispatchText", _qa("cooldown")))


@pytest.mark.parametrize(
    ("reviewer_status", "expected"),
    [("working", "recenzent pracuje"), (None, "recenzent pracuje"), ("blocked", "Centrum Decyzji")],
)
def test_b_running_reflects_reviewer_status(reviewer_status: object, expected: str) -> None:
    assert expected in _call("qaDispatchText", _qa("running", reviewer_status=reviewer_status))


def test_b_awaiting_fix_text() -> None:
    assert _call("qaDispatchText", _qa("awaiting_fix")) == "czeka na poprawkę wykonawcy"


# (c) przycisk weryfikacji dla wszystkich par (status, qa_dispatch.state ∪ null)
@pytest.mark.parametrize("state", [None, *_qa_states()])
@pytest.mark.parametrize("status", _task_status_enum())
def test_c_verify_button_state_matrix(status: str, state: object) -> None:
    task = {"status": status, "ticket": "AGP-900", "qa_dispatch": None if state is None else _qa(state)}
    result = _call("verifyButtonState", task)
    expected = VERIFY_VISIBLE_STATES.get(state) if status == "IN_VERIFICATION" else None
    if expected is None:
        assert result == {"visible": False, "label": "", "force": False}
    else:
        force, label = expected
        assert result == {"visible": True, "label": label, "force": force}


def test_c_pipeline_stage_marks_reviewer_in_verification() -> None:
    stages = _call("pipelineStages", {"status": "IN_VERIFICATION", "primary_role": "ui-developer",
                                      "verifier_role": "contract-fence-reviewer"})
    assert [s["role"] for s in stages] == ["ui-developer", "contract-fence-reviewer", "Właściciel"]
    assert [s["current"] for s in stages] == [False, True, False]


def test_c_modal_note_qa_failed_round_one_asks_executor_for_fix() -> None:
    note = _call("modalStageNote", {"status": "QA_FAILED", "verification_round": 1})
    assert "wykonawca poprawia i ponownie oznacza `Etap: implementacja-gotowa`" in note


# verifyTask: 202 / 409 / błąd sieci (fetch podstawiony w node)
def _verify_with_fetch(fetch_js: str) -> dict:
    script = (
        "const calls = [];\n"
        f"globalThis.fetch = async (url, opts) => {{ calls.push({{ url, opts }}); {fetch_js} }};\n"
        "QP.verifyTask('repo a', 'AGP-900', true).then(r => console.log(JSON.stringify({ r, calls })));\n"
    )
    return _run_node(script)


def test_verify_task_202_accepted_posts_force() -> None:
    out = _verify_with_fetch("return { status: 202, json: async () => ({ status: 'accepted', ticket: 'AGP-900', state: 'queued', attempt: 1 }) };")
    assert out["r"]["ok"] is True and out["r"]["kind"] == "success" and "Weryfikacja QA przyjęta" in out["r"]["message"]
    call = out["calls"][0]
    assert call["url"] == "/api/tasks/repo%20a/AGP-900/verify"
    assert call["opts"]["method"] == "POST" and json.loads(call["opts"]["body"]) == {"force": True}


def test_verify_task_409_message_and_reason() -> None:
    out = _verify_with_fetch(
        "return { status: 409, json: async () => ({ status: 'rejected', ticket: 'AGP-900', reason: 'already_running',"
        " state: 'running', message: 'Recenzja już trwa' }) };"
    )
    assert out["r"]["ok"] is False and "already_running" in out["r"]["message"] and "Recenzja już trwa" in out["r"]["message"]


def test_verify_task_network_error() -> None:
    out = _verify_with_fetch("throw new Error('ECONNREFUSED');")
    assert out["r"]["ok"] is False and out["r"]["kind"] == "error" and "ECONNREFUSED" in out["r"]["message"]


def test_agp139_draft_status_presentation() -> None:
    """AGP-139: stan `DRAFT` ma etykietę z „SZKIC”, klasę `pill-draft` i akcję „Szczegóły”."""
    result = _call("taskStatusPresentation", {"status": "DRAFT"})
    assert "SZKIC" in result["label"]
    assert result["pillClass"] == "pill-draft"
    assert "Szczegóły" in result["action"]["label"]
    assert result["action"]["kind"] == "details"


def test_agp137_limit_wait_text_with_reset_clock() -> None:
    text = _call("qaDispatchText", _qa("limit_wait", next_retry_at="2026-11-18T16:20:00+00:00"))
    assert re.fullmatch(r"limit konta recenzenta — wznowienie po \d{2}:\d{2} \(ta sama karta\)", text)


def test_agp137_limit_wait_text_without_time() -> None:
    assert _call("qaDispatchText", _qa("limit_wait", next_retry_at=None)) == "limit konta recenzenta — wznowienie po resecie limitu"


def test_agp137_limit_wait_hides_verify_button() -> None:
    task = {"status": "IN_VERIFICATION", "ticket": "AGP-900", "qa_dispatch": _qa("limit_wait")}
    assert _call("verifyButtonState", task) == {"visible": False, "label": "", "force": False}
