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
    discover_repositories,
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

    # AGP-072 modyfikował src/core.py -> wchodzi w IN_PROGRESS
    assert by_ticket["AGP-072"]["status"] == "IN_PROGRESS"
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
