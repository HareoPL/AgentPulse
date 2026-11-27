"""Testy jednostkowe modułu skanera Git i repozytoriów (src/scanner.py).

Weryfikuje:
- Ekstrakcję płotów zadań i statusów z docs/tasks/*.md,
- Ekstrakcję maszynowych kontraktów z contracts/*.json,
- Parsowanie stopek nawyków seniora z historii Git (Wyrocznia, Mutacja, Stanowisko),
- Integrację skanera z bazą SQLite WAL i walidację schematem kontraktu Pulse API.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from src.db import build_pulse_payload, init_schema, open_db
from src.scanner import (
    _clear_scan_warnings,
    detect_task_cycles,
    discover_repositories,
    extract_task_dependencies,
    paths_overlap,
    peek_scan_warnings,
    scan_and_save,
    scan_contracts,
    scan_git_status,
    scan_multiple_repositories,
    scan_repository,
    scan_tasks,
    scan_trailers,
)
from tests.contract.test_pulse_contract import validate_pulse_response


def test_scan_tasks_parsing(tmp_path: Path):
    """Weryfikuje parsowanie płotów docs/tasks/*.md oraz ignorowanie TEMPLATE.md."""
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # 1. Zadanie otwarte
    (tasks_dir / "AGP-010.md").write_text(
        "# AGP-010 — Testowe zadanie otwarte\n\n"
        "## Cel\nJakiś cel.\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/module\\.py`\n"
        "- `tests/test_module\\.py`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono:\n"
        "- zmierzono:\n",
        encoding="utf-8",
    )

    # 2. Zadanie zamknięte z wypełnionym odbiorem
    (tasks_dir / "AGP-011.md").write_text(
        "# AGP-011 — Testowe zadanie zamknięte\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/other\\.py`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: zaimplementowano funkcję X w module other\n"
        "- zmierzono: test jednostkowy pytest -q (passed)\n",
        encoding="utf-8",
    )

    # 3. Szablon (musi być pominięty)
    (tasks_dir / "TEMPLATE.md").write_text(
        "# KLUCZ-NNN — Szablon zadania\n",
        encoding="utf-8",
    )

    tasks = scan_tasks(tmp_path)
    assert len(tasks) == 2

    by_ticket = {t["ticket"]: t for t in tasks}
    assert "AGP-010" in by_ticket
    assert by_ticket["AGP-010"]["title"] == "Testowe zadanie otwarte"
    assert by_ticket["AGP-010"]["status"] == "FENCED"
    assert by_ticket["AGP-010"]["role"] == "fw-core-developer"
    assert by_ticket["AGP-010"]["allowed_paths"] == ["src/module\\.py", "tests/test_module\\.py"]

    assert "AGP-011" in by_ticket
    assert by_ticket["AGP-011"]["status"] == "CLOSED"


def test_scan_contracts_parsing(tmp_path: Path):
    """Weryfikuje parsowanie kontraktów maszynowych oraz ignorowanie schematów *.schema.json."""
    contracts_dir = tmp_path / "contracts"
    contracts_dir.mkdir(parents=True)

    # 1. Czysty kontrakt bez odstępstw
    (contracts_dir / "c1.json").write_text(
        json.dumps({
            "name": "c1",
            "version": "1.2.0",
            "deviations": [],
        }),
        encoding="utf-8",
    )

    # 2. Schemat (musi być zignorowany przez skaner kontraktów)
    (contracts_dir / "c1.schema.json").write_text("{}", encoding="utf-8")

    # 3. Kontrakt z zarejestrowanym odstępstwem
    (contracts_dir / "c2.json").write_text(
        json.dumps({
            "name": "c2",
            "version": "2.0.0",
            "deviations": [
                {"id": "field_x", "side": "producer", "ticket": "AGP-099", "note": "W toku"}
            ],
        }),
        encoding="utf-8",
    )

    contracts = scan_contracts(tmp_path)
    assert len(contracts) == 2

    by_name = {c["name"]: c for c in contracts}
    assert by_name["c1"]["status"] == "CLEAN"
    assert by_name["c1"]["deviations_count"] == 0
    assert by_name["c1"]["version"] == "1.2.0"

    assert by_name["c2"]["status"] == "HAS_DEVIATIONS"
    assert by_name["c2"]["deviations_count"] == 1


def test_scan_trailers_with_mocked_git(monkeypatch, tmp_path: Path):
    """Weryfikuje zliczanie stopek Wyrocznia, Mutacja, Stanowisko oraz wykrywanie brakujących stopek."""
    # Symulacja wyjścia git log z 3 commitami
    fake_git_log = (
        "sha1\x00feat(core): nowa funkcjonalnosc\x00Wyrocznia: kontrakt contracts/api.json\nMutacja: celowe zepsucie warunku w tescie\x1e"
        "sha2\x00fix(core): poprawka bledu\x00Brak stopki wyroczni tutaj\x1e"
        "sha3\x00docs: aktualizacja dokumentacji\x00Brak wymogu wyroczni dla docs\x1e"
        "sha4\x00feat(hw): obsluga gpio\x00Wyrocznia: specyfikacja doc.pdf\nNa-stanowisku: plytka STM32 zasilanie 3.3V\x1e"
    )

    def mock_run(cmd, *args, **kwargs):
        class MockResult:
            returncode = 0
            stdout = fake_git_log
            stderr = ""
        return MockResult()

    monkeypatch.setattr(subprocess, "run", mock_run)

    summary = scan_trailers(tmp_path)
    assert summary["oracle_count"] == 2
    assert summary["mutation_count"] == 1
    assert summary["bench_count"] == 1
    assert summary["missing_trailers"] == 1  # sha2 (fix bez wyroczni)


def test_scan_git_status_mocked(monkeypatch, tmp_path: Path):
    """Weryfikuje pobieranie gałęzi i statusu czystości repozytorium."""
    def mock_run(cmd, *args, **kwargs):
        class MockResult:
            returncode = 0
            stdout = "main\n" if "rev-parse" in cmd else ""
            stderr = ""
        return MockResult()

    monkeypatch.setattr(subprocess, "run", mock_run)

    branch, clean = scan_git_status(tmp_path)
    assert branch == "main"
    assert clean is True


def test_scan_and_save_real_workspace():
    """Weryfikuje pełny cykl skanowania aktualnego repozytorium AgentPulse i zapis do SQLite."""
    conn = open_db(":memory:")
    init_schema(conn)

    # Skan bieżącego repozytorium
    repo_data = scan_and_save(".", conn)

    assert repo_data["name"] == "AgentPulse"
    assert len(repo_data["tasks"]) >= 2
    assert any(t["ticket"] == "AGP-001" and t["status"] == "CLOSED" for t in repo_data["tasks"])
    assert any(t["ticket"] == "AGP-002" and t["status"] == "CLOSED" for t in repo_data["tasks"])
    assert any(c["name"] == "pulse-api" for c in repo_data["contracts"])

    payload = build_pulse_payload(conn)
    validate_pulse_response(payload)


def test_discover_repositories(tmp_path: Path):
    """Weryfikuje automatyczne wykrywanie repozytoriów z folderem .git do zadanej głębokości."""
    repo1 = tmp_path / "repo1"
    repo1.mkdir()
    (repo1 / ".git").mkdir()

    sub = tmp_path / "subdir"
    sub.mkdir()
    repo2 = sub / "repo2"
    repo2.mkdir()
    (repo2 / ".git").mkdir()

    deep = sub / "deep" / "repo3"
    deep.mkdir(parents=True)
    (deep / ".git").mkdir()

    non_repo = tmp_path / "non_repo"
    non_repo.mkdir()

    hidden_repo = tmp_path / ".hidden" / "repo4"
    hidden_repo.mkdir(parents=True)
    (hidden_repo / ".git").mkdir()

    # Głębokość 2: znajdzie repo1 i repo2, ale pominie repo3 i ukryty folder
    found = discover_repositories(tmp_path, max_depth=2)
    assert repo1.resolve() in found
    assert repo2.resolve() in found
    assert deep.resolve() not in found
    assert hidden_repo.resolve() not in found
    assert non_repo.resolve() not in found

    # Wykrywanie, gdy sam katalog jest repozytorium
    assert discover_repositories(repo1) == [repo1.resolve()]

    # Wykrywanie dla nieistniejącego folderu
    assert discover_repositories(tmp_path / "non_existent") == []


def test_scan_multiple_repositories(tmp_path: Path):
    """Weryfikuje skanowanie listy wielu repozytoriów do bazy SQLite."""
    conn = open_db(":memory:")
    init_schema(conn)

    r1 = tmp_path / "repo_a"
    r1.mkdir()
    (r1 / ".git").mkdir()

    r2 = tmp_path / "repo_b"
    r2.mkdir()
    (r2 / ".git").mkdir()

    results = scan_multiple_repositories([r1, r2, tmp_path / "does_not_exist"], conn)
    assert len(results) == 2
    names = {r["name"] for r in results}
    assert names == {"repo_a", "repo_b"}

    payload = build_pulse_payload(conn)
    assert len(payload["repositories"]) == 2


def test_extract_task_role():
    """Weryfikuje ekstrakcję roli agenta z nagłówka płotu oraz bezpieczny fallback po ścieżkach."""
    from src.scanner import extract_task_role

    # 1. Jawna rola w nagłówku z backtickami
    text1 = "# AGP-009 — Zadanie\n\n> **Rola:** `ui-developer`\n\n## Cel\nCel\n"
    assert extract_task_role(text1, ["src/main.py"]) == "ui-developer"

    # 2. Jawna rola bez backticków
    text2 = "# AGP-003 — Zadanie\n\n> **Rola:** fw-core-developer\n\n## Cel\nCel\n"
    assert extract_task_role(text2, ["web/app.js"]) == "fw-core-developer"

    # 3. Szablon z komentarzem HTML -> fallback na allowed_paths
    text3 = "# AGP-005 — Zadanie\n\n> **Rola:** <!-- WYPEŁNIJ -->\n\n## Cel\nCel\n"
    assert extract_task_role(text3, ["web/index.html", "web/app.js"]) == "ui-developer"
    assert extract_task_role(text3, ["bsp/stm32.c"]) == "fw-bsp-developer"
    assert extract_task_role(text3, ["hw/schematic.kicad_sch"]) == "hw-kicad-engineer"
    assert extract_task_role(text3, ["tests/external/test_hil.py"]) == "qa-hil-engineer"
    assert extract_task_role(text3, ["contracts/api.json", "docs/plans/backlog.md"]) == "architect-planner"
    assert extract_task_role(text3, ["src/core.py"]) == "fw-core-developer"

    # 4. Brak linii roli
    text4 = "# AGP-001 — Inicjalizacja\n\n## Cel\nCel\n"
    assert extract_task_role(text4, ["contracts/pulse-api.json"]) == "architect-planner"


def test_scan_tasks_4_lifecycle_states_and_fence_only_commits(tmp_path: Path):
    """Weryfikuje 4 stany cyklu życia zadań oraz ignorowanie commitów dotykających wyłącznie płotu/backlogu."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    plans_dir = tmp_path / "docs" / "plans"
    tasks_dir.mkdir(parents=True)
    plans_dir.mkdir(parents=True)

    # Zadanie 1: Tylko w backlog.md bez pliku w docs/tasks/ -> NEED_FENCE
    # Zadanie 2: Posiada plik docs/tasks/AGP-071.md, lecz commity dotykają wyłącznie płotu i backlogu -> FENCED
    # Zadanie 3: Posiada plik docs/tasks/AGP-072.md oraz commit modyfikujący plik kodu src/ -> IN_PROGRESS
    # Zadanie 4: Posiada plik docs/tasks/AGP-073.md i jest zamknięte w backlogu -> CLOSED

    (plans_dir / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-070` | Bez płotu | core/ | Oczekuje na zaplanowanie |\n"
        "| `AGP-071` | Zapłotowane bez kodu | web/ | Wdrożenie |\n"
        "| `AGP-072` | W trakcie realizacji | src/ | Implementacja kodu |\n"
        "| `AGP-073` | Odebrane | docs/ | **ZAMKNIĘTY 2026-10-30** (commit 9999999) |\n",
        encoding="utf-8",
    )

    (tasks_dir / "AGP-071.md").write_text(
        "# AGP-071 — Zadanie zapłotowane\n\n> **Rola:** `ui-developer`\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `web/app\\.js`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-072.md").write_text(
        "# AGP-072 — Zadanie w toku\n\n> **Rola:** `fw-core-developer`\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `src/core\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-073.md").write_text(
        "# AGP-073 — Zadanie zamknięte\n\n> **Rola:** `architect-planner`\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `docs/`\n\n## Odbiór\n- zmieniono: gotowe\n- zmierzono: sukces testów\n",
        encoding="utf-8",
    )

    # Commit 1: Dodanie początkowe struktury i płotów (tylko docs/tasks i docs/plans) ze stopką Refs: AGP-071
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): definicja plotu AGP-071\n\nRefs: AGP-071"], cwd=str(tmp_path), check=True)

    # Commit 2: Implementacja kodu produkcyjnego dla AGP-072 (plik poza płotem: src/core.py)
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True)
    (src_dir / "core.py").write_text("print('hello')", encoding="utf-8")
    subprocess.run(["git", "add", "src/core.py"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat(core): kod dla AGP-072\n\nRefs: AGP-072"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-070"]["status"] == "NEED_FENCE"
    assert by_ticket["AGP-070"]["role"] == "architect-planner"

    # AGP-071 posiada commit ze stopką Refs: AGP-071, ale commit modyfikował TYLKO docs/tasks/ i docs/plans/ -> pozostaje FENCED!
    assert by_ticket["AGP-071"]["status"] == "FENCED"
    assert by_ticket["AGP-071"]["role"] == "ui-developer"

    # AGP-072 modyfikował src/core.py -> wchodzi w READY_FOR_REVIEW (AGP-026)
    assert by_ticket["AGP-072"]["status"] == "READY_FOR_REVIEW"
    assert by_ticket["AGP-072"]["role"] == "fw-core-developer"

    assert by_ticket["AGP-073"]["status"] == "CLOSED"
    assert by_ticket["AGP-073"]["role"] == "architect-planner"


def test_is_fence_or_backlog_path():
    """Weryfikuje poprawne odróżnianie ścieżek płotów, backlogu, changeloga i decyzji od kodu produkcyjnego (AGP-012)."""
    from src.scanner import is_fence_or_backlog_path

    # Płoty i szablony
    assert is_fence_or_backlog_path("docs/tasks/AGP-012.md") is True
    assert is_fence_or_backlog_path("docs/tasks/TEMPLATE.md") is True
    assert is_fence_or_backlog_path("docs\\tasks\\AGP-001.md") is True

    # Backlog i plany
    assert is_fence_or_backlog_path("docs/plans/backlog.md") is True
    assert is_fence_or_backlog_path("./docs/plans/roadmap.md") is True

    # Changelog i rejestr decyzji (dokumentacja/planowanie)
    assert is_fence_or_backlog_path("docs/CHANGELOG.md") is True
    assert is_fence_or_backlog_path("docs/changelog.md") is True
    assert is_fence_or_backlog_path("docs/decisions.md") is True
    assert is_fence_or_backlog_path("docs\\decisions.md") is True

    # Kod produkcyjny, testy, konfiguracja, UI (implementacja)
    assert is_fence_or_backlog_path("src/scanner.py") is False
    assert is_fence_or_backlog_path("tests/test_scanner.py") is False
    assert is_fence_or_backlog_path("web/app.js") is False
    assert is_fence_or_backlog_path("contracts/pulse-api.json") is False


def test_scan_tasks_changelog_only_commit_remains_fenced(tmp_path: Path):
    """Weryfikuje, że commit modyfikujący wyłącznie docs/CHANGELOG.md nie przenosi zadania do IN_PROGRESS (AGP-012)."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    plans_dir = tmp_path / "docs" / "plans"
    tasks_dir.mkdir(parents=True)
    plans_dir.mkdir(parents=True)

    (plans_dir / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-080` | Zadanie z changelogiem | docs/ | Realizacja |\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-080.md").write_text(
        "# AGP-080 — Test changeloga\n\n> **Rola:** `fw-core-developer`\n\n## Cel\nCel\n\n## Dozwolone ścieżki\n- `docs/CHANGELOG\\.md`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    (tmp_path / "docs" / "CHANGELOG.md").write_text("# Changelog\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(changelog): wpis dla AGP-080\n\nRefs: AGP-080"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}
    # Commit dotykał wyłącznie docs/tasks, docs/plans i docs/CHANGELOG.md -> status pozostaje FENCED
    assert by_ticket["AGP-080"]["status"] == "FENCED"


def test_extract_task_dependencies_cases():
    """Weryfikuje ekstrakcję zależności z nagłówków płotów (AGP-014)."""
    assert extract_task_dependencies("> **Wymaga:** AGP-013") == ["AGP-013"]
    assert extract_task_dependencies("> **Wymaga:** AGP-012, AGP-013") == ["AGP-012", "AGP-013"]
    assert extract_task_dependencies("> **Wymaga:** brak") == []
    assert extract_task_dependencies("> **Wymaga:** -") == []
    assert extract_task_dependencies("> **Wymaga:** <!-- WYPELNIJ: TICKET-1, TICKET-2 lub brak -->") == []
    assert extract_task_dependencies("# Tytuł bez nagłówka wymaga") == []


def test_scan_tasks_dag_blocking(tmp_path: Path):
    """Weryfikuje deterministyczne wyznaczanie flagi is_blocked oraz blocked_by (AGP-014)."""
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # 1. Zadanie A - zamknięte
    (tasks_dir / "AGP-001.md").write_text(
        "# AGP-001 — Zadanie nadrzędne zamknięte\n\n"
        "> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n\n"
        "## Odbiór\n- zmieniono: zaimplementowano A\n- zmierzono: testy zaliczone 100%\n",
        encoding="utf-8",
    )

    # 2. Zadanie B - zależne od A (powinno być odblokowane, bo A jest CLOSED)
    (tasks_dir / "AGP-002.md").write_text(
        "# AGP-002 — Zadanie zależne od A\n\n"
        "> **Wymaga:** AGP-001\n\n"
        "## Dozwolone ścieżki\n- `src/b\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # 3. Zadanie C - zależne od B (powinno być zablokowane, bo B jest FENCED)
    (tasks_dir / "AGP-003.md").write_text(
        "# AGP-003 — Zadanie zależne od B\n\n"
        "> **Wymaga:** AGP-002\n\n"
        "## Dozwolone ścieżki\n- `src/c\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # 4. Zadanie D - zależne od nieistniejącego zadania
    (tasks_dir / "AGP-004.md").write_text(
        "# AGP-004 — Zadanie zależne od nieistniejącego\n\n"
        "> **Wymaga:** AGP-999\n\n"
        "## Dozwolone ścieżki\n- `src/d\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    # AGP-001: CLOSED, brak zależności
    assert by_ticket["AGP-001"]["status"] == "CLOSED"
    assert by_ticket["AGP-001"]["depends_on"] == []
    assert by_ticket["AGP-001"]["is_blocked"] is False
    assert by_ticket["AGP-001"]["blocked_by"] == []

    # AGP-002: FENCED, wymaga AGP-001 (CLOSED) -> odblokowane!
    assert by_ticket["AGP-002"]["status"] == "FENCED"
    assert by_ticket["AGP-002"]["depends_on"] == ["AGP-001"]
    assert by_ticket["AGP-002"]["is_blocked"] is False
    assert by_ticket["AGP-002"]["blocked_by"] == []

    # AGP-003: FENCED, wymaga AGP-002 (FENCED) -> zablokowane!
    assert by_ticket["AGP-003"]["status"] == "FENCED"
    assert by_ticket["AGP-003"]["depends_on"] == ["AGP-002"]
    assert by_ticket["AGP-003"]["is_blocked"] is True
    assert by_ticket["AGP-003"]["blocked_by"] == ["AGP-002"]

    # AGP-004: FENCED, wymaga AGP-999 (brak) -> zablokowane!
    assert by_ticket["AGP-004"]["status"] == "FENCED"
    assert by_ticket["AGP-004"]["depends_on"] == ["AGP-999"]
    assert by_ticket["AGP-004"]["is_blocked"] is True
    assert by_ticket["AGP-004"]["blocked_by"] == ["AGP-999"]


def test_scan_tasks_dependency_warnings_agp063(tmp_path: Path):
    """AGP-063: nieznana zależność blokuje z ostrzeżeniem, samoodwołanie nie blokuje, objaśnienie bez blokady."""
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True)
    (plans_dir / "backlog.md").write_text(
        "| ID | Tytuł | Zakres | Status |\n|---|---|---|---|\n"
        "| `AGP-020` | Zadanie z backlogu | `src/` | **ZAMKNIĘTY 2026-11-01** |\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-021.md").write_text(
        "# AGP-021 — Zależność spoza repozytorium\n\n> **Wymaga:** AGP-020, MR-03\n\n"
        "## Dozwolone ścieżki\n- `src/a\\.py`\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-022.md").write_text(
        "# AGP-022 — Samoodwołanie w objaśnieniu\n\n"
        "> **Wymaga:** AGP-020 (gałąź AGP-022 startuje po AGP-021 — po scaleniu)\n\n"
        "## Dozwolone ścieżki\n- `src/b\\.py`\n",
        encoding="utf-8",
    )

    by_ticket = {t["ticket"]: t for t in scan_tasks(tmp_path)}

    unknown = by_ticket["AGP-021"]
    assert unknown["depends_on"] == ["AGP-020", "MR-03"]
    assert unknown["is_blocked"] is True
    assert unknown["blocked_by"] == ["MR-03"]
    assert unknown["dependency_warnings"] == ["nie znaleziono MR-03 w tym repozytorium"]

    self_ref = by_ticket["AGP-022"]
    assert self_ref["depends_on"] == ["AGP-020"]
    assert self_ref["is_blocked"] is False
    assert self_ref["blocked_by"] == []
    assert self_ref["dependency_warnings"] == [
        "pominięto identyfikatory w objaśnieniu: AGP-021",
        "pole Wymaga wskazuje samo zadanie",
    ]

    assert by_ticket["AGP-020"]["dependency_warnings"] == []


def test_extract_task_dependencies_drops_explanations_agp063():
    """AGP-063: nakładka extract_task_dependencies zwraca tylko rzeczywiste zależności (pomiar MR-031)."""
    mr031 = (
        "# MR-031 — Eksport\n\n> **Wymaga:** MR-029 (parser), MR-030 (gałąź MR-031 startuje z main "
        "po scaleniu MR-030 — inaczej konflikt)\n"
    )
    assert extract_task_dependencies(mr031) == ["MR-029", "MR-030"]
    assert extract_task_dependencies("# MR-010 — X\n\n> **Wymaga:** brak (niezależny od MR-009)\n") == []


def test_scan_tasks_cycle_detection(tmp_path: Path):
    """Weryfikuje detekcję cykli w zależnościach zadań metodą DFS (AGP-014)."""
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Cykl A <-> B
    (tasks_dir / "AGP-010.md").write_text(
        "# AGP-010 — Cykliczne A\n\n> **Wymaga:** AGP-011\n\n## Dozwolone ścieżki\n- `src/a\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    (tasks_dir / "AGP-011.md").write_text(
        "# AGP-011 — Cykliczne B\n\n> **Wymaga:** AGP-010\n\n## Dozwolone ścieżki\n- `src/b\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-010"]["has_dependency_cycle"] is True
    assert by_ticket["AGP-010"]["is_blocked"] is True
    assert by_ticket["AGP-011"]["has_dependency_cycle"] is True
    assert by_ticket["AGP-011"]["is_blocked"] is True


def test_scan_tasks_path_conflicts(tmp_path: Path):
    """Weryfikuje wykrywanie kolizji nakładających się ścieżek z zadaniem IN_PROGRESS (AGP-014)."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Zadanie 1: w stanie IN_PROGRESS (posiada commit w Git)
    (tasks_dir / "AGP-020.md").write_text(
        "# AGP-020 — Zadanie aktywne\n\n"
        "> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/server\\.py`\n"
        "- `docs/CHANGELOG\\.md`\n"
        "- `docs/plans/backlog\\.md`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # Zadanie 2: nakłada się na src/server.py
    (tasks_dir / "AGP-021.md").write_text(
        "# AGP-021 — Konflikt bezpośredni\n\n"
        "> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/server\\.py`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # Zadanie 3: nakłada się przez katalog nadrzędny src/
    (tasks_dir / "AGP-022.md").write_text(
        "# AGP-022 — Konflikt katalogu\n\n"
        "> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # Zadanie 4: bezpieczne (inny plik, np. web/app.js)
    (tasks_dir / "AGP-023.md").write_text(
        "# AGP-023 — Brak konfliktu\n\n"
        "> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n"
        "- `web/app\\.js`\n"
        "- `docs/CHANGELOG\\.md`\n\n"
        "## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "server.py").write_text("# code\n", encoding="utf-8")
    (tmp_path / "docs" / "CHANGELOG.md").write_text("# cl\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat(server): praca nad AGP-020\n\nRefs: AGP-020"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-020"]["status"] == "READY_FOR_REVIEW"
    assert "AGP-020" in by_ticket["AGP-021"]["path_conflicts_with"]
    assert "AGP-020" in by_ticket["AGP-022"]["path_conflicts_with"]
    # AGP-023 ma tylko web/app.js i docs/CHANGELOG.md (metadane pomijane) -> brak konfliktu!
    assert by_ticket["AGP-023"]["path_conflicts_with"] == []


def test_scan_worktrees_detection(tmp_path: Path):
    """Weryfikuje odczyt aktywnych worktrees oraz kojarzenie ze statusem zadania i worktree_path (AGP-015)."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    # Initial commit so HEAD exists
    readme = tmp_path / "README.md"
    readme.write_text("# Test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    (tasks_dir / "AGP-015.md").write_text(
        "# AGP-015 — Zadanie w worktree\n\n> **Wymaga:** brak\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # Stworzenie worktree dla AGP-015
    wt_dir = tmp_path.parent / f"{tmp_path.name}-AGP-015"
    subprocess.run(
        ["git", "worktree", "add", "-b", "feat/AGP-015-worktree-test", str(wt_dir), "main"],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
    )

    try:
        from src.scanner import scan_worktrees
        wt_map = scan_worktrees(tmp_path)
        assert "AGP-015" in wt_map
        assert Path(wt_map["AGP-015"]).resolve() == wt_dir.resolve()

        tasks = scan_tasks(tmp_path)
        by_ticket = {t["ticket"]: t for t in tasks}
        # Samo utworzenie worktree nadaje status IN_PROGRESS (AGP-026)
        assert by_ticket["AGP-015"]["status"] == "IN_PROGRESS"
        assert by_ticket["AGP-015"]["worktree_path"] == wt_dir.resolve().as_posix()

        # Dodanie commita implementacyjnego w worktree przełącza zadanie w stan READY_FOR_REVIEW
        src_wt = wt_dir / "src"
        src_wt.mkdir(parents=True, exist_ok=True)
        (src_wt / "feature.py").write_text("print('ready')", encoding="utf-8")
        subprocess.run(["git", "add", "src/feature.py"], cwd=str(wt_dir), check=True)
        subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-015\n\nRefs: AGP-015\nWyrocznia: test"], cwd=str(wt_dir), check=True)

        tasks_after_commit = scan_tasks(tmp_path)
        by_ticket_after = {t["ticket"]: t for t in tasks_after_commit}
        assert by_ticket_after["AGP-015"]["status"] == "READY_FOR_REVIEW"
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=str(tmp_path), capture_output=True)


def test_is_metadata_path_agp025():
    """Weryfikuje AGP-025: traktowanie docs/tasks/*.md, backlogu i changelogu jako metadanych wykluczonych z kolizji."""
    from src.scanner import is_metadata_path

    assert is_metadata_path("docs/plans/backlog.md") is True
    assert is_metadata_path("docs/CHANGELOG.md") is True
    assert is_metadata_path("docs/changelog.md") is True
    assert is_metadata_path("docs/tasks/AGP-025.md") is True
    assert is_metadata_path("docs/tasks/sub/any_task.md") is True
    assert is_metadata_path("src/server.py") is False
    assert is_metadata_path("web/app.js") is False


def test_scan_tasks_closed_tasks_excluded_from_collisions_agp025(tmp_path: Path):
    """Weryfikuje AGP-025: zadania CLOSED są wykluczone z badania kolizji i nie generują ostrzeżeń."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)

    # Zadanie zamknięte (CLOSED) modyfikujące src/
    (tasks_dir / "AGP-030.md").write_text(
        "# AGP-030 — Zamknięte zadanie\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono: zaimplementowano funkcjonalność bazową\n- zmierzono: testy jednostkowe 100% zielone\n",
        encoding="utf-8",
    )

    # Zadanie w trakcie (IN_PROGRESS) modyfikujące src/
    (tasks_dir / "AGP-031.md").write_text(
        "# AGP-031 — W toku\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    # Zadanie w kolejce (FENCED) modyfikujące src/
    (tasks_dir / "AGP-032.md").write_text(
        "# AGP-032 — Oczekujące\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "core.py").write_text("# core\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: start AGP-031\n\nRefs: AGP-031"], cwd=str(tmp_path), check=True)

    tasks = scan_tasks(tmp_path)
    by_ticket = {t["ticket"]: t for t in tasks}

    assert by_ticket["AGP-030"]["status"] == "CLOSED"
    assert by_ticket["AGP-030"]["path_conflicts_with"] == []

    assert by_ticket["AGP-031"]["status"] == "READY_FOR_REVIEW"
    # AGP-031 nie koliduje z AGP-030, bo AGP-030 jest CLOSED
    assert by_ticket["AGP-031"]["path_conflicts_with"] == []

    assert by_ticket["AGP-032"]["status"] == "FENCED"
    # AGP-032 koliduje wyłącznie z aktywnym AGP-031, a nie z CLOSED AGP-030
    assert by_ticket["AGP-032"]["path_conflicts_with"] == ["AGP-031"]


def test_scan_tasks_lifecycle_distinction_agp026(tmp_path: Path):
    """Weryfikuje AGP-026: 5-etapowy cykl życia zadań (NEED_FENCE, FENCED, IN_PROGRESS, READY_FOR_REVIEW, CLOSED)."""
    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)

    # Inicjalny commit w main
    (tmp_path / "README.md").write_text("# Test\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=str(tmp_path), check=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    plans_dir = tmp_path / "docs" / "plans"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    plans_dir.mkdir(parents=True, exist_ok=True)

    # 1. NEED_FENCE: tylko w backlog.md bez pliku płotu
    (plans_dir / "backlog.md").write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-100` | Zadanie bez płotu | web/ | Kryterium 100 |\n"
        "| `AGP-101` | Zadanie zapłotowane | src/ | Kryterium 101 |\n"
        "| `AGP-102` | Zadanie z worktree | src/ | Kryterium 102 |\n"
        "| `AGP-103` | Zadanie z gałęzią | src/ | Kryterium 103 |\n"
        "| `AGP-104` | Zadanie do odbioru | src/ | Kryterium 104 |\n"
        "| `AGP-105` | Zadanie zamknięte | src/ | **ZAMKNIĘTY 2026-11-04** (commit abc) |\n",
        encoding="utf-8",
    )

    # 2. FENCED: plik płotu istnieje, brak gałęzi/worktree/commitów
    (tasks_dir / "AGP-101.md").write_text("# AGP-101 — Fenced\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")

    # 3. IN_PROGRESS (worktree): plik płotu + aktywne worktree bez commitów
    (tasks_dir / "AGP-102.md").write_text("# AGP-102 — Worktree in progress\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")
    wt_dir = tmp_path.parent / f"{tmp_path.name}-AGP-102"
    subprocess.run(["git", "worktree", "add", "-b", "feat/AGP-102-test", str(wt_dir), "main"], cwd=str(tmp_path), check=True, capture_output=True)

    # 4. IN_PROGRESS (branch): plik płotu + aktywna gałąź bez commitów
    (tasks_dir / "AGP-103.md").write_text("# AGP-103 — Branch in progress\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")
    subprocess.run(["git", "branch", "feat/AGP-103-test", "main"], cwd=str(tmp_path), check=True)

    # 5. READY_FOR_REVIEW: posiada commit implementacyjny z Refs: AGP-104
    (tasks_dir / "AGP-104.md").write_text("# AGP-104 — Ready for review\n\n## Dozwolone ścieżki\n- `src/core\\.py`\n\n## Odbiór\n- zmieniono:\n- zmierzono:\n", encoding="utf-8")
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    (src_dir / "core.py").write_text("print('core 104')", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: implementacja AGP-104\n\nRefs: AGP-104\nWyrocznia: test"], cwd=str(tmp_path), check=True)

    # 6. CLOSED: zamknięte w backlogu
    (tasks_dir / "AGP-105.md").write_text("# AGP-105 — Closed\n\n## Dozwolone ścieżki\n- `src/`\n\n## Odbiór\n- zmieniono: gotowe\n- zmierzono: testy przeszly\n", encoding="utf-8")

    try:
        tasks = scan_tasks(tmp_path)
        by_ticket = {t["ticket"]: t for t in tasks}

        assert by_ticket["AGP-100"]["status"] == "NEED_FENCE"
        assert by_ticket["AGP-101"]["status"] == "FENCED"
        assert by_ticket["AGP-102"]["status"] == "IN_PROGRESS"
        assert by_ticket["AGP-103"]["status"] == "IN_PROGRESS"
        assert by_ticket["AGP-104"]["status"] == "READY_FOR_REVIEW"
        assert by_ticket["AGP-105"]["status"] == "CLOSED"
    finally:
        subprocess.run(["git", "worktree", "remove", "--force", str(wt_dir)], cwd=str(tmp_path), capture_output=True)


def test_scan_commit_ticket_map_and_step_debug_logs(tmp_path: Path, caplog):
    """AGP-057: jedno przejście `scan_commit_ticket_map` rozróżnia Refs: z implementacją i bez niej oraz loguje kroki."""
    import logging
    from src.scan_cache import invalidate
    from src.scanner import scan_commit_ticket_map

    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)
    (tmp_path / "docs" / "tasks").mkdir(parents=True)
    (tmp_path / "src").mkdir()
    (tmp_path / "docs" / "tasks" / "AGP-701.md").write_text("# AGP-701 — A\n\n## Dozwolone ścieżki\n- `src/`\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs: plot AGP-701\n\nRefs: AGP-701"], cwd=str(tmp_path), check=True)

    (tmp_path / "src" / "x.py").write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "feat: kod\n\nRefs: AGP-702, AGP-703"], cwd=str(tmp_path), check=True)

    cmap = scan_commit_ticket_map(tmp_path)
    assert cmap["AGP-701"] == {"has_refs": True, "has_impl": False, "verification_events": []}
    assert cmap["AGP-702"] == {"has_refs": True, "has_impl": True, "verification_events": []}
    assert cmap["AGP-703"] == {"has_refs": True, "has_impl": True, "verification_events": []}

    invalidate(tmp_path)
    with caplog.at_level(logging.DEBUG):
        scan_tasks(tmp_path)
    for step_tag in ("[odcisk]", "[worktree]", "[git log]", "[parsowanie płotów]", "[DAG]"):
        assert step_tag in caplog.text


# (h) AGP-056: każde czytające wywołanie gita skanera idzie przez run_git_read (GIT_OPTIONAL_LOCKS=0)
def test_h_scanner_git_reads_go_through_run_git_read(monkeypatch, tmp_path: Path):
    import src.adapters.scan.git_reads as git_reads_mod
    import src.scanner as scanner_mod

    calls: list[list[str]] = []

    def counting_read(repo, args, extra_env=None):
        calls.append(list(args))
        return subprocess.CompletedProcess(["git", *args], 0, stdout="", stderr="")

    def forbidden_run(cmd, *args, **kwargs):
        raise AssertionError(f"skaner wywołał subprocess.run z pominięciem run_git_read: {cmd}")

    monkeypatch.setattr(git_reads_mod, "run_git_read", counting_read)
    monkeypatch.setattr(subprocess, "run", forbidden_run)

    scanner_mod.scan_git_status(tmp_path)
    scanner_mod.scan_worktrees(tmp_path)
    scanner_mod.scan_task_branches(tmp_path)
    scanner_mod.scan_trailers(tmp_path)
    scanner_mod.scan_commit_ticket_map(tmp_path)
    scanner_mod.has_implementation_commits(tmp_path, "AGP-001")
    scanner_mod.scan_committed_tickets(tmp_path)
    scanner_mod.has_ticket_commits(tmp_path, "AGP-001")

    subcommands = [c[0] for c in calls]
    assert subcommands == ["rev-parse", "status", "worktree", "branch", "log", "log", "log", "log", "log"]
    src_dir = Path(scanner_mod.__file__).resolve().parent
    checked_files = [
        Path(scanner_mod.__file__),
        *sorted((src_dir / "adapters" / "scan").glob("*.py")),
        *sorted((src_dir / "api" / "scan").glob("*.py")),
    ]
    for src_file in checked_files:
        assert "subprocess" not in src_file.read_text(encoding="utf-8"), (
            f"skaner nie uruchamia gita poza src/git_runner.py ({src_file.name})"
        )


def test_f_scan_warnings_backlog_lifecycle(caplog: pytest.LogCaptureFixture, tmp_path: Path):
    """AGP-082 (f): ostrzeżenia repozytorium o backlogu i płotach oraz ich cykl życia w kolejnych skanach."""
    import logging
    from src.scan_cache import invalidate

    _clear_scan_warnings()

    # 1. Płot bez wiersza w backlogu (TEMPLATE.md pomijany)
    repo1 = tmp_path / "repo1"
    (repo1 / "docs" / "plans").mkdir(parents=True, exist_ok=True)
    (repo1 / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo1 / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat |\n|---|---|\n| `AGP-101` | Zadanie 101 |\n", encoding="utf-8"
    )
    (repo1 / "docs" / "tasks" / "AGP-101.md").write_text("# AGP-101 — Z101\n## Cel\nC\n## Dozwolone ścieżki\n- a\n", encoding="utf-8")
    (repo1 / "docs" / "tasks" / "AGP-102.md").write_text("# AGP-102 — Z102\n## Cel\nC\n## Dozwolone ścieżki\n- b\n", encoding="utf-8")
    (repo1 / "docs" / "tasks" / "TEMPLATE.md").write_text("# AGP-NNN — Szablon\n## Cel\nC\n", encoding="utf-8")

    scan_tasks(repo1)
    w1 = peek_scan_warnings(repo1)
    assert w1 == ["płot bez wiersza w backlogu: AGP-102"]

    # 2. Brak pliku backlogu => jedno ostrzeżenie „brak docs/plans/backlog.md” zamiast listy płotów
    repo2 = tmp_path / "repo2"
    (repo2 / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo2 / "docs" / "tasks" / "AGP-201.md").write_text("# AGP-201 — Z201\n## Cel\nC\n## Dozwolone ścieżki\n- a\n", encoding="utf-8")
    (repo2 / "docs" / "tasks" / "AGP-202.md").write_text("# AGP-202 — Z202\n## Cel\nC\n## Dozwolone ścieżki\n- b\n", encoding="utf-8")

    scan_tasks(repo2)
    w2 = peek_scan_warnings(repo2)
    assert w2 == ["brak docs/plans/backlog.md"]

    # 3. Cykl życia zniknięcia i powrotu wierszy w kolejnych skanach
    repo3 = tmp_path / "repo3"
    (repo3 / "docs" / "plans").mkdir(parents=True, exist_ok=True)
    (repo3 / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    for t in ("AGP-301", "AGP-302", "AGP-303"):
        (repo3 / "docs" / "tasks" / f"{t}.md").write_text(f"# {t} — Tytul\n## Cel\nC\n## Dozwolone ścieżki\n- a\n", encoding="utf-8")

    # Skan 1: pełny backlog
    (repo3 / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat |\n|---|---|\n"
        "| `AGP-301` | Zadanie 301 |\n"
        "| `AGP-302` | Zadanie 302 |\n"
        "| `AGP-303` | Zadanie 303 |\n",
        encoding="utf-8",
    )
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        scan_tasks(repo3)
    assert peek_scan_warnings(repo3) == []
    assert not any(rec.levelno == logging.WARNING for rec in caplog.records)

    # Skan 2: backlog obcięty do AGP-301 (zniknęły AGP-302 i AGP-303)
    (repo3 / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat |\n|---|---|\n"
        "| `AGP-301` | Zadanie 301 |\n",
        encoding="utf-8",
    )
    invalidate(repo3)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        scan_tasks(repo3)

    w3_2 = peek_scan_warnings(repo3)
    assert "płot bez wiersza w backlogu: AGP-302, AGP-303" in w3_2
    assert "z backlogu zniknęły wiersze: AGP-302, AGP-303" in w3_2
    # WARNING w logu przy zmianie treści
    assert any(rec.levelno == logging.WARNING and "z backlogu zniknęły wiersze" in rec.getMessage() for rec in caplog.records)

    # Ponowny skan bez zmian w ostrzeżeniach nie generuje kolejnego wpisu WARNING w logu
    caplog.clear()
    invalidate(repo3)
    with caplog.at_level(logging.WARNING):
        scan_tasks(repo3)
    assert not any(rec.levelno == logging.WARNING and "z backlogu zniknęły wiersze" in rec.getMessage() for rec in caplog.records)

    # Skan 3: po innej zmianie (dodany nowy płot AGP-304) => ostrzeżenie o znikniętych wierszach nadal obecne
    (repo3 / "docs" / "tasks" / "AGP-304.md").write_text("# AGP-304 — Tytul\n## Cel\nC\n## Dozwolone ścieżki\n- d\n", encoding="utf-8")
    invalidate(repo3)
    scan_tasks(repo3)
    w3_3 = peek_scan_warnings(repo3)
    assert "z backlogu zniknęły wiersze: AGP-302, AGP-303" in w3_3
    assert "płot bez wiersza w backlogu: AGP-302, AGP-303, AGP-304" in w3_3

    # Skan 4: po przywróceniu wierszy w backlogu => ostrzeżenie o zniknięciu wierszy znika
    (repo3 / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat |\n|---|---|\n"
        "| `AGP-301` | Zadanie 301 |\n"
        "| `AGP-302` | Zadanie 302 |\n"
        "| `AGP-303` | Zadanie 303 |\n"
        "| `AGP-304` | Zadanie 304 |\n",
        encoding="utf-8",
    )
    invalidate(repo3)
    scan_tasks(repo3)
    w3_4 = peek_scan_warnings(repo3)
    assert w3_4 == []


def test_scan_tasks_agp125_closed_marker_in_description_does_not_close_task(tmp_path: Path):
    """AGP-129: znacznik `**ZAMKNIĘTY` w opisie wiersza backlogu nie zamyka zadania z płotem ani bez niego."""
    from src.scan_cache import invalidate

    tasks_dir = tmp_path / "docs" / "tasks"
    plans_dir = tmp_path / "docs" / "plans"
    tasks_dir.mkdir(parents=True)
    plans_dir.mkdir(parents=True)

    (tasks_dir / "AGP-125.md").write_text(
        "# AGP-125 — Scalanie backlogu\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/git_ops\\.py`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    backlog_file = plans_dir / "backlog.md"
    backlog_file.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-125` | Opis zawierający `**ZAMKNIĘTY` w treści | `src/git_ops.py` | **ZAPLANOWANY (z płotem)** |\n",
        encoding="utf-8",
    )

    invalidate(tmp_path)
    open_tasks = {t["ticket"]: t for t in scan_tasks(tmp_path)}
    assert open_tasks["AGP-125"]["status"] != "CLOSED"
    assert open_tasks["AGP-125"]["status"] == "FENCED"

    backlog_file.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-125` | Opis zawierający `**ZAMKNIĘTY` w treści | `src/git_ops.py` | **ZAMKNIĘTY 2026-11-18** (commit abc1234) — kryterium |\n",
        encoding="utf-8",
    )
    invalidate(tmp_path)
    closed_tasks = {t["ticket"]: t for t in scan_tasks(tmp_path)}
    assert closed_tasks["AGP-125"]["status"] == "CLOSED"


def test_agp139_scan_tasks_draft_before_commit_and_fenced_after(tmp_path: Path) -> None:
    """AGP-139: skan z płotem bez commita daje `DRAFT` i `fence_committed: False`, po commicie `FENCED` i `True`."""
    from src.scan_cache import invalidate

    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "--allow-empty", "-m", "chore: init"], cwd=str(tmp_path), check=True, capture_output=True)

    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    fence = tasks_dir / "AGP-139.md"
    fence.write_text(
        "# AGP-139 — Start z zacommitowanego płotu\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
        "## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )

    invalidate(tmp_path)
    before = {t["ticket"]: t for t in scan_tasks(tmp_path)}
    assert before["AGP-139"]["status"] == "DRAFT"
    assert before["AGP-139"]["fence_committed"] is False

    subprocess.run(["git", "add", "docs/tasks/AGP-139.md"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "commit", "-m", "docs(tasks): AGP-139"], cwd=str(tmp_path), check=True, capture_output=True)

    invalidate(tmp_path)
    after = {t["ticket"]: t for t in scan_tasks(tmp_path)}
    assert after["AGP-139"]["status"] == "FENCED"
    assert after["AGP-139"]["fence_committed"] is True


def test_agp139_scan_tasks_uncommitted_fences_none_marks_all_draft_and_logs_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """AGP-139: `uncommitted_fences` = `None` ustawia `DRAFT` dla wszystkich płotów i loguje jedno ostrzeżenie na skan."""
    import logging
    import src.api.scan.tasks as scan_tasks_mod
    from src.scan_cache import invalidate

    subprocess.run(["git", "init", "-b", "main"], cwd=str(tmp_path), check=True, capture_output=True)
    tasks_dir = tmp_path / "docs" / "tasks"
    tasks_dir.mkdir(parents=True)
    for idx in (1, 2):
        (tasks_dir / f"AGP-80{idx}.md").write_text(
            f"# AGP-80{idx} — Zadanie {idx}\n\n> **Rola:** python-backend-developer\n> **Wymaga:** brak\n\n"
            "## Dozwolone ścieżki\n- `src/`\n",
            encoding="utf-8",
        )

    monkeypatch.setattr(scan_tasks_mod, "uncommitted_fences", lambda repo, files: None)
    invalidate(tmp_path)
    with caplog.at_level(logging.WARNING, logger="agentpulse.scanner"):
        tasks = scan_tasks(tmp_path)

    by_ticket = {t["ticket"]: t for t in tasks}
    assert by_ticket["AGP-801"]["status"] == "DRAFT" and by_ticket["AGP-801"]["fence_committed"] is False
    assert by_ticket["AGP-802"]["status"] == "DRAFT" and by_ticket["AGP-802"]["fence_committed"] is False
    fence_warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "zacommitowania płotów" in r.getMessage()]
    assert len(fence_warnings) == 1
