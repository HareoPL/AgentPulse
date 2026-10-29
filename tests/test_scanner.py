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
    scan_and_save,
    scan_contracts,
    scan_git_status,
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
    assert by_ticket["AGP-010"]["status"] == "OPEN"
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
