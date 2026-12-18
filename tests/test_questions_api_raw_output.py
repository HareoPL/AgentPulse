"""`GET /api/herdr/questions` bez pola `raw_output` w żadnej z czterech sekcji pytań (AGP-238, D2).

Wyrocznia: specyfikacja D2 w `docs/tasks/AGP-238.md` i kontrakt `contracts/pulse-api.json` 1.53.0 — surowy ekran
workera zostaje w magazynie SQLite, a elementy pytań w odpowiedzi API go nie przenoszą.
"""
from __future__ import annotations

import json
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from src.question_buffer import QuestionBuffer, get_question_buffer, reset_global_question_buffer
from src.question_store import (
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_PENDING_SUPERVISOR,
    STATE_RESOLVED_BY_SUPERVISOR,
    STATE_SUPERVISOR_ANSWERING,
)
from src.server import create_server

RAW_SCREEN = "X" * 10_000
QUESTION = "Którą opcję wybrać?\n1. Pierwsza\n2. Druga"
SECTIONS = ("pending_human", "pending_supervisor", "resolved_by_planner", "resolved_by_supervisor")


def _fill_all_sections(buf: QuestionBuffer) -> None:
    """Po jednym pytaniu z `raw_output` 10 000 znaków w każdej z czterech sekcji odpowiedzi."""
    buf.add_or_update("AGP-901", "AGP-901", QUESTION, raw_output=RAW_SCREEN, initial_state=STATE_PENDING_HUMAN)
    buf.add_or_update("AGP-902", "AGP-902", QUESTION, raw_output=RAW_SCREEN, initial_state=STATE_PENDING_SUPERVISOR)
    planner = buf.add_or_update("AGP-903", "AGP-903", QUESTION, raw_output=RAW_SCREEN, initial_state=STATE_PENDING_PLANNER)
    assert buf.mark_resolved_by_planner(planner.id, "1")
    sup = buf.add_or_update("AGP-904", "AGP-904", QUESTION, raw_output=RAW_SCREEN, initial_state=STATE_SUPERVISOR_ANSWERING)
    assert buf.record_supervisor_outcome(sup.id, STATE_SUPERVISOR_ANSWERING, STATE_RESOLVED_BY_SUPERVISOR, None)


@pytest.fixture
def server_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[str]:
    monkeypatch.setattr("src.server.is_herdr_available", lambda: False)
    reset_global_question_buffer()
    db_file = tmp_path / "questions.db"
    _fill_all_sections(get_question_buffer(db_path=db_file))
    web_dir = tmp_path / "web"
    web_dir.mkdir()
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=web_dir, repo_root=tmp_path)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        reset_global_question_buffer()


def _section_items(payload: dict[str, Any], section: str) -> list[dict[str, Any]]:
    value = payload[section]
    if isinstance(value, dict):
        return [item for items in value.values() for item in items]
    return list(value)


def test_questions_api_items_have_no_raw_output(server_url: str) -> None:
    with urllib.request.urlopen(f"{server_url}/api/herdr/questions", timeout=3.0) as resp:
        payload = json.loads(resp.read().decode("utf-8"))

    assert payload["status"] == "ok"
    for section in SECTIONS:
        items = _section_items(payload, section)
        assert len(items) == 1, section
        item = items[0]
        assert "raw_output" not in item, section
        assert item["question"] == QUESTION
        assert item["choices"] == [{"number": "1", "label": "Pierwsza"}, {"number": "2", "label": "Druga"}]
        assert item["yes_no"] is False


def test_store_keeps_full_raw_output_behind_api(server_url: str) -> None:
    store = get_question_buffer().store
    for ticket in ("AGP-901", "AGP-902", "AGP-903", "AGP-904"):
        stored = [q for q in store.list_questions() if q.ticket == ticket]
        assert [q.raw_output for q in stored] == [RAW_SCREEN]
