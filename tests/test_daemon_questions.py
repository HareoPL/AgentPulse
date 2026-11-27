"""Testy wykrywania pytań workerów w cyklu demona oraz czystego odczytu GET /api/herdr/questions (AGP-163).

Wyrocznia: kontrakt `contracts/pulse-api.json` (`1.35.0`), płot `docs/tasks/AGP-163.md` oraz decyzje
Właściciela 2026-11-24 i 2026-11-27 (cykl w `manual` i `auto`, pomijany przy `global_pause`, `GET` bez skutków ubocznych).
"""
from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from src.api.server.background_scanner import build_question_cycle, create_daemon
from src.daemon import TaskDaemon, save_daemon_control
from src.question_buffer import get_question_buffer, reset_global_question_buffer
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
TERMINAL_ROUTES_PATH = ROOT / "src" / "api" / "server" / "terminal_routes.py"


@pytest.fixture(autouse=True)
def _reset_question_buffer_singleton() -> Any:
    """Izoluje globalny singleton bufora pytań między testami."""
    reset_global_question_buffer()
    yield
    reset_global_question_buffer()


def _make_daemon(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    global_pause: bool,
    question_cycle: Any = None,
) -> TaskDaemon:
    repo = tmp_path / "Repo"
    repo.mkdir(exist_ok=True)
    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": mode, "global_pause": global_pause}, ctrl)
    monkeypatch.setattr("src.daemon.scan_tasks", lambda _: [])
    monkeypatch.setattr("src.daemon._active_sprint_tickets_by_repo", lambda: {})
    return TaskDaemon(
        target_repos=[repo],
        control_file=ctrl,
        git_clean_checker=lambda _: True,
        dry_run=True,
        question_cycle=question_cycle,
    )


def test_step_questions_runs_once_per_tick_in_manual_and_auto(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """(i) `question_cycle` wołany raz na `tick()` w `manual` i `auto`, a wynik > 0 daje wpis INFO."""
    calls: list[int] = []

    def fake_cycle() -> int:
        calls.append(1)
        return 2

    daemon = _make_daemon(tmp_path, monkeypatch, mode="manual", global_pause=False, question_cycle=fake_cycle)
    with caplog.at_level(logging.INFO, logger="agentpulse.daemon"):
        res_manual = daemon.tick()
    assert res_manual["status"] == "ok"
    assert len(calls) == 1
    assert any("2" in rec.getMessage() for rec in caplog.records if rec.levelno == logging.INFO)

    save_daemon_control({"mode": "auto", "global_pause": False}, daemon.control_file)
    res_auto = daemon.tick()
    assert res_auto["status"] == "ok"
    assert len(calls) == 2


def test_step_questions_skipped_on_global_pause(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(i) Przy `global_pause: true` demon nie uruchamia kroku pytań ani w `auto`, ani w `manual`."""
    calls: list[int] = []
    daemon = _make_daemon(
        tmp_path,
        monkeypatch,
        mode="auto",
        global_pause=True,
        question_cycle=lambda: calls.append(1) or 1,
    )
    assert daemon.tick()["status"] == "ok"
    assert calls == []

    save_daemon_control({"mode": "manual", "global_pause": True}, daemon.control_file)
    assert daemon.tick()["status"] == "ok"
    assert calls == []
    assert daemon._step_questions(True) is None


def test_step_questions_exception_does_not_abort_tick_and_none_is_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """(i) Wyjątek z `question_cycle` daje WARNING bez przerwania `tick()`; brak kroku ⇒ brak wywołań."""

    def failing_cycle() -> int:
        raise RuntimeError("socket timeout")

    daemon = _make_daemon(tmp_path, monkeypatch, mode="manual", global_pause=False, question_cycle=failing_cycle)
    with caplog.at_level(logging.WARNING, logger="agentpulse.daemon"):
        payload = daemon.tick()
    assert payload["status"] == "ok"
    assert any("socket timeout" in rec.getMessage() for rec in caplog.records if rec.levelno == logging.WARNING)

    daemon_none = _make_daemon(tmp_path, monkeypatch, mode="manual", global_pause=False, question_cycle=None)
    assert daemon_none.question_cycle is None
    assert daemon_none._step_questions(False) is None
    assert daemon_none.tick()["status"] == "ok"


def test_build_question_cycle_skips_when_herdr_socket_unavailable(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(ii) Niedostępne gniazdo Herdr ⇒ wynik `0`, 0 wywołań cyklu i 0 wywołań `get_blocked_terminals`."""
    blocked_calls = 0
    cycle_calls = 0

    class FakeHerdrUnavailable:
        def is_socket_available(self) -> bool:
            return False

        def get_blocked_terminals(self) -> list[dict[str, Any]]:
            nonlocal blocked_calls
            blocked_calls += 1
            return []

    def fake_cycle(hc: Any, buffer: Any = None) -> int:
        nonlocal cycle_calls
        cycle_calls += 1
        hc.get_blocked_terminals()
        return 1

    monkeypatch.setattr("src.herdr_client.HerdrClient", FakeHerdrUnavailable)
    monkeypatch.setattr("src.planner_consultant.process_pending_questions_cycle", fake_cycle)

    run_cycle = build_question_cycle(tmp_path / "pulse.db")
    assert run_cycle() == 0
    assert cycle_calls == 0
    assert blocked_calls == 0


def test_build_question_cycle_uses_same_db_path_when_socket_available(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(ii) Dostępne gniazdo Herdr ⇒ 1 wywołanie cyklu z buforem o tej samej ścieżce `db_path` (także przez `create_daemon`)."""
    recorded: list[tuple[Any, Any]] = []

    class FakeHerdrAvailable:
        def is_socket_available(self) -> bool:
            return True

    def fake_cycle(hc: Any, buffer: Any = None) -> int:
        recorded.append((hc, buffer))
        return 3

    monkeypatch.setattr("src.herdr_client.HerdrClient", FakeHerdrAvailable)
    monkeypatch.setattr("src.planner_consultant.process_pending_questions_cycle", fake_cycle)

    db_file = tmp_path / "shared_agentpulse.db"
    run_cycle = build_question_cycle(db_file)
    assert run_cycle() == 3
    assert len(recorded) == 1
    assert isinstance(recorded[0][0], FakeHerdrAvailable)
    assert Path(str(recorded[0][1].store.db_path)).resolve() == db_file.resolve()

    daemon = create_daemon(
        tmp_path,
        [tmp_path],
        lambda: [tmp_path],
        (tmp_path / "agentpulse.json", None, [None]),
        db_path=db_file,
    )
    assert callable(daemon.question_cycle)
    assert daemon.question_cycle() == 3
    assert len(recorded) == 2
    assert Path(str(recorded[1][1].store.db_path)).resolve() == db_file.resolve()


def test_get_herdr_questions_reads_buffer_without_calling_herdr(
    test_server: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(iii) `GET /api/herdr/questions` nie woła `HerdrClient.get_blocked_terminals`, zwraca 200 i pytanie z bufora."""
    blocked_calls = 0

    class SpyHerdrClient:
        def get_blocked_terminals(self) -> list[dict[str, Any]]:
            nonlocal blocked_calls
            blocked_calls += 1
            return []

    monkeypatch.setattr("src.herdr_client.HerdrClient", SpyHerdrClient)

    db_file = test_server["repo_path"] / "test_server.db"
    item = get_question_buffer(db_path=db_file).add_or_update(
        ticket="AGP-163",
        worker_name="AGP-163",
        question="Czy odczyt GET ma mieć skutki uboczne?",
        initial_state="PENDING_HUMAN",
    )

    with urllib.request.urlopen(f"{test_server['url']}/api/herdr/questions", timeout=3.0) as resp:
        assert resp.status == 200
        payload = json.loads(resp.read().decode("utf-8"))

    assert blocked_calls == 0
    assert payload["status"] == "ok"
    assert "herdr_available" in payload
    assert "AGP-163" in payload["pending_human"]
    assert payload["pending_human"]["AGP-163"][0]["id"] == item.id
    assert payload["pending_human"]["AGP-163"][0]["question"] == "Czy odczyt GET ma mieć skutki uboczne?"
    assert payload["total_pending_human_count"] == 1


def test_pulse_api_contract_and_terminal_routes_parity() -> None:
    """(iv) Kontrakt `pulse-api.json` ≥ 1.35.0 opisuje sam odczyt `GET`, a `terminal_routes.py` nie zawiera cyklu pytań."""
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    version_tuple = tuple(int(part) for part in contract["version"].split("."))
    assert version_tuple >= (1, 35, 0)

    endpoints = contract.get("additional_endpoints", [])
    questions_ep = next(
        (ep for ep in endpoints if ep.get("path") == "/api/herdr/questions" and ep.get("method") == "GET"),
        None,
    )
    assert questions_ep is not None
    desc_lower = str(questions_ep.get("description", "")).lower()
    assert "czyta bufor" in desc_lower
    assert "nie uruchamia" in desc_lower
    assert "global_pause" in desc_lower

    routes_src = TERMINAL_ROUTES_PATH.read_text(encoding="utf-8")
    assert "process_pending_questions_cycle" not in routes_src
