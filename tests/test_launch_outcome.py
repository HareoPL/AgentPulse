"""Testy AGP-034: „Realizuj zadanie” zgłasza sukces tylko wtedy, gdy terminal agenta naprawdę powstał.

Wyrocznia: kontrakt `launch-agent` w `contracts/pulse-api.json` (409 `agent_limit` / zależności,
503 `terminal_unavailable`, `$defs/launch_agent_error_response`). Herdr i tmux są na atrapach,
git działa naprawdę na repozytoriach tymczasowych, okna terminala blokuje strażnik z `tests/conftest.py`.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import src.launcher as launcher_mod
import src.terminal_bridge as bridge_mod
from src.agent_limits import LaunchSlots
from src.git_ops import find_task_branch, resolve_base_repo
from src.launcher import TaskBlockedError, TerminalUnavailableError, launch_agent_cli
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP z repozytorium AGP-001

TICKET = "AGP-901"
SCHEMA = json.loads((Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
ERROR_SCHEMA = {**SCHEMA["$defs"]["launch_agent_error_response"], "$defs": SCHEMA["$defs"]}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _make_repo(parent: Path, name: str = "AgentPulse", ticket: str = TICKET) -> Path:
    repo = parent / name
    (repo / "docs" / "tasks").mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Test wyniku uruchomienia\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): {ticket}\n\nRefs: AGP-001")
    return repo


def _worktree(repo: Path, ticket: str = TICKET) -> Path:
    return repo.parent / ".worktrees" / f"{repo.name}-{ticket}"


@pytest.fixture
def herdr(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Atrapa Herdr widziana przez launcher: limit, liczba aktywnych kart i wynik otwarcia karty."""
    state: dict[str, Any] = {"limit": 3, "active": 0, "opened": True, "calls": []}
    monkeypatch.setattr(launcher_mod, "LAUNCH_SLOTS", LaunchSlots())  # AGP-079: świeże rezerwacje w każdym teście
    monkeypatch.setattr(launcher_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(launcher_mod, "is_tmux_available", lambda: False)
    monkeypatch.setattr(launcher_mod, "get_repo_agent_limit", lambda repo=None: state["limit"])
    monkeypatch.setattr(
        launcher_mod, "list_repo_workers", lambda repo, exclude_ticket=None, client=None: [f"AGP-9{i:02d}" for i in range(state["active"])]
    )

    def fake_open(**kwargs: Any) -> bool:
        state["calls"].append(kwargs)
        return state["opened"]

    monkeypatch.setattr(launcher_mod, "herdr_open_worker", fake_open)
    return state


# (a) limit 1/1 -> TaskBlockedError(agent_limit), brak worktree i gałęzi
def test_a_agent_limit_blocks_before_branch_and_worktree(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr.update(limit=1, active=1)

    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.reason == "agent_limit"
    assert "(1/1)" in str(exc.value) and "AgentPulse" in str(exc.value)
    assert not _worktree(repo).exists()
    assert find_task_branch(repo, TICKET) is None
    assert herdr["calls"] == []


# (b) herdr_open_worker False z innej przyczyny -> TerminalUnavailableError, wycofanie miejsca pracy
def test_b_terminal_failure_rolls_back_created_workspace(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.reason == "terminal_unavailable"
    assert exc.value.rollback == {"worktree_removed": True, "branch_deleted": True}
    assert len(herdr["calls"]) == 1
    assert not _worktree(repo).exists()
    assert find_task_branch(repo, TICKET) is None
    assert TICKET not in _git(repo, "worktree", "list")


def test_b_branch_mode_failure_returns_to_previous_branch(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError):
        launch_agent_cli(repo, TICKET, ai_tool="agy", use_worktree=False)

    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert find_task_branch(repo, TICKET) is None


# (c) istniejąca gałąź z commitem ticketu + porażka terminala -> gałąź i commit nienaruszone
def test_c_preexisting_branch_with_commit_is_never_deleted(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    branch = f"feat/{TICKET}-praca-agenta"
    _git(repo, "checkout", "-b", branch)
    (repo / "praca.txt").write_text("praca agenta\n", encoding="utf-8")
    _git(repo, "add", "praca.txt")
    _git(repo, "commit", "-m", f"feat({TICKET}): praca w toku")
    work_commit = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "main")
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.rollback["branch_deleted"] is False
    assert find_task_branch(repo, TICKET) == branch
    assert _git(repo, "rev-parse", branch) == work_commit


def test_c_preexisting_worktree_is_never_removed(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree(repo)
    _git(repo, "worktree", "add", "-b", f"feat/{TICKET}-x", str(wt), "main")
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.rollback == {"worktree_removed": False, "branch_deleted": False}
    assert (wt / ".git").is_file()


# (d) limit liczony dla repozytorium bazowego, nie ścieżki worktree
def test_d_limit_resolved_for_base_repository_from_worktree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "workspace"
    repo = _make_repo(ws)
    (ws / ".apcfg").mkdir()
    (ws / ".apcfg" / "daemon_control.json").write_text(
        json.dumps({"repositories": {"AgentPulse": {"execution_mode": "worktree", "max_concurrent_agents": 3}}}), encoding="utf-8"
    )
    wt = _worktree(repo)
    _git(repo, "worktree", "add", "-b", f"feat/{TICKET}-x", str(wt), "main")
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws))
    monkeypatch.chdir(ws)

    assert resolve_base_repo(wt) == repo.resolve()
    assert bridge_mod.get_max_concurrent_agents_limit(wt) == 3
    assert bridge_mod.get_max_concurrent_agents_limit(repo) == 3


# (e) sukces Herdr -> status ok, worktree zostaje
def test_e_herdr_success_keeps_worktree(tmp_path: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)

    result = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert result["status"] == "ok" and result["herdr_pane"] is True
    assert (_worktree(repo) / ".git").is_file()
    assert herdr["calls"][0]["max_agents"] == 3


# Warstwa HTTP: 409 / 503 zgodne ze schematem kontraktu
def _post_launch(url: str) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(f"{url}/api/tasks/AgentPulse/AGP-001/launch-agent", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_http_409_agent_limit_and_503_terminal_unavailable(test_server: dict[str, Any], herdr: dict[str, Any]) -> None:  # noqa: F811
    repo = test_server["repo_path"]
    herdr.update(limit=1, active=1)
    code, body = _post_launch(test_server["url"])
    assert code == 409 and body["reason"] == "agent_limit" and body["is_blocked"] is True
    jsonschema.validate(body, ERROR_SCHEMA)
    assert find_task_branch(repo, "AGP-001") is None

    herdr.update(limit=3, active=0, opened=False)
    code, body = _post_launch(test_server["url"])
    assert code == 503 and body["reason"] == "terminal_unavailable"
    assert body["rollback"] == {"worktree_removed": True, "branch_deleted": True}
    jsonschema.validate(body, ERROR_SCHEMA)
    assert find_task_branch(repo, "AGP-001") is None
    assert not _worktree(repo, "AGP-001").exists()


# --- AGP-039: blokada startu per (repo, ticket) i `already_running` ------------------------------------------

import threading  # noqa: E402

from src.launcher import LAUNCH_GUARD  # noqa: E402

SYNC_TIMEOUT_S = 10.0  # jedno źródło limitu synchronizacji wątków w tych testach


@pytest.fixture
def launch_spy(monkeypatch: pytest.MonkeyPatch, herdr: dict[str, Any]) -> dict[str, Any]:
    """Liczy `prepare_worktree` i `tab.create` (atrapa `herdr_open_worker`); działająca karta ⇒ fokus."""
    spy: dict[str, Any] = {"prepared": [], "gate": None, "tabs": set()}
    real_prepare = launcher_mod.prepare_worktree

    def prepare(repo: Path, ticket: str, *args: Any, **kwargs: Any) -> Any:
        spy["prepared"].append(ticket)
        if spy["gate"] is not None:
            spy["gate"]()
        return real_prepare(repo, ticket, *args, **kwargs)

    def open_worker(**kwargs: Any) -> bool:
        herdr["calls"].append({"method": "tab.create", **kwargs})
        spy["tabs"].add(kwargs["ticket"])
        return True

    monkeypatch.setattr(launcher_mod, "prepare_worktree", prepare)
    monkeypatch.setattr(launcher_mod, "herdr_open_worker", open_worker)
    monkeypatch.setattr(launcher_mod, "herdr_focus_task_tab", lambda ticket, worktree_path=None: ticket in spy["tabs"])
    return spy


def _run_parallel(targets: list[tuple[Path, str]], on_blocked: threading.Event | None = None) -> list[Any]:
    """Startuje równoległe `launch_agent_cli` za `threading.Barrier`; `on_blocked` ⇐ pierwsze TaskBlockedError."""
    barrier = threading.Barrier(len(targets))
    results: list[Any] = [None] * len(targets)

    def worker(i: int, repo: Path, ticket: str) -> None:
        barrier.wait(timeout=SYNC_TIMEOUT_S)
        try:
            results[i] = launch_agent_cli(repo, ticket, ai_tool="agy")
        except TaskBlockedError as e:
            results[i] = e
            if on_blocked is not None:
                on_blocked.set()

    threads = [threading.Thread(target=worker, args=(i, r, t)) for i, (r, t) in enumerate(targets)]
    for th in threads:
        th.start()
    return [threads, results]


# (l) dwa równoległe starty tego samego ticketu ⇒ jedno prepare_worktree, jedno tab.create, drugie launch_in_progress
def test_l_parallel_launch_same_ticket_runs_once(tmp_path: Path, herdr: dict[str, Any], launch_spy: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    blocked_seen = threading.Event()
    launch_spy["gate"] = lambda: blocked_seen.wait(timeout=SYNC_TIMEOUT_S)

    # Zwycięzca czeka w prepare_worktree, aż drugie żądanie dostanie 409 — oba starty nakładają się w czasie.
    threads, results = _run_parallel([(repo, TICKET), (repo, TICKET)], on_blocked=blocked_seen)
    for th in threads:
        th.join(timeout=SYNC_TIMEOUT_S)

    errors = [r for r in results if isinstance(r, TaskBlockedError)]
    oks = [r for r in results if isinstance(r, dict)]
    assert len(errors) == 1 and errors[0].reason == "launch_in_progress"
    assert len(oks) == 1 and oks[0]["status"] == "ok" and oks[0]["already_running"] is False
    assert launch_spy["prepared"] == [TICKET]
    assert [c["method"] for c in herdr["calls"]] == ["tab.create"]


# (m) po zakończonym starcie kolejne żądanie ⇒ already_running, bez nowej karty i worktree
def test_m_second_launch_after_success_reports_already_running(tmp_path: Path, herdr: dict[str, Any], launch_spy: dict[str, Any]) -> None:
    repo = _make_repo(tmp_path)
    first = launch_agent_cli(repo, TICKET, ai_tool="agy")
    second = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert first["already_running"] is False
    assert second["status"] == "ok" and second["already_running"] is True
    assert launch_spy["prepared"] == [TICKET]
    assert len(herdr["calls"]) == 1


# (n) równoległy start dwóch różnych ticketów nie jest blokowany
def test_n_parallel_launch_of_different_tickets_is_not_blocked(
    tmp_path: Path, herdr: dict[str, Any], launch_spy: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".apcfg").mkdir()
    (tmp_path / ".apcfg" / "daemon_control.json").write_text(
        json.dumps({"repositories": {"AgentPulse": {"execution_mode": "worktree", "max_concurrent_agents": 3}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))
    repo = _make_repo(tmp_path)
    (repo / "docs" / "tasks" / "AGP-902.md").write_text(
        "# AGP-902 — Drugi\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/y\\.py`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): AGP-902\n\nRefs: AGP-001")
    inside = threading.Barrier(2)
    launch_spy["gate"] = lambda: inside.wait(timeout=SYNC_TIMEOUT_S)

    threads, results = _run_parallel([(repo, TICKET), (repo, "AGP-902")])
    for th in threads:
        th.join(timeout=SYNC_TIMEOUT_S)

    assert all(isinstance(r, dict) and r["status"] == "ok" for r in results), results
    assert sorted(launch_spy["prepared"]) == sorted([TICKET, "AGP-902"])


def test_http_409_launch_in_progress_matches_contract(test_server: dict[str, Any], herdr: dict[str, Any]) -> None:  # noqa: F811
    key = LAUNCH_GUARD.try_acquire(test_server["repo_path"].resolve(), "AGP-001")
    assert key is not None
    try:
        code, body = _post_launch(test_server["url"])
    finally:
        LAUNCH_GUARD.release(key)
    assert code == 409 and body["reason"] == "launch_in_progress" and body["is_blocked"] is True
    jsonschema.validate(body, ERROR_SCHEMA)
    assert herdr["calls"] == []
    assert find_task_branch(test_server["repo_path"], "AGP-001") is None


# --- AGP-071: zaufanie agy przez `--settings` i `trust_warning` ---------------------------------------------
SUCCESS_SCHEMA = {**SCHEMA["$defs"]["launch_agent_success"], "$defs": SCHEMA["$defs"]}


@pytest.fixture
def agy_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """`HOME` i przestrzeń robocza w `tmp_path`: trwały `settings.json` agy i katalog plików sesji."""
    home = tmp_path / "home"
    settings = home / ".gemini" / "antigravity-cli" / "settings.json"
    settings.parent.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))
    return {"settings": settings, "sessions": tmp_path.resolve() / ".apcfg" / "agent_trust" / "agy"}


def _trust_agy(settings: Path, trusted: list[str]) -> bytes:
    settings.write_text(json.dumps({"trustedWorkspaces": trusted}, indent=2) + "\n", encoding="utf-8")
    return settings.read_bytes()


def test_agy_trusted_root_launch_passes_session_settings(tmp_path: Path, herdr: dict[str, Any], agy_home: dict[str, Path]) -> None:
    repo = _make_repo(tmp_path)
    before = _trust_agy(agy_home["settings"], [repo.resolve().as_posix()])
    session = agy_home["sessions"] / f"{repo.name}-{TICKET}.json"

    result = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert result["trust_warning"] is None
    jsonschema.validate(result, SUCCESS_SCHEMA)
    assert f"--settings {session.as_posix()}" in herdr["calls"][0]["command"]
    assert json.loads(session.read_text(encoding="utf-8")) == {"trustedWorkspaces": [_worktree(repo).resolve().as_posix()]}
    assert agy_home["settings"].read_bytes() == before


def test_agy_untrusted_root_launch_warns_without_settings(tmp_path: Path, herdr: dict[str, Any], agy_home: dict[str, Path]) -> None:
    repo = _make_repo(tmp_path)
    _trust_agy(agy_home["settings"], [f"{tmp_path.resolve().as_posix()}/*"])

    result = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert result["status"] == "ok"
    assert result["trust_warning"].startswith(f"Korzeń {repo.resolve().as_posix()} nie jest zaufany w agy")
    jsonschema.validate(result, SUCCESS_SCHEMA)
    assert "--settings" not in herdr["calls"][0]["command"]
    assert not agy_home["sessions"].exists()


def test_claude_launch_never_gets_settings_flag(tmp_path: Path, herdr: dict[str, Any], agy_home: dict[str, Path]) -> None:
    repo = _make_repo(tmp_path)
    _trust_agy(agy_home["settings"], [repo.resolve().as_posix()])

    result = launch_agent_cli(repo, TICKET, ai_tool="claude")

    assert "--settings" not in herdr["calls"][0]["command"]
    assert "nie jest zaufany w claude" in result["trust_warning"]
    assert not agy_home["sessions"].exists()


def test_rollback_removes_agy_session_file(tmp_path: Path, herdr: dict[str, Any], agy_home: dict[str, Path]) -> None:
    repo = _make_repo(tmp_path)
    before = _trust_agy(agy_home["settings"], [repo.resolve().as_posix()])
    herdr["opened"] = False

    with pytest.raises(TerminalUnavailableError):
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert "--settings" in herdr["calls"][0]["command"]
    assert not (agy_home["sessions"] / f"{repo.name}-{TICKET}.json").exists()
    assert agy_home["settings"].read_bytes() == before


# --- AGP-074: kolizja ścieżek z zadaniem w trakcie — `sequential` blokuje (409), `worktree` ostrzega ----------

import logging  # noqa: E402

OTHER = "AGP-902"


def _repo_with_active_conflict(ws: Path, mode: str | None) -> Path:
    """Repozytorium z AGP-901 i AGP-902 (te same ścieżki); AGP-902 w trakcie, bo ma własny worktree."""
    repo = _make_repo(ws)
    (repo / "docs" / "tasks" / f"{OTHER}.md").write_text(
        f"# {OTHER} — Zadanie w trakcie\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): {OTHER}\n\nRefs: AGP-001")
    _git(repo, "worktree", "add", "-b", f"feat/{OTHER}-w-trakcie", str(_worktree(repo, OTHER)), "main")
    (ws / ".apcfg").mkdir(exist_ok=True)
    repositories = {repo.name: {"execution_mode": mode, "max_concurrent_agents": 3}} if mode else {}
    (ws / ".apcfg" / "daemon_control.json").write_text(json.dumps({"repositories": repositories}), encoding="utf-8")
    return repo


@pytest.fixture
def conflict_ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    ws = tmp_path / "workspace"
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws))
    ws.mkdir()
    return ws


# (a) sequential + kolizja -> TaskBlockedError(path_conflict), bez gałęzi, worktree i karty Herdr
@pytest.mark.parametrize("mode", ["sequential", None])
def test_a_sequential_path_conflict_blocks_before_workspace(conflict_ws: Path, herdr: dict[str, Any], mode: str | None) -> None:
    repo = _repo_with_active_conflict(conflict_ws, mode)

    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert exc.value.reason == "path_conflict"
    assert OTHER in str(exc.value) and "Tryb sekwencyjny" in str(exc.value)
    assert find_task_branch(repo, TICKET) is None
    assert not _worktree(repo).exists()
    assert herdr["calls"] == []


# (b) worktree + kolizja -> start jak dotąd (ostrzeżenie w logu, bez wyjątku)
def test_b_worktree_path_conflict_warns_and_launches(
    conflict_ws: Path, herdr: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    repo = _repo_with_active_conflict(conflict_ws, "worktree")

    with caplog.at_level(logging.WARNING, logger="agentpulse.launcher"):
        result = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert result["status"] == "ok" and result["herdr_pane"] is True
    assert (_worktree(repo) / ".git").is_file()
    assert any(OTHER in r.getMessage() and "współdzieli ścieżki" in r.getMessage() for r in caplog.records)


# (c) sequential bez kolizji -> start jak dotąd
def test_c_sequential_without_conflict_launches(conflict_ws: Path, herdr: dict[str, Any]) -> None:
    repo = _make_repo(conflict_ws)
    (conflict_ws / ".apcfg").mkdir()
    (conflict_ws / ".apcfg" / "daemon_control.json").write_text(
        json.dumps({"repositories": {repo.name: {"execution_mode": "sequential"}}}), encoding="utf-8"
    )

    result = launch_agent_cli(repo, TICKET, ai_tool="agy")

    assert result["status"] == "ok"
    assert len(herdr["calls"]) == 1


# --- AGP-079: rezerwacja miejsca w limicie przed gałęzią i worktree; kolejka git ------------------------------
SECOND_TICKET = "AGP-902"


def _add_fence(repo: Path, ticket: str) -> None:
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Drugi\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/y\\.py`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): {ticket}\n\nRefs: AGP-001")


def _has_workspace(repo: Path, ticket: str) -> bool:
    """Wyrocznia: `git branch --list` i `git worktree list` repozytorium."""
    return ticket in _git(repo, "branch", "--list") or ticket in _git(repo, "worktree", "list")


# (a) limit 1, 0 kart, dwa równoległe starty różnych zadań ⇒ jeden przechodzi, drugi od razu 409 „w tym 1 uruchamiane”
def test_agp079_a_parallel_different_tickets_second_gets_agent_limit(
    tmp_path: Path, herdr: dict[str, Any], launch_spy: dict[str, Any]
) -> None:
    repo = _make_repo(tmp_path)
    _add_fence(repo, SECOND_TICKET)
    herdr.update(limit=1, active=0)
    blocked_seen = threading.Event()
    # Zwycięzca czeka w prepare_worktree (po rezerwacji), aż drugi start dostanie 409 — starty nakładają się w czasie.
    launch_spy["gate"] = lambda: blocked_seen.wait(timeout=SYNC_TIMEOUT_S)

    threads, results = _run_parallel([(repo, TICKET), (repo, SECOND_TICKET)], on_blocked=blocked_seen)
    for th in threads:
        th.join(timeout=SYNC_TIMEOUT_S)

    errors = [r for r in results if isinstance(r, TaskBlockedError)]
    oks = [r for r in results if isinstance(r, dict)]
    assert len(errors) == 1 and len(oks) == 1, results
    assert errors[0].reason == "agent_limit"
    loser = SECOND_TICKET if oks[0]["ticket"] == TICKET else TICKET
    winner = oks[0]["ticket"]
    assert f"(1/1, w tym 1 uruchamiane: {winner})" in str(errors[0]) and "AgentPulse" in str(errors[0])
    assert launch_spy["prepared"] == [winner], "przegrany nie dochodzi do prepare_worktree"
    assert not _has_workspace(repo, loser)
    assert _has_workspace(repo, winner)


def _second_launch_passes(repo: Path) -> None:
    result = launch_agent_cli(repo, SECOND_TICKET, ai_tool="agy")
    assert result["status"] == "ok"


# (b) rezerwacja zwolniona po sukcesie, 409, 503 i wyjątku — kolejny start innego zadania przechodzi (limit 1)
@pytest.mark.parametrize("outcome", ["success", "agent_limit", "terminal_unavailable", "exception"])
def test_agp079_b_reservation_released_on_every_outcome(
    tmp_path: Path, herdr: dict[str, Any], monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    repo = _make_repo(tmp_path)
    _add_fence(repo, SECOND_TICKET)
    herdr["limit"] = 1
    real_prepare = launcher_mod.prepare_worktree
    if outcome == "agent_limit":
        herdr["active"] = 1
    if outcome == "terminal_unavailable":
        herdr["opened"] = False
    if outcome == "exception":
        def broken_prepare(*args: Any, **kwargs: Any) -> Any:
            raise OSError("dysk pełny")
        monkeypatch.setattr(launcher_mod, "prepare_worktree", broken_prepare)

    expected: dict[str, type[BaseException]] = {"agent_limit": TaskBlockedError, "terminal_unavailable": TerminalUnavailableError, "exception": OSError}
    if outcome == "success":
        launch_agent_cli(repo, TICKET, ai_tool="agy")
        herdr["active"] = 0  # karta pierwszego zadania „zamknięta” — liczy się tylko rezerwacja
    else:
        with pytest.raises(expected[outcome]):
            launch_agent_cli(repo, TICKET, ai_tool="agy")
    assert launcher_mod.LAUNCH_SLOTS.starting(repo) == []

    herdr.update(active=0, opened=True)
    monkeypatch.setattr(launcher_mod, "prepare_worktree", real_prepare)
    _second_launch_passes(repo)


# (d) ten sam ticket w trakcie startu ⇒ launch_in_progress (nie agent_limit), także przy limicie 1
def test_agp079_d_same_ticket_in_progress_reports_launch_in_progress(
    tmp_path: Path, herdr: dict[str, Any], launch_spy: dict[str, Any]
) -> None:
    repo = _make_repo(tmp_path)
    herdr["limit"] = 1
    blocked_seen = threading.Event()
    launch_spy["gate"] = lambda: blocked_seen.wait(timeout=SYNC_TIMEOUT_S)

    threads, results = _run_parallel([(repo, TICKET), (repo, TICKET)], on_blocked=blocked_seen)
    for th in threads:
        th.join(timeout=SYNC_TIMEOUT_S)

    errors = [r for r in results if isinstance(r, TaskBlockedError)]
    assert len(errors) == 1 and errors[0].reason == "launch_in_progress"


# (e) launcher: wyczerpane ponowienia na `index.lock` ⇒ 409 `git_locked`, bez gałęzi i worktree, blokada nietknięta
def test_agp079_e_git_locked_branch_mode_is_task_blocked(tmp_path: Path, herdr: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    import src.git_runner as git_runner

    repo = _make_repo(tmp_path)
    monkeypatch.setattr(git_runner, "_sleep", lambda delay: None)
    lock = repo / ".git" / "index.lock"
    lock.write_text("cudzy proces", encoding="utf-8")

    with pytest.raises(TaskBlockedError) as exc:
        launch_agent_cli(repo, TICKET, ai_tool="agy", use_worktree=False)

    assert exc.value.reason == "git_locked" and "index.lock" in str(exc.value)
    assert lock.read_text(encoding="utf-8") == "cudzy proces"
    lock.unlink()
    assert not _has_workspace(repo, TICKET)
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert herdr["calls"] == []
    assert launcher_mod.LAUNCH_SLOTS.starting(repo) == []
    jsonschema.validate({"status": "error", "reason": exc.value.reason, "message": str(exc.value)}, ERROR_SCHEMA)


# --- AGP-080: `already_running` tylko dla karty z działającym agentem -------------------------------------------
#
# Wyrocznia: diagnoza SB-016 w `docs/tasks/AGP-080.md` — karta z bezczynną powłoką uchodziła za działającego agenta.
# Prawdziwe `herdr_focus_task_tab` na atrapie Herdr z `pane.process_info` (`tests/test_herdr_tab_lifecycle.py`).

import src.herdr_client as herdr_client_mod  # noqa: E402
import src.herdr_ops as herdr_ops_mod  # noqa: E402
from tests.test_herdr_tab_lifecycle import CLAUDE_FG, ProcessHerdr  # noqa: E402


@pytest.fixture
def task_tab(monkeypatch: pytest.MonkeyPatch, herdr: dict[str, Any]) -> ProcessHerdr:
    server = ProcessHerdr()
    monkeypatch.setattr(herdr_ops_mod, "is_herdr_available", lambda: True)
    monkeypatch.setattr(herdr_ops_mod, "get_herdr_bin", lambda: "herdr")
    monkeypatch.setattr(herdr_client_mod, "HerdrClient", lambda *a, **k: server)
    return server


def _open_task_tab(server: ProcessHerdr, repo: Path) -> tuple[str, str]:
    return server.add_tab(server.add_space(repo.name), TICKET, str(_worktree(repo)))


# (d) działający agent ⇒ `already_running: true`, fokus, bez worktree i bez drugiego polecenia
def test_agp080_d_running_agent_reports_already_running(tmp_path: Path, herdr: dict[str, Any], task_tab: ProcessHerdr) -> None:
    repo = _make_repo(tmp_path)
    tab_id, pane_id = _open_task_tab(task_tab, repo)
    task_tab.foreground[pane_id] = CLAUDE_FG

    result = launch_agent_cli(repo, TICKET, ai_tool="claude")

    assert result["already_running"] is True
    assert herdr["calls"] == [] and task_tab.inputs(pane_id) == []
    assert task_tab.requested("tab.focus") == [{"tab_id": tab_id}]
    assert not _worktree(repo).exists()


# (c) karta z bezczynną powłoką ⇒ pełny start (worktree, `herdr_open_worker` z poleceniem agenta), nie fokus
def test_agp080_c_idle_shell_tab_relaunches_agent(tmp_path: Path, herdr: dict[str, Any], task_tab: ProcessHerdr) -> None:
    repo = _make_repo(tmp_path)
    first = launch_agent_cli(repo, TICKET, ai_tool="claude")
    marker = _worktree(repo) / "praca-agenta.txt"
    marker.write_text("niezacommitowana praca", encoding="utf-8")
    _open_task_tab(task_tab, repo)  # agent zakończony (`/exit`): w karcie została sama powłoka

    second = launch_agent_cli(repo, TICKET, ai_tool="claude")

    assert first["already_running"] is False and second["already_running"] is False and second["status"] == "ok"
    assert [c["ticket"] for c in herdr["calls"]] == [TICKET, TICKET] and herdr["calls"][1]["command"]
    assert task_tab.requested("tab.focus") == []
    assert second["worktree_path"] == first["worktree_path"]
    assert marker.read_text(encoding="utf-8") == "niezacommitowana praca", "worktree bez zmian (AGP-036)"


def test_agp135_launch_guard_active_tracks_acquire_and_release() -> None:
    """AGP-135: `LaunchGuard.active()` zwraca kopię aktywnych kluczy po `try_acquire` i usuwa po `release`."""
    guard = launcher_mod.LaunchGuard()
    assert guard.active() == []

    k1 = guard.try_acquire(Path("/workspace/AgentPulse"), "agp-135")
    k2 = guard.try_acquire(Path("/workspace/Other"), "OTH-007")
    assert k1 is not None and k2 is not None
    snapshot = guard.active()
    assert set(snapshot) == {k1, k2}
    snapshot.clear()
    assert len(guard.active()) == 2, "active() musi zwracać kopię, nie referencję do wewnętrznego zbioru"

    guard.release(k1)
    assert guard.active() == [k2]
    guard.release(k2)
    assert guard.active() == []
