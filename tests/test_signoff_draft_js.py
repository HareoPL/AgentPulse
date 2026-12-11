"""Testy `web/signoff_draft.js` w `node` (AGP-212, Wyrocznia a).

Reguły szkicu odbioru są czyste, więc test ładuje plik przez `require` i porównuje wyniki z punktem 1
„Zachowania po zmianie” płotu AGP-212 oraz z polami `$defs.signoff_draft_response` z `contracts/pulse-api.schema.json`.
Brak `node` ⇒ `pytest.skip` (pomiar powtarzany w Docker Appliance).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIGNOFF_DRAFT = ROOT / "web" / "signoff_draft.js"
CONTRACT = ROOT / "contracts" / "pulse-api.schema.json"
NODE = shutil.which("node")
NODE_TIMEOUT_S = 30

pytestmark = pytest.mark.skipif(NODE is None, reason="brak node — pomiar AGP-212 powtórzyć w Docker Appliance")

KEYS = ["zmieniono", "zmierzono", "nie_uruchomiono", "co_by_to_obaliło"]
NESTED_LIST = "- punkt\n  - zagnieżdżony\n    - głębiej"
DRAFT = {"zmieniono": "Z1", "zmierzono": "Z2", "nie_uruchomiono": "Z3", "co_by_to_obaliło": "Z4"}
LABELS = {"zmieniono": "1. Co zmieniono", "zmierzono": "2. Co zmierzono", "nie_uruchomiono": "3. Czego nie uruchomiono",
          "co_by_to_obaliło": "4. Co by to obaliło"}
FETCH_ERROR = "Nie udało się pobrać szkicu: "


def _run_node(script: str) -> object:
    prelude = f"const SD = require({json.dumps(str(SIGNOFF_DRAFT))});\n"
    proc = subprocess.run([NODE, "-e", prelude + script], capture_output=True, text=True,
                          timeout=NODE_TIMEOUT_S, check=False, cwd=ROOT)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _call(function: str, *args: object) -> object:
    encoded = ", ".join(json.dumps(a) for a in args)
    return _run_node(f"console.log(JSON.stringify(SD.{function}({encoded})));")


def _plan(current: dict, draft: dict = DRAFT) -> dict:
    return _call("planInsert", current, draft)  # type: ignore[return-value]


def _availability(response: object, error: object = None) -> dict:
    return _call("draftAvailability", response, error)  # type: ignore[return-value]


def _ok_response(**changes: object) -> dict:
    response = {"status": "ok", "ticket": "AGP-001", "source": "agentpulse", "available": True, "reason": None,
                "verdict_stale": False, "draft": DRAFT, "draft_stale": None, "facts_draft": None}
    response.update(changes)
    return response


def test_module_exports_functions_without_globals() -> None:
    kinds = _run_node("console.log(JSON.stringify(Object.fromEntries(Object.entries(SD).map(([k, v]) => [k, typeof v]))));")
    for name in ("planInsert", "draftAvailability", "labelText", "overwriteWarning"):
        assert kinds[name] == "function", f"brak funkcji {name}"  # type: ignore[index]
    assert _run_node("console.log(JSON.stringify(typeof globalThis.SignoffDraft));") == "undefined", "w node bez globali"


def test_file_declares_nothing_outside_iife_and_touches_no_dom() -> None:
    source = SIGNOFF_DRAFT.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S).strip()
    assert code.startswith("(function (root) {"), "plik zaczyna się od IIFE"
    assert code.endswith("})(typeof window !== 'undefined' ? window : null);"), "plik kończy się wywołaniem IIFE"
    assert not re.search(r"^(?:async\s+)?(?:function|const|let|var|class)\b", source, re.M)
    assert "document." not in source and "fetch(" not in source, "moduł bez DOM i bez sieci"


def test_field_keys_match_contract_draft_fields() -> None:
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    draft_schema = contract["$defs"]["signoff_draft_response"]["properties"]["draft"]
    assert draft_schema["required"] == KEYS
    assert list(draft_schema["properties"]) == KEYS
    assert _run_node("console.log(JSON.stringify(SD.FIELD_KEYS));") == KEYS


def test_plan_insert_fills_empty_and_whitespace_fields_without_previous() -> None:
    plan = _plan({"zmieniono": "", "zmierzono": "  \n\t", "nie_uruchomiono": "", "co_by_to_obaliło": "   "})
    assert plan == {"values": DRAFT, "filled": KEYS, "overwritten": [], "previous": {}}


def test_plan_insert_treats_missing_current_keys_as_empty() -> None:
    plan = _plan({})
    assert plan["filled"] == KEYS and plan["overwritten"] == [] and plan["previous"] == {}


def test_plan_insert_overwrites_other_text_and_keeps_previous() -> None:
    plan = _plan({"zmieniono": "moje", "zmierzono": "", "nie_uruchomiono": NESTED_LIST, "co_by_to_obaliło": "Z4"})
    assert plan["values"] == DRAFT
    assert plan["overwritten"] == ["zmieniono", "nie_uruchomiono"]
    assert plan["previous"] == {"zmieniono": "moje", "nie_uruchomiono": NESTED_LIST}
    assert plan["filled"] == ["zmierzono"]


def test_plan_insert_leaves_field_with_the_same_text_untouched() -> None:
    plan = _plan(DRAFT)
    assert plan == {"values": DRAFT, "filled": [], "overwritten": [], "previous": {}}


def test_availability_enabled_for_available_draft() -> None:
    assert _availability(_ok_response()) == {"enabled": True, "reason": "", "stale": False}


@pytest.mark.parametrize(("verdict_stale", "expected"), [(True, True), (False, False), (None, False)])
def test_availability_stale_follows_verdict_stale(verdict_stale: object, expected: bool) -> None:
    result = _availability(_ok_response(verdict_stale=verdict_stale))
    assert result == {"enabled": True, "reason": "", "stale": expected}


def test_availability_unavailable_draft_gives_reason() -> None:
    reason = "brak commitów implementacji na gałęzi zadania"
    response = _ok_response(available=False, reason=reason, draft=None, verdict_stale=None)
    assert _availability(response) == {"enabled": False, "reason": f"Brak szkicu: {reason}", "stale": False}


def test_availability_available_flag_false_blocks_even_with_draft_object() -> None:
    result = _availability(_ok_response(available=False, reason="powód testowy"))
    assert result["enabled"] is False and result["reason"] == "Brak szkicu: powód testowy"


def test_availability_null_draft_blocks_even_when_available_is_true() -> None:
    result = _availability(_ok_response(draft=None, reason="pusty szkic"))
    assert result["enabled"] is False and result["reason"] == "Brak szkicu: pusty szkic"


def test_availability_stale_is_false_when_draft_is_disabled() -> None:
    result = _availability(_ok_response(available=False, reason="x", draft=None, verdict_stale=True))
    assert result["stale"] is False


def test_availability_transport_error_and_http_without_json() -> None:
    assert _availability(None, "HTTP 500") == {"enabled": False, "reason": FETCH_ERROR + "HTTP 500", "stale": False}
    assert _availability(None, {"message": "Failed to fetch"})["reason"] == FETCH_ERROR + "Failed to fetch"


def test_availability_error_status_response_uses_message() -> None:
    response = {"status": "error", "message": "Nieznane repozytorium: Brak"}
    assert _availability(response) == {"enabled": False, "reason": FETCH_ERROR + "Nieznane repozytorium: Brak", "stale": False}


def test_availability_response_without_message_has_fallback_reason() -> None:
    assert _availability({"status": "error"})["reason"] == FETCH_ERROR + "nieznany błąd"


def test_label_text_for_agentpulse_and_other_source() -> None:
    assert _call("labelText", "agentpulse") == "Szkic — AgentPulse (fakty gałęzi), przejrzyj"
    assert _call("labelText", "zarzadca") == "Szkic — zarzadca, przejrzyj"
    assert _call("labelText", None) == "Szkic — nieznane źródło, przejrzyj"


def test_overwrite_warning_lists_field_names() -> None:
    text = _call("overwriteWarning", ["zmieniono", "co_by_to_obaliło"], LABELS)
    assert text == "Szkic nadpisał pola: 1. Co zmieniono, 4. Co by to obaliło. „Cofnij” przywraca ich poprzedni tekst."


def test_overwrite_warning_empty_list_gives_empty_text() -> None:
    assert _call("overwriteWarning", [], LABELS) == ""
    assert _call("overwriteWarning", None, LABELS) == ""


def test_checking_text_and_stale_note_match_the_fence() -> None:
    assert _run_node("console.log(JSON.stringify(SD.CHECKING_TEXT));") == "Sprawdzam szkic odbioru…"
    assert _run_node("console.log(JSON.stringify(SD.STALE_NOTE));") == (
        "Werdykt QA w szkicu jest nieaktualny: Recenzja-HEAD różni się od ostatniego commitu implementacji.")


def test_label_text_for_supervisor_source_agp180() -> None:
    assert _call("labelText", "supervisor") == "Szkic — Zarządca (przegląd po QA PASS), przejrzyj"
    assert _run_node("console.log(JSON.stringify(SD.SUPERVISOR_STALE_NOTE));") == (
        "Szkic Zarządcy dotyczy starszego commitu niż bieżący HEAD gałęzi zadania — przejrzyj albo wstaw szkic z faktów.")


@pytest.mark.parametrize(("changes", "expected"), [
    ({"source": "supervisor", "draft_stale": True, "facts_draft": {"zmieniono": "F"}},
     {"draftStale": True, "factsDraft": {"zmieniono": "F"}}),
    ({"source": "supervisor", "draft_stale": True, "facts_draft": None}, {"draftStale": True, "factsDraft": None}),
    ({"source": "supervisor", "draft_stale": False, "facts_draft": {"zmieniono": "F"}},
     {"draftStale": False, "factsDraft": None}),
    ({"source": "supervisor"}, {"draftStale": False, "factsDraft": None}),
    ({"source": "agentpulse", "draft_stale": True, "facts_draft": {"zmieniono": "F"}},
     {"draftStale": False, "factsDraft": None}),
])
def test_supervisor_draft_view_follows_draft_stale_agp180(changes: dict, expected: dict) -> None:
    assert _call("supervisorDraftView", _ok_response(**changes)) == expected
    assert _call("supervisorDraftView", None) == {"draftStale": False, "factsDraft": None}
