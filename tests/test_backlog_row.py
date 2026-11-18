"""Testy jednostkowe rozpoznawania zamknięcia w wierszu backlogu (AGP-129)."""
from __future__ import annotations

import pytest

from src.domain.backlog_row import is_closed_row, is_ticket_closed, status_cell


def test_is_closed_row_accepts_marker_at_start_of_status_cell() -> None:
    """Znacznik na początku czwartej kolumny (także z datą, commitem i dodatkowym `|` dalej) oznacza zamknięcie."""
    assert is_closed_row("| `AGP-129` | Temat | src/ | **ZAMKNIĘTY** |") is True
    assert is_closed_row("| `AGP-129` | Temat | src/ | **ZAMKNIĘTY 2026-11-17** (commit abc1234) — OK |") is True
    assert (
        is_closed_row(
            "  | `AGP-103` | Bramka | `scripts/hooks/gates.conf` | **ZAMKNIĘTY 2026-11-16** — wzorzec `(^|/)` |"
        )
        is True
    )
    assert is_closed_row("| `AGP-129` | | | **ZAMKNIĘTY 2026-11-18** |") is True


@pytest.mark.parametrize(
    "row",
    [
        "| `AGP-129` | Temat | src/ | **zamknięty 2026-11-18** |",
        "| `AGP-129` | Temat | src/ | **Zamknięte** — kryterium |",
        "| `AGP-129` | Temat | src/ |   **zAmKnIęTy** |",
    ],
)
def test_is_closed_row_is_case_insensitive(row: str) -> None:
    """Wielkość liter znacznika `**ZAMKNIĘT` nie wpływa na rozpoznanie zamknięcia."""
    assert is_closed_row(row) is True


@pytest.mark.parametrize(
    "row",
    [
        "| `AGP-125` | Opis zawierający `**ZAMKNIĘTY` w tytule | `src/git_ops.py` | **ZAPLANOWANY (z płotem)** |",
        "| `AGP-125` | Opis | `src/**ZAMKNIĘTY` | **ZAPLANOWANY (z płotem)** |",
        "| `AGP-129` | Opis | src/ | Kryterium **ZAMKNIĘTY 2026-11-01** |",
        "| `AGP-129` | **ZAMKNIĘTY 2026-11-01** |",
        "| `AGP-129` | Opis | **ZAMKNIĘTY 2026-11-01** |",
        "| `AGP-129` | Opis | src/",
        "`AGP-129` | Opis | src/ | **ZAMKNIĘTY 2026-11-18** |",
        "Tekst poza tabelą **ZAMKNIĘTY 2026-11-18**",
    ],
)
def test_is_closed_row_rejects_marker_outside_status_start(row: str) -> None:
    """Znacznik w tytule, ścieżkach, środku statusu, za krótkim wierszu lub bez wiodącej kreski nie zamyka."""
    assert is_closed_row(row) is False


def test_status_cell_extracts_fourth_column_or_empty() -> None:
    """`status_cell` zwraca czwartą kolumnę niezależnie od pustych komórek i pusty napis dla błędnych wierszy."""
    assert status_cell("| `AGP-129` | | | **ZAPLANOWANY** |") == "**ZAPLANOWANY**"
    assert status_cell("| `AGP-103` | T | S | **ZAMKNIĘTY** — `(^|/)` |") == "**ZAMKNIĘTY** — `(^"
    assert status_cell("| `AGP-129` | Opis | **ZAMKNIĘTY** |") == ""
    assert status_cell("`AGP-129` | Opis | src/ | **ZAMKNIĘTY** |") == ""
    assert status_cell("") == ""


def test_is_ticket_closed_matches_first_cell_and_whole_ticket() -> None:
    """`is_ticket_closed` nie myli prefiksów ticketów ani ticketu w innej komórce zamkniętego wiersza."""
    backlog = (
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-125` | Opis | src/ | **ZAMKNIĘTY 2026-11-17** |\n"
        "| `AGP-200` | `AGP-129` | src/ | **ZAMKNIĘTY 2026-11-01** |\n"
        "| `AGP-129` | Opis ze znacznikiem `**ZAMKNIĘTY` | src/ | **ZAPLANOWANY (z płotem)** |\n"
        "| AGP-300 | Bez backticków | docs/ | **ZAMKNIĘTY 2026-11-02** |\n"
    )
    assert is_ticket_closed(backlog, "AGP-125") is True
    assert is_ticket_closed(backlog, "AGP-12") is False
    assert is_ticket_closed(backlog, "AGP-129") is False
    assert is_ticket_closed(backlog, "AGP-200") is True
    assert is_ticket_closed(backlog, "AGP-300") is True
    assert is_ticket_closed("", "AGP-125") is False
    assert is_ticket_closed(backlog, "") is False
