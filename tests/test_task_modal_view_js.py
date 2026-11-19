"""Testy `web/task_modal_view.js` w `node` (AGP-140, Wyrocznia a, c).

Reguła widoku okna zadania jest czysta, więc test ładuje plik przez `require` i porównuje wynik `taskModalView`
z tabelą z punktu 1 „Zachowania po zmianie” płotu AGP-140 oraz z enumem stanów kontraktu
(`contracts/pulse-api.schema.json`). Brak `node` ⇒ `pytest.skip` (pomiar powtarzany w Docker Appliance).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TASK_MODAL_VIEW = ROOT / "web" / "task_modal_view.js"
SCHEMA = ROOT / "contracts" / "pulse-api.schema.json"
NODE = shutil.which("node")
NODE_TIMEOUT_S = 30

pytestmark = pytest.mark.skipif(NODE is None, reason="brak node — pomiar AGP-140 powtórzyć w Docker Appliance")

FLAGS = ("launch", "planner", "relaunchCandidate", "qaPipeline", "closedBanner", "fencePreview")

# Tabela widoków z płotu AGP-140: stan ⇒ (signoff, zestaw flag ✓, note).
VIEW_TABLE = {
    "NEED_FENCE": ("hidden", {"planner"}, "need_fence"),
    "OPEN": ("hidden", {"planner"}, "need_fence"),
    "DRAFT": ("hidden", {"fencePreview"}, "draft"),
    "FENCED": ("hidden", {"launch", "fencePreview"}, "fenced"),
    "IN_PROGRESS": ("hidden", {"relaunchCandidate", "fencePreview"}, "in_progress"),
    "IN_VERIFICATION": ("hidden", {"qaPipeline", "fencePreview"}, "qa"),
    "QA_FAILED": ("hidden", {"relaunchCandidate", "qaPipeline", "fencePreview"}, "qa"),
    "READY_FOR_REVIEW": ("edit", {"fencePreview"}, "review"),
    "CLOSED": ("readonly", {"closedBanner"} | {"fencePreview"}, "closed"),
}
UNKNOWN_STATES = ("SOMETHING_NEW", "", None)


def _task_status_enum() -> list[str]:
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    tasks = schema["$defs"]["pulse_response"]["properties"]["repositories"]["items"]["properties"]["tasks"]
    return tasks["items"]["properties"]["status"]["enum"]


def _run_node(script: str) -> object:
    """Uruchamia `script` w node z `TMV` = `require(web/task_modal_view.js)`; wynik to JSON z `console.log`."""
    prelude = f"const TMV = require({json.dumps(str(TASK_MODAL_VIEW))});\n"
    proc = subprocess.run([NODE, "-e", prelude + script], capture_output=True, text=True,
                          timeout=NODE_TIMEOUT_S, check=False, cwd=ROOT)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _call(function: str, *args: object) -> object:
    encoded = ", ".join(json.dumps(a) for a in args)
    return _run_node(f"console.log(JSON.stringify(TMV.{function}({encoded})));")


def _views(tasks: list[dict]) -> list[dict]:
    return _run_node(f"console.log(JSON.stringify({json.dumps(tasks)}.map(t => TMV.taskModalView(t))));")


def test_module_exports_functions_without_globals() -> None:
    kinds = _run_node("console.log(JSON.stringify(Object.fromEntries(Object.entries(TMV).map(([k, v]) => [k, typeof v]))));")
    for name in ("taskModalView", "stateNotes", "relaunchConfirmText", "loadErrorText", "alreadyRunningText"):
        assert kinds[name] == "function", f"brak funkcji {name}"
    assert _run_node("console.log(JSON.stringify(typeof globalThis.TaskModalView));") == "undefined", "w node bez globali"


def test_file_declares_nothing_outside_iife() -> None:
    source = TASK_MODAL_VIEW.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S).strip()
    assert code.startswith("(function (root) {"), "plik zaczyna się od IIFE"
    assert code.endswith("})(typeof window !== 'undefined' ? window : null);"), "plik kończy się wywołaniem IIFE"
    assert not re.search(r"^(?:async\s+)?(?:function|const|let|var|class)\b", source, re.M)
    assert "document." not in source and "fetch(" not in source, "moduł bez DOM i bez sieci"


@pytest.mark.parametrize("status", sorted(VIEW_TABLE))
def test_view_table_row(status: str) -> None:
    signoff, flags, note = VIEW_TABLE[status]
    view = _call("taskModalView", {"ticket": "AGP-900", "status": status, "fence_committed": True})
    assert view["signoff"] == signoff, f"{status}: signoff"
    assert view["note"] == note, f"{status}: note"
    for flag in FLAGS:
        assert view[flag] is (flag in flags), f"{status}: {flag}"
    assert view["fenceChangedLocally"] is False


@pytest.mark.parametrize("status", UNKNOWN_STATES)
def test_unknown_state_is_preview_only(status: object) -> None:
    view = _call("taskModalView", {"ticket": "AGP-900", "status": status})
    assert view["signoff"] == "hidden" and view["note"] == "unknown"
    assert not any(view[flag] for flag in FLAGS), "nieznany stan bez akcji i bez sekcji"


def test_every_contract_state_has_known_view() -> None:
    states = _task_status_enum()
    assert set(states) <= set(VIEW_TABLE), f"stan kontraktu bez wiersza tabeli: {set(states) - set(VIEW_TABLE)}"
    views = _views([{"ticket": "AGP-900", "status": s} for s in states])
    for status, view in zip(states, views, strict=True):
        assert view["note"] != "unknown", f"{status}: stan kontraktu nieznany GUI"
    notes = _run_node(
        f"console.log(JSON.stringify({json.dumps(states)}.map(s => TMV.stateNotes({{ ticket: 'AGP-900', status: s }}, {{ qaNote: 'QA' }}))));"
    )
    assert len(notes) == len(states)


@pytest.mark.parametrize("status", sorted(VIEW_TABLE))
def test_fence_changed_locally_except_draft_and_closed(status: str) -> None:
    view = _call("taskModalView", {"ticket": "AGP-900", "status": status, "fence_committed": False})
    assert view["fenceChangedLocally"] is (status not in ("DRAFT", "CLOSED")), status
    missing = _call("taskModalView", {"ticket": "AGP-900", "status": status})
    assert missing["fenceChangedLocally"] is False, "brak pola ⇒ bez ostrzeżenia"


def test_fence_changed_note_follows_main_note() -> None:
    notes = _call("stateNotes", {"ticket": "AGP-900", "status": "FENCED", "fence_committed": False, "role": "ui-developer"}, {})
    assert [n["kind"] for n in notes] == ["info", "warning"]
    assert "ui-developer" in notes[0]["text"]
    assert notes[1]["text"].startswith("⚠️ Płot różni się od wersji w gałęzi bazowej albo jego stanu nie da się ustalić")
    assert _call("stateNotes", {"ticket": "AGP-900", "status": "DRAFT", "fence_committed": False}, {}) == [{
        "kind": "warning",
        "text": "✏️ Płot jest zapisany, ale nie zacommitowany w gałęzi bazowej — zadanie wystartuje po commicie Planisty.",
    }]


def test_state_notes_texts() -> None:
    assert _call("stateNotes", {"ticket": "AGP-900", "status": "CLOSED"}, {}) == [], "CLOSED — baner wystarcza"
    unknown = _call("stateNotes", {"ticket": "AGP-900", "status": "ZOMBIE"}, {})
    assert unknown == [{"kind": "warning", "text": "Stan ZOMBIE nie jest znany tej wersji GUI — tylko podgląd."}]
    need = _call("stateNotes", {"ticket": "AGP-900", "status": "NEED_FENCE"}, {})
    assert need[0]["text"] == "⏳ Zadanie wymaga zaplanowania płotu w docs/tasks/AGP-900.md."
    qa_failed = _call("stateNotes", {"ticket": "AGP-900", "status": "QA_FAILED"}, {"qaNote": "nota QA"})
    assert qa_failed == [{"kind": "warning", "text": "nota QA"}]
    assert _call("stateNotes", {"ticket": "AGP-900", "status": "IN_VERIFICATION"}, {"qaNote": "nota"})[0]["kind"] == "info"


def test_fenced_note_blocked_then_conflict_then_ready() -> None:
    blocked = {"ticket": "AGP-900", "status": "FENCED", "is_blocked": True, "blocked_by": ["AGP-1", "X-2"],
               "blocked_by_repo": {"X-2": "inne"}}
    note = _call("stateNotes", blocked, {"conflictTitle": "kolizja"})[0]
    assert note == {"kind": "warning", "text": "🔒 Zadanie jest zablokowane przez niezamknięte zadania: AGP-1, X-2 (inne). "
                                               "Wymagane wcześniejsze zamknięcie poprzedników."}
    conflict = _call("stateNotes", {"ticket": "AGP-900", "status": "FENCED"}, {"conflictTitle": "kolizja"})[0]
    assert conflict == {"kind": "warning", "text": "⚠️ kolizja"}


def test_relaunch_confirm_text_by_state() -> None:
    qa_failed = _call("relaunchConfirmText", {"ticket": "AGP-900", "status": "QA_FAILED"})
    assert qa_failed == ("Zadanie AGP-900 jest odrzucone przez QA, a karta nie ma agenta wykonawczego. Uruchomić wykonawcę "
                         "ponownie w tym samym worktree? Zlecenie poprawki dostarczy nadzór QA, jeśli czeka na poprawkę "
                         "(stan nadzoru w oknie).")
    in_progress = _call("relaunchConfirmText", {"ticket": "AGP-900", "status": "IN_PROGRESS"})
    assert in_progress == "Karta zadania AGP-900 nie ma działającego agenta. Uruchomić agenta ponownie w tym samym worktree?"


def test_load_error_and_already_running_texts() -> None:
    assert _call("loadErrorText", "HTTP 500") == "Nie udało się wczytać szczegółów zadania (HTTP 500) — zamknij okno i spróbuj ponownie."
    assert _call("alreadyRunningText", "AGP-900") == "✓ Agent AGP-900 już działa — przełączono na jego kartę"
