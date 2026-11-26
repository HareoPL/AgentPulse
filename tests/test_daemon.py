"""Testy jednostkowe i integracyjne Automatycznego Demona Nadzorującego DAG (src/daemon.py).

Weryfikuje:
- Odczyt i atomowy zapis pliku daemon_control.json (load_daemon_control, save_daemon_control),
- Hot-reload konfiguracji w locie,
- Blokadę dyspozycji w trybie manual oraz przy fladze global_pause,
- Dysponowanie w trybie sekwencyjnym (max_concurrent_agents: 1, is_repo_clean, active_tasks == 0),
- Oczekiwanie w trybie sekwencyjnym przy zadaniach w toku lub brudnym repozytorium,
- Dysponowanie w trybie równoległym worktree (max_concurrent_agents > 1) z respektowaniem limitu,
- Wykluczanie kolizji ścieżek (path_conflicts_with) w trybie równoległym,
- Strukturę i poprawność zwracanego statusu GET /api/daemon/status,
- Poprawny cykl życia wątku TaskDaemon (start, stop, graceful join).
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from src.daemon import (
    DEFAULT_DAEMON_CONFIG,
    TaskDaemon,
    get_daemon_status,
    load_daemon_control,
    save_daemon_control,
)


@pytest.fixture
def dummy_repo(tmp_path: Path) -> Path:
    """Fixture tworzący minimalne repozytorium Git z plikami zadań."""
    repo = tmp_path / "DummyRepo"
    repo.mkdir(parents=True, exist_ok=True)

    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(repo), check=True)

    tasks_dir = repo / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    plans_dir = repo / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)

    # Inicjalny commit
    (repo / "README.md").write_text("# DummyRepo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(repo), check=True)

    return repo


def _commit_fences(repo: Path) -> None:
    """Commituje zapisane pliki płotów na gałęzi bazowej repozytorium testowego."""
    subprocess.run(["git", "add", "docs/tasks"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "docs(tasks): commit fences"], cwd=str(repo), check=True)


def test_load_and_save_daemon_control(tmp_path: Path) -> None:
    """Weryfikuje wczytywanie i atomowy zapis pliku daemon_control.json."""
    control_file = tmp_path / "daemon_control.json"

    # Brak pliku -> wartości domyślne
    cfg = load_daemon_control(control_file)
    assert cfg["mode"] == "manual"
    assert cfg["global_pause"] is False
    assert cfg["poll_interval_sec"] == 5

    # Zapis i aktualizacja parametrów
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": True,
            "poll_interval_sec": 10,
            "repositories": {
                "DummyRepo": {
                    "enabled": True,
                    "execution_mode": "worktree",
                    "max_concurrent_agents": 3,
                }
            },
        },
        control_path=control_file,
    )

    reloaded = load_daemon_control(control_file)
    assert reloaded["mode"] == "auto"
    assert reloaded["global_pause"] is True
    assert reloaded["poll_interval_sec"] == 10
    assert "DummyRepo" in reloaded["repositories"]
    assert reloaded["repositories"]["DummyRepo"]["max_concurrent_agents"] == 3


def test_daemon_manual_mode_does_not_dispatch(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje, że w trybie manual demon nie dysponuje żadnych zadań."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False}, control_file)

    task_file = dummy_repo / "docs" / "tasks" / "AGP-101.md"
    task_file.write_text(
        "# AGP-101 — Pierwsze zadanie\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 101\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 0
    assert status["mode"] == "manual"
    assert status["active_agents_count"] == 0


def test_daemon_global_pause_does_not_dispatch(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje, że flaga global_pause natychmiast blokuje dysponowanie nawet w trybie auto."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": True}, control_file)

    task_file = dummy_repo / "docs" / "tasks" / "AGP-101.md"
    task_file.write_text(
        "# AGP-101 — Pierwsze zadanie\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 101\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 0
    assert status["global_pause"] is True


def test_daemon_sequential_mode_clean_repo_dispatches_first_unblocked(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje dysponowanie w trybie sekwencyjnym pierwszego odblokowanego zadania FENCED."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                dummy_repo.name: {
                    "enabled": True,
                    "execution_mode": "sequential",
                    "max_concurrent_agents": 1,
                }
            },
        },
        control_file,
    )

    tasks_dir = dummy_repo / "docs" / "tasks"
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Zadanie 1\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 101\n\n## Dozwolone ścieżki\n- `src/a.py`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Zadanie 2 zablokowane\n\n> **Rola:** fw-core-developer\n> **Wymaga:** AGP-101\n\n## Cel\nCel 102\n\n## Dozwolone ścieżki\n- `src/b.py`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 1
    assert dispatched[0]["ticket"] == "AGP-101"
    assert dispatched[0]["use_worktree"] is False


def test_daemon_sequential_mode_waits_for_active_tasks(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje, że w trybie sekwencyjnym demon czeka, aż liczba zadań w toku wyniesie 0."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                dummy_repo.name: {
                    "enabled": True,
                    "execution_mode": "sequential",
                    "max_concurrent_agents": 1,
                }
            },
        },
        control_file,
    )

    tasks_dir = dummy_repo / "docs" / "tasks"
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Zadanie 1\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 101\n\n## Dozwolone ścieżki\n- `src/a.py`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Zadanie 2\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 102\n\n## Dozwolone ścieżki\n- `src/b.py`\n",
        encoding="utf-8",
    )

    # Symulacja aktywnej gałęzi zadaniowej dla AGP-101 (stan IN_PROGRESS)
    subprocess.run(["git", "branch", "feat/AGP-101-zadanie-1"], cwd=str(dummy_repo), check=True)

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 0
    assert status["repositories"][dummy_repo.name]["active_tasks_count"] == 1


def test_daemon_sequential_mode_dirty_repo_blocks_dispatch(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje, że w trybie sekwencyjnym nieczyste drzewo robocze wstrzymuje start zadania."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                dummy_repo.name: {
                    "enabled": True,
                    "execution_mode": "sequential",
                    "max_concurrent_agents": 1,
                }
            },
        },
        control_file,
    )

    tasks_dir = dummy_repo / "docs" / "tasks"
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Zadanie 1\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 101\n\n## Dozwolone ścieżki\n- `src/a.py`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: False,  # Repozytorium brudne!
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 0
    assert status["repositories"][dummy_repo.name]["is_clean"] is False


def test_daemon_worktree_parallel_dispatch(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje równoległe dysponowanie zadań w odrębnych git worktree do zadanego limitu."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                dummy_repo.name: {
                    "enabled": True,
                    "execution_mode": "worktree",
                    "max_concurrent_agents": 2,
                }
            },
        },
        control_file,
    )

    tasks_dir = dummy_repo / "docs" / "tasks"
    # Dwa niezależne zadania bez kolizji ścieżek
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Moduł A\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nA\n\n## Dozwolone ścieżki\n- `src/module_a.py`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Moduł B\n\n> **Rola:** ui-developer\n> **Wymaga:** brak\n\n## Cel\nB\n\n## Dozwolone ścieżki\n- `web/module_b.js`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-103.md").write_text(
        "# AGP-103 — Moduł C\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nC\n\n## Dozwolone ścieżki\n- `src/module_c.py`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    # Limit to 2 agentów, więc powinny wystartować dokładnie 2 zadania w worktree
    assert len(dispatched) == 2
    dispatched_tickets = {d["ticket"] for d in dispatched}
    assert dispatched_tickets == {"AGP-101", "AGP-102"}
    for d in dispatched:
        assert d["use_worktree"] is True


def test_daemon_worktree_path_conflicts_prevent_simultaneous_dispatch(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje, że zadania ze wspólnymi ścieżkami nie są uruchamiane współbieżnie."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                dummy_repo.name: {
                    "enabled": True,
                    "execution_mode": "worktree",
                    "max_concurrent_agents": 3,
                }
            },
        },
        control_file,
    )

    tasks_dir = dummy_repo / "docs" / "tasks"
    # Dwa zadania dotykające tego samego pliku src/shared.py
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Zadanie 1\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\n1\n\n## Dozwolone ścieżki\n- `src/shared.py`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Zadanie 2\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\n2\n\n## Dozwolone ścieżki\n- `src/shared.py`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    def mock_launcher(**kwargs: Any) -> dict[str, Any]:
        dispatched.append(kwargs)
        return {"status": "ok", "ticket": kwargs.get("ticket")}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=mock_launcher,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    # Pomimo wolnego slotu, zadanie 2 koliduje ze ścieżkami zadania 1, więc startuje tylko jedno
    assert len(dispatched) == 1
    assert dispatched[0]["ticket"] == "AGP-101"


def test_daemon_disabled_repository_is_skipped(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje pomijanie repozytorium z flagą enabled: false."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                dummy_repo.name: {
                    "enabled": False,
                    "execution_mode": "worktree",
                    "max_concurrent_agents": 2,
                }
            },
        },
        control_file,
    )

    tasks_dir = dummy_repo / "docs" / "tasks"
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Zadanie\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\n1\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )

    dispatched = []
    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=lambda **k: dispatched.append(k) or {"status": "ok"},
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 0
    assert status["repositories"][dummy_repo.name]["enabled"] is False


def test_daemon_get_status_helper(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje funkcję pomocniczą get_daemon_status."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False}, control_file)

    status = get_daemon_status([dummy_repo], control_file=control_file)
    assert status["status"] == "ok"
    assert status["mode"] == "manual"
    assert dummy_repo.name in status["repositories"]


def test_daemon_thread_lifecycle(dummy_repo: Path, tmp_path: Path) -> None:
    """Weryfikuje poprawny start, działanie pętli i zatrzymanie wątku TaskDaemon."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "poll_interval_sec": 1}, control_file)

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        dry_run=True,
    )
    daemon.start()
    assert daemon.is_alive()

    daemon.stop()
    daemon.join(timeout=2.0)
    assert not daemon.is_alive()


def test_daemon_orphan_sweep_every_n_ticks_and_at_most_once_per_minute(dummy_repo: Path, tmp_path: Path) -> None:
    """AGP-039: zamiatanie sierot co `SWEEP_EVERY_TICKS` cykli, nie częściej niż co `SWEEP_MIN_INTERVAL_S`,
    z ticketami CLOSED z repozytoriów i retencją sesji z `agentpulse.json`."""
    from src.daemon import SWEEP_EVERY_TICKS, SWEEP_MIN_INTERVAL_S

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False}, control_file)
    config_file = tmp_path / "agentpulse.json"
    config_file.write_text(json.dumps({"agent_sessions_retention_days": 3}), encoding="utf-8")
    (dummy_repo / "docs" / "tasks" / "AGP-120.md").write_text(
        "# AGP-120 — Zamknięte\n\n> **Rola:** fw-core-developer\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n- zmieniono: Zmieniono moduł\n- zmierzono: Testy zielone\n"
        "- nie uruchomiono: Brak sprzętu\n- co by to obaliło: Czerwony test\n",
        encoding="utf-8",
    )
    sweeps: list[tuple[list[Path], set[str], int]] = []
    now = [1000.0]
    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        config_file=config_file,
        launcher_func=lambda **kw: {"status": "ok"},
        git_clean_checker=lambda _: True,
        dry_run=True,
        orphan_sweep=lambda repos, closed, days: sweeps.append((repos, closed, days)) or {},
        clock=lambda: now[0],
    )

    for _ in range(SWEEP_EVERY_TICKS - 1):
        daemon.tick()
    assert sweeps == []
    daemon.tick()
    assert sweeps == [([dummy_repo.resolve()], {"AGP-120"}, 3)]

    for _ in range(SWEEP_EVERY_TICKS):
        now[0] += 1.0
        daemon.tick()
    assert len(sweeps) == 1, "nie częściej niż raz na minutę"
    now[0] += SWEEP_MIN_INTERVAL_S
    daemon.tick()
    assert len(sweeps) == 2


def test_f_daemon_start_to_start_interval_and_overrun_warning(
    dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AGP-057 (f): cykl 2 s przy interwale 5 s ⇒ wait(3 s); cykl 7 s ⇒ wait(0 s) i WARNING; last_cycle_duration_ms."""
    import logging
    import src.daemon as daemon_mod

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False, "poll_interval_sec": 5}, control_file)

    now = [1000.0]
    cycle_durations = [2.0, 7.0]
    cycle_idx = [0]
    waits: list[float] = []
    observed_durations_ms: list[int | None] = []

    def fake_scan_tasks(_repo: Path) -> list[dict[str, Any]]:
        idx = cycle_idx[0]
        cycle_idx[0] += 1
        now[0] += cycle_durations[idx]
        return []

    monkeypatch.setattr(daemon_mod, "scan_tasks", fake_scan_tasks)

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=lambda **kw: {"status": "ok"},
        dry_run=True,
        clock=lambda: now[0],
    )

    def spy_wait(timeout: float | None = None) -> bool:
        waits.append(0.0 if timeout is None else float(timeout))
        observed_durations_ms.append(daemon.get_status().get("last_cycle_duration_ms"))
        if len(waits) >= 2:
            daemon.stop()
        return daemon.stop_event.is_set()

    monkeypatch.setattr(daemon._wake_event, "wait", spy_wait)

    with caplog.at_level(logging.WARNING, logger="agentpulse.daemon"):
        daemon.run()

    assert len(waits) == 2
    assert waits[0] == pytest.approx(3.0)
    assert waits[1] == pytest.approx(0.0)
    assert observed_durations_ms == [2000, 7000]

    final_status = daemon.get_status()
    assert final_status["last_cycle_duration_ms"] == 7000
    assert isinstance(final_status["last_cycle_started_at"], str)
    assert final_status["last_cycle_started_at"].endswith("Z")
    assert any("7.00 s" in rec.message and rec.levelname == "WARNING" for rec in caplog.records)


def test_g_daemon_get_status_before_first_cycle_does_not_scan(
    dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AGP-057 (g): get_status() przed pierwszym cyklem nie woła skanu (szpieg) i zwraca last_tick: None."""
    import src.daemon as daemon_mod

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": True, "poll_interval_sec": 5}, control_file)

    scan_calls: list[Path] = []
    clean_calls: list[Path] = []
    monkeypatch.setattr(daemon_mod, "scan_tasks", lambda p: scan_calls.append(p) or [])

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        git_clean_checker=lambda p: clean_calls.append(p) or True,
        dry_run=True,
    )

    status = daemon.get_status()
    assert scan_calls == [], "get_status() przed pierwszym cyklem nie może wywoływać scan_tasks"
    assert clean_calls == [], "get_status() przed pierwszym cyklem nie może wywoływać git_clean_checker"
    assert status["last_tick"] is None
    assert status["last_cycle_started_at"] is None
    assert status["last_cycle_duration_ms"] is None
    assert status["global_pause"] is True
    assert dummy_repo.name in status["repositories"]


def test_agp071_sweep_orphans_reports_claude_and_agy_traces(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AGP-071 (f): cykl sierot demona zamiata przez fasadę wpisy claude i pliki sesji agy."""
    import src.daemon as daemon_mod

    monkeypatch.setattr(daemon_mod, "remember_worker_panes", lambda: {})
    monkeypatch.setattr(daemon_mod, "sweep_orphan_worker_tabs", lambda predicate: [])
    monkeypatch.setattr(daemon_mod, "sweep_task_processes", lambda repos, closed: [])
    monkeypatch.setattr(daemon_mod.agent_trust, "sweep_orphans", lambda: {"claude": ["/w/.worktrees/R-AGP-1"], "agy": ["R-AGP-2.json"]})

    result = daemon_mod.sweep_orphans([tmp_path / "Repo"], set(), 0)

    assert result["trust_removed"] == ["/w/.worktrees/R-AGP-1", "R-AGP-2.json"]
    assert result["processes_terminated"] == []


def test_agp131_sweep_orphans_order_and_processes_terminated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """AGP-131: kolejność remember_worker_panes -> zamknięcie kart -> sweep_task_processes i klucz wyniku."""
    import src.daemon as daemon_mod

    order: list[str] = []
    monkeypatch.setattr(daemon_mod, "remember_worker_panes", lambda: order.append("remember") or {})
    monkeypatch.setattr(daemon_mod, "sweep_orphan_worker_tabs", lambda predicate: order.append("tabs") or ["AGP-1"])
    monkeypatch.setattr(
        daemon_mod,
        "sweep_task_processes",
        lambda repos, closed: order.append(f"procs:{sorted(closed)}") or [{"pid": 42, "ticket": "AGP-1", "via": "pane", "program": "sleep"}],
    )
    monkeypatch.setattr(daemon_mod.agent_trust, "sweep_orphans", lambda: {"claude": [], "agy": []})
    monkeypatch.setattr(daemon_mod, "_sweep_empty_product_repo_spaces", lambda repos: [])

    result = daemon_mod.sweep_orphans([tmp_path / "Repo"], {"agp-1"}, 0)

    assert order == ["remember", "tabs", "procs:['AGP-1']"]
    assert result["tabs_closed"] == ["AGP-1"]
    assert result["processes_terminated"] == [{"pid": 42, "ticket": "AGP-1", "via": "pane", "program": "sleep"}]


def test_agp131_sweep_orphans_exception_in_process_cleanup_continues(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """AGP-131: wyjątek sprzątania procesów daje `processes_terminated: []` i nie przerywa dalszych kroków."""
    import logging
    import src.daemon as daemon_mod

    monkeypatch.setattr(daemon_mod, "remember_worker_panes", lambda: {})
    monkeypatch.setattr(daemon_mod, "sweep_orphan_worker_tabs", lambda predicate: ["AGP-2"])
    monkeypatch.setattr(daemon_mod, "sweep_task_processes", lambda repos, closed: (_ for _ in ()).throw(RuntimeError("proc error")))
    monkeypatch.setattr(daemon_mod.agent_trust, "sweep_orphans", lambda: {"claude": ["c1"], "agy": []})
    monkeypatch.setattr(daemon_mod, "_sweep_empty_product_repo_spaces", lambda repos: [])

    with caplog.at_level(logging.ERROR):
        result = daemon_mod.sweep_orphans([tmp_path / "Repo"], {"AGP-2"}, 0)

    assert result["tabs_closed"] == ["AGP-2"]
    assert result["processes_terminated"] == []
    assert result["trust_removed"] == ["c1"]
    assert "proc error" in caplog.text


# AGP-066 (h): repozytorium dodane między cyklami jest przetwarzane bez restartu, usunięte znika
def test_agp066_daemon_takes_repositories_from_provider_each_cycle(tmp_path: Path) -> None:
    from src import workspace_repos

    ws = tmp_path / "ws"
    (ws / "AgentPulse" / ".git").mkdir(parents=True)
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False}, control_file)
    daemon = TaskDaemon(
        target_repos=[ws / "AgentPulse"],
        control_file=control_file,
        git_clean_checker=lambda _: True,
        dry_run=True,
        repos_provider=lambda: workspace_repos.monitored_repos(discover=[str(ws)], default_root=ws, max_age_s=0),
    )

    assert sorted(daemon.tick()["repositories"]) == ["AgentPulse"]
    (ws / "prod" / "prod_fw" / "docs" / "tasks").mkdir(parents=True)
    (ws / "prod" / "prod_fw" / ".git").mkdir()
    assert sorted(daemon.tick()["repositories"]) == ["AgentPulse", "prod_fw"]
    (ws / "prod" / "prod_fw" / ".git").rmdir()
    assert sorted(daemon.tick()["repositories"]) == ["AgentPulse"]


def test_agp066_daemon_provider_failure_keeps_last_list(dummy_repo: Path, tmp_path: Path) -> None:
    def broken() -> list[Path]:
        raise OSError("dysk niedostępny")

    daemon = TaskDaemon(target_repos=[dummy_repo], control_file=tmp_path / "c.json", repos_provider=broken)
    assert daemon.refresh_repos() == [dummy_repo.resolve()]


# --- AGP-079: demon nie tworzy worktree przed launcherem; `agent_limit` ⇒ INFO i czekanie ------------------------
def _agp079_daemon(dummy_repo: Path, tmp_path: Path, launcher: Any) -> TaskDaemon:
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {"mode": "auto", "global_pause": False, "repositories": {dummy_repo.name: {"enabled": True, "execution_mode": "worktree", "max_concurrent_agents": 2}}},
        control_file,
    )
    (dummy_repo / "docs" / "tasks" / "AGP-111.md").write_text(
        "# AGP-111 — Limit\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nA\n\n## Dozwolone ścieżki\n- `src/a.py`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(dummy_repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "docs(tasks): AGP-111"], cwd=str(dummy_repo), check=True)
    return TaskDaemon(target_repos=[dummy_repo], control_file=control_file, launcher_func=launcher, git_clean_checker=lambda _: True, dry_run=False)


def _agp079_workspace_exists(repo: Path) -> bool:
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--list"], capture_output=True, text=True, check=True).stdout
    worktrees = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True, check=True).stdout
    return "AGP-111" in branches or "AGP-111" in worktrees or (repo.parent / ".worktrees" / f"{repo.name}-AGP-111").exists()


# (f) launcher dostaje zadanie, zanim demon cokolwiek utworzy w gicie
def test_agp079_f_daemon_does_not_create_worktree_before_launcher(dummy_repo: Path, tmp_path: Path) -> None:
    seen: list[bool] = []

    def launcher(**kwargs: Any) -> dict[str, Any]:
        seen.append(_agp079_workspace_exists(kwargs["repo_path"]))
        return {"status": "ok", "ticket": kwargs["ticket"]}

    _agp079_daemon(dummy_repo, tmp_path, launcher).tick()
    assert seen == [False]


# (f) `agent_limit` z launchera ⇒ INFO, worktree i gałąź nie powstają, zadanie czeka do następnego cyklu
def test_agp079_f_agent_limit_from_launcher_leaves_no_worktree(dummy_repo: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    from src.launcher import TaskBlockedError

    calls: list[str] = []

    def launcher(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs["ticket"])
        raise TaskBlockedError("Osiągnięto limit równoległych agentów (2/2, w tym 1 uruchamiane: AGP-112)", reason="agent_limit")

    daemon = _agp079_daemon(dummy_repo, tmp_path, launcher)
    with caplog.at_level("INFO", logger="agentpulse.daemon"):
        status = daemon.tick()
        daemon.tick()

    assert calls == ["AGP-111", "AGP-111"], "zadanie czeka i wraca w następnym cyklu"
    assert not _agp079_workspace_exists(dummy_repo)
    assert status["dispatched_tasks"] == []
    blocked = [r for r in caplog.records if "agent_limit" in r.getMessage()]
    assert blocked and all(r.levelname == "INFO" for r in blocked)


def test_daemon_dispatches_qa_reviewer_for_in_verification_task(dummy_repo: Path, tmp_path: Path) -> None:
    """AGP-051: Demon w cyklu tick() dysponuje recenzenta dla zadania w IN_VERIFICATION."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": False}, control_file)

    task_file = dummy_repo / "docs" / "tasks" / "AGP-201.md"
    task_file.write_text(
        "# AGP-201 — Zadanie QA\n\n> **Rola:** fw-core-developer ➔ qa-hil-engineer\n> **Wymaga:** brak\n\n## Cel\nCel 201\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "checkout", "-b", "feat/AGP-201-qa"], cwd=str(dummy_repo), check=True)
    (dummy_repo / "src").mkdir(parents=True, exist_ok=True)
    (dummy_repo / "src" / "a.py").write_text("# code\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(dummy_repo), check=True)
    msg = "feat(core): ready\n\nEtap: implementacja-gotowa\nRefs: AGP-201"
    subprocess.run(["git", "commit", "-m", msg], cwd=str(dummy_repo), check=True)

    qa_dispatched = []

    def mock_qa(**kwargs: Any) -> dict[str, Any]:
        qa_dispatched.append(kwargs)
        return {"status": "ok", "verdict": "PASS"}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        qa_reviewer_func=mock_qa,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert daemon.qa_supervisor.wait_idle(10.0), "AGP-092: próba recenzji biegnie w wątku roboczym"
    assert len(qa_dispatched) == 1
    assert qa_dispatched[0]["task_data"]["ticket"] == "AGP-201"
    assert any(d.get("ticket") == "AGP-201" and d.get("action") == "qa_review" for d in status["dispatched_tasks"])


def test_daemon_qa_failed_round_2_does_not_dispatch(dummy_repo: Path, tmp_path: Path) -> None:
    """AGP-051: Zadanie QA_FAILED z runda >= 2 nie jest dysponowane (wymaga interwencji człowieka)."""
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": False}, control_file)

    task_file = dummy_repo / "docs" / "tasks" / "AGP-202.md"
    task_file.write_text(
        "# AGP-202 — Zadanie QA\n\n> **Rola:** fw-core-developer ➔ qa-hil-engineer\n> **Wymaga:** brak\n\n## Cel\nCel 202\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "checkout", "-b", "feat/AGP-202-qa"], cwd=str(dummy_repo), check=True)
    for r in (1, 2):
        subprocess.run(["git", "commit", "--allow-empty", "-m", f"feat: r{r}\n\nEtap: implementacja-gotowa\nRefs: AGP-202"], cwd=str(dummy_repo), check=True)
        subprocess.run(["git", "commit", "--allow-empty", "-m", f"docs(qa): fail r{r}\n\nEtap: weryfikacja\nWeryfikacja: FAIL\nRecenzent: qa-hil-engineer\nRefs: AGP-202"], cwd=str(dummy_repo), check=True)

    qa_dispatched = []

    def mock_qa(**kwargs: Any) -> dict[str, Any]:
        qa_dispatched.append(kwargs)
        return {"status": "ok"}

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        qa_reviewer_func=mock_qa,
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert len(qa_dispatched) == 0


def test_daemon_active_sprint_skips_outside_tasks(dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(l) Zadanie FENCED spoza aktywnego Sprintu nie startuje i trafia do outside_sprint_skipped (AGP-068)."""
    sb_dir = tmp_path / "second_brain"
    proj_dir = sb_dir / "01_Projects" / "moj_prod"
    proj_dir.mkdir(parents=True)
    manifest = {
        "schema_version": "1.0.0",
        "product": "moj_prod",
        "title": "Mój Produkt",
        "layout": "flat",
        "root": None,
        "repos": [{"name": dummy_repo.name, "key": "AGP", "domain": "SRV"}],
        "contracts": [],
        "epics": [],
        "sprints": [
            {
                "id": "SPRINT-1",
                "goal": "Aktywny Sprint",
                "state": "active",
                "start": "2026-11-01",
                "end": "2026-11-15",
                "items": [{"ticket": "AGP-101", "epic": "EPIC-1"}],
            }
        ],
    }
    (proj_dir / "product.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(sb_dir))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(dummy_repo.parent))

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": False}, control_file)

    tasks_dir = dummy_repo / "docs" / "tasks"
    # Tylko AGP-102 (FENCED, ale poza aktywnym sprintem SPRINT-1)
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Zadanie poza Sprintem\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 102\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=lambda **kw: dispatched.append(kw) or {"status": "ok"},
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    # AGP-102 nie powinien wystartować
    assert len(dispatched) == 0
    repo_st = status["repositories"][dummy_repo.name]
    assert "AGP-102" in repo_st["outside_sprint_skipped"]


def test_daemon_product_without_active_sprint_dispatches_normally(dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(m) Produkt bez aktywnego Sprintu → demon dysponuje zadania jak dotychczas (AGP-068)."""
    sb_dir = tmp_path / "second_brain"
    proj_dir = sb_dir / "01_Projects" / "prod_planned"
    proj_dir.mkdir(parents=True)
    manifest = {
        "schema_version": "1.0.0",
        "product": "prod_planned",
        "title": "Produkt Planowany",
        "layout": "flat",
        "root": None,
        "repos": [{"name": dummy_repo.name, "key": "AGP", "domain": "SRV"}],
        "contracts": [],
        "epics": [],
        "sprints": [
            {
                "id": "SPRINT-1",
                "goal": "Planowany Sprint",
                "state": "planned",
                "start": "2026-11-01",
                "end": "2026-11-15",
                "items": [{"ticket": "AGP-101", "epic": "EPIC-1"}],
            }
        ],
    }
    (proj_dir / "product.json").write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(sb_dir))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(dummy_repo.parent))

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": False}, control_file)

    tasks_dir = dummy_repo / "docs" / "tasks"
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Zadanie\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 102\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=lambda **kw: dispatched.append(kw) or {"status": "ok", "ticket": kw.get("ticket")},
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    # AGP-102 startuje normalnie
    assert len(dispatched) == 1
    assert dispatched[0]["ticket"] == "AGP-102"
    repo_st = status["repositories"][dummy_repo.name]
    assert repo_st["outside_sprint_skipped"] == []


def test_daemon_repository_outside_products_dispatches_normally(dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(n) Repozytorium spoza produktów → demon dysponuje zadania jak dotychczas (AGP-068)."""
    sb_dir = tmp_path / "second_brain"
    (sb_dir / "01_Projects").mkdir(parents=True)
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(sb_dir))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(dummy_repo.parent))

    control_file = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": False}, control_file)

    tasks_dir = dummy_repo / "docs" / "tasks"
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Zadanie\n\n> **Rola:** fw-core-developer\n> **Wymaga:** brak\n\n## Cel\nCel 102\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    dispatched = []

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control_file,
        launcher_func=lambda **kw: dispatched.append(kw) or {"status": "ok", "ticket": kw.get("ticket")},
        git_clean_checker=lambda _: True,
        dry_run=True,
    )

    status = daemon.tick()
    assert len(dispatched) == 1
    assert dispatched[0]["ticket"] == "AGP-102"
    repo_st = status["repositories"][dummy_repo.name]
    assert repo_st["outside_sprint_skipped"] == []


def _verification_repo(repo: Path, ticket: str = "AGP-203") -> None:
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Zadanie QA\n\n> **Rola:** fw-core-developer ➔ qa-hil-engineer\n> **Wymaga:** brak\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "checkout", "-b", f"feat/{ticket}-qa"], cwd=str(repo), check=True, capture_output=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "src" / "a.py").write_text("# code\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", f"feat(core): ready\n\nEtap: implementacja-gotowa\nRefs: {ticket}"], cwd=str(repo), check=True, capture_output=True)


def _gated_daemon(repo: Path, control: Path, started: Any, release: Any, calls: list[Any]) -> TaskDaemon:
    def review(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        started.set()
        assert release.wait(10.0)
        return {"status": "ok", "verdict": "PASS"}

    return TaskDaemon(target_repos=[repo], control_file=control, qa_reviewer_func=review, git_clean_checker=lambda _: True, dry_run=True)


# AGP-092 (a): w trybie manual tick() zleca recenzję i wraca natychmiast; FENCED nadal nie startuje
def test_agp092_a_manual_mode_dispatches_reviewer_without_blocking_tick(dummy_repo: Path, tmp_path: Path) -> None:
    import threading
    import time

    control = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual"}, control)
    (dummy_repo / "docs" / "tasks" / "AGP-300.md").write_text("# AGP-300 — Płot\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `docs/`\n", encoding="utf-8")
    _verification_repo(dummy_repo)
    started, release, calls = threading.Event(), threading.Event(), []
    launched: list[str] = []
    daemon = _gated_daemon(dummy_repo, control, started, release, calls)
    daemon.launcher_func = lambda *a, **k: launched.append(k.get("ticket") or a[1]) or {"status": "ok"}
    t0 = time.monotonic()
    try:
        status = daemon.tick()
        assert time.monotonic() - t0 < 5.0
        assert started.wait(5.0) and len(calls) == 1
        assert not release.is_set()
        assert not daemon.qa_supervisor.wait_idle(0), "recenzent musi nadal pracować w tle po powrocie tick()"
        assert launched == [], "manual blokuje start nowych ticketów z FENCED"
        assert any(d.get("action") == "qa_review" for d in status["dispatched_tasks"]) or daemon.dispatched_history
    finally:
        release.set()
    assert daemon.qa_supervisor.wait_idle(10.0)


# AGP-092 (b): pauza globalna i auto_qa_handoff=false blokują próby automatyczne, ręczne żądanie działa
@pytest.mark.parametrize("override", [{"global_pause": True}, {"auto_qa_handoff": False}])
def test_agp092_b_pause_or_flag_blocks_auto_attempt_but_request_works(dummy_repo: Path, tmp_path: Path, override: dict[str, Any]) -> None:
    import threading

    control = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", **override}, control)
    _verification_repo(dummy_repo)
    started, release, calls = threading.Event(), threading.Event(), []
    release.set()
    daemon = _gated_daemon(dummy_repo, control, started, release, calls)
    daemon.tick()
    assert daemon.qa_supervisor.wait_idle(5.0) and calls == []
    res = daemon.qa_supervisor.request(dummy_repo, "AGP-203")
    assert res.accepted
    assert daemon.qa_supervisor.wait_idle(10.0) and len(calls) == 1


def test_agp092_auto_qa_handoff_default_and_status() -> None:
    assert DEFAULT_DAEMON_CONFIG["auto_qa_handoff"] is True
    assert get_daemon_status([], control_file=None)["auto_qa_handoff"] is True


def test_agp135_reload_pending_blocks_dispatch_and_forces_qa_allow_auto_false(
    dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AGP-135: przy `reload_pending() == True` demon nie woła `_dispatch_task` i wywołuje `qa_supervisor.poll` z `allow_auto=False`."""
    control = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "auto", "global_pause": False, "auto_qa_handoff": True}, control)
    (dummy_repo / "docs" / "tasks" / "AGP-410.md").write_text(
        "# AGP-410 — Zadanie podczas przeładowania\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n## Cel\nTest\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    _commit_fences(dummy_repo)

    poll_allow_auto: list[bool] = []
    dispatch_calls: list[str] = []

    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=control,
        launcher_func=lambda **kw: dispatch_calls.append(str(kw.get("ticket"))) or {"status": "ok"},
        git_clean_checker=lambda _: True,
        dry_run=True,
        reload_pending=lambda: True,
    )
    orig_poll = daemon.qa_supervisor.poll

    def spy_poll(repo_path: Path, tasks: list[dict[str, Any]], *, allow_auto: bool) -> list[dict[str, Any]]:
        poll_allow_auto.append(allow_auto)
        return orig_poll(repo_path, tasks, allow_auto=allow_auto)

    monkeypatch.setattr(daemon.qa_supervisor, "poll", spy_poll)
    monkeypatch.setattr(daemon, "_dispatch_task", lambda *a, **k: dispatch_calls.append("called") or {})

    daemon.tick()
    assert dispatch_calls == [], "_dispatch_task nie może być wywołane przy reload_pending"
    assert poll_allow_auto == [False], "qa_supervisor.poll musi dostać allow_auto=False przy reload_pending"


# --- AGP-166: git status tylko przy próbie startu (Wyrocznia c) i pętla active/idle (Wyrocznia d) ---


def _write_fenced_task(repo: Path, ticket: str = "AGP-501") -> None:
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Kandydat\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/a.py`\n",
        encoding="utf-8",
    )
    _commit_fences(repo)


@pytest.mark.parametrize(
    "case",
    [
        ("manual", False, "sequential", 1, True),
        ("auto", True, "sequential", 1, True),
        ("auto", False, "sequential", 1, False),
        ("auto", False, "worktree", 2, True),
    ],
)
def test_agp166_c_git_clean_not_called_outside_sequential_launch(
    dummy_repo: Path, tmp_path: Path, case: tuple[str, bool, str, int, bool]
) -> None:
    """Wyrocznia (c): 0 wywołań `git_clean_checker` i `is_clean is None` dla manual, pauzy, braku kandydata i worktree > 1."""
    mode, global_pause, exec_mode, max_concurrent, with_candidate = case
    if with_candidate:
        _write_fenced_task(dummy_repo)
    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": mode,
            "global_pause": global_pause,
            "repositories": {
                dummy_repo.name: {"enabled": True, "execution_mode": exec_mode, "max_concurrent_agents": max_concurrent}
            },
        },
        ctrl,
    )
    clean_calls: list[Path] = []
    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=ctrl,
        launcher_func=lambda **kw: {"status": "ok", "ticket": kw.get("ticket")},
        git_clean_checker=lambda p: clean_calls.append(p) or True,
        dry_run=True,
    )
    assert daemon.get_status()["repositories"][dummy_repo.name]["is_clean"] is None
    status = daemon.tick()
    assert clean_calls == []
    assert status["repositories"][dummy_repo.name]["is_clean"] is None


@pytest.mark.parametrize(("exec_mode", "clean", "expect_dispatched"), [("worktree", True, 1), ("sequential", True, 1), ("sequential", False, 0)])
def test_agp166_c_git_clean_called_once_on_sequential_candidate(
    dummy_repo: Path, tmp_path: Path, exec_mode: str, clean: bool, expect_dispatched: int
) -> None:
    """Wyrocznia (c): `auto` sekwencyjny (`sequential` lub `worktree` z limitem 1) + kandydat ⇒ 1 wywołanie `git_clean_checker`."""
    _write_fenced_task(dummy_repo)
    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {dummy_repo.name: {"enabled": True, "execution_mode": exec_mode, "max_concurrent_agents": 1}},
        },
        ctrl,
    )
    clean_calls: list[Path] = []
    dispatched: list[str] = []
    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=ctrl,
        launcher_func=lambda **kw: dispatched.append(str(kw.get("ticket"))) or {"status": "ok"},
        git_clean_checker=lambda p: clean_calls.append(p) or clean,
        dry_run=True,
    )
    status = daemon.tick()
    assert len(clean_calls) == 1
    assert len(dispatched) == expect_dispatched
    assert status["repositories"][dummy_repo.name]["is_clean"] is clean


def test_agp166_d_idle_loop_full_ticks_and_light_activity_probes(
    dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wyrocznia (d): w `idle` pełny cykl co `idle_poll_interval_sec` (od startu z 4 s trwania ⇒ 30 s), między nimi tylko sondy co `poll_interval_sec`."""
    import src.daemon as daemon_mod

    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control(
        {"mode": "manual", "poll_interval_sec": 5, "idle_poll_interval_sec": 30, "idle_after_sec": 10},
        ctrl,
    )
    now = [0.0]
    tick_starts: list[float] = []
    probe_times: list[float] = []

    def fake_scan(_repo: Path) -> list[dict[str, Any]]:
        tick_starts.append(now[0])
        now[0] += 4.0
        return []

    monkeypatch.setattr(daemon_mod, "scan_tasks", fake_scan)
    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=ctrl,
        dry_run=True,
        clock=lambda: now[0],
        activity_source=lambda: probe_times.append(now[0]) or False,
    )
    # Przejście poza okno idle_after_sec przed pierwszym cyklem: start był w t=0.
    now[0] = 100.0

    def spy_wait(timeout: float | None = None) -> bool:
        now[0] += 0.0 if timeout is None else float(timeout)
        if len(tick_starts) >= 2:
            daemon.stop()
            return True
        return False

    monkeypatch.setattr(daemon._wake_event, "wait", spy_wait)
    daemon.run()

    assert tick_starts == [pytest.approx(100.0), pytest.approx(130.0)]
    between_probes = [t for t in probe_times if 104.0 < t < 130.0]
    assert between_probes == [pytest.approx(109.0), pytest.approx(114.0), pytest.approx(119.0), pytest.approx(124.0), pytest.approx(129.0)]


def test_agp166_d_activity_source_breaks_idle_and_returns_to_active_cadence(
    dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wyrocznia (d): źródło aktywności w `idle` wywołuje natychmiastowy pełny cykl i powrót do `poll_interval_sec`."""
    import src.daemon as daemon_mod

    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control(
        {"mode": "manual", "poll_interval_sec": 5, "idle_poll_interval_sec": 30, "idle_after_sec": 120},
        ctrl,
    )
    now = [0.0]
    tick_starts: list[float] = []
    active_flag = [False]

    def fake_scan(_repo: Path) -> list[dict[str, Any]]:
        tick_starts.append(now[0])
        if len(tick_starts) >= 3:
            daemon.stop()
        return []

    def fake_activity() -> bool:
        if now[0] >= 210.0:
            active_flag[0] = True
        return active_flag[0]

    monkeypatch.setattr(daemon_mod, "scan_tasks", fake_scan)
    daemon = TaskDaemon(
        target_repos=[dummy_repo],
        control_file=ctrl,
        dry_run=True,
        clock=lambda: now[0],
        activity_source=fake_activity,
    )
    now[0] = 200.0

    def spy_wait(timeout: float | None = None) -> bool:
        now[0] += 0.0 if timeout is None else float(timeout)
        return daemon.stop_event.is_set()

    monkeypatch.setattr(daemon._wake_event, "wait", spy_wait)
    daemon.run()

    assert tick_starts == [pytest.approx(200.0), pytest.approx(210.0), pytest.approx(215.0)]


def test_agp166_d_wake_during_wait_and_wake_during_tick_not_lost(
    dummy_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wyrocznia (d): `wake()` podczas czekania i `wake()` w trakcie `tick()` uruchamiają kolejny cykl < 1 s."""
    import threading
    import time
    import src.daemon as daemon_mod

    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "poll_interval_sec": 30, "idle_poll_interval_sec": 60, "idle_after_sec": 120}, ctrl)
    tick_times: list[float] = []
    ev1, in_t2, rel_t2, ev3 = threading.Event(), threading.Event(), threading.Event(), threading.Event()

    def fake_scan(_repo: Path) -> list[dict[str, Any]]:
        tick_times.append(time.monotonic())
        if len(tick_times) == 1:
            ev1.set()
        elif len(tick_times) == 2:
            in_t2.set()
            rel_t2.wait(timeout=3.0)
        elif len(tick_times) >= 3:
            ev3.set()
        return []

    monkeypatch.setattr(daemon_mod, "scan_tasks", fake_scan)
    daemon = TaskDaemon(target_repos=[dummy_repo], control_file=ctrl, dry_run=True)
    daemon.start()
    try:
        assert ev1.wait(timeout=2.0)
        time.sleep(0.05)
        t_wake1 = time.monotonic()
        daemon.wake()
        assert str(daemon.get_status()["last_activity_at"]).endswith("Z")
        assert in_t2.wait(timeout=1.0) and (tick_times[1] - t_wake1 < 1.0)
        daemon.wake()
        t_rel = time.monotonic()
        rel_t2.set()
        assert ev3.wait(timeout=1.0) and (tick_times[2] - t_rel < 1.0)
    finally:
        daemon.stop()
        daemon.join(timeout=2.0)
    assert not daemon.is_alive()
