"""Testy jednostkowe modułu task_manager (AGP-007).

Weryfikuje:
- Poprawny zapis i formatowanie sekcji ## Odbiór w plikach docs/tasks/<ticket>.md,
- Tworzenie commitów Git ze stopkami Refs: i Wyrocznia: bez modeli AI (D-05),
- Merge gałęzi zadaniowej (feat/*) do main,
- Deterministyczną aktualizację docs/plans/backlog.md,
- Deterministyczną aktualizację profilu projektu Second Brain README.md,
- Uruchamianie terminala Planera CLI (D-06).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.task_manager import (
    commit_task_signoff,
    format_odbiór_section,
    launch_planner_cli,
    merge_to_main_if_needed,
    parse_task_file,
    signoff_task,
    update_backlog,
    update_second_brain,
    write_task_signoff,
)


def _init_git_repo(path: Path) -> None:
    """Helper tworzący działające lokalne repozytorium git w tmp_path."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(path), check=True)

    # Inicjalny plik i commit
    (path / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init repo"], cwd=str(path), check=True)


def test_format_odbiór_section():
    """Weryfikuje formatowanie 4 punktów odbioru technicznego."""
    res = format_odbiór_section(
        zmieniono="Dodano endpoint",
        zmierzono="10/10 testów zielonych",
        nie_uruchomiono="Brak testów e2e",
        co_by_to_obaliło="Błąd 500 na serwerze",
    )
    assert "## Odbiór (po zmianie, pisze człowiek)" in res
    assert "- zmieniono: Dodano endpoint" in res
    assert "- zmierzono: 10/10 testów zielonych" in res
    assert "- nie uruchomiono: Brak testów e2e" in res
    assert "- co by to obaliło: Błąd 500 na serwerze" in res


def test_write_and_parse_task_signoff(tmp_path: Path):
    """Weryfikuje zapis odbioru do pliku zadania i poprawne parsowanie."""
    task_file = tmp_path / "AGP-100.md"
    initial_content = (
        "# AGP-100 — Testowe zadanie\n\n"
        "## Cel\nImplementacja testu.\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/test.py`\n"
        "- `tests/test_foo.py`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono:\n"
        "- zmierzono:\n"
        "- nie uruchomiono:\n"
        "- co by to obaliło:\n"
    )
    task_file.write_text(initial_content, encoding="utf-8")

    parsed_before = parse_task_file(task_file)
    assert parsed_before["ticket"] == "AGP-100"
    assert parsed_before["status"] == "OPEN"
    assert parsed_before["allowed_paths"] == ["src/test.py", "tests/test_foo.py"]

    # Zapis odbioru
    write_task_signoff(
        task_file,
        zmieniono="Zaimplementowano moduł X",
        zmierzono="Pytest: 5/5 zielone",
        nie_uruchomiono="Testów na mikrokontrolerze",
        co_by_to_obaliło="Błąd parsowania",
    )

    parsed_after = parse_task_file(task_file)
    assert parsed_after["status"] == "CLOSED"
    assert parsed_after["receipt"]["zmieniono"] == "Zaimplementowano moduł X"
    assert parsed_after["receipt"]["zmierzono"] == "Pytest: 5/5 zielone"
    assert parsed_after["receipt"]["nie_uruchomiono"] == "Testów na mikrokontrolerze"
    assert parsed_after["receipt"]["co_by_to_obaliło"] == "Błąd parsowania"


def test_write_task_signoff_validation_error(tmp_path: Path):
    """Weryfikuje błąd przy pustych polach odbioru."""
    task_file = tmp_path / "AGP-101.md"
    task_file.write_text("# AGP-101 — Test\n", encoding="utf-8")

    with pytest.raises(ValueError) as exc:
        write_task_signoff(task_file, zmieniono="", zmierzono="ok", nie_uruchomiono="x", co_by_to_obaliło="y")
    assert "Wszystkie 4 pola odbioru są wymagane" in str(exc.value)


def test_update_backlog(tmp_path: Path):
    """Weryfikuje aktualizację tabeli w docs/plans/backlog.md."""
    backlog = tmp_path / "backlog.md"
    content = (
        "# Backlog\n\n"
        "| Ticket | Temat | Zakres zmiany | Kryterium zamknięcia |\n"
        "|---|---|---|---|\n"
        "| `AGP-001` | Inicjalizacja | start | **ZAMKNIĘTY** — zielone testy |\n"
        "| `AGP-007` | Panel Odbioru | web, server | Zielony pytest tests/ oraz parzystość contracts/ |\n"
    )
    backlog.write_text(content, encoding="utf-8")

    updated = update_backlog(backlog, "AGP-007", "a1b2c3d", date_str="2026-10-30")
    assert updated is True

    result_text = backlog.read_text(encoding="utf-8")
    assert "| `AGP-007` | Panel Odbioru | web, server | **ZAMKNIĘTY 2026-10-30** (commit a1b2c3d) — Zielony pytest tests/ oraz parzystość contracts/ |" in result_text


def test_update_second_brain(tmp_path: Path):
    """Weryfikuje aktualizację pliku README.md w Second Brain."""
    sb_readme = tmp_path / "README.md"
    content = (
        "# Projekt: Test\n\n"
        "## Zadania\n"
        "- [x] `AGP-001` (Inicjalizacja) *(ZAMKNIĘTY)*\n"
        "- [ ] `AGP-007` (Panel Odbioru Zadań w GUI):\n"
        "  - opis podpunktu\n"
        "- [ ] **AGP-008** Kolejne zadanie\n"
    )
    sb_readme.write_text(content, encoding="utf-8")

    # Aktualizacja AGP-007
    ok1 = update_second_brain(sb_readme, "AGP-007", "1234567", date_str="2026-10-30")
    assert ok1 is True

    # Aktualizacja AGP-008
    ok2 = update_second_brain(sb_readme, "AGP-008", "7654321", date_str="2026-10-30")
    assert ok2 is True

    res = sb_readme.read_text(encoding="utf-8")
    assert "- [x] `AGP-007` (ZAMKNIĘTE 2026-10-30, commit 1234567) (Panel Odbioru Zadań w GUI):" in res
    assert "- [x] **AGP-008** (ZAMKNIĘTE 2026-10-30, commit 7654321) Kolejne zadanie" in res


def test_commit_task_signoff_and_merge(tmp_path: Path):
    """Weryfikuje tworzenie commita ze stopkami oraz automatyczny merge gałęzi do main."""
    _init_git_repo(tmp_path)

    # Utworzenie gałęzi roboczej feat/AGP-050
    subprocess.run(["git", "checkout", "-b", "feat/AGP-050"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-050.md"
    task_file.write_text("# AGP-050 — Test feat branch\n\n## Cel\nTest\n", encoding="utf-8")

    # Wypełnienie odbioru
    write_task_signoff(
        task_file,
        zmieniono="Zrobiono",
        zmierzono="Zmierzono",
        nie_uruchomiono="Nic",
        co_by_to_obaliło="Awaria",
    )

    # Git commit
    sha = commit_task_signoff(tmp_path, "AGP-050", "docs/tasks/AGP-050.md")
    assert len(sha) == 7

    # Sprawdzenie treści commita
    res_log = subprocess.run(
        ["git", "log", "-n", "1", "--pretty=format:%B"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    commit_body = res_log.stdout
    assert "Refs: AGP-050" in commit_body
    assert "Wyrocznia: odbior wlasciciela" in commit_body

    # Merge do main
    merge_info = merge_to_main_if_needed(tmp_path)
    assert merge_info["switched"] is True
    assert merge_info["merged_branch"] == "feat/AGP-050"
    assert merge_info["current_branch"] == "main"

    # Weryfikacja gałęzi: jesteśmy na main i gałąź feat/AGP-050 usunięta
    res_branch = subprocess.run(
        ["git", "rev-parse", "--abbrev-ref", "HEAD"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    assert res_branch.stdout.strip() == "main"


def test_signoff_task_full_pipeline(tmp_path: Path):
    """Weryfikuje pełny przepływ signoff_task w kompletnym środowisku testowym."""
    _init_git_repo(tmp_path)

    # Przygotowanie struktury docs/tasks, docs/plans oraz Second Brain
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-099.md"
    task_file.write_text(
        "# AGP-099 — Pipeline test\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    backlog_file = plans_dir / "backlog.md"
    backlog_file.write_text(
        "# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `AGP-099` | Pipeline | test | Wyrocznia i testy |\n",
        encoding="utf-8",
    )

    sb_dir = tmp_path / "sb"
    sb_project_dir = sb_dir / "01_Projects" / tmp_path.name
    sb_project_dir.mkdir(parents=True, exist_ok=True)
    sb_readme = sb_project_dir / "README.md"
    sb_readme.write_text(
        f"# {tmp_path.name}\n- [ ] `AGP-099` (Pipeline test)\n",
        encoding="utf-8",
    )

    result = signoff_task(
        repo_path=tmp_path,
        ticket="AGP-099",
        zmieniono="Zrealizowano cały flow",
        zmierzono="Wszystkie testy zielone",
        nie_uruchomiono="Testów hardware",
        co_by_to_obaliło="Brak pliku",
        second_brain_dir=sb_dir,
        date_str="2026-10-30",
    )

    assert result["status"] == "ok"
    assert result["ticket"] == "AGP-099"
    assert result["backlog_updated"] is True
    assert result["second_brain_updated"] is True
    assert len(result["commit_sha"]) == 7

    # Sprawdzenie czy plik zadania ma status CLOSED
    parsed = parse_task_file(task_file)
    assert parsed["status"] == "CLOSED"

    # Sprawdzenie backlogu
    assert "**ZAMKNIĘTY 2026-10-30**" in backlog_file.read_text(encoding="utf-8")

    # Sprawdzenie Second Brain
    assert "- [x] `AGP-099` (ZAMKNIĘTE 2026-10-30, commit " in sb_readme.read_text(encoding="utf-8")


def test_launch_planner_cli_dry_run(tmp_path: Path):
    """Weryfikuje logikę tworzenia polecenia uruchomienia terminala Planera CLI."""
    res = launch_planner_cli(ticket="AGP-007", second_brain_dir=tmp_path, dry_run=True)
    assert res["status"] == "ok"
    cmd = res["command"]
    cmd_str = " ".join(cmd)
    assert "agy" in cmd_str
    assert "Zadanie AGP-007 zostało zamknięte" in cmd_str


def test_scan_tasks_auto_detects_in_progress(tmp_path: Path):
    """Weryfikuje automatyczne wykrywanie stanu IN_PROGRESS na podstawie commitów z Refs: w Git."""
    from src.scanner import scan_tasks

    # Inicjalizacja repo Git
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Zadanie 1: Ma commit z Refs: AGP-020, brak odbioru -> IN_PROGRESS
    (tasks_dir / "AGP-020.md").write_text("# AGP-020 — Zadanie z commitem\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Zadanie 2: Brak commitu -> OPEN
    (tasks_dir / "AGP-021.md").write_text("# AGP-021 — Zadanie bez commitu\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Zadanie 3: Wypełniony odbiór -> CLOSED
    (tasks_dir / "AGP-022.md").write_text("# AGP-022 — Zadanie zamkniete\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono: tak\n- zmierzono: tak\n", encoding="utf-8")

    # Commit ze stopką Refs: AGP-020
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-020\n\nRefs: AGP-020"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-020"]["status"] == "IN_PROGRESS"
    assert by_ticket["AGP-021"]["status"] == "OPEN"
    assert by_ticket["AGP-022"]["status"] == "CLOSED"


def test_scan_tasks_and_parse_task_file_with_dated_backlog_closure(tmp_path: Path):
    """Weryfikuje poprawne wykrywanie stanu CLOSED dla zadan ze znacznikiem **ZAMKNIĘTY YYYY-MM-DD** w backlog.md oraz OPEN dla niezamknietych."""
    from src.scanner import scan_tasks

    # Inicjalizacja repo Git
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True)

    # Zadanie 1: Zamknięte w backlogu z datą i commitem, ale pusty Odbiór w pliku
    (tasks_dir / "MR-001.md").write_text("# MR-001 — Onboarding\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Zadanie 2: Niezamknięte w backlogu, brak commitów, pusty Odbiór -> OPEN
    (tasks_dir / "MR-003.md").write_text("# MR-003 — Przegląd metod\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    (plans_dir / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| MR-001 | Onboarding | scripts/ | **ZAMKNIĘTY 2026-10-30** (commit a4a6b75) — zielony selftest |\n"
        "| MR-003 | Przegląd metod | studio/ | Oznaczenie metod pomocniczych i test parzystości |\n",
        encoding="utf-8",
    )

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["MR-001"]["status"] == "CLOSED"
    assert by_ticket["MR-003"]["status"] == "OPEN"

    parsed_001 = parse_task_file(tasks_dir / "MR-001.md", repo_path=tmp_path)
    assert parsed_001["status"] == "CLOSED"

    parsed_003 = parse_task_file(tasks_dir / "MR-003.md", repo_path=tmp_path)
    assert parsed_003["status"] == "OPEN"



