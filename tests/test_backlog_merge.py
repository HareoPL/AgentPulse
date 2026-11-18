"""Testy jednostkowe czystej logiki trójstronnego i dwustronnego scalania backlogu (AGP-125)."""
from __future__ import annotations

import pytest

from src.domain.backlog_merge import (
    BacklogMergeConflict,
    BacklogMergeResult,
    merge_backlog_three_way,
    merge_backlog_two_way,
)

HEADER = "# Backlog\n\n| Ticket | Temat | Zakres | Status |\n|---|---|---|---|"


def _doc(*rows: str, header: str = HEADER, footer: str = "") -> str:
    parts = [header] if header else []
    parts.extend(rows)
    if footer:
        parts.append(footer)
    return "\n".join(parts) + "\n"


def _row(ticket: str, topic: str = "Temat", scope: str = "src/", status: str = "Otwarty") -> str:
    return f"| `{ticket}` | {topic} | {scope} | {status} |"


def test_change_only_in_ours_keeps_ours():
    """Zmiana tylko w `ours` (`theirs == ancestor`) zachowuje wersję `ours`."""
    ancestor = _doc(_row("TST-001", status="Otwarty"), _row("TST-002", status="Otwarty"))
    ours = _doc(_row("TST-001", status="Sprint S-05"), _row("TST-002", status="Otwarty"))
    theirs = ancestor

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert isinstance(result, BacklogMergeResult)
    assert result.conflicts == ()
    assert not result.has_conflicts
    assert result.text == ours


def test_change_only_in_theirs_keeps_theirs():
    """Zmiana tylko w `theirs` (`ours == ancestor`) wybiera wersję `theirs`."""
    ancestor = _doc(_row("TST-001", status="Otwarty"), _row("TST-002", status="Otwarty"))
    ours = ancestor
    theirs = _doc(_row("TST-001", status="Otwarty"), _row("TST-002", status="**W REALIZACJI**"))

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert result.conflicts == ()
    assert result.text == theirs


def test_equal_changes_on_both_sides_merge_cleanly():
    """Jednakowa zmiana tego samego wiersza po obu stronach nie daje konfliktu."""
    ancestor = _doc(_row("TST-001", status="Otwarty"))
    updated = _doc(_row("TST-001", status="Sprint S-05"))

    result = merge_backlog_three_way(updated, updated, ancestor)

    assert result.conflicts == ()
    assert result.text == updated


def test_different_changes_on_both_sides_report_conflict():
    """Różne zmiany w tym samym wierszu bez `**ZAMKNIĘT` dają konflikt i `text=None`."""
    ancestor = _doc(_row("TST-001", status="Otwarty"), _row("TST-002", status="Otwarty"))
    ours = _doc(_row("TST-001", status="Sprint S-05"), _row("TST-002", status="Otwarty"))
    theirs = _doc(_row("TST-001", status="Horyzont: teraz"), _row("TST-002", status="Otwarty"))

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert result.text is None
    assert result.has_conflicts
    assert result.conflicts == ("TST-001",)


def test_closed_marker_on_one_side_wins_both_sides_modified():
    """Przy zmianie po obu stronach wyłączny znacznik `**ZAMKNIĘT` wygrywa z obu kierunków."""
    ancestor = _doc(_row("TST-001", status="Otwarty"))
    planned = _doc(_row("TST-001", status="Sprint S-05, Gotowość: tak"))
    closed = _doc(_row("TST-001", status="**ZAMKNIĘTY 2026-11-17** (commit abc)"))

    res_theirs_closed = merge_backlog_three_way(planned, closed, ancestor)
    res_ours_closed = merge_backlog_three_way(closed, planned, ancestor)

    assert res_theirs_closed.conflicts == ()
    assert res_theirs_closed.text == closed
    assert res_ours_closed.conflicts == ()
    assert res_ours_closed.text == closed


def test_different_closed_rows_on_both_sides_report_conflict():
    """Gdy obie strony zamknęły ten sam ticket różną treścią, powstaje konflikt."""
    ancestor = _doc(_row("TST-001", status="Otwarty"))
    ours = _doc(_row("TST-001", status="**ZAMKNIĘTY 2026-11-17** (commit aaa)"))
    theirs = _doc(_row("TST-001", status="**ZAMKNIĘTY 2026-11-17** (commit bbb)"))

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert result.text is None
    assert result.conflicts == ("TST-001",)


def test_delete_on_one_side_when_other_unchanged_removes_row():
    """Wiersz z `ancestor` usunięty po jednej stronie i niezmieniony po drugiej znika."""
    ancestor = _doc(_row("TST-001"), _row("TST-002"))
    without_two = _doc(_row("TST-001"))

    res_del_ours = merge_backlog_three_way(without_two, ancestor, ancestor)
    res_del_theirs = merge_backlog_three_way(ancestor, without_two, ancestor)

    assert res_del_ours.conflicts == ()
    assert res_del_ours.text == without_two
    assert res_del_theirs.conflicts == ()
    assert res_del_theirs.text == without_two


def test_delete_vs_modify_reports_conflict():
    """Usunięcie wiersza po jednej stronie przy zmianie po drugiej zgłasza konflikt."""
    ancestor = _doc(_row("TST-001"), _row("TST-002", status="Otwarty"))
    deleted = _doc(_row("TST-001"))
    modified = _doc(_row("TST-001"), _row("TST-002", status="Sprint S-05"))

    res_del_ours = merge_backlog_three_way(deleted, modified, ancestor)
    res_del_theirs = merge_backlog_three_way(modified, deleted, ancestor)

    assert res_del_ours.text is None
    assert res_del_ours.conflicts == ("TST-002",)
    assert res_del_theirs.text is None
    assert res_del_theirs.conflicts == ("TST-002",)


def test_delete_on_both_sides_removes_row():
    """Usunięcie wiersza po obu stronach usuwa go bez konfliktu."""
    ancestor = _doc(_row("TST-001"), _row("TST-002"))
    without_two = _doc(_row("TST-001"))

    result = merge_backlog_three_way(without_two, without_two, ancestor)

    assert result.conflicts == ()
    assert result.text == without_two


def test_new_rows_added_on_each_side_are_preserved():
    """Nowe wiersze z obu stron zostają; kolejność wierszy z `ours`, nowe z `theirs` na końcu tabeli."""
    ancestor = _doc(_row("TST-002"), _row("TST-001"))
    ours = _doc(_row("TST-002"), _row("TST-001"), _row("TST-004", topic="Z main"))
    theirs = _doc(_row("TST-003", topic="Z zadania"), _row("TST-002"), _row("TST-001"))

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert result.conflicts == ()
    assert result.text == _doc(
        _row("TST-002"),
        _row("TST-001"),
        _row("TST-004", topic="Z main"),
        _row("TST-003", topic="Z zadania"),
    )


def test_new_row_on_both_sides_without_ancestor():
    """Wiersz dodany bez `ancestor` po obu stronach: równy zostaje, różny bez zamknięcia daje konflikt."""
    ancestor = _doc(_row("TST-001"))
    same_new = _doc(_row("TST-001"), _row("TST-009", topic="Identyczny"))
    ours_diff = _doc(_row("TST-001"), _row("TST-009", status="Otwarty"))
    theirs_diff = _doc(_row("TST-001"), _row("TST-009", status="W toku"))
    theirs_closed = _doc(_row("TST-001"), _row("TST-009", status="**ZAMKNIĘTY**"))

    assert merge_backlog_three_way(same_new, same_new, ancestor).text == same_new

    res_conflict = merge_backlog_three_way(ours_diff, theirs_diff, ancestor)
    assert res_conflict.text is None
    assert res_conflict.conflicts == ("TST-009",)

    res_closed = merge_backlog_three_way(ours_diff, theirs_closed, ancestor)
    assert res_closed.conflicts == ()
    assert res_closed.text == theirs_closed


def test_header_change_only_in_theirs_is_kept():
    """Zmiana samego bloku nagłówka po stronie `theirs` zostaje zachowana."""
    ancestor = _doc(_row("TST-001"))
    new_header = "# Backlog v2\n\n| Ticket | Temat | Zakres | Status |\n|---|---|---|---|"
    theirs = _doc(_row("TST-001"), header=new_header)

    result = merge_backlog_three_way(ancestor, theirs, ancestor)

    assert result.conflicts == ()
    assert result.text == theirs


def test_header_and_footer_conflicts_report_block_keys():
    """Rozbieżne zmiany w nagłówku lub stopce zgłaszają klucze `naglowek` / `stopka`."""
    ancestor = _doc(_row("TST-001"), footer="## Stopka\nv1")
    ours = _doc(_row("TST-001"), header="# H1\n| T | S |\n|---|---|", footer="## Stopka\nv-ours")
    theirs = _doc(_row("TST-001"), header="# H2\n| T | S |\n|---|---|", footer="## Stopka\nv-theirs")

    res_header = merge_backlog_three_way(ours, theirs, ancestor)
    assert res_header.text is None
    assert res_header.conflicts == ("naglowek", "stopka")

    res_footer_only = merge_backlog_three_way(
        _doc(_row("TST-001"), footer="## Stopka\nA"),
        _doc(_row("TST-001"), footer="## Stopka\nB"),
        ancestor,
    )
    assert res_footer_only.text is None
    assert res_footer_only.conflicts == ("stopka",)


def test_footer_change_only_in_theirs_and_interleaved_lines():
    """Zmiana stopki tylko w `theirs` przechodzi; linie między wierszami trafiają do stopki."""
    ancestor = _doc(_row("TST-001"), _row("TST-002"), footer="## Uwagi\nstare")
    ours = ancestor
    theirs = _doc(_row("TST-001"), "Komentarz w środku", _row("TST-002"), footer="## Uwagi\nnowe")

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert result.conflicts == ()
    assert "## Uwagi\nnowe" in (result.text or "")
    assert "Komentarz w środku" in (result.text or "")


def test_duplicate_ticket_uses_last_row_and_preserves_order():
    """Duplikat ticketu w jednej wersji wybiera ostatnie wystąpienie, a kolejność bierze z `ours`."""
    ancestor = _doc(_row("TST-002", topic="Pierwszy"), _row("TST-001", topic="Środek"))
    ours = _doc(
        _row("TST-002", topic="Pierwszy"),
        _row("TST-001", topic="Środek"),
        _row("TST-002", topic="Ostatni"),
    )
    theirs = _doc(
        _row("TST-002", topic="Pierwszy"),
        _row("TST-001", topic="Środek"),
        _row("TST-003", topic="Stary"),
        _row("TST-003", topic="Nowy"),
    )

    result = merge_backlog_three_way(ours, theirs, ancestor)

    assert result.conflicts == ()
    lines = [line for line in (result.text or "").splitlines() if line.startswith("| `TST-")]
    assert lines == [
        _row("TST-002", topic="Ostatni"),
        _row("TST-001", topic="Środek"),
        _row("TST-003", topic="Nowy"),
    ]


def test_two_way_compatibility_and_conflict_exception():
    """Scalanie dwustronne zachowuje poprzednią regułę, a wyjątek `BacklogMergeConflict` niesie listę."""
    base = _doc(_row("TST-001", status="Otwarty"))
    task = _doc(_row("TST-001", status="W toku"), _row("TST-002", status="Nowy"))

    merged = merge_backlog_two_way(base, task)
    assert "| `TST-001` | Temat | src/ | W toku |" in merged
    assert "| `TST-002` | Temat | src/ | Nowy |" in merged

    exc = BacklogMergeConflict(["TST-001", "stopka"])
    assert exc.conflicts == ("TST-001", "stopka")
    assert "TST-001" in str(exc)


def test_closed_marker_in_description_does_not_resolve_conflict():
    """AGP-129: znacznik `**ZAMKNIĘTY` w opisie po jednej stronie konfliktu nie zamyka i zgłasza konflikt."""
    ancestor = _doc(_row("TST-001", topic="Opis", status="Otwarty"))
    ours = _doc(_row("TST-001", topic="Opis", status="Sprint S-05"))
    theirs = _doc(_row("TST-001", topic="Opis z **ZAMKNIĘTY** w treści", status="Horyzont: teraz"))

    res_theirs = merge_backlog_three_way(ours, theirs, ancestor)
    res_ours = merge_backlog_three_way(theirs, ours, ancestor)

    assert res_theirs.text is None
    assert res_theirs.has_conflicts
    assert res_theirs.conflicts == ("TST-001",)
    assert res_ours.text is None
    assert res_ours.has_conflicts
    assert res_ours.conflicts == ("TST-001",)
