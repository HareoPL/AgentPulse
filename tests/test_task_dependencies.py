"""Testy parsowania pola „Wymaga” w płotach zadań (AGP-063).

Wyrocznia: specyfikacja `docs/tasks/AGP-063.md` (tabela przypadków) oraz pomiar 2026-11-08 — linia `Wymaga`
z płotu MR-031 (monthly_report, wersja sprzed 0542ab1) dawała przed zmianą `['MR-029', 'MR-030', 'MR-031']`.
"""
from __future__ import annotations

import pytest

from src.task_dependencies import (
    WARNING_SELF_REFERENCE,
    DependencyParse,
    find_own_ticket,
    parse_dependencies,
    unknown_dependency_warnings,
)

MR_031_FENCE = (
    "# MR-031 — Raport miesięczny: eksport\n\n"
    "> **Rola:** python-backend-developer\n"
    "> **Wymaga:** MR-029 (parser kosztów), MR-030 (gałąź MR-031 startuje z main po scaleniu MR-030 — "
    "inaczej konflikt w eksporcie)\n\n"
    "## Dozwolone ścieżki\n- `src/export\\.py`\n"
)


def _requires(value: str, title: str = "# AGP-050 — Zadanie testowe") -> str:
    return f"{title}\n\n> **Rola:** python-backend-developer\n> **Wymaga:** {value}\n"


def test_mr031_line_drops_explanation_and_self_reference() -> None:
    result = parse_dependencies(MR_031_FENCE)
    assert result.tickets == ["MR-029", "MR-030"]
    assert "pominięto identyfikatory w objaśnieniu: MR-030" in result.warnings
    assert WARNING_SELF_REFERENCE in result.warnings
    assert len(result.warnings) == 2


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("brak (niezależny od MR-009)", []),
        ("brak", []),
        ("Brak", []),
        ("none", []),
        ("-", []),
        ("n/a", []),
        ("AGP-012, AGP-013", ["AGP-012", "AGP-013"]),
        ("AGP-012; uwaga AGP-099", ["AGP-012"]),
        ("AGP-012 — po AGP-099", ["AGP-012"]),
        ("AGP-012 – po AGP-099", ["AGP-012"]),
        ("<!-- WYPEŁNIJ: TICKET-1, TICKET-2 lub brak -->", []),
        ("AGP-012, AGP-013, AGP-012", ["AGP-012", "AGP-013"]),
        ("AGP-013, AGP-012, AGP-013", ["AGP-013", "AGP-012"]),
        ("AGP-012 [por. AGP-099], AGP-013", ["AGP-012", "AGP-013"]),
        ("AGP-012 (po AGP-099 (i AGP-098))", ["AGP-012"]),
        ("AGP-012 (niedomknięte AGP-099", ["AGP-012"]),
    ],
)
def test_requires_value_cases(value: str, expected: list[str]) -> None:
    assert parse_dependencies(_requires(value)).tickets == expected


def test_plain_ids_have_no_warnings() -> None:
    assert parse_dependencies(_requires("AGP-012, AGP-013")) == DependencyParse(
        tickets=["AGP-012", "AGP-013"], warnings=[]
    )


def test_explanation_ids_are_reported_once_in_order() -> None:
    result = parse_dependencies(_requires("AGP-012 (po AGP-099, AGP-098), AGP-013 [AGP-099]"))
    assert result.tickets == ["AGP-012", "AGP-013"]
    assert result.warnings == ["pominięto identyfikatory w objaśnieniu: AGP-099, AGP-098"]


def test_brackets_without_ids_give_no_warning() -> None:
    assert parse_dependencies(_requires("AGP-012 (parser)")).warnings == []


def test_brak_with_explanation_gives_no_warning() -> None:
    assert parse_dependencies(_requires("brak (niezależny od MR-009)")).warnings == []


def test_self_reference_from_title_is_removed() -> None:
    result = parse_dependencies(_requires("AGP-012, AGP-050", title="# AGP-050 — Zadanie"))
    assert result.tickets == ["AGP-012"]
    assert result.warnings == [WARNING_SELF_REFERENCE]


def test_self_reference_from_own_ticket_argument_wins_over_title() -> None:
    text = _requires("AGP-012, AGP-077", title="# Tytuł bez numeru")
    result = parse_dependencies(text, own_ticket="AGP-077")
    assert result.tickets == ["AGP-012"]
    assert result.warnings == [WARNING_SELF_REFERENCE]


def test_missing_field_and_empty_value() -> None:
    assert parse_dependencies("# AGP-050 — Bez pola\n") == DependencyParse(tickets=[], warnings=[])
    assert parse_dependencies(_requires("")).tickets == []


def test_find_own_ticket_reads_title_only() -> None:
    assert find_own_ticket("# MR-031 — Eksport\n> **Wymaga:** MR-029\n") == "MR-031"
    assert find_own_ticket("Tekst bez tytułu MR-031\n") is None


def test_unknown_dependency_warnings_lists_only_missing_once() -> None:
    warnings = unknown_dependency_warnings(["MR-029", "MR-03", "MR-03"], {"MR-029", "MR-030"})
    assert warnings == ["nie znaleziono MR-03 w tym repozytorium"]
    assert unknown_dependency_warnings([], {"MR-029"}) == []
