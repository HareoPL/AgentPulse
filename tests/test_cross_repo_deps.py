"""Testy modułu cross_repo_deps — rozwiązywanie zależności między repozytoriami (AGP-067).

Wyrocznia:
- (a) B-002 z Wymaga: A-001 z innego repozytorium: przy A-001 FENCED zadanie jest zablokowane
      z blocked_by_repo == {"A-001": "repoA"}, przy A-001 CLOSED odblokowane;
- (b) nieznany ticket -> zablokowane z ostrzeżeniem „w monitorowanych repozytoriach”;
- (c) ticket w dwóch repozytoriach -> zablokowane z ostrzeżeniem o niejednoznaczności;
- (d) cykl A-001 -> B-001 -> A-001 przez dwa repozytoria -> has_dependency_cycle w obu;
- (e) dla zależności lokalnych wynik jak dziś (parzystość z danymi z tests/test_scanner.py).
"""
from __future__ import annotations

from src.cross_repo_deps import (
    WARNING_AMBIGUOUS_DEP,
    WARNING_UNKNOWN_DEP,
    apply_cross_repo_overlay,
    resolve_cross_repo,
)


def test_a_cross_repo_dependency_blocks_when_fenced_and_unblocks_when_closed() -> None:
    """(a) B-002 z Wymaga: A-001 z innego repozytorium: przy A-001 FENCED zablokowane z blocked_by_repo, przy CLOSED odblokowane."""
    # Stan 1: A-001 jest FENCED w repoA
    tasks_by_repo = {
        "repoA": [
            {"ticket": "A-001", "status": "FENCED", "depends_on": []},
        ],
        "repoB": [
            {"ticket": "B-002", "status": "FENCED", "depends_on": ["A-001"]},
        ],
    }

    overlay = resolve_cross_repo(tasks_by_repo)
    b002 = overlay[("repoB", "B-002")]
    assert b002["is_blocked"] is True
    assert b002["blocked_by"] == ["A-001"]
    assert b002["blocked_by_repo"] == {"A-001": "repoA"}
    assert b002["has_dependency_cycle"] is False
    assert b002["dependency_warnings"] == []

    # Stan 2: A-001 zostaje odebrane i ma status CLOSED
    tasks_by_repo["repoA"][0]["status"] = "CLOSED"
    overlay_closed = resolve_cross_repo(tasks_by_repo)
    b002_unblocked = overlay_closed[("repoB", "B-002")]
    assert b002_unblocked["is_blocked"] is False
    assert b002_unblocked["blocked_by"] == []
    assert b002_unblocked["blocked_by_repo"] == {}
    assert b002_unblocked["has_dependency_cycle"] is False
    assert b002_unblocked["dependency_warnings"] == []


def test_b_unknown_dependency_blocks_with_warning() -> None:
    """(b) Nieznany ticket -> zablokowane z ostrzeżeniem „w monitorowanych repozytoriach”."""
    tasks_by_repo = {
        "repoA": [
            {"ticket": "A-001", "status": "FENCED", "depends_on": ["UNKNOWN-999"]},
        ],
        "repoB": [
            {"ticket": "B-001", "status": "FENCED", "depends_on": []},
        ],
    }

    overlay = resolve_cross_repo(tasks_by_repo)
    a001 = overlay[("repoA", "A-001")]
    assert a001["is_blocked"] is True
    assert a001["blocked_by"] == ["UNKNOWN-999"]
    assert a001["blocked_by_repo"] == {}
    assert a001["dependency_warnings"] == [
        WARNING_UNKNOWN_DEP.format(ticket="UNKNOWN-999")
    ]


def test_c_ambiguous_dependency_in_multiple_repos_blocks_with_warning() -> None:
    """(c) Ticket w dwóch repozytoriach -> zablokowane z ostrzeżeniem o niejednoznaczności (bez zgadywania)."""
    tasks_by_repo = {
        "repoA": [
            {"ticket": "DUP-001", "status": "CLOSED", "depends_on": []},
        ],
        "repoB": [
            {"ticket": "DUP-001", "status": "FENCED", "depends_on": []},
        ],
        "repoC": [
            {"ticket": "C-001", "status": "FENCED", "depends_on": ["DUP-001"]},
        ],
    }

    overlay = resolve_cross_repo(tasks_by_repo)
    c001 = overlay[("repoC", "C-001")]
    assert c001["is_blocked"] is True
    assert c001["blocked_by"] == ["DUP-001"]
    assert c001["blocked_by_repo"] == {}  # Zakaz zgadywania i automatycznego rozstrzygania
    expected_warning = WARNING_AMBIGUOUS_DEP.format(
        ticket="DUP-001", repos="repoA, repoB"
    )
    assert c001["dependency_warnings"] == [expected_warning]


def test_d_cross_repo_cycle_detected_in_all_participating_repos() -> None:
    """(d) Cykl A-001 -> B-001 -> A-001 przez dwa repozytoria -> has_dependency_cycle w obu."""
    tasks_by_repo = {
        "repoA": [
            {"ticket": "A-001", "status": "FENCED", "depends_on": ["B-001"]},
        ],
        "repoB": [
            {"ticket": "B-001", "status": "FENCED", "depends_on": ["A-001"]},
        ],
    }

    overlay = resolve_cross_repo(tasks_by_repo)
    a001 = overlay[("repoA", "A-001")]
    b001 = overlay[("repoB", "B-001")]

    assert a001["has_dependency_cycle"] is True
    assert a001["is_blocked"] is True
    assert b001["has_dependency_cycle"] is True
    assert b001["is_blocked"] is True


def test_e_local_dependencies_parity_with_scanner_behavior() -> None:
    """(e) Dla zależności lokalnych wynik jak dziś (parzystość z danymi z tests/test_scanner.py)."""
    tasks_by_repo = {
        "single_repo": [
            {
                "ticket": "AGP-001",
                "status": "CLOSED",
                "depends_on": [],
                "dependency_warnings": [],
            },
            {
                "ticket": "AGP-002",
                "status": "FENCED",
                "depends_on": ["AGP-001"],
                "dependency_warnings": [],
            },
            {
                "ticket": "AGP-003",
                "status": "FENCED",
                "depends_on": ["AGP-002"],
                "dependency_warnings": [],
            },
            {
                "ticket": "AGP-022",
                "status": "FENCED",
                "depends_on": ["AGP-001"],
                "dependency_warnings": [
                    "pominięto identyfikatory w objaśnieniu: AGP-021",
                    "pole Wymaga wskazuje samo zadanie",
                ],
            },
        ],
    }

    apply_cross_repo_overlay(tasks_by_repo)
    by_ticket = {t["ticket"]: t for t in tasks_by_repo["single_repo"]}

    # AGP-001: CLOSED, brak blokad
    assert by_ticket["AGP-001"]["is_blocked"] is False
    assert by_ticket["AGP-001"]["blocked_by"] == []
    assert by_ticket["AGP-001"]["blocked_by_repo"] == {}

    # AGP-002: wymaga AGP-001 (CLOSED) -> odblokowane
    assert by_ticket["AGP-002"]["is_blocked"] is False
    assert by_ticket["AGP-002"]["blocked_by"] == []
    assert by_ticket["AGP-002"]["blocked_by_repo"] == {}

    # AGP-003: wymaga AGP-002 (FENCED) -> zablokowane lokalnie
    assert by_ticket["AGP-003"]["is_blocked"] is True
    assert by_ticket["AGP-003"]["blocked_by"] == ["AGP-002"]
    assert by_ticket["AGP-003"]["blocked_by_repo"] == {}

    # AGP-022: ostrzeżenia z parsowania pola Wymaga zachowane
    assert by_ticket["AGP-022"]["is_blocked"] is False
    assert by_ticket["AGP-022"]["dependency_warnings"] == [
        "pominięto identyfikatory w objaśnieniu: AGP-021",
        "pole Wymaga wskazuje samo zadanie",
    ]


def test_f_three_consumers_see_same_cross_repo_block_and_unblock(tmp_path: Path) -> None:
    """(f) Ten sam wynik z trzech konsumentów: /api/pulse, cykl demona (dry_run) i launcher widzą tę samą blokadę.

    Po zamknięciu zależności w repozytorium A (commit odbioru) wszystkie trzy widzą odblokowanie
    BEZ zmiany w repozytorium B (pamięć skanu B nietknięta).
    """
    import json
    import subprocess
    import threading
    import urllib.request
    import pytest
    from src.daemon import TaskDaemon, save_daemon_control
    from src.db import init_schema, open_db
    from src.launcher import TaskBlockedError, launch_agent_cli
    from src.scanner import scan_and_save
    from src.server import create_server

    repoA = tmp_path / "repoA"
    repoB = tmp_path / "repoB"
    repoA.mkdir(parents=True, exist_ok=True)
    repoB.mkdir(parents=True, exist_ok=True)

    # Inicjalizacja git w repoA i repoB
    for r in (repoA, repoB):
        subprocess.run(["git", "init", "-b", "main"], cwd=str(r), check=True, capture_output=True)
        subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(r), check=True)
        subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(r), check=True)
        (r / ".gitignore").write_text("*.db*\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(r), check=True)
        subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(r), check=True, capture_output=True)

    # Zadanie RA-001 w repoA (FENCED)
    tasksA = repoA / "docs" / "tasks"
    tasksA.mkdir(parents=True, exist_ok=True)
    (tasksA / "RA-001.md").write_text(
        "# RA-001 — Zadanie w repoA\n\n"
        "> **Rola:** python-backend-developer\n"
        "> **Wymaga:** brak\n\n"
        "## Cel\nBazowe zadanie A\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repoA), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-067 RA-001"], cwd=str(repoA), check=True, capture_output=True)

    # Zadanie RB-002 w repoB (FENCED, wymaga RA-001)
    tasksB = repoB / "docs" / "tasks"
    tasksB.mkdir(parents=True, exist_ok=True)
    (tasksB / "RB-002.md").write_text(
        "# RB-002 — Zadanie w repoB\n\n"
        "> **Rola:** python-backend-developer\n"
        "> **Wymaga:** RA-001\n\n"
        "## Cel\nZadanie B zależne od RA-001\n\n"
        "## Dozwolone ścieżki\n- `src/b\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(repoB), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-067 RB-002"], cwd=str(repoB), check=True, capture_output=True)

    # Inicjalizacja bazy SQLite i wstępny zapis skanów obu repozytoriów
    db_file = tmp_path / "agentpulse.db"
    conn = open_db(db_file)
    init_schema(conn)
    scan_and_save(repoA, conn)
    scan_and_save(repoB, conn)
    conn.close()

    # Konfiguracja sterowania demona
    control_file = tmp_path / "daemon_control.json"
    save_daemon_control(
        {
            "mode": "auto",
            "global_pause": False,
            "repositories": {
                "repoA": {"enabled": True, "execution_mode": "sequential", "max_concurrent_agents": 1},
                "repoB": {"enabled": True, "execution_mode": "sequential", "max_concurrent_agents": 1},
            },
        },
        control_file,
    )

    # Start serwera HTTP testowego
    server = create_server(
        host="127.0.0.1",
        port=0,
        db_path=db_file,
        repo_root=tmp_path,
    )
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        # === ETAP 1: RA-001 jest FENCED — weryfikacja blokady we wszystkich 3 konsumentach ===

        # 1. Konsument 1: /api/pulse
        pulse_url = f"http://127.0.0.1:{port}/api/pulse"
        with urllib.request.urlopen(pulse_url, timeout=3.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        repoB_data = next((r for r in data["repositories"] if r["name"] == "repoB"), None)
        assert repoB_data is not None
        rb002_task = next((t for t in repoB_data["tasks"] if t["ticket"] == "RB-002"), None)
        assert rb002_task is not None
        assert rb002_task["is_blocked"] is True
        assert rb002_task["blocked_by"] == ["RA-001"]
        assert rb002_task["blocked_by_repo"] == {"RA-001": "repoA"}

        # 2. Konsument 2: cykl demona (dry_run)
        dispatched: list[str] = []
        daemon = TaskDaemon(
            target_repos=[repoA, repoB],
            control_file=control_file,
            launcher_func=lambda repo_path=None, ticket=None, **kw: (dispatched.append(ticket) or {"status": "ok", "ticket": ticket}),
            git_clean_checker=lambda _: True,
            dry_run=True,
        )
        daemon.tick()
        assert "RB-002" not in dispatched, "Demon nie może wystartować zadania zablokowanego cross-repo"

        # 3. Konsument 3: launcher (launch_agent_cli)
        with pytest.raises(TaskBlockedError) as exc_info:
            launch_agent_cli(repoB, "RB-002", ai_tool="agy", dry_run=True)
        assert "repoA" in str(exc_info.value), f"Komunikat 409 musi podawać repozytorium blokady: {exc_info.value}"
        assert "RA-001" in str(exc_info.value)

        # === ETAP 2: Odbiór RA-001 w repoA (repoB pozostaje całkowicie nietknięte!) ===

        (tasksA / "RA-001.md").write_text(
            "# RA-001 — Zadanie w repoA\n\n"
            "> **Rola:** python-backend-developer\n"
            "> **Wymaga:** brak\n\n"
            "## Cel\nBazowe zadanie A\n\n"
            "## Dozwolone ścieżki\n- `src/a\\.py`\n\n"
            "## Odbiór\n"
            "- zmieniono: zaimplementowano funkcjonalność bazową\n"
            "- zmierzono: testy jednostkowe 100% zielone\n"
            "- nie uruchomiono: brak\n"
            "- co by to obaliło: błąd testów integracyjnych\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(repoA), check=True)
        subprocess.run(["git", "commit", "-m", "docs(tasks): odbior RA-001"], cwd=str(repoA), check=True, capture_output=True)

        # Aktualizacja skanu tylko repozytorium A w bazie danych
        conn_rescan = open_db(db_file)
        scan_and_save(repoA, conn_rescan)
        conn_rescan.close()

        # === ETAP 3: Weryfikacja odblokowania we wszystkich 3 konsumentach ===

        # 1. Konsument 1: /api/pulse
        with urllib.request.urlopen(pulse_url, timeout=3.0) as resp:
            data2 = json.loads(resp.read().decode("utf-8"))
        repoB_data2 = next((r for r in data2["repositories"] if r["name"] == "repoB"), None)
        assert repoB_data2 is not None
        rb002_task2 = next((t for t in repoB_data2["tasks"] if t["ticket"] == "RB-002"), None)
        assert rb002_task2 is not None
        assert rb002_task2["is_blocked"] is False
        assert rb002_task2["blocked_by"] == []
        assert rb002_task2["blocked_by_repo"] == {}

        # 2. Konsument 2: cykl demona (dry_run)
        dispatched.clear()
        daemon.tick()
        assert "RB-002" in dispatched, "Demon musi wystartować odblokowane zadanie RB-002"

        # 3. Konsument 3: launcher (launch_agent_cli)
        res_launcher = launch_agent_cli(repoB, "RB-002", ai_tool="agy", dry_run=True)
        assert res_launcher.get("status") == "ok"
        assert res_launcher.get("ticket") == "RB-002"

    finally:
        server.shutdown()
        server.server_close()


def test_launcher_overlay_does_not_scan_root_or_fail_on_permission_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AGP-084: launcher overlay nie skanuje root '/' i nie rzuca PermissionError na niedostępnych folderach."""
    from src.launcher import _apply_launcher_cross_repo_overlay
    from src import workspace_repos

    repo = tmp_path / "DirectRepo"
    (repo / ".git").mkdir(parents=True)
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "tasks" / "DR-001.md").write_text(
        "# DR-001\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n## Cel\nTest\n",
        encoding="utf-8",
    )

    scanned_roots: list[Path] = []
    real_scan = workspace_repos._scan_workspace

    def spy_scan(root: Path) -> list[Path]:
        scanned_roots.append(root)
        return real_scan(root)

    monkeypatch.setattr(workspace_repos, "_scan_workspace", spy_scan)
    task_data = {"ticket": "DR-001"}

    _apply_launcher_cross_repo_overlay(repo, task_data)

    assert task_data.get("ticket") == "DR-001"
    assert not any(r == r.parent for r in scanned_roots), "Skaner nie może nigdy otrzymać katalogu głównego systemu plików"
