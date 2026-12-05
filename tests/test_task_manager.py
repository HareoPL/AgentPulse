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
    TaskBlockedError,
    commit_task_signoff,
    detect_base_branch,
    find_task_branch,
    format_odbiór_section,
    launch_agent_cli,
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
    path.mkdir(parents=True, exist_ok=True)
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
    assert parsed_before["status"] == "FENCED"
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


def test_write_task_signoff_with_regex_escape_characters(tmp_path: Path):
    """Weryfikuje, że tekst odbioru zawierający znaki ucieczki (\\d, \\s, ścieżki Windows) nie powoduje błędu re.PatternError."""
    task_file = tmp_path / "AGP-102.md"
    task_file.write_text(
        "# AGP-102 — Test znaków specjalnych\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono:\n"
        "- zmierzono:\n",
        encoding="utf-8",
    )

    write_task_signoff(
        task_file,
        zmieniono=r"Wdrożono wzorce \d+ oraz \s+ i ścieżkę C:\Users\Jan\file",
        zmierzono="10/10 testów zielonych",
        nie_uruchomiono="Środowiska CI",
        co_by_to_obaliło=r"Pojawienie się wzorca [A-Z]+-\d+ poza formatem",
    )

    parsed = parse_task_file(task_file)
    assert parsed["status"] == "CLOSED"
    assert r"\d+" in parsed["receipt"]["zmieniono"]
    assert r"[A-Z]+-\d+" in parsed["receipt"]["co_by_to_obaliło"]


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

    # Aktualizacja bez przekazania SHA (przed commitem w Standardzie 1.8.5)
    updated_no_sha = update_backlog(backlog, "AGP-001", date_str="2026-10-30")
    assert updated_no_sha is True
    res_no_sha = backlog.read_text(encoding="utf-8")
    assert "| `AGP-001` | Inicjalizacja | start | **ZAMKNIĘTY 2026-10-30** — zielone testy |" in res_no_sha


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
    """Weryfikuje pełny przepływ signoff_task w kompletnym środowisku testowym ze Standardem 1.8.5."""
    _init_git_repo(tmp_path)

    # Przełączenie na gałąź zadaniową feat/AGP-099
    subprocess.run(["git", "checkout", "-b", "feat/AGP-099"], cwd=str(tmp_path), check=True)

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

    # Second Brain znajduje się poza katalogiem repozytorium (zgodnie ze strukturą workspace'u)
    sb_dir = tmp_path.parent / f"sb_{tmp_path.name}"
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
    assert result["branch"] == "main"
    assert result["merged_branch"] == "feat/AGP-099"
    assert result["backlog_updated"] is True
    assert result["second_brain_updated"] is True
    assert len(result["commit_sha"]) == 7

    # 1. Weryfikacja czystości drzewa roboczego na main (zero niezacommitowanych plików)
    res_status = subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    assert res_status.stdout.strip() == "", f"Drzewo robocze nie jest czyste: {res_status.stdout}"

    # 2. Weryfikacja commita: OBA pliki (task_file i backlog) zacommitowane w commicie sign-off
    res_diff_tree = subprocess.run(
        ["git", "diff-tree", "--no-commit-id", "--name-only", "-r", "HEAD"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    committed_files = res_diff_tree.stdout.strip().splitlines()
    assert "docs/tasks/AGP-099.md" in committed_files
    assert "docs/plans/backlog.md" in committed_files

    # 3. Weryfikacja treści wiadomości commita i stopek
    res_log = subprocess.run(
        ["git", "log", "-n", "1", "--pretty=format:%B"],
        cwd=str(tmp_path),
        capture_output=True,
        text=True,
        check=True,
    )
    commit_body = res_log.stdout
    assert "docs(tasks): odbior wlasciciela i zamkniecie zadania AGP-099" in commit_body
    assert "Refs: AGP-099" in commit_body
    assert "Wyrocznia: odbior wlasciciela" in commit_body

    # 4. Sprawdzenie czy plik zadania ma status CLOSED
    parsed = parse_task_file(task_file)
    assert parsed["status"] == "CLOSED"

    # 5. Sprawdzenie backlogu
    assert "**ZAMKNIĘTY 2026-10-30**" in backlog_file.read_text(encoding="utf-8")

    # 6. Sprawdzenie Second Brain
    assert "- [x] `AGP-099` (ZAMKNIĘTE 2026-10-30, commit " in sb_readme.read_text(encoding="utf-8")


def test_launch_planner_cli_dry_run(tmp_path: Path):
    """Weryfikuje logikę tworzenia polecenia uruchomienia terminala Planera CLI."""
    res = launch_planner_cli(ticket="AGP-007", second_brain_dir=tmp_path, dry_run=True)
    assert res["status"] == "ok"
    cmd = res["command"]
    cmd_str = " ".join(cmd)
    assert "agy" in cmd_str
    assert "Zadanie AGP-007 zostało zamknięte" in cmd_str
    if "agy" in cmd_str:
        assert "-i" in cmd_str


def test_launch_planner_cli_with_feature_and_model_choice(tmp_path: Path):
    """Weryfikuje AGP-010: generowanie promptu wywiadu 3 Warstw, wybór narzędzia i pliku kanonu."""
    # 1. Test z narzędziem agy (Gemini)
    res_agy = launch_planner_cli(
        feature_description="Formularz planowania nowej funkcjonalności w GUI",
        ai_tool="agy",
        repo_name="AgentPulse",
        repo_key="AGP",
        second_brain_dir=tmp_path,
        dry_run=True,
    )
    assert res_agy["status"] == "ok"
    cmd_agy_str = " ".join(res_agy["command"])
    assert "agy" in cmd_agy_str
    assert "-i" in cmd_agy_str
    assert "GEMINI.md" in cmd_agy_str
    assert "3 Warstw (DLACZEGO -> CO -> JAK)" in cmd_agy_str
    assert "Formularz planowania nowej funkcjonalności w GUI" in cmd_agy_str
    assert "01_Projects/AgentPulse/README.md" in cmd_agy_str
    assert "docs/tasks/AGP-NNN.md" in cmd_agy_str

    # 2. Test z narzędziem claude (Claude Code)
    res_claude = launch_planner_cli(
        feature_description="Eksport danych do CSV",
        ai_tool="claude",
        repo_name="monthly_report",
        repo_key="MR",
        second_brain_dir=tmp_path,
        dry_run=True,
    )
    assert res_claude["status"] == "ok"
    cmd_claude_str = " ".join(res_claude["command"])
    assert "claude" in cmd_claude_str
    assert "CLAUDE.md" in cmd_claude_str
    assert "Eksport danych do CSV" in cmd_claude_str
    assert "docs/tasks/MR-NNN.md" in cmd_claude_str


def test_scan_tasks_auto_detects_in_progress(tmp_path: Path):
    """Weryfikuje automatyczne wykrywanie stanu IN_PROGRESS na podstawie commitów z Refs: w Git."""
    from src.scanner import scan_tasks

    # Inicjalizacja repo Git
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Zadanie 1: Ma commit z Refs: AGP-020, brak odbioru -> READY_FOR_REVIEW (AGP-026)
    (tasks_dir / "AGP-020.md").write_text("# AGP-020 — Zadanie z commitem\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Zadanie 2: Brak commitu i brak gałęzi -> FENCED
    (tasks_dir / "AGP-021.md").write_text("# AGP-021 — Zadanie bez commitu\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Zadanie 3: Wypełniony odbiór (co najmniej 5 znaków w każdym polu) -> CLOSED
    (tasks_dir / "AGP-022.md").write_text("# AGP-022 — Zadanie zamkniete\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono: zaimplementowano funkcjonalnosc\n- zmierzono: test jednostkowy passed\n", encoding="utf-8")

    # Zadanie 4: Posiada gałąź zadaniową, lecz brak commitów implementacyjnych -> IN_PROGRESS (AGP-026)
    (tasks_dir / "AGP-023.md").write_text("# AGP-023 — Zadanie w toku\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Dodanie pliku kodu produkcyjnego poza płotem, aby commit stanowił zmianę implementacyjną
    (tmp_path / "src").mkdir(parents=True, exist_ok=True)
    (tmp_path / "src" / "feature.py").write_text("print('feat')", encoding="utf-8")

    # Commit ze stopką Refs: AGP-020
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-020\n\nRefs: AGP-020"], cwd=str(tmp_path), check=True)

    # Gałąź zadaniowa utworzona po commicie początkowym
    subprocess.run(["git", "branch", "feat/AGP-023-work", "main"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-020"]["status"] == "READY_FOR_REVIEW"
    assert by_ticket["AGP-021"]["status"] == "FENCED"
    assert by_ticket["AGP-022"]["status"] == "CLOSED"
    assert by_ticket["AGP-023"]["status"] == "IN_PROGRESS"


def test_scan_tasks_and_parse_task_file_with_dated_backlog_closure(tmp_path: Path):
    """Weryfikuje poprawne wykrywanie stanu CLOSED dla zadan ze znacznikiem **ZAMKNIĘTY YYYY-MM-DD** w backlog.md oraz FENCED dla zapłotowanych."""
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

    # Zadanie 2: Niezamknięte w backlogu, brak commitów, pusty Odbiór -> FENCED
    (tasks_dir / "MR-003.md").write_text("# MR-003 — Przegląd metod\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    (plans_dir / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| MR-001 | Onboarding | scripts/ | **ZAMKNIĘTY 2026-10-30** (commit a4a6b75) — zielony selftest |\n"
        "| MR-003 | Przegląd metod | studio/ | Oznaczenie metod pomocniczych i test parzystości |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): setup MR-001 and MR-003"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["MR-001"]["status"] == "CLOSED"
    assert by_ticket["MR-003"]["status"] == "FENCED"

    parsed_001 = parse_task_file(tasks_dir / "MR-001.md", repo_path=tmp_path)
    assert parsed_001["status"] == "CLOSED"

    parsed_003 = parse_task_file(tasks_dir / "MR-003.md", repo_path=tmp_path)
    assert parsed_003["status"] == "FENCED"


def test_strict_receipt_validation_requires_minimum_5_chars(tmp_path: Path):
    """Weryfikuje rygorystyczna walidacje odbioru (wymagane >= 5 znakow po dwukropku)."""
    from src.scanner import scan_tasks

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Zadanie 1: Puste szablony -> FENCED (nie moze byc CLOSED)
    (tasks_dir / "AGP-030.md").write_text(
        "# AGP-030 — Puste szablony\n\n## Cel\nCel\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # Zadanie 2: Zbyt krotkie wpisy (< 5 znakow) -> FENCED (nie moze byc CLOSED)
    (tasks_dir / "AGP-031.md").write_text(
        "# AGP-031 — Krotkie wpisy\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono: ok\n- zmierzono: tak\n",
        encoding="utf-8",
    )

    # Zadanie 3: Jedno pole dlugie, drugie krotkie -> FENCED (nie moze byc CLOSED)
    (tasks_dir / "AGP-032.md").write_text(
        "# AGP-032 — Jedno za krotkie\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono: poprawiono modul calkowicie\n- zmierzono: tak\n",
        encoding="utf-8",
    )

    # Zadanie 4: Oba pola maja co najmniej 5 znakow -> CLOSED
    (tasks_dir / "AGP-033.md").write_text(
        "# AGP-033 — Wypelnione oba pola\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono: 12345\n- zmierzono: abcde\n",
        encoding="utf-8",
    )

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-030"]["status"] == "FENCED"
    assert by_ticket["AGP-031"]["status"] == "FENCED"
    assert by_ticket["AGP-032"]["status"] == "FENCED"
    assert by_ticket["AGP-033"]["status"] == "CLOSED"

    # Weryfikacja rowniez przez parse_task_file
    assert parse_task_file(tasks_dir / "AGP-030.md", repo_path=tmp_path)["status"] == "FENCED"
    assert parse_task_file(tasks_dir / "AGP-031.md", repo_path=tmp_path)["status"] == "FENCED"
    assert parse_task_file(tasks_dir / "AGP-032.md", repo_path=tmp_path)["status"] == "FENCED"
    assert parse_task_file(tasks_dir / "AGP-033.md", repo_path=tmp_path)["status"] == "CLOSED"


def test_backlog_only_tasks_included_in_scanner(tmp_path: Path):
    """Weryfikuje uwzglednianie zadan z tabeli docs/plans/backlog.md bez plikow w docs/tasks/."""
    from src.scanner import scan_tasks

    _init_git_repo(tmp_path)

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True)

    (plans_dir / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-040` | Zadanie zamkniete w backlogu | core/ | **ZAMKNIĘTY 2026-10-30** (commit 1111111) |\n"
        "| `AGP-041` | Zadanie z commitem bez pliku | web/ | Wdrozenie w toku |\n"
        "| `AGP-042` | Zadanie czysto planowane | docs/ | Planowane na przyszlosc |\n",
        encoding="utf-8",
    )

    # Commit dla AGP-041
    (tmp_path / "dummy.txt").write_text("test", encoding="utf-8")
    subprocess.run(["git", "add", "dummy.txt"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: praca nad AGP-041\n\nRefs: AGP-041"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert "AGP-040" in by_ticket
    assert by_ticket["AGP-040"]["status"] == "CLOSED"
    assert by_ticket["AGP-040"]["title"] == "Zadanie zamkniete w backlogu"

    assert "AGP-041" in by_ticket
    assert by_ticket["AGP-041"]["status"] == "READY_FOR_REVIEW"

    assert "AGP-042" in by_ticket
    assert by_ticket["AGP-042"]["status"] == "NEED_FENCE"
    assert by_ticket["AGP-042"]["allowed_paths"] == []


def test_git_log_all_detects_commits_on_feature_branch(tmp_path: Path):
    """Weryfikuje, ze git log --all wykrywa commity na galezi zadaniowej nawet gdy HEAD jest na main."""
    from src.scanner import scan_committed_tickets, scan_tasks

    _init_git_repo(tmp_path)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    (tasks_dir / "AGP-055.md").write_text("# AGP-055 — Feature branch task\n\n## Cel\nCel\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # Tworzymy commit poczatkowy na main
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup task AGP-055"], cwd=str(tmp_path), check=True)

    # Tworzymy nowa galaz feat/AGP-055 i robimy commit z Refs: AGP-055
    subprocess.run(["git", "checkout", "-b", "feat/AGP-055"], cwd=str(tmp_path), check=True)
    (tmp_path / "feat.txt").write_text("feature content", encoding="utf-8")
    subprocess.run(["git", "add", "feat.txt"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat(core): implementacja\n\nRefs: AGP-055"], cwd=str(tmp_path), check=True)

    # Przelaczamy z powrotem na main (HEAD nie ma commita z Refs na swojej galezi!)
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)

    # scan_committed_tickets z --all musi wykryc AGP-055
    committed = scan_committed_tickets(tmp_path)
    assert "AGP-055" in committed

    # scan_tasks musi oznaczyc AGP-055 jako READY_FOR_REVIEW (poniewaz posiada commit ze stopka Refs: AGP-055)
    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}
    assert by_ticket["AGP-055"]["status"] == "READY_FOR_REVIEW"

    # parse_task_file z repo_path rowniez musi widziec READY_FOR_REVIEW (poniewaz posiada commit implementacyjny)
    parsed = parse_task_file(tasks_dir / "AGP-055.md", repo_path=tmp_path)
    assert parsed["status"] == "READY_FOR_REVIEW"


def test_launch_agent_cli_creates_branch_and_command(tmp_path: Path, monkeypatch):
    """Weryfikuje tworzenie gałęzi feat/<TICKET>-<slug> oraz komendy terminala CLI dla dedykowanego agenta."""
    from src.task_manager import launch_agent_cli

    _init_git_repo(tmp_path)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_file = tasks_dir / "AGP-060.md"
    task_file.write_text(
        "# AGP-060 — Implementacja nowego komponentu UI\n\n"
        "> **Rola:** `ui-developer`\n\n"
        "## Cel\nCel\n\n"
        "## Dozwolone ścieżki\n- `web/component.js`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): dodanie AGP-060\n\nRefs: AGP-060"], cwd=str(tmp_path), check=True)

    # 1. Przebieg na czystym repozytorium z dry_run=False i mock Popen
    popen_called = []
    orig_popen = subprocess.Popen

    def mock_popen(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] != "git":
            popen_called.append((cmd, kwargs.get("cwd")))

            class MockProc:
                pid = 1234

            return MockProc()
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", mock_popen)

    res = launch_agent_cli(tmp_path, "AGP-060", use_worktree=False)
    assert res["status"] == "ok"
    assert res["ticket"] == "AGP-060"
    assert res["role"] == "ui-developer"
    assert res["branch"] == "feat/AGP-060-implementacja-nowego-komponentu-ui"
    assert len(popen_called) == 1
    assert popen_called[0][1] == str(tmp_path)
    cmd = popen_called[0][0]
    assert any("ui-developer" in arg for arg in cmd)
    if any("agy" in arg for arg in cmd):
        assert any("-i" in arg for arg in cmd)

    # Weryfikacja, że gałąź została utworzona i zacheckoutowana w Git
    res_branch = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "--abbrev-ref", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert res_branch.stdout.strip() == "feat/AGP-060-implementacja-nowego-komponentu-ui"

    # 2. Ponowne uruchomienie re-używa istniejącą gałąź
    res2 = launch_agent_cli(tmp_path, "AGP-060", dry_run=True)
    assert res2["status"] == "ok"
    assert res2["branch"] == "feat/AGP-060-implementacja-nowego-komponentu-ui"


def test_launch_agent_cli_dirty_tree_auto_worktree_or_explicit_fail(tmp_path: Path):
    """Weryfikuje AGP-023: launch_agent_cli przy brudnym repo automatycznie izoluje w worktree, a przy use_worktree=False blokuje."""
    from src.task_manager import launch_agent_cli

    _init_git_repo(tmp_path)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-061.md").write_text("# AGP-061 — Test\n\n## Cel\nCel\n", encoding="utf-8")
    subprocess.run(["git", "add", "docs/tasks/AGP-061.md"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-061"], cwd=str(tmp_path), check=True)

    # Tworzymy brudny plik w drzewie roboczym
    (tmp_path / "dirty.txt").write_text("niezacommitowane zmiany", encoding="utf-8")

    # 1. Domyślne uruchomienie — płynna izolacja w dedykowanym worktree
    res = launch_agent_cli(tmp_path, "AGP-061", dry_run=True)
    assert res["status"] == "ok"
    assert res["worktree_path"] is not None
    assert "AGP-061" in res["worktree_path"]

    # 2. Jawne wyłączenie use_worktree na brudnym drzewie — blokada błędem
    with pytest.raises(RuntimeError) as exc_info:
        launch_agent_cli(tmp_path, "AGP-061", dry_run=True, use_worktree=False)

    assert "nie jest czyste" in str(exc_info.value)


def test_launch_agent_cli_command_flags_for_agy_and_claude(tmp_path: Path, monkeypatch):
    """Weryfikuje, że agy otrzymuje flagę -i dla promptu interaktywnego, a claude prompt pozycyjny."""
    import shutil
    from src.task_manager import launch_agent_cli

    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    (tasks_dir / "AGP-062.md").write_text("# AGP-062\n## Cel\nCel\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-062\n\nRefs: AGP-062"], cwd=str(tmp_path), check=True)

    monkeypatch.setenv("SHELL", "/bin/bash")

    # 1. agy w powłoce POSIX (flaga -i dla promptu interaktywnego)
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/local/bin/agy" if cmd == "agy" else None)
    res_agy = launch_agent_cli(tmp_path, "AGP-062", ai_tool="agy", dry_run=True)
    cmd_agy = res_agy["command"]
    assert cmd_agy[0] == "/bin/bash"
    assert cmd_agy[1] == "-c"
    assert " && agy -i '" in cmd_agy[2]
    assert "AGP-062" in cmd_agy[2]

    # 2. claude w powłoce POSIX (prompt pozycyjny bez -i)
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/local/bin/claude" if cmd == "claude" else None)
    res_claude = launch_agent_cli(tmp_path, "AGP-062", ai_tool="claude", dry_run=True)
    cmd_claude = res_claude["command"]
    assert cmd_claude[0] == "/bin/bash"
    assert cmd_claude[1] == "-c"
    assert " && claude '" in cmd_claude[2]
    assert " -i " not in cmd_claude[2]
    assert "AGP-062" in cmd_claude[2]


def test_resolve_agent_file_local_and_alias(tmp_path: Path):
    """Weryfikuje mapowanie aliasów ról oraz lokalizowanie plików agentów w .claude/agents/."""
    from src.task_manager import resolve_agent_file

    agents_dir = tmp_path / ".claude" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "fw-core-developer.md").write_text("# Core Dev", encoding="utf-8")
    (agents_dir / "ui-developer.md").write_text("# UI Dev", encoding="utf-8")

    # 1. Alias studio-backend-developer -> fw-core-developer
    eff_role, path_disp = resolve_agent_file(tmp_path, "studio-backend-developer")
    assert eff_role == "fw-core-developer"
    assert path_disp == ".claude/agents/fw-core-developer.md"

    # 2. Rola bezpośrednia ui-developer
    eff_role_ui, path_ui = resolve_agent_file(tmp_path, "ui-developer")
    assert eff_role_ui == "ui-developer"
    assert path_ui == ".claude/agents/ui-developer.md"

    # 3. Nieznana rola bez pliku -> fallback ze standardową ścieżką
    eff_custom, path_custom = resolve_agent_file(tmp_path, "custom-tester")
    assert eff_custom == "custom-tester"
    assert path_custom == ".claude/agents/custom-tester.md"


def test_resolve_agent_file_studio_ui_alias_to_ui_developer(tmp_path: Path):
    """Stary płot z rolą `studio-ui-developer` rozwiązuje się do profilu `ui-developer` (AGP-213, usunięty duplikat)."""
    from src.task_manager import resolve_agent_file

    agents_dir = tmp_path / ".claude" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "ui-developer.md").write_text("# UI Dev", encoding="utf-8")
    empty_sb = tmp_path / "sb"
    empty_sb.mkdir()

    for role in ("studio-ui-developer", "Studio-UI-Developer", "`studio-ui-developer`"):
        assert resolve_agent_file(tmp_path, role, empty_sb) == ("ui-developer", ".claude/agents/ui-developer.md")


def test_launch_agent_cli_hardened_prompt_and_guardrails(tmp_path: Path):
    """Weryfikuje, że launch_agent_cli generuje pancerny prompt ze ścieżkami i bezwzględnymi zakazami."""
    from src.task_manager import launch_agent_cli

    _init_git_repo(tmp_path)
    (tmp_path / "GEMINI.md").write_text("# GEMINI Canon\n", encoding="utf-8")
    agents_dir = tmp_path / ".claude" / "agents"
    agents_dir.mkdir(parents=True)
    (agents_dir / "fw-core-developer.md").write_text("# fw-core-developer\n", encoding="utf-8")

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    task_content = (
        "# AGP-063 — Test pancernego promptu\n\n"
        "> **Rola:** studio-backend-developer\n\n"
        "## Cel\nImplementacja\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/logic\\.py`\n"
        "- `tests/test_logic\\.py`\n\n"
        "## Wyrocznia\npytest tests/\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n"
    )
    (tasks_dir / "AGP-063.md").write_text(task_content, encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-063\n\nRefs: AGP-001"], cwd=str(tmp_path), check=True)

    # Uruchomienie z ai_tool="agy"
    res = launch_agent_cli(tmp_path, "AGP-063", ai_tool="agy", dry_run=True)
    assert res["status"] == "ok"
    assert res["cli_tool"] == "agy"
    assert res["role"] == "fw-core-developer"
    assert res["agent_file"] == ".claude/agents/fw-core-developer.md"
    assert res["canon_file"] == "GEMINI.md"

    prompt = res["prompt"]
    # Weryfikacja kluczowych sekcji i ścieżek
    assert "Twoja rola to 'fw-core-developer'" in prompt
    assert ".claude/agents/fw-core-developer.md" in prompt
    assert "GEMINI.md" in prompt
    assert "docs/tasks/AGP-063.md" in prompt
    assert "`src/logic\\.py`" in prompt

    # Weryfikacja nakazu changeloga oraz braku mylącego polecenia przełączania gałęzi (AGP-012)
    assert "Przełącz się na gałąź" not in prompt
    assert "docs/CHANGELOG.md" in prompt
    assert "(AGP-063)" in prompt

    # Weryfikacja twardych zakazów (HARD GUARDRAILS)
    assert "BEZWZGLĘDNE ZAKAZY DLA AGENTA WYKONAWCZEGO" in prompt
    assert "ZAKAZ wypełniania sekcji '## Odbiór (po zmianie, pisze człowiek)'" in prompt
    assert "ZAKAZ oznaczania zadania jako ZAMKNIĘTY w docs/plans/backlog.md" in prompt
    assert "ZAKAZ wykonywania commita ze stopką 'Wyrocznia: odbiór właściciela'" in prompt
    assert "ZAKAZ wychodzenia poza dozwolone ścieżki" in prompt


def test_launch_planner_cli_layer3_prompt_structure_agp012(tmp_path: Path):
    """Weryfikuje strukturę promptu planera CLI (Warstwa 3 JAK) z polem Wymaga i changelogiem (AGP-012)."""
    res = launch_planner_cli(
        feature_description="Nowy feature z obsługą DAG",
        ai_tool="agy",
        repo_name="AgentPulse",
        repo_key="AGP",
        second_brain_dir=tmp_path,
        dry_run=True,
    )
    assert res["status"] == "ok"
    cmd = res["command"]
    prompt = " ".join(cmd)
    assert "WARSTWA 3 (JAK)" in prompt
    assert "> **Wymaga:**" in prompt
    assert "docs/CHANGELOG" in prompt
    # AGP-063: reguła kanonu dla pola Wymaga — wyłącznie identyfikatory albo brak, objaśnienia osobno
    assert "pole Wymaga zawiera wyłącznie identyfikatory zadań oddzielone przecinkami" in prompt
    assert "albo słowo `brak`" in prompt
    assert "objaśnienia zależności zapisz w osobnym akapicie pod nagłówkiem płotu" in prompt


def test_detect_base_branch_main_and_master(tmp_path: Path):
    """Weryfikuje AGP-013: poprawną detekcję gałęzi bazowej (main lub master)."""
    # 1. Repozytorium z gałęzią main
    repo_main = tmp_path / "repo_main"
    repo_main.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo_main), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_main), check=True)
    subprocess.run(["git", "config", "user.email", "test@test.pl"], cwd=str(repo_main), check=True)
    (repo_main / "README.md").write_text("main", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo_main), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init main"], cwd=str(repo_main), check=True)
    assert detect_base_branch(repo_main) == "main"

    # 2. Repozytorium z gałęzią master
    repo_master = tmp_path / "repo_master"
    repo_master.mkdir()
    subprocess.run(["git", "init", "-b", "master"], cwd=str(repo_master), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(repo_master), check=True)
    subprocess.run(["git", "config", "user.email", "test@test.pl"], cwd=str(repo_master), check=True)
    (repo_master / "README.md").write_text("master", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo_master), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init master"], cwd=str(repo_master), check=True)
    assert detect_base_branch(repo_master) == "master"


def test_find_task_branch(tmp_path: Path):
    """Weryfikuje AGP-013: automatyczne odnajdywanie gałęzi zadaniowej (feat/*, fix/*)."""
    _init_git_repo(tmp_path)

    subprocess.run(["git", "checkout", "-b", "feat/AGP-070-nowy-modul"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "checkout", "-b", "fix/AGP-071-poprawka"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "checkout", "-b", "feat/AGP-072"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)

    assert find_task_branch(tmp_path, "AGP-070") == "feat/AGP-070-nowy-modul"
    assert find_task_branch(tmp_path, "AGP-071") == "fix/AGP-071-poprawka"
    assert find_task_branch(tmp_path, "AGP-072") == "feat/AGP-072"
    assert find_task_branch(tmp_path, "AGP-999") is None


def test_signoff_task_already_closed_fails(tmp_path: Path):
    """Weryfikuje AGP-013: blokadę odbioru dla zadania o statusie CLOSED."""
    _init_git_repo(tmp_path)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-080.md"
    task_file.write_text(
        "# AGP-080 — Zamknięte zadanie\n\n"
        "## Cel\nCel\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: Zaimplementowano moduł X\n"
        "- zmierzono: Pytest: 5/5 zielone\n"
        "- nie uruchomiono: Testów na mikrokontrolerze\n"
        "- co by to obaliło: Błąd parsowania\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): dodanie AGP-080"], cwd=str(tmp_path), check=True)

    with pytest.raises(RuntimeError) as exc_info:
        signoff_task(
            repo_path=tmp_path,
            ticket="AGP-080",
            zmieniono="Nowa zmiana",
            zmierzono="Nowy pomiar",
            nie_uruchomiono="Brak",
            co_by_to_obaliło="Awaria",
        )

    assert "jest już zamknięte" in str(exc_info.value)
    assert "CLOSED" in str(exc_info.value)


def test_signoff_task_dirty_current_branch_blocks_with_runtime_error(tmp_path: Path):
    """Weryfikuje AGP-013: blokadę odbioru przy obecności niezacommitowanych zmian na bieżącej gałęzi."""
    _init_git_repo(tmp_path)

    # Gałąź zadaniowa feat/AGP-081-test
    subprocess.run(["git", "checkout", "-b", "feat/AGP-081-test"], cwd=str(tmp_path), check=True)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-081.md"
    task_file.write_text("# AGP-081 — Test\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/`\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-081"], cwd=str(tmp_path), check=True)

    # Przełączenie z powrotem na main
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)

    # Tworzymy niezacommitowane zmiany na main
    (tmp_path / "dirty_on_main.txt").write_text("niezacommitowane", encoding="utf-8")

    with pytest.raises(RuntimeError) as exc_info:
        signoff_task(
            repo_path=tmp_path,
            ticket="AGP-081",
            zmieniono="Zrobiono",
            zmierzono="Zmierzono",
            nie_uruchomiono="Nic",
            co_by_to_obaliło="Awaria",
        )

    assert "zawiera niezacommitowane zmiany" in str(exc_info.value)
    assert "main" in str(exc_info.value)


def test_signoff_task_switches_to_task_branch_and_merges(tmp_path: Path):
    """Weryfikuje AGP-013: bezpieczne przełączenie na gałąź zadania, commit odbioru na niej oraz fast-forward merge do bazy."""
    _init_git_repo(tmp_path)

    # Tworzymy gałąź zadania feat/AGP-082-feature
    subprocess.run(["git", "checkout", "-b", "feat/AGP-082-feature"], cwd=str(tmp_path), check=True)
    (tmp_path / "feature.txt").write_text("nowy feature", encoding="utf-8")
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-082.md"
    task_file.write_text("# AGP-082 — Feature\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `feature.txt`\n", encoding="utf-8")

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "backlog.md").write_text("# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `AGP-082` | Feature | all | test |\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: implementacja feature\n\nRefs: AGP-082"], cwd=str(tmp_path), check=True)

    # Przełączamy się na main (drzewo czyste)
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)
    assert not (tmp_path / "feature.txt").exists()

    result = signoff_task(
        repo_path=tmp_path,
        ticket="AGP-082",
        zmieniono="Dodano feature.txt",
        zmierzono="10/10 testów zielonych",
        nie_uruchomiono="Brak",
        co_by_to_obaliło="Awaria modułu",
    )

    assert result["status"] == "ok"
    assert result["branch"] == "main"
    assert result["merged_branch"] == "feat/AGP-082-feature"

    # Weryfikacja: jesteśmy na main, plik feature.txt istnieje po merge
    res_curr = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(tmp_path), capture_output=True, text=True, check=True)
    assert res_curr.stdout.strip() == "main"
    assert (tmp_path / "feature.txt").is_file()

    # Gałąź lokalna feat/AGP-082-feature została usunięta
    res_branches = subprocess.run(["git", "branch", "--list"], cwd=str(tmp_path), capture_output=True, text=True, check=True)
    assert "feat/AGP-082-feature" not in res_branches.stdout


def test_launch_agent_cli_need_fence_fails(tmp_path: Path):
    """Weryfikuje AGP-013: blokadę uruchomienia agenta gdy plik płotu nie istnieje (stan NEED_FENCE)."""
    _init_git_repo(tmp_path)

    with pytest.raises(RuntimeError) as exc_info:
        launch_agent_cli(tmp_path, "AGP-083")

    assert "NEED_FENCE" in str(exc_info.value)
    assert "nie posiada pliku płotu" in str(exc_info.value)


def test_launch_agent_cli_already_closed_fails(tmp_path: Path):
    """Weryfikuje AGP-013: blokadę uruchomienia agenta gdy zadanie posiada status CLOSED."""
    _init_git_repo(tmp_path)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-084.md"
    task_file.write_text(
        "# AGP-084 — Zamknięte\n\n"
        "## Cel\nCel\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: Gotowe i przetestowane\n"
        "- zmierzono: 100% testów OK\n"
        "- nie uruchomiono: Brak\n"
        "- co by to obaliło: Błąd\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): dodanie AGP-084"], cwd=str(tmp_path), check=True)

    with pytest.raises(RuntimeError) as exc_info:
        launch_agent_cli(tmp_path, "AGP-084")

    assert "CLOSED" in str(exc_info.value)


def test_launch_agent_cli_branches_out_from_base_branch(tmp_path: Path):
    """Weryfikuje AGP-013: twarde wyprowadzanie nowej gałęzi z bazy (main) bez dziedziczenia commitów z innej gałęzi."""
    _init_git_repo(tmp_path)

    # 1. Tworzymy i commitujemy plik płotu AGP-086 na gałęzi main
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-086.md").write_text(
        "# AGP-086 — Nowe niezależne zadanie\n\n"
        "> **Rola:** `fw-core-developer`\n\n"
        "## Cel\nCel\n\n"
        "## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-086 na main"], cwd=str(tmp_path), check=True)

    # 2. Tworzymy gałąź innego zadania feat/AGP-085-other i robimy na niej commit z unikalnym plikiem
    subprocess.run(["git", "checkout", "-b", "feat/AGP-085-other"], cwd=str(tmp_path), check=True)
    (tmp_path / "other_exclusive.txt").write_text("unikalna treść innej gałęzi", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: prace na innej gałęzi AGP-085"], cwd=str(tmp_path), check=True)

    # Upewniamy się, że aktualny HEAD jest na feat/AGP-085-other
    res_head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(tmp_path), capture_output=True, text=True, check=True)
    assert res_head.stdout.strip() == "feat/AGP-085-other"
    assert (tmp_path / "other_exclusive.txt").is_file()

    # 3. Uruchamiamy launch_agent_cli dla AGP-086 będąc na innej gałęzi zadaniowej w trybie głównego drzewa
    res = launch_agent_cli(tmp_path, "AGP-086", use_worktree=False)
    assert res["status"] == "ok"
    assert res["branch"] == "feat/AGP-086-nowe-niezalezne-zadanie"

    # Weryfikacja: nowa gałąź została wyprowadzona z main, a nie z feat/AGP-085-other
    res_new_head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(tmp_path), capture_output=True, text=True, check=True)
    assert res_new_head.stdout.strip() == "feat/AGP-086-nowe-niezalezne-zadanie"

    # Plik other_exclusive.txt NIE MOŻE istnieć na nowej gałęzi!
    assert not (tmp_path / "other_exclusive.txt").exists(), "Nowa gałąź odziedziczyła plik z innej gałęzi roboczej!"


def test_launch_planner_cli_hub_and_spoke_paths_agp019(tmp_path: Path):
    """Weryfikuje AGP-019: Wstrzykiwanie bezwzględnych ścieżek Hub (Second Brain) i Spoke (Repozytorium docelowe)."""
    sb_dir = tmp_path / "second-brain"
    target_repo = tmp_path / "target_repo"
    sb_dir.mkdir()
    target_repo.mkdir()

    res = launch_planner_cli(
        feature_description="Podgląd ofert pracy w oknie popup",
        ai_tool="agy",
        repo_name="monthly_report",
        repo_key="MR",
        second_brain_dir=sb_dir,
        target_repo_path=target_repo,
        dry_run=True,
    )
    assert res["status"] == "ok"
    prompt = " ".join(res["command"])

    # Weryfikacja Hub-and-Spoke
    assert "WZORZEC HUB-AND-SPOKE (ŚCIEŻKI BEZWZGLĘDNE):" in prompt
    assert target_repo.as_posix() in prompt
    assert sb_dir.as_posix() in prompt
    assert f"{target_repo.as_posix()}/docs/tasks/MR-NNN.md" in prompt
    assert f"{target_repo.as_posix()}/docs/plans/backlog.md" in prompt
    assert f"{target_repo.as_posix()}/contracts/" in prompt
    assert f"{target_repo.as_posix()}/docs/decisions.md" in prompt
    assert f"{sb_dir.as_posix()}/01_Projects/monthly_report/README.md" in prompt


def test_launch_planner_cli_structured_interview_contract_agp019(tmp_path: Path):
    """Weryfikuje AGP-019: Kontrakt wywiadu architektonicznego (pola wyboru, (Zalecane), kryteria D-NN)."""
    res = launch_planner_cli(
        feature_description="Nowy moduł telemetrii",
        ai_tool="claude",
        repo_name="AgentPulse",
        repo_key="AGP",
        second_brain_dir=tmp_path,
        target_repo_path=tmp_path / "agentpulse",
        dry_run=True,
    )
    assert res["status"] == "ok"
    prompt = " ".join(res["command"])

    # Weryfikacja formatu pytań i kryteriów D-NN
    assert "KONTRAKT WYWIADU ARCHITEKTONICZNEGO:" in prompt
    assert "(Zalecane)" in prompt
    assert "pole wyboru (opcje A, B, C...)" in prompt
    assert "Zwykłe zadania i ulepszenia NIE wymagają wpisu D-NN" in prompt


def test_launch_planner_cli_physical_write_instruction_agp019(tmp_path: Path):
    """Weryfikuje AGP-019: Twardy nakaz fizycznego zapisu plików i obustronnego commita planistycznego po zatwierdzeniu wywiadu."""
    res = launch_planner_cli(
        feature_description="Automatyczny rebase gałęzi",
        ai_tool="agy",
        repo_name="AgentPulse",
        repo_key="AGP",
        second_brain_dir=tmp_path,
        target_repo_path=tmp_path / "agentpulse",
        dry_run=True,
    )
    assert res["status"] == "ok"
    prompt = " ".join(res["command"])

    # Weryfikacja instrukcji zapisu i commita obustronnego
    assert "KROK ZATWIERDZENIA I OBUSTRONNY COMMIT PLANISTY" in prompt
    assert "FIZYCZNIE zapisz pliki na dysku" in prompt
    assert "Płot zadania:" in prompt
    assert "Backlog projektu:" in prompt
    assert "Rejestr w Second Brain:" in prompt
    assert "Refs: AGP-001" in prompt
    assert "synchronizacja zadan AgentPulse w Second Brain" in prompt


def test_launch_planner_cli_quote_sanitization_and_no_double_quotes(tmp_path: Path):
    """Weryfikuje ochronę przed błędem 'unexpected argument definicja' poprzez zamianę podwójnych cudzysłowów na pojedyncze."""
    from src.task_manager import launch_planner_cli

    res = launch_planner_cli(
        feature_description='Chciałbym dodać przycisk "Planer" z parametrem "definicja" oraz akcją "zapisz"',
        ai_tool="agy",
        repo_name="AgentPulse",
        repo_key="AGP",
        second_brain_dir=tmp_path,
        target_repo_path=tmp_path / "agentpulse",
        dry_run=True,
    )
    assert res["status"] == "ok"
    prompt = res["prompt"]

    # Prompt nie może zawierać ŻADNEGO podwójnego cudzysłowu (który rozbija argumenty w Windows Terminal)
    assert '"' not in prompt
    # Oryginalne cudzysłowy użytkownika zostały przekonwertowane na pojedyncze
    assert "'Planer'" in prompt
    assert "'definicja'" in prompt
    assert "'zapisz'" in prompt


def test_launch_planner_cli_disk_backup_and_preflight(tmp_path: Path, monkeypatch):
    """Weryfikuje zapis kopii zapasowej na dysku (.last_planner_prompt.md) oraz pre-flight checki."""
    import shutil
    import subprocess
    from src.task_manager import launch_planner_cli

    sb_dir = tmp_path / "secound-brain"
    sb_dir.mkdir()
    target_repo = tmp_path / "target_repo"
    target_repo.mkdir()

    # 1. Błąd pre-flight: brak narzędzia w PATH
    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    with pytest.raises(RuntimeError) as exc_tool:
        launch_planner_cli(
            feature_description="Nowy pomysł",
            ai_tool="agy",
            second_brain_dir=sb_dir,
            target_repo_path=target_repo,
            dry_run=False,
        )
    assert "nie zostało odnalezione w zmiennej PATH" in str(exc_tool.value)

    # 2. Błąd pre-flight: brak katalogu Second Brain
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/local/bin/agy" if "agy" in cmd else None)
    with pytest.raises(RuntimeError) as exc_dir:
        launch_planner_cli(
            feature_description="Nowy pomysł",
            ai_tool="agy",
            second_brain_dir=tmp_path / "nieistniejacy_katalog",
            target_repo_path=target_repo,
            dry_run=False,
        )
    assert "nie istnieje" in str(exc_dir.value)

    # 3. Sukces: zapis kopii zapasowej na dysku i uruchomienie w karcie Herdr planner (AGP-045)
    import src.planner_launch as planner_launch

    class FakeHerdr:
        def __init__(self) -> None:
            self.sent: list[tuple[str, str]] = []

        def get_snapshot(self) -> dict[str, Any]:
            return {"workspaces": [{"workspace_id": "ws-sup", "label": "Supervisor"}], "tabs": [], "panes": []}

        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
            if method == "tab.create":
                return {"result": {"tab": {"tab_id": "t-p", "label": "planner"}, "root_pane": {"pane_id": "p-p"}}}
            return {"result": {}}

        def send_terminal_input(self, name: str, text: str) -> bool:
            self.sent.append((name, text))
            return True

    monkeypatch.setattr(planner_launch, "_RECENT_LAUNCHES", {})
    fake_herdr = FakeHerdr()

    res = launch_planner_cli(
        feature_description="Opis ważnego feature z cudzysłowem \"test\"",
        ai_tool="agy",
        repo_name="AgentPulse",
        repo_key="AGP",
        second_brain_dir=sb_dir,
        target_repo_path=target_repo,
        dry_run=False,
        client=fake_herdr,
    )

    assert res["status"] == "ok"
    assert res["verified"] is True
    assert res["tab"] == "planner"
    assert len(fake_herdr.sent) == 1
    assert "saved_to" in res

    # Weryfikacja fizycznego pliku na dysku w Second Brain
    backup_file_sb = sb_dir / "docs" / "plans" / ".last_planner_prompt.md"
    assert backup_file_sb.is_file()
    content_sb = backup_file_sb.read_text(encoding="utf-8")
    assert "Ostatni prompt Planera Second Brain" in content_sb
    assert "Opis ważnego feature z cudzysłowem \"test\"" in content_sb
    assert "AgentPulse" in content_sb

    # Weryfikacja fizycznego pliku na dysku w target_repo
    backup_file_target = target_repo / "docs" / "plans" / ".last_planner_prompt.md"
    assert backup_file_target.is_file()


def test_ensure_backlog_in_task_fence(tmp_path: Path):
    """Weryfikuje automatyczne dopisywanie docs/plans/backlog.md do dozwolonych ścieżek podczas odbioru."""
    from src.task_manager import ensure_backlog_in_task_fence, write_task_signoff

    task_file = tmp_path / "TEST-001.md"
    task_file.write_text(
        "# TEST-001 — Zadanie testowe\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/app\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )

    # 1. ensure_backlog_in_task_fence dopisuje wpis
    added = ensure_backlog_in_task_fence(task_file)
    assert added is True
    content = task_file.read_text(encoding="utf-8")
    assert "- `docs/plans/backlog\\.md`" in content

    # 2. Ponowne wywołanie jest idempotentne (nie dubluje wpisu)
    added_again = ensure_backlog_in_task_fence(task_file)
    assert added_again is False

    # 3. write_task_signoff również automatycznie zabezpiecza wpis backlogu
    task_file2 = tmp_path / "TEST-002.md"
    task_file2.write_text(
        "# TEST-002 — Drugie zadanie\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/other\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )
    write_task_signoff(
        task_file2,
        zmieniono="Zmieniono plik",
        zmierzono="Testy zielone",
        nie_uruchomiono="Brak",
        co_by_to_obaliło="Błąd asercji",
    )
    content2 = task_file2.read_text(encoding="utf-8")
    assert "- `docs/plans/backlog\\.md`" in content2
    assert "- zmieniono: Zmieniono plik" in content2


def test_commit_task_signoff_gate_error_formatting(tmp_path: Path, monkeypatch):
    """Weryfikuje, że błędy bramek Gita z polskimi znakami i cudzysłowami UTF-8 są czytelnie zwracane bez wywalania Pythona."""
    from src.task_manager import commit_task_signoff

    _init_git_repo(tmp_path)
    task_file = tmp_path / "docs" / "tasks" / "MR-007.md"
    task_file.parent.mkdir(parents=True, exist_ok=True)
    task_file.write_text("# MR-007\n", encoding="utf-8")

    class MockFailedCommit:
        returncode = 1
        stdout = ""
        stderr = "✗ Diff poza płotem zadania MR-007 (docs/tasks/MR-007.md, sekcja „Dozwolone ścieżki”):\n    docs/plans/backlog.md"

    real_run = subprocess.run

    def mock_run(cmd, *args, **kwargs):
        if "commit" in cmd:
            return MockFailedCommit()
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", mock_run)

    with pytest.raises(RuntimeError) as exc_info:
        commit_task_signoff(tmp_path, "MR-007")

    err_msg = str(exc_info.value)
    assert "Bramka Gita odrzuciła commit odbioru" in err_msg
    assert "Diff poza płotem zadania MR-007" in err_msg
    assert "„Dozwolone ścieżki”" in err_msg


def test_ideas_crud_and_prompt(tmp_path: Path):
    """Weryfikuje AGP-021: operacje CRUD na skrzynce pomysłów w work/<repo>/inbox oraz budowanie promptu."""
    from src.task_manager import (
        build_idea_prompt,
        delete_idea,
        get_ideas_dir,
        list_ideas,
        save_idea,
    )

    sb_dir = tmp_path / "second-brain"
    repo_name = "test_project"

    # 1. get_ideas_dir zwraca ścieżkę work/<repo>/inbox bez tworzenia katalogu przed zapisem (AGP-073)
    inbox = get_ideas_dir(repo_name, second_brain_dir=sb_dir)
    assert not inbox.is_dir()
    assert inbox == sb_dir / "work" / repo_name / "inbox"

    # 2. Początkowo lista jest pusta
    initial_ideas = list_ideas(repo_name, second_brain_dir=sb_dir)
    assert initial_ideas == []

    # 3. Zapis nowego pomysłu
    idea1 = save_idea(
        repo_name=repo_name,
        title="Nowy Moduł Raportowania",
        content="Chcę dodać eksport do PDF i CSV w jednym kliknięciu.",
        second_brain_dir=sb_dir,
    )
    assert idea1["title"] == "Nowy Moduł Raportowania"
    assert idea1["content"] == "Chcę dodać eksport do PDF i CSV w jednym kliknięciu."
    assert idea1["id"].endswith(".md")
    assert "Nowy Moduł Raportowania" in idea1["prompt"]
    assert f"work/{repo_name}/inbox/{idea1['id']}" in idea1["prompt"]

    # 4. Sprawdzenie fizycznego pliku na dysku
    saved_file = inbox / idea1["id"]
    assert saved_file.is_file()
    saved_text = saved_file.read_text(encoding="utf-8")
    assert "# Pomysł: Nowy Moduł Raportowania" in saved_text
    assert f"- **Projekt:** {repo_name}" in saved_text
    assert "## Opis Właściciela" in saved_text
    assert "Chcę dodać eksport do PDF i CSV w jednym kliknięciu." in saved_text

    # 5. Listowanie pomysłów
    listed = list_ideas(repo_name, second_brain_dir=sb_dir)
    assert len(listed) == 1
    assert listed[0]["id"] == idea1["id"]
    assert listed[0]["title"] == "Nowy Moduł Raportowania"
    assert listed[0]["content"] == "Chcę dodać eksport do PDF i CSV w jednym kliknięciu."

    # 6. Edycja istniejącego pomysłu (ten sam idea_id)
    updated = save_idea(
        repo_name=repo_name,
        title="Nowy Moduł Raportowania v2",
        content="Rozszerzona treść: dodano także eksport do XLSX.",
        idea_id=idea1["id"],
        second_brain_dir=sb_dir,
    )
    assert updated["id"] == idea1["id"]
    assert updated["title"] == "Nowy Moduł Raportowania v2"
    assert "eksport do XLSX" in updated["content"]

    listed_after_edit = list_ideas(repo_name, second_brain_dir=sb_dir)
    assert len(listed_after_edit) == 1
    assert listed_after_edit[0]["title"] == "Nowy Moduł Raportowania v2"
    assert "eksport do XLSX" in listed_after_edit[0]["content"]

    # 7. Walidacja budowania promptu
    prompt_direct = build_idea_prompt(repo_name, "Test Title", "2026-11-02_test.md")
    assert "architect-planner.md" in prompt_direct
    assert "Standardem Prowadzenia Projektu" in prompt_direct
    assert "3 Warstw (DLACZEGO -> CO -> JAK)" in prompt_direct
    assert f"work/{repo_name}/inbox/2026-11-02_test.md" in prompt_direct

    # 8. Walidacja błędów walidacji przy pustym tytule lub treści
    with pytest.raises(ValueError):
        save_idea(repo_name=repo_name, title="", content="opis", second_brain_dir=sb_dir)
    with pytest.raises(ValueError):
        save_idea(repo_name=repo_name, title="Tytuł", content="   ", second_brain_dir=sb_dir)

    # 9. Usunięcie pomysłu
    del_ok = delete_idea(repo_name, idea1["id"], second_brain_dir=sb_dir)
    assert del_ok is True
    assert not saved_file.exists()
    assert list_ideas(repo_name, second_brain_dir=sb_dir) == []

    # 10. Powtórne usunięcie zwraca False
    del_again = delete_idea(repo_name, idea1["id"], second_brain_dir=sb_dir)
    assert del_again is False


def test_save_idea_preserves_status_on_edit(tmp_path: Path):
    """Weryfikuje AGP-024: zachowanie dotychczasowego statusu pomysłu podczas edycji w save_idea."""
    from src.task_manager import get_ideas_dir, list_ideas, save_idea

    sb_dir = tmp_path / "second-brain"
    repo_name = "test_status_repo"

    # 1. Tworzenie nowego pomysłu — domyślny status NOWY_DO_ANALIZY
    idea = save_idea(
        repo_name=repo_name,
        title="Pomysł z niestandardowym statusem",
        content="Opis początkowy.",
        second_brain_dir=sb_dir,
    )
    assert idea["status"] == "NOWY_DO_ANALIZY"

    # 2. Symulacja przejścia w stan ZAPLANOWANY (np. przez Planera)
    inbox = get_ideas_dir(repo_name, second_brain_dir=sb_dir)
    file_path = inbox / idea["id"]
    content_with_status = (
        f"# Pomysł: {idea['title']}\n"
        f"- **Projekt:** {repo_name}\n"
        f"- **Data:** 2026-11-04 10:00\n"
        f"- **Status:** ZAPLANOWANY (AGP-024)\n\n"
        f"## Opis Właściciela\n"
        f"Opis początkowy z zaplanowanym ticketem.\n"
    )
    file_path.write_text(content_with_status, encoding="utf-8")

    # Weryfikacja że list_ideas odczytuje ten status
    ideas_before = list_ideas(repo_name, second_brain_dir=sb_dir)
    assert len(ideas_before) == 1
    assert ideas_before[0]["status"] == "ZAPLANOWANY (AGP-024)"

    # 3. Edycja istniejącego pomysłu bez podawania statusu — status ZAPLANOWANY (AGP-024) MUSI zostać zachowany
    updated = save_idea(
        repo_name=repo_name,
        title="Pomysł z niestandardowym statusem (Poprawiony)",
        content="Zaktualizowany opis bez resetu statusu.",
        idea_id=idea["id"],
        second_brain_dir=sb_dir,
    )
    assert updated["id"] == idea["id"]
    assert updated["title"] == "Pomysł z niestandardowym statusem (Poprawiony)"
    assert updated["status"] == "ZAPLANOWANY (AGP-024)"

    ideas_after = list_ideas(repo_name, second_brain_dir=sb_dir)
    assert len(ideas_after) == 1
    assert ideas_after[0]["status"] == "ZAPLANOWANY (AGP-024)"
    assert "Zaktualizowany opis bez resetu statusu." in ideas_after[0]["content"]

    # 4. Jawne podanie statusu ZREALIZOWANY
    updated_done = save_idea(
        repo_name=repo_name,
        title="Pomysł z niestandardowym statusem (Poprawiony)",
        content="Zaktualizowany opis.",
        idea_id=idea["id"],
        second_brain_dir=sb_dir,
        status="ZREALIZOWANY",
    )
    assert updated_done["status"] == "ZREALIZOWANY"
    ideas_done = list_ideas(repo_name, second_brain_dir=sb_dir)
    assert ideas_done[0]["status"] == "ZREALIZOWANY"

    # 5. Kolejna edycja bez parametru status — zachowuje ZREALIZOWANY
    updated_kept = save_idea(
        repo_name=repo_name,
        title="Pomysł z niestandardowym statusem (Wersja 3)",
        content="Opis v3.",
        idea_id=idea["id"],
        second_brain_dir=sb_dir,
    )
    assert updated_kept["status"] == "ZREALIZOWANY"

def test_commit_second_brain_sync(tmp_path: Path):
    """Weryfikuje AGP-022: commit_second_brain_sync tworzy Git commit w Second Brain ze stopką Refs:."""
    from src.task_manager import commit_second_brain_sync, update_second_brain

    sb_dir = tmp_path / "second_brain"
    _init_git_repo(sb_dir)

    # 1. Przygotowanie pliku README projektu w Second Brain
    project_readme = sb_dir / "01_Projects" / "TestApp" / "README.md"
    project_readme.parent.mkdir(parents=True, exist_ok=True)
    project_readme.write_text("# TestApp\n- [ ] `AGP-022` (Auto commit)\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(sb_dir), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init sb project"], cwd=str(sb_dir), check=True)

    # 2. Aktualizacja notatki
    updated = update_second_brain(project_readme, "AGP-022", commit_sha="abc1234", date_str="2026-11-02")
    assert updated is True

    # 3. Wywołanie commit_second_brain_sync
    rel_path = project_readme.relative_to(sb_dir).as_posix()
    committed = commit_second_brain_sync(sb_dir, rel_path, ticket="AGP-022", repo_name="TestApp")
    assert committed is True

    # 4. Sprawdzenie historii Gita w Second Brain
    log_res = subprocess.run(
        ["git", "log", "-1", "--pretty=format:%B"],
        cwd=str(sb_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    commit_msg = log_res.stdout
    assert "docs(projects): synchronizacja odbioru zadania AGP-022 w TestApp" in commit_msg
    assert "Refs: AGP-022" in commit_msg

    # 5. Ponowne wywołanie bez zmian zwraca False (brak zmian do commitu)
    committed_again = commit_second_brain_sync(sb_dir, rel_path, ticket="AGP-022", repo_name="TestApp")
    assert committed_again is False

    # 6. Wywołanie dla katalogu niebędącego repozytorium Gita zwraca False
    no_git_dir = tmp_path / "no_git"
    no_git_dir.mkdir(parents=True, exist_ok=True)
    committed_no_git = commit_second_brain_sync(no_git_dir, "some/path.md", ticket="AGP-022", repo_name="TestApp")
    assert committed_no_git is False


def test_signoff_task_auto_commits_second_brain(tmp_path: Path):
    """Weryfikuje AGP-022: pełna integracja signoff_task automatycznie commituje zmiany w Second Brain."""
    _init_git_repo(tmp_path)

    # Tworzymy gałąź zadania feat/AGP-077
    subprocess.run(["git", "checkout", "-b", "feat/AGP-077-sync"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-077.md"
    task_file.write_text("# AGP-077\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `app.py`\n", encoding="utf-8")

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "backlog.md").write_text("# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `AGP-077` | Sync | all | OK |\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: code\n\nRefs: AGP-077"], cwd=str(tmp_path), check=True)

    # Przygotowujemy repozytorium Second Brain
    sb_dir = tmp_path.parent / f"sb_{tmp_path.name}"
    _init_git_repo(sb_dir)
    sb_readme = sb_dir / "01_Projects" / tmp_path.name / "README.md"
    sb_readme.parent.mkdir(parents=True, exist_ok=True)
    sb_readme.write_text(f"# {tmp_path.name}\n- [ ] `AGP-077` (Sync test)\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(sb_dir), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init sb"], cwd=str(sb_dir), check=True)

    # Wywołanie signoff_task
    result = signoff_task(
        repo_path=tmp_path,
        ticket="AGP-077",
        zmieniono="Zrealizowano moduł",
        zmierzono="10/10 testów OK",
        nie_uruchomiono="Brak",
        co_by_to_obaliło="Błąd asercji",
        second_brain_dir=sb_dir,
    )

    assert result["status"] == "ok"
    assert result["second_brain_updated"] is True
    assert result.get("second_brain_committed") is True

    # Sprawdzenie commita w Second Brain
    sb_log = subprocess.run(
        ["git", "log", "-1", "--pretty=format:%B"],
        cwd=str(sb_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    ).stdout
    assert f"docs(projects): synchronizacja odbioru zadania AGP-077 w {tmp_path.name}" in sb_log
    assert "Refs: AGP-077" in sb_log


def test_parse_task_file_with_dependencies(tmp_path: Path):
    """Weryfikuje AGP-014: parsowanie nagłówka Wymaga: oraz metryk blokad w parse_task_file."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    (tasks_dir / "AGP-090.md").write_text(
        "# AGP-090 — Zadanie pierwsze\n\n"
        "> **Rola:** fw-core-developer\n"
        "> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-091.md").write_text(
        "# AGP-091 — Zadanie drugie\n\n"
        "> **Rola:** ui-developer\n"
        "> **Wymaga:** AGP-090\n\n"
        "## Dozwolone ścieżki\n- `web/b\\.js`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    t90 = parse_task_file(tasks_dir / "AGP-090.md", repo_path=tmp_path)
    assert t90["depends_on"] == []
    assert t90["is_blocked"] is False
    assert t90["blocked_by"] == []

    t91 = parse_task_file(tasks_dir / "AGP-091.md", repo_path=tmp_path)
    assert t91["depends_on"] == ["AGP-090"]
    assert t91["is_blocked"] is True
    assert t91["blocked_by"] == ["AGP-090"]


def test_launch_agent_cli_blocked_task_raises_task_blocked_error(tmp_path: Path):
    """Weryfikuje AGP-014: rzucenie wyjątku TaskBlockedError/RuntimeError przy próbie startu zadania zablokowanego."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # AGP-092 jest FENCED i nie ma commitów (nie jest CLOSED)
    (tasks_dir / "AGP-092.md").write_text(
        "# AGP-092 — Poprzednik\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-093.md").write_text(
        "# AGP-093 — Zablokowany następnik\n\n> **Wymaga:** AGP-092\n\n## Dozwolone ścieżki\n- `web/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup tasks"], cwd=str(tmp_path), check=True)

    with pytest.raises(TaskBlockedError) as exc_info:
        launch_agent_cli(tmp_path, "AGP-093", dry_run=True)

    assert "AGP-093" in str(exc_info.value)
    assert "AGP-092" in str(exc_info.value)
    assert "zablokowane" in str(exc_info.value).lower()
    # TaskBlockedError dziedziczy po RuntimeError
    assert isinstance(exc_info.value, RuntimeError)


def test_launch_agent_cli_cycle_raises_task_blocked_error(tmp_path: Path):
    """Weryfikuje AGP-014: twardą blokadę uruchomienia agenta w przypadku wykrycia cyklu zależności."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    (tasks_dir / "AGP-094.md").write_text(
        "# AGP-094 — Cykl 1\n\n> **Wymaga:** AGP-095\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-095.md").write_text(
        "# AGP-095 — Cykl 2\n\n> **Wymaga:** AGP-094\n\n## Dozwolone ścieżki\n- `web/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup cycle tasks"], cwd=str(tmp_path), check=True)

    with pytest.raises(TaskBlockedError) as exc_info:
        launch_agent_cli(tmp_path, "AGP-094", dry_run=True)

    assert "cykl" in str(exc_info.value).lower()


def test_launch_agent_cli_unblocked_task_succeeds(tmp_path: Path):
    """Weryfikuje AGP-014: pomyślne uruchomienie agenta, gdy wszystkie zależności zadania są w stanie CLOSED."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Poprzednik zamknięty (posiada odbiór)
    (tasks_dir / "AGP-096.md").write_text(
        "# AGP-096 — Zamknięty\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/`\n\n"
        "## Odbiór\n- zmieniono: zrobione\n- zmierzono: testy zaliczone\n",
        encoding="utf-8",
    )
    # Następnik zależny od AGP-096
    (tasks_dir / "AGP-097.md").write_text(
        "# AGP-097 — Odblokowane zadanie\n\n> **Wymaga:** AGP-096\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup tasks"], cwd=str(tmp_path), check=True)

    res = launch_agent_cli(tmp_path, "AGP-097", dry_run=True)
    assert res["status"] == "ok"
    assert res["ticket"] == "AGP-097"


def test_signoff_task_auto_rebases_when_main_diverged(tmp_path: Path):
    """Weryfikuje automatyczny rebase gałęzi zadaniowej na main i udany fast-forward merge, gdy main poszedł do przodu."""
    _init_git_repo(tmp_path)

    # 1. Tworzymy gałąź zadania feat/AGP-098-diverge od początkowego stanu main
    subprocess.run(["git", "checkout", "-b", "feat/AGP-098-diverge"], cwd=str(tmp_path), check=True)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-098.md"
    task_file.write_text("# AGP-098 — Zadanie\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/feat\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "feat.py").write_text("# kod zadania\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-098\n\nRefs: AGP-098"], cwd=str(tmp_path), check=True)

    # 2. Przełączamy z powrotem na main i tworzymy commit bezpośrednio na main (rozjechanie gałęzi)
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)
    (tmp_path / "other_doc.md").write_text("# Inny commit na main\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs: commit na main w międzyczasie"], cwd=str(tmp_path), check=True)

    # 3. Wywołanie signoff_task dla AGP-098 (powinno wykonać automatyczny rebase na main i udany merge --ff-only)
    res = signoff_task(
        repo_path=tmp_path,
        ticket="AGP-098",
        zmieniono="Zrealizowano feat.py",
        zmierzono="Testy OK",
        nie_uruchomiono="Brak",
        co_by_to_obaliło="Brak testów",
    )

    assert res["status"] == "ok"
    assert res["branch"] == "main"
    assert res["merged_branch"] == "feat/AGP-098-diverge"
    # Po odbiorze jesteśmy na main i historia jest liniowa (fast-forward)
    res_head = subprocess.run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(tmp_path), capture_output=True, text=True, check=True)
    assert res_head.stdout.strip() == "main"


def test_launch_agent_cli_path_conflicts_warning_only_agp025(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch, caplog
):
    """Weryfikuje AGP-025: w trybie worktree kolizja ścieżek jest ostrzeżeniem w logach (sequential ⇒ 409, AGP-074)."""
    workspace = tmp_path_factory.mktemp("agp025_ws")
    (workspace / ".apcfg").mkdir()
    (workspace / ".apcfg" / "daemon_control.json").write_text(
        '{"repositories": {"default": {"execution_mode": "worktree"}}}', encoding="utf-8"
    )
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(workspace))
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # Aktywne zadanie 1 modyfikujące src/
    (tasks_dir / "AGP-101.md").write_text(
        "# AGP-101 — Aktywne\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "app.py").write_text("# app\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat(app): AGP-101\n\nRefs: AGP-101"], cwd=str(tmp_path), check=True)

    # Zadanie 2 kolidujące z AGP-101 na src/
    (tasks_dir / "AGP-102.md").write_text(
        "# AGP-102 — Kolidujące\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/app\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup AGP-102"], cwd=str(tmp_path), check=True)

    with caplog.at_level("WARNING"):
        res = launch_agent_cli(tmp_path, "AGP-102", dry_run=True)

    assert res["status"] == "ok"
    assert "AGP-101" in caplog.text
    assert "współdzieli ścieżki" in caplog.text


def test_launch_agent_cli_creates_worktree_when_requested(tmp_path: Path, monkeypatch):
    """Weryfikuje AGP-015: tworzenie izolowanego drzewa roboczego worktree i konfigurację hooków."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    (tasks_dir / "AGP-103.md").write_text(
        "# AGP-103 — Zadanie w worktree\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `web/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup AGP-103"], cwd=str(tmp_path), check=True)

    expected_wt = tmp_path.parent / ".worktrees" / f"{tmp_path.name}-AGP-103"

    popen_called = []
    orig_popen = subprocess.Popen

    def mock_popen(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] != "git":
            popen_called.append((cmd, kwargs.get("cwd")))

            class MockProc:
                pid = 1234

            return MockProc()
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", mock_popen)

    try:
        res = launch_agent_cli(tmp_path, "AGP-103", use_worktree=True, dry_run=False)
        assert res["status"] == "ok"
        assert res["worktree_path"] == expected_wt.as_posix()
        assert expected_wt.is_dir()
        assert len(popen_called) == 1
        assert popen_called[0][1] == str(expected_wt)

        # Sprawdzenie konfiguracji hooków
        res_cfg = subprocess.run(
            ["git", "-C", str(expected_wt), "config", "core.hooksPath"],
            capture_output=True,
            text=True,
            check=True,
        )
        assert res_cfg.stdout.strip() == "scripts/hooks"

        # Sprawdzenie czy w głównym repozytorium worktree jest widoczny
        from src.scanner import scan_worktrees
        wt_map = scan_worktrees(tmp_path)
        assert "AGP-103" in wt_map
    finally:
        subprocess.run(["git", "-C", str(tmp_path), "worktree", "remove", "--force", str(expected_wt)], capture_output=True)


def test_signoff_task_with_dedicated_worktree_cleans_up_and_merges(tmp_path: Path, monkeypatch):
    """Weryfikuje AGP-015: pełny cykl sign-off dla zadania w dedykowanym worktree (commit w worktree, usunięcie worktree, ff-only merge)."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    (tasks_dir / "AGP-104.md").write_text(
        "# AGP-104 — Worktree signoff\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/wt\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    backlog_path = tmp_path / "docs" / "plans" / "backlog.md"
    backlog_path.parent.mkdir(parents=True, exist_ok=True)
    backlog_path.write_text(
        "# Backlog\n\n| Ticket | Tytuł | Status | Kryterium zamknięcia |\n|---|---|---|---|\n| `AGP-104` | Worktree signoff | FENCED | Test |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup AGP-104"], cwd=str(tmp_path), check=True)

    popen_called = []
    orig_popen = subprocess.Popen

    def mock_popen(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] != "git":
            popen_called.append((cmd, kwargs.get("cwd")))

            class MockProc:
                pid = 1234

            return MockProc()
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", mock_popen)

    # Uruchomienie w worktree
    res_launch = launch_agent_cli(tmp_path, "AGP-104", use_worktree=True, dry_run=False)
    wt_path = Path(res_launch["worktree_path"])
    assert wt_path.is_dir()

    # Symulacja pracy agenta wewnątrz worktree
    (wt_path / "src").mkdir(parents=True, exist_ok=True)
    (wt_path / "src" / "wt.py").write_text("# implementacja w worktree\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(wt_path), "commit", "-m", "feat: praca w worktree\n\nRefs: AGP-104"], check=True)

    # Wykonanie signoff_task
    res_signoff = signoff_task(
        repo_path=tmp_path,
        ticket="AGP-104",
        zmieniono="Zaimplementowano w worktree",
        zmierzono="100% testów OK",
        nie_uruchomiono="Brak",
        co_by_to_obaliło="Brak testów",
    )

    assert res_signoff["status"] == "ok"
    assert res_signoff["branch"] == "main"
    # Worktree zostało usunięte
    assert not wt_path.exists()

    # Gałąź została scalona i usunięta
    res_br = subprocess.run(["git", "-C", str(tmp_path), "branch", "--list"], capture_output=True, text=True, check=True)
    assert "feat/AGP-104" not in res_br.stdout

    # Zmiany z worktree są obecne na main
    assert (tmp_path / "src" / "wt.py").is_file()
    assert (tmp_path / "src" / "wt.py").read_text(encoding="utf-8") == "# implementacja w worktree\n"

    # Backlog zaktualizowany na main
    assert "**ZAMKNIĘTY" in (tmp_path / "docs" / "plans" / "backlog.md").read_text(encoding="utf-8")


def test_launch_agent_cli_auto_worktree_when_main_busy(tmp_path: Path, monkeypatch):
    """Weryfikuje AGP-015: automatyczne utworzenie worktree, gdy główne drzewo realizuje inne zadanie IN_PROGRESS."""
    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)

    # Zadanie 1 (IN_PROGRESS)
    (tasks_dir / "AGP-105.md").write_text(
        "# AGP-105 — Aktywne w głównym drzewie\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/a\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup AGP-105"], cwd=str(tmp_path), check=True)

    # Przełączamy główne drzewo na gałąź feat/AGP-105-task i robimy commit (staje się IN_PROGRESS)
    subprocess.run(["git", "checkout", "-b", "feat/AGP-105-task"], cwd=str(tmp_path), check=True)
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "a.py").write_text("# a\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: AGP-105 in progress\n\nRefs: AGP-105"], cwd=str(tmp_path), check=True)

    # Zadanie 2 (FENCED, bez kolizji, np. web/)
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)
    (tasks_dir / "AGP-106.md").write_text(
        "# AGP-106 — Równoległe zadanie\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `web/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup AGP-106"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "checkout", "feat/AGP-105-task"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "checkout", "main", "--", "docs/tasks/AGP-106.md"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: sync AGP-106 fence"], cwd=str(tmp_path), check=True)

    popen_called = []
    orig_popen = subprocess.Popen

    def mock_popen(cmd, *args, **kwargs):
        if isinstance(cmd, list) and cmd and cmd[0] != "git":
            popen_called.append((cmd, kwargs.get("cwd")))

            class MockProc:
                pid = 1234

            return MockProc()
        return orig_popen(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", mock_popen)

    expected_wt = tmp_path.parent / ".worktrees" / f"{tmp_path.name}-AGP-106"
    try:
        # Uruchamiamy AGP-106 bez jawnego use_worktree=True — powinno wykryć zajęte główne drzewo i utworzyć worktree!
        res = launch_agent_cli(tmp_path, "AGP-106", dry_run=False)
        assert res["status"] == "ok"
        assert res["worktree_path"] == expected_wt.as_posix()
        assert expected_wt.is_dir()
    finally:
        if expected_wt.exists():
            subprocess.run(["git", "-C", str(tmp_path), "worktree", "remove", "--force", str(expected_wt)], capture_output=True)


def test_signoff_task_aborts_when_main_dirty_without_destroying_worktree(tmp_path: Path):
    """Weryfikuje AGP-023: signoff_task nie niszczy worktree gdy główne drzewo robocze posiada uncommitted changes."""
    from src.task_manager import cleanup_worktree, launch_agent_cli, signoff_task

    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-201.md").write_text(
        "# AGP-201 — Zadanie w worktree\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/feat201\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup AGP-201"], cwd=str(tmp_path), check=True)

    # Uruchamiamy zadanie w worktree
    res_launch = launch_agent_cli(tmp_path, "AGP-201", dry_run=True, use_worktree=True)
    assert res_launch["status"] == "ok"
    wt_path = Path(res_launch["worktree_path"])

    # Tworzymy faktyczne worktree
    subprocess.run(["git", "worktree", "add", "-b", "feat/AGP-201-zadanie-w-worktree", str(wt_path), "main"], cwd=str(tmp_path), check=True)
    try:
        # Tworzymy commit wewnątrz worktree
        src_wt = wt_path / "src"
        src_wt.mkdir(parents=True, exist_ok=True)
        (src_wt / "feat201.py").write_text("# kod w worktree\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(wt_path), check=True)
        subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-201\n\nRefs: AGP-201"], cwd=str(wt_path), check=True)

        # Zabrudzamy główne drzewo robocze
        (tmp_path / "dirty_on_main.txt").write_text("robocze notatki czlowieka", encoding="utf-8")

        # Próba odbioru — powinna zakończyć się błędem z powodu brudnego głównego drzewa
        with pytest.raises(RuntimeError) as exc_info:
            signoff_task(
                repo_path=tmp_path,
                ticket="AGP-201",
                zmieniono="Dodano feat201.py",
                zmierzono="Testy OK",
                nie_uruchomiono="Brak",
                co_by_to_obaliło="Brak",
            )
        assert "posiada niezatwierdzone zmiany" in str(exc_info.value)

        # KLUCZOWA ASERCJA AGP-023: worktree NIE zostało usunięte!
        assert wt_path.is_dir(), "Worktree nie powinno zostać usunięte po błędzie scalenia!"

        # Uporządkowanie głównego drzewa (usunięcie pliku roboczego)
        (tmp_path / "dirty_on_main.txt").unlink()

        # Ponowna próba odbioru — teraz powinna zakończyć się sukcesem i usunąć worktree
        res_signoff = signoff_task(
            repo_path=tmp_path,
            ticket="AGP-201",
            zmieniono="Dodano feat201.py",
            zmierzono="Testy OK",
            nie_uruchomiono="Brak",
            co_by_to_obaliło="Brak",
        )
        assert res_signoff["status"] == "ok"
        assert res_signoff["merged_branch"] == "feat/AGP-201-zadanie-w-worktree"
        assert not wt_path.exists(), "Worktree powinno zostać pomyślnie posprzątane po udanym scaleniu do main!"
    finally:
        if wt_path.exists():
            subprocess.run(["git", "worktree", "remove", "--force", str(wt_path)], cwd=str(tmp_path), capture_output=True)


def test_cleanup_worktree_function(tmp_path: Path):
    """Weryfikuje AGP-023: funkcję cleanup_worktree do sprzątania zablokowanych worktrees."""
    from src.task_manager import cleanup_worktree

    _init_git_repo(tmp_path)
    wt_path = tmp_path.parent / ".worktrees" / f"{tmp_path.name}-AGP-202"
    wt_path.parent.mkdir(parents=True, exist_ok=True)

    subprocess.run(["git", "worktree", "add", "-b", "feat/AGP-202-cleanup", str(wt_path), "main"], cwd=str(tmp_path), check=True)
    assert wt_path.is_dir()

    res = cleanup_worktree(tmp_path, "AGP-202")
    assert res["status"] == "ok"
    assert not wt_path.exists()


def test_fetch_available_models_agy_and_claude(monkeypatch):
    """Weryfikuje AGP-018: dynamiczne pobieranie modeli agy i claude."""
    import shutil
    import subprocess
    from src.task_manager import fetch_available_models

    # 1. Claude tool (AGP-031: aliasy + rodzina 5.x, bez wycofanych 3.x; bez klucza API — bez sieci)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    models_claude = fetch_available_models("claude")
    assert len(models_claude) >= 2
    ids_c = [m["id"] for m in models_claude]
    assert "sonnet" in ids_c
    assert "claude-opus-5-5" in ids_c
    assert "claude-3-7-sonnet" not in ids_c

    # 2. agy tool z mockiem subprocess
    fake_output = (
        "Fetching available models...\n"
        "gemini-4-argon-medium\tGemini 4 Argon (Medium)\n"
        "gemini-3.8-flash-high\tGemini 3.8 Flash (High)\n"
    )

    class MockCompletedProcess:
        returncode = 0
        stdout = fake_output

    monkeypatch.setattr(shutil, "which", lambda cmd: "agy.exe" if cmd == "agy" else None)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: MockCompletedProcess())

    models_agy = fetch_available_models("agy")
    assert len(models_agy) == 2
    assert models_agy[0]["id"] == "gemini-4-argon-medium"
    assert models_agy[0]["name"] == "Gemini 4 Argon (Medium)"
    assert models_agy[1]["id"] == "gemini-3.8-flash-high"
    assert models_agy[1]["name"] == "Gemini 3.8 Flash (High)"

    # 3. agy tool fallback gdy brak w PATH
    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    models_fallback = fetch_available_models("agy")
    assert len(models_fallback) > 0
    ids_fb = [m["id"] for m in models_fallback]
    assert "gemini-3.8-flash-high" in ids_fb


def test_launch_agent_cli_with_model_mode_effort_flags(tmp_path: Path, monkeypatch):
    """Weryfikuje AGP-018: dołączanie flag --model, --mode, --effort do polecenia Agenta Wykonawczego."""
    import shutil
    from src.task_manager import launch_agent_cli

    _init_git_repo(tmp_path)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    (tasks_dir / "AGP-099.md").write_text("# AGP-099\n## Cel\nCel zadania\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-099\n\nRefs: AGP-099"], cwd=str(tmp_path), check=True)

    monkeypatch.setenv("SHELL", "/bin/bash")

    # 1. Tryb interaktywny (-i) z kompletem flag w powłoce POSIX
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/local/bin/agy" if "agy" in cmd else None)
    res_int = launch_agent_cli(
        tmp_path,
        "AGP-099",
        ai_tool="agy",
        model="gemini-4-argon",
        mode="auto",
        effort="high",
        sandbox=True,
        skip_permissions=True,
        interactive=True,
        dry_run=True,
    )
    cmd_int = res_int["command"]
    assert cmd_int[0] == "/bin/bash"
    assert cmd_int[1] == "-c"
    line_int = cmd_int[2]
    assert "--model gemini-4-argon" in line_int
    assert "--mode auto" in line_int
    assert "--effort high" in line_int
    assert "--sandbox" in line_int
    assert "--dangerously-skip-permissions" in line_int
    assert " -i " in line_int

    # 2. Tryb nieinteraktywny (-p) i model z sufiksem poziomu
    res_nonint = launch_agent_cli(
        tmp_path,
        "AGP-099",
        ai_tool="agy",
        model="gemini-3.8-flash-low",
        mode="accept-edits",
        effort="medium",
        interactive=False,
        dry_run=True,
    )
    cmd_nonint = res_nonint["command"]
    assert cmd_nonint[0] == "/bin/bash"
    assert cmd_nonint[1] == "-c"
    line_nonint = cmd_nonint[2]
    assert "--model gemini-3.8-flash-low" in line_nonint
    assert "--mode accept-edits" in line_nonint
    # AGP-037: model agy z sufiksem poziomu niesie effort — bez sprzecznego --effort medium
    assert "--effort" not in line_nonint
    assert " -p " in line_nonint


def test_launch_planner_cli_with_model_mode_effort_flags(tmp_path: Path, monkeypatch):
    """Weryfikuje AGP-018: dołączanie flag --model, --mode, --effort do polecenia Planera CLI."""
    import shutil
    from src.task_manager import launch_planner_cli

    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/local/bin/agy" if "agy" in cmd else None)
    res = launch_planner_cli(
        feature_description="Architektura nowego modułu",
        ai_tool="agy",
        model="gemini-4-argon",
        mode="plan",
        effort="max",
        sandbox=True,
        second_brain_dir=tmp_path,
        dry_run=True,
    )
    cmd = res["command"]
    assert "--model" in cmd
    assert cmd[cmd.index("--model") + 1] == "gemini-4-argon"
    assert "--mode" in cmd
    assert cmd[cmd.index("--mode") + 1] == "plan"
    assert "--effort" in cmd
    assert cmd[cmd.index("--effort") + 1] == "max"
    assert "--sandbox" in cmd


def test_atomic_write_utils_agp025(tmp_path: Path):
    """Weryfikuje AGP-025: atomowy zapis tekstu i JSON z tworzeniem katalogów nadrzędnych."""
    import json
    from src.io_utils import atomic_write_json, atomic_write_text

    nested_file = tmp_path / "subdir" / "nested" / "test.txt"
    atomic_write_text(nested_file, "Zawartość testowa UTF-8: zażółć gęślą jaźń")
    assert nested_file.exists()
    assert nested_file.read_text(encoding="utf-8") == "Zawartość testowa UTF-8: zażółć gęślą jaźń"

    # Nadpisanie
    atomic_write_text(nested_file, "Nowa zawartość")
    assert nested_file.read_text(encoding="utf-8") == "Nowa zawartość"

    # Atomowy JSON
    json_file = tmp_path / "subdir" / "data.json"
    test_obj = {"ticket": "AGP-025", "done": False, "tags": ["refactor", "arch"]}
    atomic_write_json(json_file, test_obj)
    assert json_file.exists()
    with open(json_file, "r", encoding="utf-8") as f:
        loaded = json.load(f)
    assert loaded == test_obj


def test_git_ops_port_protocol_agp025(tmp_path: Path):
    """Weryfikuje AGP-025: implementację kontraktu GitOpsPort przez SubprocessGitAdapter."""
    from src.git_ops import GitOpsPort, SubprocessGitAdapter

    adapter = SubprocessGitAdapter()
    assert isinstance(adapter, GitOpsPort)

    _init_git_repo(tmp_path)
    clean = adapter.is_tree_clean(tmp_path)
    assert clean is True

    # Dirty repo check
    dirty_file = tmp_path / "dirty.txt"
    dirty_file.write_text("mod", encoding="utf-8")
    assert adapter.is_tree_clean(tmp_path) is False


def test_task_manager_facade_reexports_agp025():
    """Weryfikuje AGP-025: fasada task_manager re-eksportuje wszystkie wymagane symbole domenowe."""
    import src.task_manager as tm

    expected_symbols = [
        "atomic_write_text",
        "atomic_write_json",
        "GitOpsPort",
        "SubprocessGitAdapter",
        "is_tree_clean",
        "detect_base_branch",
        "find_task_branch",
        "cleanup_worktree",
        "prepare_worktree",
        "prepare_branch",
        "merge_to_main_if_needed",
        "commit_task_signoff",
        "format_odbiór_section",
        "parse_task_file",
        "write_task_signoff",
        "ensure_backlog_in_task_fence",
        "update_backlog",
        "get_ideas_dir",
        "build_idea_prompt",
        "list_ideas",
        "save_idea",
        "delete_idea",
        "update_second_brain",
        "commit_second_brain_sync",
        "AgentCommandBuilder",
        "launch_agent_cli",
        "launch_planner_cli",
        "signoff_task",
        "rebase_onto_base",
        "RebaseConflictError",
        "merge_changelog_contents",
        "is_ancestor",
    ]
    for sym in expected_symbols:
        assert hasattr(tm, sym), f"Brak symbolu {sym} w fasadzie src.task_manager"


def test_signoff_task_semantic_merge_changelog_conflict(tmp_path: Path):
    """Weryfikuje AGP-017: signoff_task automatycznie i semantycznie scala docs/CHANGELOG.md przy rozbieżności."""
    _init_git_repo(tmp_path)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)
    cl_path = docs_dir / "CHANGELOG.md"
    cl_path.write_text("# Historia zmian\n\n## 0.1.0 — 2026-10-01\n### Dodano\n- Start\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init changelog"], cwd=str(tmp_path), check=True)

    # 1. Tworzymy gałąź zadania feat/AGP-077-merge
    subprocess.run(["git", "checkout", "-b", "feat/AGP-077-merge"], cwd=str(tmp_path), check=True)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-077.md").write_text(
        "# AGP-077 — Zadanie z changelogiem\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `docs/CHANGELOG\\.md`\n- `src/f\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "f.py").write_text("x = 1\n", encoding="utf-8")
    cl_path.write_text(
        "# Historia zmian\n\n## 0.2.0 — 2026-11-04\n### Dodano\n- Wpis AGP-077 w gałęzi zadania\n\n## 0.1.0 — 2026-10-01\n### Dodano\n- Start\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-077\n\nRefs: AGP-077"], cwd=str(tmp_path), check=True)

    # 2. Main poszedł do przodu z innym wpisem w changelogu
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)
    cl_path.write_text(
        "# Historia zmian\n\n## 0.2.0 — 2026-11-04\n### Dodano\n- Wpis AGP-015 z maina\n\n## 0.1.0 — 2026-10-01\n### Dodano\n- Start\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "commit", "-am", "feat: changelog na main"], cwd=str(tmp_path), check=True)

    # 3. Wywołanie signoff_task (powinno semantycznie scalić CHANGELOG.md, zrobić signoff commit i ff-merge do main)
    res = signoff_task(
        repo_path=tmp_path,
        ticket="AGP-077",
        zmieniono="Dodano f.py",
        zmierzono="Pytest OK",
        nie_uruchomiono="Nic",
        co_by_to_obaliło="Brak",
    )

    assert res["status"] == "ok"
    assert res["branch"] == "main"
    # Sprawdzamy stan pliku CHANGELOG.md na main po scaleniu
    final_cl = cl_path.read_text(encoding="utf-8")
    assert "- Wpis AGP-077 w gałęzi zadania" in final_cl
    assert "- Wpis AGP-015 z maina" in final_cl


def test_signoff_task_aborts_on_code_conflict_and_leaves_repo_clean(tmp_path: Path):
    """Weryfikuje AGP-017: signoff_task rzuca RebaseConflictError i wycofuje rebase przy konflikcie w kodzie."""
    from src.git_ops import RebaseConflictError, is_rebase_in_progress, is_tree_clean

    _init_git_repo(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True)
    app_file = src_dir / "app.py"
    app_file.write_text("VERSION = '1.0'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "init app"], cwd=str(tmp_path), check=True)

    # Gałąź zadania
    subprocess.run(["git", "checkout", "-b", "feat/AGP-088-conflict"], cwd=str(tmp_path), check=True)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    (tasks_dir / "AGP-088.md").write_text(
        "# AGP-088 — Konflikt\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/app\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    app_file.write_text("VERSION = '2.0-task'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: task change\n\nRefs: AGP-088"], cwd=str(tmp_path), check=True)

    # Main poszedł do przodu z kolidującą zmianą w app.py
    subprocess.run(["git", "checkout", "main"], cwd=str(tmp_path), check=True)
    app_file.write_text("VERSION = '2.0-main'\n", encoding="utf-8")
    subprocess.run(["git", "commit", "-am", "feat: main change"], cwd=str(tmp_path), check=True)

    with pytest.raises(RebaseConflictError) as exc_info:
        signoff_task(
            repo_path=tmp_path,
            ticket="AGP-088",
            zmieniono="Zmieniono app.py",
            zmierzono="Pytest OK",
            nie_uruchomiono="Nic",
            co_by_to_obaliło="Brak",
        )

    assert "AGP-088" in exc_info.value.message
    assert any("app.py" in f for f in exc_info.value.conflicted_files)
    assert not is_rebase_in_progress(tmp_path)
    assert is_tree_clean(tmp_path)


def test_signoff_task_recovery_mode_agp026(tmp_path: Path):
    """Weryfikuje AGP-026: wznowienie odbioru (Recovery Mode) dla zadania z gotowym commitem odbioru na niescalonej gałęzi."""
    _init_git_repo(tmp_path)

    # Przygotowanie docs/plans/backlog.md
    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    backlog_path = plans_dir / "backlog.md"
    backlog_path.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-099` | Zadanie recovery | src/ | Kryterium |\n",
        encoding="utf-8",
    )

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-099.md"
    task_file.write_text(
        "# AGP-099 — Zadanie testowe recovery\n\n"
        "## Cel\nCel\n\n"
        "## Dozwolone ścieżki\n- `src/`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup repo"], cwd=str(tmp_path), check=True)

    # Utworzenie dedykowanego worktree dla AGP-099
    worktrees_parent = tmp_path.parent / ".worktrees"
    worktrees_parent.mkdir(parents=True, exist_ok=True)
    wt_dir = worktrees_parent / f"{tmp_path.name}-AGP-099"

    subprocess.run(
        ["git", "worktree", "add", "-b", "feat/AGP-099-recovery-test", str(wt_dir), "main"],
        cwd=str(tmp_path),
        check=True,
    )

    try:
        # W worktree wprowadzamy zmianę implementacyjną
        src_wt = wt_dir / "src"
        src_wt.mkdir(parents=True, exist_ok=True)
        (src_wt / "feature.py").write_text("print('recovery feat')", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(wt_dir), check=True)
        subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-099\n\nRefs: AGP-099\nWyrocznia: test"], cwd=str(wt_dir), check=True)

        # Symulacja przerwanego odbioru: sekcja odbioru została już wypełniona i zacommitowana w worktree (status CLOSED w pliku),
        # lecz gałąź feat/AGP-099-recovery-test NIE została jeszcze scalona do main
        (wt_dir / "docs" / "tasks" / "AGP-099.md").write_text(
            "# AGP-099 — Zadanie testowe recovery\n\n"
            "## Cel\nCel\n\n"
            "## Dozwolone ścieżki\n- `src/`\n\n"
            "## Odbiór (po zmianie, pisze człowiek)\n"
            "- zmieniono: zaimplementowano funkcję recovery\n"
            "- zmierzono: testy przeszły pomyślnie\n"
            "- nie uruchomiono: testów manualnych\n"
            "- co by to obaliło: błąd w rebase\n",
            encoding="utf-8",
        )
        (wt_dir / "docs" / "plans" / "backlog.md").write_text(
            "# Backlog\n"
            "| Ticket | Temat | Zakres | Kryterium |\n"
            "|---|---|---|---|\n"
            "| `AGP-099` | Zadanie recovery | src/ | **ZAMKNIĘTY 2026-11-04** (commit 1234567) |\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(wt_dir), check=True)
        subprocess.run(["git", "commit", "-m", "docs(tasks): odbior wlasciciela i zamkniecie zadania AGP-099\n\nRefs: AGP-099\nWyrocznia: odbior wlasciciela"], cwd=str(wt_dir), check=True)

        # Na gałęzi main pojawia się dodatkowy commit (baza odjechała)
        (tmp_path / "other.txt").write_text("main update", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
        subprocess.run(["git", "commit", "-m", "chore: commit w main"], cwd=str(tmp_path), check=True)

        # Wywołanie signoff_task nie może rzucić błędu 'jest już zamknięte (status: CLOSED)'!
        # Wchodzi w tryb Recovery Mode, wykonuje rebase, scala do main i sprząta worktree.
        res = signoff_task(
            repo_path=tmp_path,
            ticket="AGP-099",
            zmieniono="zaimplementowano funkcję recovery",
            zmierzono="testy przeszły pomyślnie",
            nie_uruchomiono="testów manualnych",
            co_by_to_obaliło="błąd w rebase",
        )

        assert res["status"] == "ok"
        assert res["ticket"] == "AGP-099"
        assert res["branch"] == "main"
        assert not wt_dir.exists()

        # Sprawdzenie czy main zawiera zmiany z AGP-099
        assert (tmp_path / "src" / "feature.py").is_file()
        assert "print('recovery feat')" in (tmp_path / "src" / "feature.py").read_text(encoding="utf-8")
        assert "ZAMKNIĘTY" in (tmp_path / "docs" / "plans" / "backlog.md").read_text(encoding="utf-8")

        # Ponowne wywołanie signoff_task dla już w pełni scalonego zadania:
        # Ponieważ worktree już nie istnieje i zadanie jest w main, zgłasza CLOSED
        with pytest.raises(RuntimeError) as exc_info:
            signoff_task(
                repo_path=tmp_path,
                ticket="AGP-099",
                zmieniono="...",
                zmierzono="...",
                nie_uruchomiono="...",
                co_by_to_obaliło="...",
            )
        assert "jest już zamknięte" in str(exc_info.value)
    finally:
        if wt_dir.exists():
            subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=str(tmp_path), capture_output=True)


def test_signoff_task_recovery_mode_multiline_receipt_agp082(tmp_path: Path):
    """AGP-082 (e): odbiór zadania, którego płot w worktree ma już wielowierszowy Odbiór => ścieżka Recovery kończy się sukcesem."""
    _init_git_repo(tmp_path)

    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    backlog_path = plans_dir / "backlog.md"
    backlog_path.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-098` | Zadanie recovery multiline | src/ | Kryterium |\n",
        encoding="utf-8",
    )

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-098.md"
    task_file.write_text(
        "# AGP-098 — Zadanie recovery multiline\n\n"
        "## Cel\nCel\n\n"
        "## Dozwolone ścieżki\n- `src/`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup repo"], cwd=str(tmp_path), check=True)

    worktrees_parent = tmp_path.parent / ".worktrees"
    worktrees_parent.mkdir(parents=True, exist_ok=True)
    wt_dir = worktrees_parent / f"{tmp_path.name}-AGP-098"

    subprocess.run(
        ["git", "worktree", "add", "-b", "feat/AGP-098-recovery-multiline", str(wt_dir), "main"],
        cwd=str(tmp_path),
        check=True,
    )

    try:
        src_wt = wt_dir / "src"
        src_wt.mkdir(parents=True, exist_ok=True)
        (src_wt / "feature.py").write_text("print('recovery multiline feat')", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(wt_dir), check=True)
        subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-098\n\nRefs: AGP-098\nWyrocznia: test"], cwd=str(wt_dir), check=True)

        # W worktree płot ma wielowierszową sekcję Odbiór (kontynuacja bez wcięcia jak w SB-001)
        (wt_dir / "docs" / "tasks" / "AGP-098.md").write_text(
            "# AGP-098 — Zadanie recovery multiline\n\n"
            "## Cel\nCel\n\n"
            "## Dozwolone ścieżki\n- `src/`\n\n"
            "## Odbiór (po zmianie, pisze człowiek)\n"
            "- zmieniono: zaimplementowano funkcję recovery multiline\n"
            "druga linia opisu zmiany bez wcięcia\n"
            "trzecia linia opisu zmiany\n"
            "- zmierzono: testy przeszły pomyślnie z wynikiem 100%\n"
            "- nie uruchomiono: testów manualnych\n"
            "- co by to obaliło: błąd w rebase\n",
            encoding="utf-8",
        )
        (wt_dir / "docs" / "plans" / "backlog.md").write_text(
            "# Backlog\n"
            "| Ticket | Temat | Zakres | Kryterium |\n"
            "|---|---|---|---|\n"
            "| `AGP-098` | Zadanie recovery multiline | src/ | **ZAMKNIĘTY 2026-11-09** (commit abc1234) |\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "add", "."], cwd=str(wt_dir), check=True)
        subprocess.run(["git", "commit", "-m", "docs(tasks): odbior wlasciciela i zamkniecie zadania AGP-098\n\nRefs: AGP-098\nWyrocznia: odbior wlasciciela"], cwd=str(wt_dir), check=True)

        # Na gałęzi main baza odjeżdża
        (tmp_path / "main_change.txt").write_text("update in main", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
        subprocess.run(["git", "commit", "-m", "chore: commit w main"], cwd=str(tmp_path), check=True)

        # Wywołanie signoff_task wchodzi w Recovery Mode dzięki poprawnemu odczytowi wielowierszowego odbioru
        res = signoff_task(
            repo_path=tmp_path,
            ticket="AGP-098",
            zmieniono="zaimplementowano funkcję recovery multiline\ndruga linia\ntrzecia linia",
            zmierzono="testy przeszły pomyślnie z wynikiem 100%",
            nie_uruchomiono="testów manualnych",
            co_by_to_obaliło="błąd w rebase",
        )

        assert res["status"] == "ok"
        assert res["ticket"] == "AGP-098"
        assert res["branch"] == "main"
        assert not wt_dir.exists()
        assert (tmp_path / "src" / "feature.py").is_file()
        assert "print('recovery multiline feat')" in (tmp_path / "src" / "feature.py").read_text(encoding="utf-8")
        assert "ZAMKNIĘTY" in (tmp_path / "docs" / "plans" / "backlog.md").read_text(encoding="utf-8")
    finally:
        if wt_dir.exists():
            subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=str(tmp_path), capture_output=True)


def test_signoff_recovery_mode_preserves_task_fence_and_backlog(tmp_path: Path):
    """(e) W trybie recovery, gdy commit odbioru nie istnieje, treść pliku zadania i stan backlogu zostają utrwalone w commicie gałęzi docelowej (AGP-086)."""
    _init_git_repo(tmp_path)

    # Przygotowanie docs/plans/backlog.md
    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    backlog_path = plans_dir / "backlog.md"
    backlog_path.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-086` | Defensywna obsługa uprawnień worktree | src/ | Kryterium |\n",
        encoding="utf-8",
    )

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "AGP-086.md"
    task_file.write_text(
        "# AGP-086 — Defensywna obsługa uprawnień\n\n"
        "## Cel\nCel\n\n"
        "## Dozwolone ścieżki\n- `src/`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "chore: setup repo"], cwd=str(tmp_path), check=True)

    # Utworzenie worktree dla zadania AGP-086
    worktrees_parent = tmp_path.parent / ".worktrees"
    worktrees_parent.mkdir(parents=True, exist_ok=True)
    wt_dir = worktrees_parent / f"{tmp_path.name}-AGP-086"

    subprocess.run(
        ["git", "worktree", "add", "-b", "feat/AGP-086-recovery-preserve", str(wt_dir), "main"],
        cwd=str(tmp_path),
        check=True,
    )

    try:
        # Commit ze zmianą funkcjonalną w worktree (ostatni commit na gałęzi)
        src_wt = wt_dir / "src"
        src_wt.mkdir(parents=True, exist_ok=True)
        (src_wt / "feature.py").write_text("# new feature", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=str(wt_dir), check=True)
        subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-086\n\nRefs: AGP-086\nWyrocznia: test"], cwd=str(wt_dir), check=True)

        # Symulacja: plik zadania w worktree ma sekcję Odbiór (czyli status CLOSED),
        # a backlog ma status ZAMKNIĘTY, ALE NIE ZOSTAŁ UTWORZONY COMMIT ODBIORU na gałęzi zadania!
        (wt_dir / "docs" / "tasks" / "AGP-086.md").write_text(
            "# AGP-086 — Defensywna obsługa uprawnień\n\n"
            "## Cel\nCel\n\n"
            "## Dozwolone ścieżki\n- `src/`\n\n"
            "## Odbiór (po zmianie, pisze człowiek)\n"
            "- zmieniono: naprawa recovery mode\n"
            "- zmierzono: test e zielony\n"
            "- nie uruchomiono: nic\n"
            "- co by to obaliło: brak commitu na main\n",
            encoding="utf-8",
        )
        (wt_dir / "docs" / "plans" / "backlog.md").write_text(
            "# Backlog\n"
            "| Ticket | Temat | Zakres | Kryterium |\n"
            "|---|---|---|---|\n"
            "| `AGP-086` | Defensywna obsługa uprawnień worktree | src/ | **ZAMKNIĘTY 2026-11-10** (commit 1234567) |\n",
            encoding="utf-8",
        )

        # Wywołanie signoff_task w trybie recovery musi wykryć brak commita odbioru
        # i scommitować zmiany na gałęzi bazowej (main)
        res = signoff_task(
            repo_path=tmp_path,
            ticket="AGP-086",
            zmieniono="naprawa recovery mode",
            zmierzono="test e zielony",
            nie_uruchomiono="nic",
            co_by_to_obaliło="brak commitu na main",
        )

        assert res["status"] == "ok"
        assert res["ticket"] == "AGP-086"
        assert res["branch"] == "main"
        assert not wt_dir.exists(), "worktree powinno zostać posprzątane"

        # Weryfikacja: na gałęzi main treść zadania i backlogu została utrwalona!
        main_task_content = (tmp_path / "docs" / "tasks" / "AGP-086.md").read_text(encoding="utf-8")
        assert "## Odbiór (po zmianie, pisze człowiek)" in main_task_content
        assert "- zmieniono: naprawa recovery mode" in main_task_content

        main_backlog_content = (tmp_path / "docs" / "plans" / "backlog.md").read_text(encoding="utf-8")
        assert "ZAMKNIĘTY" in main_backlog_content

        # Weryfikacja: HEAD na main to commit odbioru z odpowiednimi stopkami
        head_log = subprocess.run(
            ["git", "-C", str(tmp_path), "log", "-1", "--format=%B"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        assert "Refs: AGP-086" in head_log
        assert "Wyrocznia: odbior wlasciciela" in head_log
    finally:
        if wt_dir.exists():
            subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=str(tmp_path), capture_output=True)


def test_agent_command_builder_always_uses_posix_shell(monkeypatch, tmp_path: Path):
    """AGP-030 / AGP-075: terminal zawsze startuje przez `$SHELL -c`, nawet gdy `which` znajduje inne programy."""
    import shutil

    from src.task_manager import AgentCommandBuilder

    monkeypatch.setattr(shutil, "which", lambda cmd: f"/fake/bin/{cmd}")
    monkeypatch.setenv("SHELL", "/bin/bash")
    work_dir = tmp_path / "repo z spacja"

    cmd = AgentCommandBuilder("claude").with_model("sonnet").with_prompt("Zrób zadanie").with_work_dir(work_dir).build_terminal_command()

    assert cmd[0] == "/bin/bash"
    assert cmd[1] == "-c"
    assert cmd[2].startswith(f"cd '{work_dir.resolve().as_posix()}' && claude --model sonnet ")


# --- AGP-039: zamknięcie karty zadania (TerminalPort) dopiero po udanym `merge --ff-only` -----------------


class _RecordingTerminal:
    """Atrapa `TerminalPort`: zapisuje wywołania we wspólnym dzienniku zdarzeń."""

    def __init__(self, events: list[str], result: bool = True) -> None:
        self.events = events
        self.result = result
        self.calls: list[tuple[str, Path | None]] = []

    def close_task_terminal(self, ticket: str, worktree_path: Path | None) -> bool:
        self.calls.append((ticket, worktree_path))
        self.events.append("close_task_terminal")
        return self.result


def _worktree_task_repo(base: Path, ticket: str, conflict: bool = False) -> tuple[Path, Path]:
    """Repozytorium z płotem `ticket` i worktree `.worktrees/Repo-<ticket>` z commitem agenta (prawdziwy git)."""
    repo = base / "Repo"
    _init_git_repo(repo)
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Karta\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/app\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VERSION = '1.0'\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", f"chore: setup {ticket}"], cwd=str(repo), check=True)
    wt = base / ".worktrees" / f"Repo-{ticket}"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", f"feat/{ticket}-karta", str(wt), "main"], check=True, capture_output=True)
    (wt / "src" / "app.py").write_text("VERSION = '2.0-task'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(wt), "commit", "-am", f"feat: praca\n\nRefs: {ticket}"], check=True)
    if conflict:
        (repo / "src" / "app.py").write_text("VERSION = '2.0-main'\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "commit", "-am", "feat: main change"], check=True)
    return repo, wt


def _record_git_steps(monkeypatch: pytest.MonkeyPatch, events: list[str]) -> None:
    """Dopisuje do dziennika `merge --ff-only` i `worktree remove` wykonywane przez `signoff_task`."""
    real_run = subprocess.run

    def run(cmd, *args, **kwargs):
        res = real_run(cmd, *args, **kwargs)
        if isinstance(cmd, list) and "merge" in cmd and "--ff-only" in cmd and res.returncode == 0:
            events.append("merge_ff_only")
        if isinstance(cmd, list) and "worktree" in cmd and "remove" in cmd:
            events.append("worktree_remove")
        return res

    monkeypatch.setattr(subprocess, "run", run)


def _signoff(repo: Path, ticket: str, sb: Path, terminal: _RecordingTerminal) -> dict:
    return signoff_task(
        repo_path=repo, ticket=ticket, zmieniono="Zmieniono app.py", zmierzono="pytest zielony",
        nie_uruchomiono="Nic", co_by_to_obaliło="Czerwony test", second_brain_dir=sb, terminal=terminal,
    )


# (e) udany odbiór ⇒ karta zamykana po merge --ff-only i przed git worktree remove
def test_signoff_closes_task_terminal_after_ff_merge_before_worktree_remove(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, wt = _worktree_task_repo(tmp_path, "AGP-201")
    events: list[str] = []
    terminal = _RecordingTerminal(events)
    _record_git_steps(monkeypatch, events)

    result = _signoff(repo, "AGP-201", tmp_path / "sb", terminal)

    assert result["status"] == "ok" and result["terminal_closed"] is True
    assert terminal.calls == [("AGP-201", wt.resolve())]
    assert events.index("merge_ff_only") < events.index("close_task_terminal") < events.index("worktree_remove")
    assert not wt.exists()


# (f) konflikt rebase ⇒ karta zostaje (close_task_terminal niewywołane)
def test_signoff_rebase_conflict_keeps_task_terminal(tmp_path: Path) -> None:
    from src.git_ops import RebaseConflictError

    repo, wt = _worktree_task_repo(tmp_path, "AGP-202", conflict=True)
    terminal = _RecordingTerminal([])

    with pytest.raises(RebaseConflictError):
        _signoff(repo, "AGP-202", tmp_path / "sb", terminal)

    assert terminal.calls == []
    assert wt.is_dir()


# (g) atrapa zwraca False ⇒ odbiór nadal ok, terminal_closed false
def test_signoff_terminal_close_failure_is_warning_only(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo, _wt = _worktree_task_repo(tmp_path, "AGP-203")
    terminal = _RecordingTerminal([], result=False)

    result = _signoff(repo, "AGP-203", tmp_path / "sb", terminal)

    assert result["status"] == "ok" and result["terminal_closed"] is False
    assert len(terminal.calls) == 1
    assert "nie została zamknięta" in caplog.text


def test_cleanup_task_worktree_closes_terminal_only_for_merged_branch(tmp_path: Path) -> None:
    from src.task_manager import cleanup_task_worktree

    repo, wt = _worktree_task_repo(tmp_path, "AGP-204")
    terminal = _RecordingTerminal([])

    result = cleanup_task_worktree(repo, "AGP-204", terminal=terminal)

    assert result["status"] == "ok" and result["terminal_closed"] is False
    assert terminal.calls == []
    assert not wt.exists()


def test_signoff_uses_warm_cache_logs_steps_and_invalidates_cache(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """AGP-057: signoff_task korzysta z ciepłej pamięci main_repo, loguje kroki DEBUG i unieważnia pamięć po scaleniu."""
    import logging
    from src.scan_cache import peek_cached_tasks
    from src.scanner import scan_tasks

    repo, wt = _worktree_task_repo(tmp_path, "AGP-205")
    scan_tasks(repo)
    assert peek_cached_tasks(repo) is not None

    terminal = _RecordingTerminal([])
    with caplog.at_level(logging.DEBUG, logger="agentpulse.task_manager"):
        result = _signoff(repo, "AGP-205", tmp_path / "sb", terminal)

    assert result["status"] == "ok"
    assert not wt.exists()
    assert peek_cached_tasks(repo) is None, "Po odbiorze pamięć skanu main_repo musi zostać unieważniona"
    for step_tag in ("[rebase]", "[merge]", "[zamknięcie karty]", "[worktree remove]", "[Second Brain]"):
        assert step_tag in caplog.text


# AGP-071 (e): odbiór i sprzątanie worktree usuwają plik sesji agy; trwały settings.json nietknięty
@pytest.mark.parametrize("action", ["signoff", "cleanup"])
def test_release_removes_agy_session_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str) -> None:
    import json

    from src.agent_trust import trust_task_dir
    from src.task_manager import cleanup_task_worktree

    ticket = "AGP-206" if action == "signoff" else "AGP-207"
    repo, wt = _worktree_task_repo(tmp_path, ticket)
    settings = tmp_path / "home" / ".gemini" / "antigravity-cli" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"trustedWorkspaces": [repo.resolve().as_posix()]}) + "\n", encoding="utf-8")
    before = settings.read_bytes()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))
    session = trust_task_dir("agy", wt, repo, ticket).settings_file
    assert session is not None and session.is_file()

    if action == "signoff":
        assert _signoff(repo, ticket, tmp_path / "sb", _RecordingTerminal([]))["status"] == "ok"
    else:
        assert cleanup_task_worktree(repo, ticket, terminal=_RecordingTerminal([]))["status"] == "ok"

    assert not wt.exists()
    assert not session.exists()
    assert settings.read_bytes() == before


# --- AGP-056: odbiór bez fałszywych konfliktów i blokad index.lock ---

def _repo_with_task_worktree(root: Path, ticket: str) -> tuple[Path, Path]:
    """Repozytorium `root/repo` z worktree zadania w `root/.worktrees/repo-<ticket>` i rozjechanym `main`."""
    repo = root / "repo"
    _init_git_repo(repo)
    subprocess.run(["git", "config", "core.hooksPath", "no-hooks"], cwd=str(repo), check=True)
    wt = root / ".worktrees" / f"repo-{ticket}"
    subprocess.run(["git", "worktree", "add", "-q", "-b", f"feat/{ticket}-odbior", str(wt)], cwd=str(repo), check=True)
    (wt / "docs" / "tasks").mkdir(parents=True)
    (wt / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Zadanie\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/x\\.py`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )
    (wt / "x.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(wt), check=True)
    subprocess.run(["git", "commit", "-q", "-m", f"feat: {ticket}\n\nRefs: {ticket}"], cwd=str(wt), check=True)
    (repo / "main.txt").write_text("main\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "docs: main w międzyczasie"], cwd=str(repo), check=True)
    return repo, wt


def _signoff_agp056(repo: Path, ticket: str, sb_dir: Path) -> dict:
    return signoff_task(
        repo_path=repo, ticket=ticket, zmieniono="z", zmierzono="m", nie_uruchomiono="n",
        co_by_to_obaliło="o", second_brain_dir=sb_dir,
    )


# (g) odbiór przy chwilowym index.lock w głównym repozytorium (np. skaner/inny proces) kończy się sukcesem
def test_g_signoff_succeeds_with_transient_index_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.git_runner as git_runner

    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-901")
    lock = repo / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")
    waited: list[float] = []

    def virtual_sleep(delay: float) -> None:
        # Wirtualny zegar: cudzy proces zwalnia blokadę w trakcie pierwszego odstępu ponowienia
        waited.append(delay)
        if lock.exists():
            lock.unlink()

    monkeypatch.setattr(git_runner, "_sleep", virtual_sleep)
    res = _signoff_agp056(repo, "AGP-901", tmp_path / "sb")

    assert res["status"] == "ok" and res["branch"] == "main"
    assert waited, "merge --ff-only musiał trafić na blokadę i ją przeczekać"
    log = subprocess.run(["git", "log", "-1", "--pretty=%s"], cwd=str(repo), capture_output=True, text=True, check=True).stdout
    assert "AGP-901" in log
    assert not wt.exists()


# (g) stała blokada ⇒ SignoffError git_locked z treścią gita; index.lock nietknięty
def test_g_signoff_reports_git_locked_and_keeps_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import src.git_runner as git_runner
    from src.task_manager import SignoffError

    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-902")
    lock = repo / ".git" / "index.lock"
    lock.write_text("cudzy", encoding="utf-8")
    monkeypatch.setattr(git_runner, "_sleep", lambda _delay: None)

    with pytest.raises(SignoffError) as exc_info:
        _signoff_agp056(repo, "AGP-902", tmp_path / "sb")
    assert exc_info.value.reason == "git_locked"
    assert "index.lock" in str(exc_info.value)
    assert lock.read_text(encoding="utf-8") == "cudzy"
    assert wt.exists(), "przy nieudanym scaleniu worktree zostaje"


# (e) zmieniony albo nieśledzony plik w worktree ⇒ dirty_task_worktree przed rebase
def test_e_signoff_with_local_file_in_worktree_reports_dirty_task_worktree(tmp_path: Path):
    from src.task_manager import RebaseConflictError, SignoffError, is_rebase_in_progress

    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-903")
    (repo / "clash.txt").write_text("main\n", encoding="utf-8")
    subprocess.run(["git", "add", "clash.txt"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "main: clash"], cwd=str(repo), check=True)
    (wt / "clash.txt").write_text("lokalny plik właściciela\n", encoding="utf-8")

    with pytest.raises(SignoffError) as exc_info:
        _signoff_agp056(repo, "AGP-903", tmp_path / "sb")
    assert not isinstance(exc_info.value, RebaseConflictError)
    assert exc_info.value.reason == "dirty_task_worktree"
    assert "clash.txt" in str(exc_info.value)
    assert not is_rebase_in_progress(wt)
    assert (wt / "clash.txt").read_text(encoding="utf-8") == "lokalny plik właściciela\n"


def _drop_git_identity(repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Repozytorium i proces bez tożsamości gita (`HOME` na `tmp_path`, bez zgadywania z nazwy hosta)."""
    for key in ("user.name", "user.email"):
        subprocess.run(["git", "config", "--unset", key], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.useConfigOnly", "true"], cwd=str(repo), check=True)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL", "GIT_CONFIG_GLOBAL"):
        monkeypatch.delenv(var, raising=False)


def _git_state(path: Path) -> tuple[str, str, str]:
    def out(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=str(path), capture_output=True, text=True, check=True).stdout
    return out("rev-parse", "HEAD"), out("status", "--porcelain"), out("for-each-ref")


# (n) odbiór bez tożsamości ⇒ git_identity_missing przed pierwszą operacją git: czysty worktree, brak commitu
def test_n_signoff_without_identity_reports_git_identity_missing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.task_manager import RebaseConflictError, SignoffError, is_rebase_in_progress

    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-904")
    _drop_git_identity(repo, tmp_path, monkeypatch)
    task_file = wt / "docs" / "tasks" / "AGP-904.md"
    task_before = task_file.read_text(encoding="utf-8")
    repo_before, wt_before = _git_state(repo), _git_state(wt)

    with pytest.raises(SignoffError) as exc_info:
        _signoff_agp056(repo, "AGP-904", tmp_path / "sb")

    err = exc_info.value
    assert not isinstance(err, RebaseConflictError)
    assert err.reason == "git_identity_missing"
    assert "user.name / user.email" in str(err) and "Git / Tożsamość" in str(err)
    assert _git_state(repo) == repo_before and _git_state(wt) == wt_before, "żadnej zmiany w repozytorium ani worktree"
    assert task_file.read_text(encoding="utf-8") == task_before, "sekcja Odbiór niezapisana"
    assert not is_rebase_in_progress(wt) and wt.exists()


# --- AGP-089: Rejestr postępu procedury odbioru technicznego na żywo ---


def test_signoff_reports_all_steps_to_progress(tmp_path: Path):
    """Weryfikuje AGP-089: udany signoff przechodzi przez wszystkie 6 etapów i raportuje do trackera."""
    from src.signoff_progress import SignoffProgressTracker

    tracker = SignoffProgressTracker()
    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-089")
    sb_dir = tmp_path / "second_brain"
    sb_dir.mkdir()

    res = signoff_task(
        repo_path=repo,
        ticket="AGP-089",
        zmieniono="Wprowadzono moduł postępu",
        zmierzono="100% testów OK",
        nie_uruchomiono="Brak",
        co_by_to_obaliło="Brak",
        second_brain_dir=sb_dir,
        tracker=tracker,
    )

    assert res["status"] == "ok"
    assert "second_brain_committed" in res
    assert "step_durations_ms" in res
    assert "steps" in res

    progress = tracker.get_progress(repo.name, "AGP-089")
    assert progress is not None
    assert progress["status"] == "done"
    assert progress["total_duration_ms"] > 0

    expected_steps = [
        "pre_check",
        "worktree_commit",
        "git_merge",
        "herdr_cleanup",
        "worktree_remove",
        "second_brain_sync",
    ]
    step_ids = [s["id"] for s in progress["steps"]]
    assert step_ids == expected_steps

    for s in progress["steps"]:
        assert s["status"] == "done", f"Krok {s['id']} nie ma statusu done: {s['status']}"
        assert s["duration_ms"] >= 0.0

    sb_step = next(s for s in progress["steps"] if s["id"] == "second_brain_sync")
    assert sb_step["status"] == "done"


def test_signoff_reports_failed_step_on_error(tmp_path: Path):
    """Weryfikuje AGP-089: błąd na danym etapie (dirty main) oznacza krok jako failed z opisem błędu."""
    from src.signoff_progress import SignoffProgressTracker
    from src.git_ops import SignoffError

    tracker = SignoffProgressTracker()
    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-089")
    sb_dir = tmp_path / "second_brain"
    sb_dir.mkdir()

    (repo / "dirty_file.txt").write_text("niezatwierdzona zmiana", encoding="utf-8")

    with pytest.raises(SignoffError) as exc_info:
        signoff_task(
            repo_path=repo,
            ticket="AGP-089",
            zmieniono="zmiana",
            zmierzono="pomiar",
            nie_uruchomiono="brak",
            co_by_to_obaliło="brak",
            second_brain_dir=sb_dir,
            tracker=tracker,
        )

    assert exc_info.value.reason == "dirty_main_tree"

    progress = tracker.get_progress(repo.name, "AGP-089")
    assert progress is not None
    assert progress["status"] == "failed"
    assert "dirty" in (progress["error"] or "").lower() or "niezatwierdzone" in (progress["error"] or "")

    pre_check = next(s for s in progress["steps"] if s["id"] == "pre_check")
    assert pre_check["status"] == "failed"
    assert pre_check["error"] is not None
