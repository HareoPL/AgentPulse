"""Testy jednostkowe statusów i mechanizmu „Zrealizowane” w skrzynce pomysłów (AGP-065)."""
from __future__ import annotations

from pathlib import Path
import pytest

from src.ideas import (
    IdeaItem,
    list_ideas,
    mark_linked_ideas_completed,
    normalize_idea_status,
    parse_idea_markdown,
    save_idea,
    update_idea_status,
)


def test_normalize_idea_status_priority_and_synonyms():
    """Weryfikuje normalizację synonimów oraz ścisły priorytet DONE > PLANNED > NEW."""
    # DONE
    assert normalize_idea_status("ZREALIZOWANY") == "DONE"
    assert normalize_idea_status("zrealizowana") == "DONE"
    assert normalize_idea_status("ZAMKNIĘTY") == "DONE"
    assert normalize_idea_status("zamkniety") == "DONE"
    assert normalize_idea_status("UKOŃCZONY") == "DONE"
    assert normalize_idea_status("wdrożony") == "DONE"
    assert normalize_idea_status("GOTOWY") == "DONE"
    assert normalize_idea_status("DONE") == "DONE"
    assert normalize_idea_status("CLOSED") == "DONE"
    assert normalize_idea_status("COMPLETED") == "DONE"
    # Priorytet DONE nad PLANNED (gdy w statusie występują oba podciągi)
    assert normalize_idea_status("ZAPLANOWANY -> ZREALIZOWANY") == "DONE"
    assert normalize_idea_status("ZREALIZOWANY (ZAPLANOWANY)") == "DONE"

    # PLANNED
    assert normalize_idea_status("ZAPLANOWANY") == "PLANNED"
    assert normalize_idea_status("ZAPLANOWANY (AGP-065)") == "PLANNED"
    assert normalize_idea_status("W_REALIZACJI") == "PLANNED"
    assert normalize_idea_status("w realizacji") == "PLANNED"
    assert normalize_idea_status("ZATWIERDZONY") == "PLANNED"
    assert normalize_idea_status("rozpisany") == "PLANNED"
    assert normalize_idea_status("PLANNED") == "PLANNED"
    assert normalize_idea_status("FENCED") == "PLANNED"
    assert normalize_idea_status("IN_PROGRESS") == "PLANNED"
    # Niepusta lista linked_tickets wymusza PLANNED przy braku innego statusu
    assert normalize_idea_status("", linked_tickets=["AGP-065"]) == "PLANNED"
    assert normalize_idea_status("NOWY", linked_tickets=["AGP-065"]) == "PLANNED"

    # NEW (fallback)
    assert normalize_idea_status("NOWY") == "NEW"
    assert normalize_idea_status("NOWY_DO_ANALIZY") == "NEW"
    assert normalize_idea_status("DO_ANALIZY") == "NEW"
    assert normalize_idea_status("W_ANALIZIE") == "NEW"
    assert normalize_idea_status("szkic") == "NEW"
    assert normalize_idea_status("draft") == "NEW"
    assert normalize_idea_status("") == "NEW"
    assert normalize_idea_status("NIEZNANY_STATUS") == "NEW"


def test_parse_idea_markdown_header_variants():
    """Weryfikuje elastyczne formaty zapisu linii statusu w nagłówku."""
    variants = [
        "- **Status:** NOWY_DO_ANALIZY",
        "* **Status:** NOWY_DO_ANALIZY",
        "> **Status:** NOWY_DO_ANALIZY",
        "- **Status**: NOWY_DO_ANALIZY",
        "Status: NOWY_DO_ANALIZY",
        "- **Status:** `NOWY_DO_ANALIZY`",
        "- **Status:** **NOWY_DO_ANALIZY**",
    ]
    for status_line in variants:
        doc = f"# Pomysł: Test wariantu\n- **Projekt:** AgentPulse\n{status_line}\n\n## Opis Właściciela\nTreść."
        parsed = parse_idea_markdown(doc, filename="test.md", repo_name="AgentPulse")
        assert parsed["status"] == "NOWY_DO_ANALIZY"
        assert parsed["status_category"] == "NEW"
        assert parsed["title"] == "Test wariantu"


def test_status_and_tickets_inside_body_do_not_leak_into_header_metadata():
    """Dowód: linia statusu i tickety wewnątrz treści opisu lub ## Analiza Planisty nie zmieniają metadanych i nie znikają."""
    doc = (
        "# Pomysł: Bezpieczne parsowanie\n"
        "- **Projekt:** AgentPulse\n"
        "- **Data:** 2026-11-08 14:00\n"
        "- **Status:** NOWY_DO_ANALIZY\n\n"
        "## Opis Właściciela\n"
        "To jest treść z fałszywym statusem:\n"
        "- **Status:** ZREALIZOWANY\n"
        "Wspominamy też o ticketach MR-004 i AGP-062 w treści opisu.\n\n"
        "## Analiza Planisty\n"
        "Planista analizuje zadanie AGP-010 i pisze:\n"
        "- **Status:** WDROŻONY\n"
    )
    parsed = parse_idea_markdown(doc, filename="secure.md", repo_name="AgentPulse")

    # Metadane nagłówka muszą być nienaruszone
    assert parsed["status"] == "NOWY_DO_ANALIZY"
    assert parsed["status_category"] == "NEW"
    assert parsed["linked_tickets"] == []  # MR-004, AGP-062, AGP-010 nie wyciekły z treści!
    assert parsed["has_planner_analysis"] is True

    # Treść nie została okrojona z linii statusu
    assert "- **Status:** ZREALIZOWANY" in parsed["content"]
    assert "- **Status:** WDROŻONY" in parsed["content"]
    assert "MR-004 i AGP-062" in parsed["content"]


def test_update_idea_status_preserves_body_and_blocks_traversal(tmp_path: Path):
    """update_idea_status podmienia tylko nagłówek i odrzuca path traversal."""
    sb_dir = tmp_path / "second-brain"
    repo_name = "AgentPulse"

    saved = save_idea(
        repo_name=repo_name,
        title="Wielosekcyjny Pomysł",
        content="Początkowy opis.",
        second_brain_dir=sb_dir,
    )
    inbox = sb_dir / "work" / repo_name / "inbox"
    idea_file = inbox / saved["id"]

    # Symulacja dodania sekcji Analiza Planisty
    full_content = (
        f"# Pomysł: Wielosekcyjny Pomysł\n"
        f"- **Projekt:** {repo_name}\n"
        f"- **Data:** 2026-11-08 10:00\n"
        f"- **Status:** NOWY_DO_ANALIZY\n\n"
        f"## Opis Właściciela\n"
        f"Początkowy opis właściciela.\n\n"
        f"## Analiza Planisty\n"
        f"Analiza Planisty z tabelą:\n"
        f"| Krok | Status |\n"
        f"|---|---|\n"
        f"| 1 | OK |\n"
    )
    idea_file.write_text(full_content, encoding="utf-8")

    # Aktualizacja statusu
    updated = update_idea_status(
        repo_name=repo_name,
        idea_id=saved["id"],
        status="ZREALIZOWANY",
        tickets=["AGP-065"],
        second_brain_dir=sb_dir,
    )
    assert updated["status"] == "ZREALIZOWANY (AGP-065)"
    assert updated["status_category"] == "DONE"
    assert updated["linked_tickets"] == ["AGP-065"]

    after_file_text = idea_file.read_text(encoding="utf-8")
    assert "- **Status:** ZREALIZOWANY (AGP-065)" in after_file_text
    assert "## Opis Właściciela\nPoczątkowy opis właściciela." in after_file_text
    assert "## Analiza Planisty\nAnaliza Planisty z tabelą:\n| Krok | Status |\n|---|---|\n| 1 | OK |" in after_file_text

    # Path traversal
    with pytest.raises(PermissionError):
        update_idea_status(repo_name, "../evil.md", "DONE", second_brain_dir=sb_dir)

    with pytest.raises(PermissionError):
        update_idea_status(repo_name, "subdir/test.md", "DONE", second_brain_dir=sb_dir)

    with pytest.raises(FileNotFoundError):
        update_idea_status(repo_name, "nonexistent.md", "DONE", second_brain_dir=sb_dir)


def test_list_ideas_auto_sync_with_scanned_tasks(tmp_path: Path, monkeypatch):
    """Automatyczna synchronizacja statusów pomysłów względem stanu zadań w repozytorium."""
    sb_dir = tmp_path / "second-brain"
    repo_name = "SyncRepo"
    inbox = sb_dir / "work" / repo_name / "inbox"
    inbox.mkdir(parents=True)

    # Pomysł 1: 1 ticket AGP-065 (będzie CLOSED -> DONE)
    (inbox / "idea1.md").write_text(
        "# Pomysł: Pomysł 1\n- **Projekt:** SyncRepo\n- **Status:** ZAPLANOWANY (AGP-065)\n\n## Opis Właściciela\nOpis 1.\n",
        encoding="utf-8",
    )
    # Pomysł 2: 2 tickety AGP-016 i AGP-027 (jeden CLOSED, drugi OPEN -> zostaje PLANNED)
    (inbox / "idea2.md").write_text(
        "# Pomysł: Pomysł 2\n- **Projekt:** SyncRepo\n- **Status:** ZAPLANOWANY (AGP-016, AGP-027)\n\n## Opis Właściciela\nOpis 2.\n",
        encoding="utf-8",
    )
    # Pomysł 3: 1 ticket AGP-010 (w repo OPEN, status pomysłu był NOWY -> promuje do PLANNED)
    (inbox / "idea3.md").write_text(
        "# Pomysł: Pomysł 3\n- **Projekt:** SyncRepo\n- **Status:** NOWY_DO_ANALIZY\n- **Tickety:** AGP-010\n\n## Opis Właściciela\nOpis 3.\n",
        encoding="utf-8",
    )

    fake_tasks = [
        {"ticket": "AGP-065", "status": "CLOSED"},
        {"ticket": "AGP-016", "status": "CLOSED"},
        {"ticket": "AGP-027", "status": "IN_PROGRESS"},
        {"ticket": "AGP-010", "status": "FENCED"},
    ]
    import src.scanner
    monkeypatch.setattr(src.scanner, "scan_tasks", lambda repo_path: fake_tasks)

    ideas = list_ideas(repo_name, second_brain_dir=sb_dir, repo_path=tmp_path)
    by_id = {i["id"]: i for i in ideas}

    # Idea 1: AGP-065 jest CLOSED -> promowane do ZREALIZOWANY
    assert by_id["idea1.md"]["status_category"] == "DONE"
    assert "ZREALIZOWANY" in by_id["idea1.md"]["status"]

    # Idea 2: AGP-027 nie jest CLOSED -> zostaje PLANNED
    assert by_id["idea2.md"]["status_category"] == "PLANNED"
    assert "ZAPLANOWANY" in by_id["idea2.md"]["status"]

    # Idea 3: AGP-010 istnieje w repo -> promowane z NOWY do PLANNED
    assert by_id["idea3.md"]["status_category"] == "PLANNED"
    assert "ZAPLANOWANY" in by_id["idea3.md"]["status"]


def test_mark_linked_ideas_completed_on_signoff(tmp_path: Path, monkeypatch):
    """mark_linked_ideas_completed przestawia powiązane pomysły na ZREALIZOWANY przy signoff."""
    sb_dir = tmp_path / "second-brain"
    repo_name = "SignoffRepo"
    inbox = sb_dir / "work" / repo_name / "inbox"
    inbox.mkdir(parents=True)

    (inbox / "idea_closed.md").write_text(
        "# Pomysł: Zamykany\n- **Projekt:** SignoffRepo\n- **Status:** ZAPLANOWANY (AGP-065)\n\n## Opis Właściciela\nOpis.\n",
        encoding="utf-8",
    )

    fake_tasks = [{"ticket": "AGP-065", "status": "CLOSED"}]
    import src.scanner
    monkeypatch.setattr(src.scanner, "scan_tasks", lambda repo_path: fake_tasks)

    updated = mark_linked_ideas_completed(repo_name, "AGP-065", repo_path=tmp_path, second_brain_dir=sb_dir)
    assert updated == ["idea_closed.md"]

    content = (inbox / "idea_closed.md").read_text(encoding="utf-8")
    assert "ZREALIZOWANY (AGP-065)" in content
