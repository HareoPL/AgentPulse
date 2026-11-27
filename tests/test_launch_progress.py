"""Testy AGP-167: postęp startu zadania na żywo (rejestr, launcher, demon, REST API, kontrakt i GUI).

Wyrocznia: kontrakt `contracts/pulse-api.json` (`1.36.0`) i `contracts/pulse-api.schema.json`
(`$defs/launch_progress_response`), wzorzec AGP-089 (`signoff-progress`) i płot `docs/tasks/AGP-167.md`.
"""
from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import src.launcher as launcher_mod
from src.agent_limits import LaunchSlots
from src.daemon import TaskDaemon
from src.launcher import TaskBlockedError, TerminalUnavailableError, launch_agent_cli
from src.signoff_progress import (
    LAUNCH_STEP_DEFINITIONS, STEP_DEFINITIONS, SignoffProgressTracker,
    get_launch_progress_tracker, get_signoff_progress_tracker, reset_launch_progress_tracker,
)
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP z repozytorium AGP-001

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
TICKET = "AGP-967"
EXPECTED_LAUNCH_STEPS = [
    ("clean_check", "Sprawdzenie czystości drzewa (demon)"),
    ("pre_check", "Płot, stan i zależności zadania"),
    ("slot", "Miejsce w limicie agentów"),
    ("workspace", "Gałąź i worktree zadania"),
    ("trust", "Zaufanie folderu dla CLI"),
    ("terminal", "Karta Herdr i uruchomienie CLI z promptem"),
]


@pytest.fixture(autouse=True)
def _reset_launch_tracker() -> Any:
    """Czyści singleton rejestru startu przed i po każdym teście (AGP-167)."""
    reset_launch_progress_tracker()
    yield
    reset_launch_progress_tracker()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _make_repo(parent: Path, ticket: str = TICKET, requires: str = "brak") -> Path:
    repo = parent / "AgentPulse"
    (repo / "docs" / "tasks").mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Test postępu startu\n\n> **Rola:** python-backend-developer\n> **Wymaga:** {requires}\n\n"
        "## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): {ticket}\n\nRefs: AGP-001")
    return repo


def _steps_by_id(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in snapshot["steps"]}


@pytest.fixture
def herdr(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Atrapa Herdr wzorowana na `tests/test_launch_outcome.py:54-71`."""
    state: dict[str, Any] = {"limit": 3, "active": 0, "opened": True, "focused": False, "calls": []}
    monkeypatch.setattr(launcher_mod, "LAUNCH_SLOTS", LaunchSlots())
    monkeypatch.setattr(launcher_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(launcher_mod, "is_tmux_available", lambda: False)
    monkeypatch.setattr(launcher_mod, "get_repo_agent_limit", lambda repo=None: state["limit"])
    monkeypatch.setattr(
        launcher_mod, "list_repo_workers",
        lambda repo, exclude_ticket=None, client=None: [f"AGP-9{i:02d}" for i in range(state["active"])],
    )
    monkeypatch.setattr(launcher_mod, "herdr_focus_task_tab", lambda ticket, wt=None: bool(state["focused"]))

    def fake_open(**kwargs: Any) -> bool:
        state["calls"].append(kwargs)
        return bool(state["opened"])

    monkeypatch.setattr(launcher_mod, "herdr_open_worker", fake_open)
    return state


# (i) Rejestr postępu startu vs rejestr odbioru
def test_i_tracker_step_definitions_signoff_unchanged_and_launch_order() -> None:
    custom = SignoffProgressTracker(step_definitions=[("a", "Krok A"), ("b", "Krok B")])
    snap = custom.start_signoff("Repo", "T-1")
    assert [(s["id"], s["label"]) for s in snap["steps"]] == [("a", "Krok A"), ("b", "Krok B")]
    custom.record_step("Repo", "T-1", "a", "done", 14.76)
    rec = custom.get_progress("Repo", "T-1")
    assert rec is not None and _steps_by_id(rec)["a"]["duration_ms"] == 14.8

    signoff_snap = get_signoff_progress_tracker().start_signoff("Repo", "AGP-089")
    assert len(signoff_snap["steps"]) == 6
    assert [(s["id"], s["label"]) for s in signoff_snap["steps"]] == STEP_DEFINITIONS

    assert LAUNCH_STEP_DEFINITIONS == EXPECTED_LAUNCH_STEPS
    launch_snap = get_launch_progress_tracker().start_signoff("Repo", "AGP-167")
    assert [(s["id"], s["label"]) for s in launch_snap["steps"]] == EXPECTED_LAUNCH_STEPS


# (ii) Przebieg startu z atrapami Herdr
def test_ii_successful_launch_clean_check_and_dry_run(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    assert launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)["status"] == "ok"
    snap = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert snap is not None and snap["status"] == "done" and snap["error"] is None
    steps = _steps_by_id(snap)
    assert steps["clean_check"]["status"] == "skipped"
    assert all(steps[sid]["status"] == "done" for sid in ("pre_check", "slot", "workspace", "trust", "terminal"))

    assert launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False, origin="daemon", clean_check_ms=12.5)["status"] == "ok"
    snap2 = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert snap2 is not None and _steps_by_id(snap2)["clean_check"]["status"] == "done"
    assert _steps_by_id(snap2)["clean_check"]["duration_ms"] == 12.5

    assert launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=True)["status"] == "ok"
    dry_snap = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert dry_snap is not None and dry_snap["status"] == "done"
    dry_steps = _steps_by_id(dry_snap)
    assert dry_steps["pre_check"]["status"] == "done" and dry_steps["workspace"]["status"] == "done"
    assert all(dry_steps[sid]["status"] == "skipped" for sid in ("clean_check", "slot", "trust", "terminal"))


def test_ii_terminal_unavailable_and_agent_limit_mark_failed_step(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr["opened"] = False
    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)
    snap = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert snap is not None and snap["status"] == "failed" and snap["error"] == str(exc.value)
    steps = _steps_by_id(snap)
    assert steps["terminal"]["status"] == "failed" and steps["terminal"]["error"] == str(exc.value)
    assert steps["workspace"]["status"] == "done"

    herdr.update(opened=True, limit=1, active=1)
    with pytest.raises(TaskBlockedError) as limit_exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)
    limit_snap = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert limit_snap is not None and limit_snap["status"] == "failed"
    assert _steps_by_id(limit_snap)["slot"]["status"] == "failed"
    assert _steps_by_id(limit_snap)["slot"]["error"] == str(limit_exc.value)


def test_ii_dependency_blocked_marks_pre_check_failed(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path, requires="AGP-999")
    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)
    snap = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert snap is not None and snap["status"] == "failed" and snap["error"] == str(exc.value)
    steps = _steps_by_id(snap)
    assert steps["pre_check"]["status"] == "failed" and steps["pre_check"]["error"] == str(exc.value)
    assert all(steps[sid]["status"] == "pending" for sid in ("slot", "workspace", "trust", "terminal"))


def test_ii_already_running_skips_steps_after_pre_check(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr["focused"] = True
    assert launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)["already_running"] is True
    snap = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert snap is not None and snap["status"] == "done"
    steps = _steps_by_id(snap)
    assert steps["pre_check"]["status"] == "done"
    assert all(steps[sid]["status"] == "skipped" for sid in ("clean_check", "slot", "workspace", "trust", "terminal"))


def test_ii_parallel_launch_in_progress_preserves_running_entry(
    tmp_path: Path, herdr: dict[str, Any], monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo = _make_repo(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def slow_open(**kwargs: Any) -> bool:
        entered.set()
        assert release.wait(timeout=5.0)
        return True

    monkeypatch.setattr(launcher_mod, "herdr_open_worker", slow_open)
    results: list[dict[str, Any]] = []
    worker = threading.Thread(
        target=lambda: results.append(launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)),
        daemon=True,
    )
    worker.start()
    assert entered.wait(timeout=5.0)
    try:
        with pytest.raises(TaskBlockedError) as exc:
            launch_agent_cli(repo, TICKET, ai_tool="agy", dry_run=False)
        assert exc.value.reason == "launch_in_progress"
        mid = get_launch_progress_tracker().get_progress(repo.name, TICKET)
        assert mid is not None and mid["status"] == "running" and mid["current_step"] == "terminal"
        assert _steps_by_id(mid)["workspace"]["status"] == "done"
    finally:
        release.set()
        worker.join(timeout=5.0)
    assert len(results) == 1 and results[0]["status"] == "ok"
    done = get_launch_progress_tracker().get_progress(repo.name, TICKET)
    assert done is not None and done["status"] == "done"


# (iii) Demon przekazuje origin="daemon" i clean_check_ms w trybie sekwencyjnym
def test_iii_daemon_sequential_passes_origin_and_numeric_clean_check_ms(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    control = tmp_path / "daemon_control.json"
    control.write_text(
        json.dumps({"mode": "auto", "repositories": {repo.name: {"execution_mode": "sequential", "max_concurrent_agents": 1}}}),
        encoding="utf-8",
    )
    calls: list[dict[str, Any]] = []
    daemon = TaskDaemon(
        target_repos=[repo], control_file=control, git_clean_checker=lambda _: True, dry_run=True,
        launcher_func=lambda **kw: calls.append(kw) or {"status": "ok", "ticket": kw["ticket"]},
    )
    daemon.tick()
    assert len(calls) == 1 and calls[0]["origin"] == "daemon"
    assert isinstance(calls[0]["clean_check_ms"], (int, float)) and calls[0]["clean_check_ms"] >= 0.0

    control.write_text(
        json.dumps({"mode": "auto", "repositories": {repo.name: {"execution_mode": "worktree", "max_concurrent_agents": 2}}}),
        encoding="utf-8",
    )
    calls.clear()
    daemon.tick()
    assert len(calls) == 1 and calls[0]["origin"] == "daemon" and "clean_check_ms" not in calls[0]


# (iv) Endpoint GET /api/tasks/{repo_id}/{ticket}/launch-progress
def test_iv_http_launch_progress_404_and_200_schema_valid(test_server: dict[str, Any]) -> None:
    url = f"{test_server['url']}/api/tasks/AgentPulse/{TICKET}/launch-progress"
    with pytest.raises(urllib.error.HTTPError) as exc:
        urllib.request.urlopen(url, timeout=5.0)
    assert exc.value.code == 404
    err_body = json.loads(exc.value.read().decode("utf-8"))
    assert err_body["status"] == "error" and TICKET in err_body["message"]

    tracker = get_launch_progress_tracker()
    tracker.start_signoff("AgentPulse", TICKET)
    tracker.record_step("AgentPulse", TICKET, "clean_check", "done", 8.2)
    tracker.start_step("AgentPulse", TICKET, "pre_check")
    tracker.finish_step("AgentPulse", TICKET, "pre_check", status="done")

    with urllib.request.urlopen(url, timeout=5.0) as resp:
        assert resp.status == 200
        payload = json.loads(resp.read().decode("utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    jsonschema.validate(instance=payload, schema=schema["$defs"]["launch_progress_response"])
    assert payload["repo"] == "AgentPulse" and payload["ticket"] == TICKET and len(payload["steps"]) == 6


# (v) Parzystość kontraktu i niezmienniki statyczne GUI
def test_v_contract_parity() -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert tuple(int(p) for p in contract["version"].split(".")) >= (1, 36, 0)
    jsonschema.validate(instance=contract, schema=schema)

    ep = {(e["path"], e["method"]): e for e in contract.get("additional_endpoints", [])}[
        ("/api/tasks/{repo_id}/{ticket}/launch-progress", "GET")
    ]
    assert ep["response"]["schema_ref"] == "#/$defs/launch_progress_response"
    assert "404" in ep["response"]["error_responses"]
    assert "launch_progress_response" in schema["$defs"]
    example = ep["response"]["example"]
    jsonschema.validate(instance=example, schema=schema["$defs"]["launch_progress_response"])
    assert len(example["steps"]) == 6
    assert [s["id"] for s in example["steps"]] == [sid for sid, _ in EXPECTED_LAUNCH_STEPS]


def test_v_gui_static_invariants() -> None:
    lp_js = (ROOT / "web" / "launch_progress.js").read_text(encoding="utf-8")
    assert len(lp_js.splitlines()) <= 200
    assert "launch-progress" in lp_js
    assert "2000" in lp_js
    assert "400" in lp_js
    assert lp_js.index("res.status") < lp_js.index(".json()")

    index_html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    for el in ("launch-progress-box", "launch-total-time", "launch-stepper"):
        assert f'id="{el}"' in index_html
    assert index_html.index('src="app_init.js"') < index_html.index('src="launch_progress.js"')

    app_launch = (ROOT / "web" / "app_launch.js").read_text(encoding="utf-8")
    app_modal = (ROOT / "web" / "app_task_modal.js").read_text(encoding="utf-8")
    assert "startLaunchProgressPolling" in app_launch
    assert "finishLaunchProgressRequest" in app_launch
    assert "startLaunchProgressPolling" in app_modal
    assert "stopLaunchProgressPolling" in app_modal
