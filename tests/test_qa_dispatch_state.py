"""Testy magazynu stanu nadzoru recenzji QA (src/qa_dispatch_state.py, AGP-092, D-16).

Wyrocznia: `updated_at` zmienia się tylko przy zmianie stanu, prób albo `reviewer_status` (ETag `/api/pulse`, AGP-064);
zapis jest atomowy (`.tmp` + `os.replace`); uszkodzony plik daje pusty stan, nie wyjątek.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.qa_dispatch_state import (
    ACTIVE_STATES, STATES, QADispatchStore, format_time, make_key, parse_time,
)


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 13, 12, 0, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> QADispatchStore:
    return QADispatchStore(tmp_path / "qa_dispatch.json", clock=clock)


def test_states_match_contract_enum() -> None:
    schema = json.loads((Path(__file__).resolve().parents[1] / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
    assert list(STATES) == schema["$defs"]["qa_dispatch"]["properties"]["state"]["enum"]
    assert set(ACTIVE_STATES) <= set(STATES)


def test_update_persists_under_repo_ticket_key_and_survives_reload(store: QADispatchStore, tmp_path: Path) -> None:
    store.update("Repo", "AGP-1", round=1, state="running", attempts=1, pane_id="w1:p2", terminal_id="t-9", agent_session="sess-9", tab_id="w1:t2")
    raw = json.loads((tmp_path / "qa_dispatch.json").read_text(encoding="utf-8"))
    assert list(raw) == [make_key("Repo", "AGP-1")] == ["Repo::AGP-1"]
    reloaded = QADispatchStore(tmp_path / "qa_dispatch.json")
    rec = reloaded.get("Repo", "AGP-1")
    assert rec is not None and rec["pane_id"] == "w1:p2" and rec["terminal_id"] == "t-9" and rec["agent_session"] == "sess-9" and rec["attempts"] == 1
    assert not list(tmp_path.glob("*.tmp")), "zapis atomowy nie zostawia pliku .tmp"


def test_updated_at_changes_only_with_state_attempts_or_reviewer_status(store: QADispatchStore, clock: Clock) -> None:
    first = store.update("R", "AGP-1", round=1, state="running", attempts=0, reviewer_status="working")
    clock.now += timedelta(seconds=30)
    same = store.update("R", "AGP-1", round=1, state="running", attempts=0, reviewer_status="working")
    assert same["updated_at"] == first["updated_at"], "powtórny poll bez zmiany nie rusza updated_at (ETag)"
    clock.now += timedelta(seconds=30)
    err_only = store.update("R", "AGP-1", last_error="coś")
    assert err_only["updated_at"] == first["updated_at"] and err_only["last_error"] == "coś"
    clock.now += timedelta(seconds=30)
    changed = store.update("R", "AGP-1", reviewer_status="blocked")
    assert changed["updated_at"] != first["updated_at"]
    assert parse_time(changed["updated_at"]) == clock.now


def test_no_write_when_nothing_changed(store: QADispatchStore, tmp_path: Path) -> None:
    store.update("R", "AGP-1", round=1, state="queued", attempts=0)
    path = tmp_path / "qa_dispatch.json"
    path.write_text(path.read_text(encoding="utf-8") + "# znacznik\n", encoding="utf-8")
    store.update("R", "AGP-1", round=1, state="queued", attempts=0)
    assert path.read_text(encoding="utf-8").endswith("# znacznik\n"), "brak zmiany treści ⇒ brak ponownego zapisu"
    store.update("R", "AGP-1", state="running")
    assert "# znacznik" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize("content", ["{nie json", "[1, 2]", ""])
def test_corrupt_file_gives_empty_state_and_warning(tmp_path: Path, content: str, caplog: pytest.LogCaptureFixture) -> None:
    path = tmp_path / "qa_dispatch.json"
    path.write_text(content, encoding="utf-8")
    with caplog.at_level("WARNING"):
        store = QADispatchStore(path)
    assert store.for_repo("R") == {}
    assert store.update("R", "AGP-1", round=1, state="queued")["state"] == "queued"


def test_for_repo_filters_and_delete(store: QADispatchStore) -> None:
    store.update("A", "AGP-1", round=1, state="queued")
    store.update("A", "AGP-2", round=1, state="running")
    store.update("B", "AGP-1", round=2, state="cooldown")
    assert set(store.for_repo("A")) == {"AGP-1", "AGP-2"}
    assert store.delete("A", "AGP-1") is True and store.delete("A", "AGP-1") is False
    assert store.get("A", "AGP-1") is None and store.get("B", "AGP-1") is not None


def test_unknown_field_is_rejected(store: QADispatchStore) -> None:
    with pytest.raises(ValueError):
        store.update("R", "AGP-1", bogus=1)


def test_time_helpers_roundtrip() -> None:
    moment = datetime(2026, 11, 13, 7, 39, 28, tzinfo=timezone.utc)
    assert format_time(moment) == "2026-11-13T07:39:28Z"
    assert parse_time(format_time(moment)) == moment
    assert parse_time("nie-data") is None and parse_time(None) is None


def test_agp109_nonce_persists_without_changing_updated_at(store: QADispatchStore, clock: Clock, tmp_path: Path) -> None:
    first = store.update("R", "AGP-1", round=1, state="starting", attempts=0, nonce="3fa91c07")
    clock.now += timedelta(seconds=30)
    cleared = store.update("R", "AGP-1", nonce=None)
    assert cleared["nonce"] is None and cleared["updated_at"] == first["updated_at"]
    clock.now += timedelta(seconds=30)
    updated = store.update("R", "AGP-1", nonce="deadbeef")
    assert updated["nonce"] == "deadbeef" and updated["updated_at"] == first["updated_at"]
    reloaded = QADispatchStore(tmp_path / "qa_dispatch.json").get("R", "AGP-1")
    assert reloaded is not None and reloaded["nonce"] == "deadbeef"


def test_agp100_fix_fields_persist_without_changing_updated_at_and_unknown_rejected(
    store: QADispatchStore, clock: Clock, tmp_path: Path
) -> None:
    first = store.update("R", "AGP-1", round=1, state="awaiting_fix", attempts=0)
    clock.now += timedelta(seconds=45)
    updated = store.update(
        "R",
        "AGP-1",
        fix_state="sending",
        fix_last="busy",
        fix_attempts=1,
        fix_retry_at="2026-11-13T12:05:00Z",
        fix_pane_id="w1:p3",
        fix_seq=7,
        fix_commit="a1b2c3d",
    )
    assert updated["updated_at"] == first["updated_at"]
    clock.now += timedelta(seconds=45)
    delivered = store.update("R", "AGP-1", fix_state="delivered", fix_last="delivered", fix_retry_at=None)
    assert delivered["updated_at"] == first["updated_at"]
    reloaded = QADispatchStore(tmp_path / "qa_dispatch.json").get("R", "AGP-1")
    assert reloaded is not None and reloaded["fix_state"] == "delivered" and reloaded["fix_commit"] == "a1b2c3d"
    with pytest.raises(ValueError):
        store.update("R", "AGP-1", fix_unknown="x")


def test_agp137_limit_wait_last_state_active_and_limit_fields_do_not_stamp(store: QADispatchStore, clock: Clock) -> None:
    assert STATES[-1] == "limit_wait" and "limit_wait" in ACTIVE_STATES
    first = store.update("R", "AGP-1", round=1, state="limit_wait", attempts=0)
    clock.now += timedelta(seconds=30)
    changed = store.update("R", "AGP-1", limit_until="2026-11-13T13:00:00Z", limit_resends=1)
    assert changed["updated_at"] == first["updated_at"]
    assert changed["limit_until"] == "2026-11-13T13:00:00Z" and changed["limit_resends"] == 1
