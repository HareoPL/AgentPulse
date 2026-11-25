"""Testy czystej logiki trybu aktywności i bezczynności (AGP-166, Wyrocznia a).

Wyrocznia: `docs/tasks/AGP-166.md` (punkt 1, Wyrocznia a).
"""
from __future__ import annotations

import ast
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from src.domain.activity_mode import (
    DEFAULT_IDLE_AFTER_SEC,
    DEFAULT_IDLE_POLL_INTERVAL_SEC,
    DEFAULT_POLL_INTERVAL_SEC,
    IDLE_AFTER_MAX,
    IDLE_AFTER_MIN,
    IDLE_FULL_SCAN_S,
    IDLE_POLL_INTERVAL_MAX,
    IDLE_POLL_INTERVAL_MIN,
    MODE_ACTIVE,
    MODE_IDLE,
    POLL_INTERVAL_MAX,
    POLL_INTERVAL_MIN,
    ActivitySettings,
    ActivityTracker,
    has_active_herdr_agent,
    has_activity_busy_item,
    is_ai_switch_active,
    normalize_activity_settings,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_a_active_to_idle_transition_and_intervals() -> None:
    """Aktywność w chwili 0 przy `idle_after_sec=120`: `active` w 119 (5 s), `idle` w 120 (30 s)."""
    now = [0.0]
    wall = [datetime(2026, 11, 25, 8, 0, 0, tzinfo=timezone.utc)]
    tracker = ActivityTracker(clock=lambda: now[0], wall_clock=lambda: wall[0])
    settings = normalize_activity_settings({"poll_interval_sec": 5, "idle_poll_interval_sec": 30, "idle_after_sec": 120})

    now[0] = 119.0
    assert tracker.mode(settings) == MODE_ACTIVE
    assert tracker.interval_for(settings) == 5

    now[0] = 120.0
    assert tracker.mode(settings) == MODE_IDLE
    assert tracker.interval_for(settings) == 30

    wall[0] = datetime(2026, 11, 25, 8, 2, 0, tzinfo=timezone.utc)
    recorded = tracker.note_activity(now=120.0)
    assert recorded == "2026-11-25T08:02:00Z"
    assert tracker.last_activity_at() == "2026-11-25T08:02:00Z"
    assert tracker.mode(settings, now=120.0) == MODE_ACTIVE
    assert tracker.mode(settings, now=239.0) == MODE_ACTIVE
    assert tracker.mode(settings, now=240.0) == MODE_IDLE


def test_a_idle_after_zero_is_immediately_idle() -> None:
    """`idle_after_sec=0` ⇒ tryb `idle` od razu po starcie i od razu po `note_activity`."""
    now = [10.0]
    tracker = ActivityTracker(clock=lambda: now[0])
    settings = normalize_activity_settings({"idle_after_sec": 0})

    assert settings.idle_after_sec == 0
    assert tracker.mode(settings) == MODE_IDLE
    assert tracker.interval_for(settings) == DEFAULT_IDLE_POLL_INTERVAL_SEC

    tracker.note_activity(now=10.0)
    assert tracker.mode(settings, now=10.0) == MODE_IDLE


def test_a_idle_poll_never_below_min_nor_poll_interval() -> None:
    """`idle_poll_interval_sec` 2 albo 3 przy `poll=5` ⇒ 5; `poll=10` i `idle_poll=7` ⇒ 10 w trybie `idle`."""
    s_two = normalize_activity_settings({"poll_interval_sec": 5, "idle_poll_interval_sec": 2})
    s_three = normalize_activity_settings({"poll_interval_sec": 5, "idle_poll_interval_sec": 3})
    assert s_two.idle_poll_interval_sec == 5
    assert s_three.idle_poll_interval_sec == 5

    s_higher_poll = normalize_activity_settings({"poll_interval_sec": 10, "idle_poll_interval_sec": 7, "idle_after_sec": 0})
    assert s_higher_poll.poll_interval_sec == 10
    assert s_higher_poll.idle_poll_interval_sec == 10

    tracker = ActivityTracker(clock=lambda: 0.0)
    assert tracker.mode(s_higher_poll) == MODE_IDLE
    assert tracker.interval_for(s_higher_poll) == 10

    s_default_below_poll = normalize_activity_settings({"poll_interval_sec": 60})
    assert s_default_below_poll.idle_poll_interval_sec == 60


@pytest.mark.parametrize(
    ("raw_cfg", "expected"),
    [
        (None, ActivitySettings(DEFAULT_POLL_INTERVAL_SEC, DEFAULT_IDLE_POLL_INTERVAL_SEC, DEFAULT_IDLE_AFTER_SEC)),
        (
            {"poll_interval_sec": "x", "idle_poll_interval_sec": "x", "idle_after_sec": "x"},
            ActivitySettings(DEFAULT_POLL_INTERVAL_SEC, DEFAULT_IDLE_POLL_INTERVAL_SEC, DEFAULT_IDLE_AFTER_SEC),
        ),
        (
            {"poll_interval_sec": True, "idle_poll_interval_sec": False, "idle_after_sec": 3.5},
            ActivitySettings(DEFAULT_POLL_INTERVAL_SEC, DEFAULT_IDLE_POLL_INTERVAL_SEC, DEFAULT_IDLE_AFTER_SEC),
        ),
        (
            {"poll_interval_sec": -1, "idle_poll_interval_sec": -1, "idle_after_sec": -1},
            ActivitySettings(POLL_INTERVAL_MIN, IDLE_POLL_INTERVAL_MIN, IDLE_AFTER_MIN),
        ),
        (
            {"poll_interval_sec": 100000, "idle_poll_interval_sec": 100000, "idle_after_sec": 100000},
            ActivitySettings(POLL_INTERVAL_MAX, IDLE_POLL_INTERVAL_MAX, IDLE_AFTER_MAX),
        ),
    ],
)
def test_a_settings_clamping_and_non_int_defaults(raw_cfg: dict | None, expected: ActivitySettings) -> None:
    """Wartości niecałkowite dają domyślne, a wartości spoza zakresu są obcinane do granic z pkt 1."""
    assert normalize_activity_settings(raw_cfg) == expected
    assert IDLE_FULL_SCAN_S == 600


def test_a_domain_predicates_and_thread_safety() -> None:
    """Czyste predykaty aktywności oraz równoległy zapis i odczyt pod `threading.Lock`."""
    assert has_active_herdr_agent({"agents": [{"pane_id": "w1:p1", "agent_status": "working"}]}) is True
    assert has_active_herdr_agent({"agents": [{"pane_id": "w1:p1", "agent_status": "blocked"}]}) is True
    assert has_active_herdr_agent({"agents": [{"pane_id": "w1:p1", "agent_status": "idle"}]}) is False
    assert has_active_herdr_agent({"agents": [{"pane_id": "w1:p1", "agent_status": "done"}]}) is False
    assert has_active_herdr_agent({"tabs": [{"tab_id": "w1:t1"}], "agents": []}) is False
    assert has_active_herdr_agent(None) is False

    assert has_activity_busy_item([{"kind": "scan"}]) is False
    assert has_activity_busy_item([{"kind": "signoff"}]) is True
    assert has_activity_busy_item([{"kind": "launch"}]) is True
    assert has_activity_busy_item([{"kind": "qa"}]) is True

    assert is_ai_switch_active({"state": "idle"}) is False
    assert is_ai_switch_active({"state": "pending"}) is True
    assert is_ai_switch_active({"state": "switching"}) is True
    assert is_ai_switch_active(None) is False

    tracker = ActivityTracker(clock=lambda: 5.0)
    settings = ActivitySettings(5, 30, 120)
    errors: list[Exception] = []

    def writer() -> None:
        try:
            for step in range(50):
                tracker.note_activity(now=float(step))
        except Exception as exc:
            errors.append(exc)

    def reader() -> None:
        try:
            for _ in range(50):
                mode, ts = tracker.snapshot(settings)
                assert mode in (MODE_ACTIVE, MODE_IDLE)
                assert ts is not None and ts.endswith("Z")
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer), threading.Thread(target=reader)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3.0)
    assert errors == []


def test_a_domain_layer_has_no_io_or_src_imports() -> None:
    """Czystość warstwy `src/domain/activity_mode.py`: brak importów `src.*` i modułów I/O."""
    tree = ast.parse((REPO_ROOT / "src" / "domain" / "activity_mode.py").read_text(encoding="utf-8"))
    forbidden = {"os", "subprocess", "socket", "sqlite3", "http", "urllib"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("src")
                assert alias.name.split(".")[0] not in forbidden
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("src")
            assert node.module.split(".")[0] not in forbidden
