"""Testy AGP-048 (Wyrocznia b): domena skrzynki `src/domain/supervisor_inbox.py`, `GET /api/supervisor/inbox`,
`ap-read inbox` i pola `pending_supervisor` w `GET /api/herdr/questions`.

Wyrocznia: płot `docs/tasks/AGP-048.md` („Zachowanie po zmianie” pkt 1–5), pomiar DZ-43 (stany karty `idle` / `done`),
`MAX_OUTPUT_CHARS` z `src/domain/supervisor_views.py` oraz lokalna atrapa serwera HTTP z `tests/test_ap_read.py`.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import pytest

from src.api import ap_read
from src.api.supervisor import routes
from src.domain import supervisor_inbox as inbox
from src.domain.supervisor_session import (
    INBOX_READ_ENDPOINTS,
    READ_ENDPOINTS,
    InvalidReadCommandError,
    format_read_usage,
    resolve_read_command,
)
from src.domain.supervisor_views import MAX_OUTPUT_CHARS
from src.question_buffer import QuestionBuffer
from src.question_store import (
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_PENDING_SUPERVISOR,
)
from tests.test_ap_read import FAKE_BEARER, _json_bytes, _prepare_ws_with_bearer, _RouteServer

SUPERVISOR_SRC = Path(inbox.__file__).read_text(encoding="utf-8")


def _buffer_with(states: list[tuple[str, str, str]]) -> QuestionBuffer:
    """Bufor w pamięci z pytaniami `(ticket, pytanie, stan)`, `created_at` rosnące w kolejności listy (od końca)."""
    buf = QuestionBuffer()
    for idx, (ticket, question, state) in enumerate(states):
        item = buf.add_or_update(ticket, ticket, question, initial_state=state)
        item.created_at = 1_000_000.0 - 10.0 * (len(states) - idx)
    return buf


# --- domena ----------------------------------------------------------------------------------------------------


def test_b_domain_module_imports_no_src_module() -> None:
    imported = {
        node.module for node in ast.walk(ast.parse(SUPERVISOR_SRC))
        if isinstance(node, ast.ImportFrom) and node.module
    } | {
        alias.name for node in ast.walk(ast.parse(SUPERVISOR_SRC)) if isinstance(node, ast.Import) for alias in node.names
    }
    assert not any(name.startswith("src") for name in imported), imported


@pytest.mark.parametrize(("value", "expected"), [(None, "Z1"), ("Z1", "Z1"), ("Z2", "Z2"), ("z2", "Z1"), (2, "Z1")])
def test_b_normalize_level(value: Any, expected: str) -> None:
    assert inbox.normalize_level(value) == expected


@pytest.mark.parametrize(("body", "is_error"), [
    ({}, False), ({"supervisor_level": "Z1"}, False), ({"supervisor_level": "Z2"}, False),
    ({"supervisor_level": "Z3"}, True), ({"supervisor_level": None}, True), ({"supervisor_level": ["Z2"]}, True),
])
def test_b_validate_level_update(body: dict[str, Any], is_error: bool) -> None:
    assert (inbox.validate_level_update(body) is not None) is is_error


def test_b_routing_decision() -> None:
    assert inbox.routes_to_supervisor("Z2", True) is True
    assert inbox.routes_to_supervisor("Z2", False) is False
    assert inbox.routes_to_supervisor("Z1", True) is False


@pytest.mark.parametrize(("level", "present", "age", "expected"), [
    ("Z2", True, 0.0, None),
    ("Z2", True, 299.0, None),
    ("Z2", True, 300.0, "timeout"),
    ("Z2", False, 0.0, "no_supervisor"),
    ("Z1", True, 0.0, "level_z1"),
    ("Z1", False, 500.0, "level_z1"),
])
def test_b_fallback_reason(level: str, present: bool, age: float, expected: str | None) -> None:
    assert inbox.fallback_reason(level, present, age) == expected


@pytest.mark.parametrize(("status", "last", "now", "count", "expected"), [
    ("idle", None, 0.0, 1, True),
    ("done", None, 0.0, 1, True),
    ("working", None, 0.0, 1, False),
    ("blocked", None, 0.0, 1, False),
    ("unknown", None, 0.0, 1, False),
    ("idle", None, 0.0, 0, False),
    ("idle", 100.0, 129.0, 1, False),
    ("idle", 100.0, 130.0, 1, True),
])
def test_b_should_wake(status: str, last: float | None, now: float, count: int, expected: bool) -> None:
    assert inbox.should_wake("Z2", status, count, last, now) is expected
    assert inbox.should_wake("Z1", status, count, last, now) is False


def test_b_wake_line_and_agent_parsing() -> None:
    assert inbox.wake_line(3, "/ws/AgentPulse/scripts/ap-read") == (
        "📥 3 nowych zdarzeń — sprawdź: /ws/AgentPulse/scripts/ap-read inbox"
    )
    ok = {"result": {"agent": {"agent": "Claude", "agent_status": "DONE"}}}
    assert inbox.parse_agent_info(ok) == ("claude", "done")
    assert inbox.parse_agent_info({"result": {"agent": {"status": "idle"}}}) == (None, "idle")
    assert inbox.parse_agent_info(None) == (None, "unknown")
    assert inbox.parse_agent_info({"error": {"code": "not_found"}}) == (None, "unknown")


def test_b_select_single_tab_pane() -> None:
    snap = {"panes": [{"pane_id": "p1", "tab_id": "t1"}, {"pane_id": "p2", "tab_id": "t2"}, {"pane_id": "p3", "tab_id": "t2"}]}
    assert inbox.select_single_tab_pane(snap, "t1") == "p1"
    assert inbox.select_single_tab_pane(snap, "t2") is None
    assert inbox.select_single_tab_pane(snap, "t9") is None
    assert inbox.select_single_tab_pane(snap, None) is None
    worktree = {"panes": [{"pane_id": "p1", "tab_id": "t1", "cwd": "/ws/.worktrees/AgentPulse-AGP-900"}]}
    assert inbox.select_single_tab_pane(worktree, "t1") is None


def test_b_unannounced_ids_keep_order() -> None:
    assert inbox.unannounced_ids(["a", "b", "c"], {"b"}) == ["a", "c"]


# --- zdarzenia skrzynki i GET /api/supervisor/inbox ------------------------------------------------------------


def _mixed_buffer() -> QuestionBuffer:
    return _buffer_with([
        ("AGP-901", "Najstarsze w skrzynce?", STATE_PENDING_SUPERVISOR),
        ("AGP-902", "Do Właściciela?", STATE_PENDING_HUMAN),
        ("AGP-903", "X" * 2500, STATE_PENDING_SUPERVISOR),
        ("AGP-904", "Do Planisty?", STATE_PENDING_PLANNER),
    ])


def test_b_inbox_payload_only_pending_supervisor_oldest_first_truncated() -> None:
    buf = _mixed_buffer()
    payload = routes.inbox_payload(buf, "Z2", 1_000_000.0)
    assert payload["status"] == "ok" and payload["level"] == "Z2" and payload["count"] == 2
    assert [ev["ticket"] for ev in payload["events"]] == ["AGP-901", "AGP-903"]
    assert all(ev["kind"] == "QUESTION" for ev in payload["events"])
    assert payload["events"][0]["waiting_s"] == 40
    assert len(payload["events"][1]["question"]) == 2000


class _GetHandler:
    def __init__(self, root: Path) -> None:
        self.repo_root = root
        self.db_path = None
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def test_b_handle_supervisor_dispatches_only_get_inbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    buf = _mixed_buffer()
    monkeypatch.setattr(routes, "get_question_buffer", lambda db_path=None: buf)
    root = tmp_path / "ws"
    (root / ".apcfg").mkdir(parents=True)
    (root / ".apcfg" / "agentpulse.json").write_text(json.dumps({"supervisor_level": "Z2"}), encoding="utf-8")
    handler = _GetHandler(root)

    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/inbox") is True
    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/inbox/") is True
    assert routes.handle_supervisor(handler, "POST", "/api/supervisor/inbox") is False
    assert routes.handle_supervisor(handler, "POST", "/api/supervisor/answers") is False
    assert routes.handle_supervisor(handler, "GET", "/api/supervisor/other") is False
    assert routes.handle_supervisor(handler, "GET", "/api/herdr/questions") is False

    assert len(handler.sent) == 2
    code, payload = handler.sent[0]
    assert code == 200 and payload["level"] == "Z2"
    assert [ev["ticket"] for ev in payload["events"]] == ["AGP-901", "AGP-903"]


# --- ap-read inbox ---------------------------------------------------------------------------------------------


def test_b_inbox_read_outside_read_endpoints_and_usage() -> None:
    assert [ep.name for ep in INBOX_READ_ENDPOINTS] == ["inbox"]
    assert "inbox" not in [ep.name for ep in READ_ENDPOINTS]
    assert "inbox" not in format_read_usage()
    resolved = resolve_read_command(["inbox"])
    assert resolved.paths == ("/api/supervisor/inbox",)
    assert resolved.view is inbox.render_inbox
    with pytest.raises(InvalidReadCommandError):
        resolve_read_command(["inbox", "extra"])


def test_b_ap_read_inbox_shows_only_inbox_events_within_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    _prepare_ws_with_bearer(tmp_path, monkeypatch, FAKE_BEARER)
    buf = _mixed_buffer()
    for idx in range(20):
        item = buf.add_or_update(f"AGP-{950 + idx}", f"AGP-{950 + idx}", f"Długie {idx} " + "y" * 1900,
                                 initial_state=STATE_PENDING_SUPERVISOR)
        item.created_at = 1_000_000.0 + idx
    payload = routes.inbox_payload(buf, "Z2", 1_000_100.0)
    with _RouteServer({"/api/supervisor/inbox": (200, _json_bytes(payload))}) as srv:
        rc = ap_read.main(["inbox"], base_url=srv.base_url)

    out = capsys.readouterr()
    assert rc == 0 and out.err == ""
    assert [req["path"] for req in srv.requests] == ["/api/supervisor/inbox"]
    assert len(out.out) <= MAX_OUTPUT_CHARS
    assert out.out.startswith("Skrzynka Zarządcy (poziom Z2): 22 zdarzeń, najstarsze pierwsze.")
    assert out.out.index("AGP-901") < out.out.index("AGP-903")
    for absent in ("AGP-902", "AGP-904", "Do Właściciela?", "Do Planisty?"):
        assert absent not in out.out
    assert FAKE_BEARER not in out.out


def test_b_render_inbox_empty() -> None:
    assert inbox.render_inbox({"status": "ok", "level": "Z1", "events": [], "count": 0}) == (
        "Skrzynka Zarządcy (poziom Z1): brak zdarzeń.\n"
    )


# --- GET /api/herdr/questions: pending_supervisor -------------------------------------------------------------


def test_b_grouped_summary_has_pending_supervisor_in_pending_human_shape() -> None:
    buf = _mixed_buffer()
    summary = buf.get_grouped_summary()
    assert set(summary["pending_supervisor"]) == {"AGP-901", "AGP-903"}
    assert summary["total_pending_supervisor_count"] == 2
    assert summary["total_pending_human_count"] == 1
    sup_item = summary["pending_supervisor"]["AGP-901"][0]
    human_item = summary["pending_human"]["AGP-902"][0]
    assert set(sup_item) == set(human_item)
    assert sup_item["state"] == STATE_PENDING_SUPERVISOR
    empty = QuestionBuffer().get_grouped_summary()
    assert empty["pending_supervisor"] == {} and empty["total_pending_supervisor_count"] == 0
