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


# --- AGP-073: Ustawienia Demona i „Nowy pomysł” per projekt -----------------


def test_agp073_c_save_idea_product_whole_vs_target_repo(tmp_path: Path):
    """(c) zapis 'Cały projekt' trafia do work/<produkt>/inbox, a dla repo do work/<repo>/inbox."""
    sb_dir = tmp_path / "second-brain"
    from src.product_registry import Product

    product = Product(
        id="ekosystem",
        title="Ekosystem",
        layout="hub-and-spoke",
        root="hub",
        valid=True,
        repos=[{"name": "hub"}, {"name": "spoke1"}],
    )

    # Cały projekt
    saved_all = save_idea(
        repo_name="ekosystem",
        title="Pomysł globalny",
        content="Opis globalny.",
        second_brain_dir=sb_dir,
        product=product,
        target_repo="wszystkie",
    )
    path_all = sb_dir / "work" / "ekosystem" / "inbox" / saved_all["id"]
    assert path_all.is_file()
    text_all = path_all.read_text(encoding="utf-8")
    assert "- **Projekt:** Ekosystem" in text_all
    assert "- **Repozytorium:** Cały projekt" in text_all

    # Pojedyncze repozytorium spoke1
    saved_spoke = save_idea(
        repo_name="ekosystem",
        title="Pomysł dla spoke",
        content="Opis dla spoke.",
        second_brain_dir=sb_dir,
        product=product,
        target_repo="spoke1",
    )
    path_spoke = sb_dir / "work" / "spoke1" / "inbox" / saved_spoke["id"]
    assert path_spoke.is_file()
    text_spoke = path_spoke.read_text(encoding="utf-8")
    assert "- **Projekt:** Ekosystem" in text_spoke
    assert "- **Repozytorium:** spoke1" in text_spoke


def test_agp073_d_list_ideas_combines_product_and_repo_inboxes(tmp_path: Path):
    """(d) lista łączy obie skrzynki i oznacza pomysły plakietką repozytorium."""
    sb_dir = tmp_path / "second-brain"
    from src.product_registry import Product

    product = Product(
        id="ekosystem",
        title="Ekosystem",
        layout="hub-and-spoke",
        root="hub",
        valid=True,
        repos=[{"name": "hub"}, {"name": "spoke1"}],
    )

    save_idea(
        repo_name="ekosystem",
        title="Pomysł globalny",
        content="Opis globalny.",
        second_brain_dir=sb_dir,
        product=product,
        target_repo="wszystkie",
    )
    save_idea(
        repo_name="ekosystem",
        title="Pomysł dla spoke",
        content="Opis dla spoke.",
        second_brain_dir=sb_dir,
        product=product,
        target_repo="spoke1",
    )

    # Wszystkie pomysły produktu
    all_ideas = list_ideas("ekosystem", second_brain_dir=sb_dir, product=product)
    assert len(all_ideas) == 2
    by_title = {i["title"]: i for i in all_ideas}
    assert by_title["Pomysł globalny"]["repo"] in ("Cały projekt", "wszystkie", "ekosystem")
    assert by_title["Pomysł globalny"]["project"] == "Ekosystem"
    assert by_title["Pomysł dla spoke"]["repo"] == "spoke1"
    assert by_title["Pomysł dla spoke"]["project"] == "Ekosystem"

    # Filtrowanie po target_repo="spoke1"
    spoke_only = list_ideas("ekosystem", second_brain_dir=sb_dir, product=product, target_repo="spoke1")
    assert len(spoke_only) == 1
    assert spoke_only[0]["title"] == "Pomysł dla spoke"
    assert spoke_only[0]["repo"] == "spoke1"


def test_agp073_e_list_ideas_does_not_create_directory_on_read(tmp_path: Path):
    """(e) list_ideas dla nieistniejącej skrzynki nie tworzy katalogów w tmp_path."""
    sb_dir = tmp_path / "second-brain"
    assert not sb_dir.exists()

    ideas = list_ideas("NonExistentRepo", second_brain_dir=sb_dir)
    assert ideas == []
    assert not sb_dir.exists()


def test_agp073_f_idea_transitions_to_done_when_last_ticket_closed(tmp_path: Path, monkeypatch):
    """(f) pomysł z ticketami z dwóch repozytoriów produktu przechodzi w DONE po zamknięciu ostatniego."""
    sb_dir = tmp_path / "second-brain"
    repo1 = tmp_path / "repo1"
    repo2 = tmp_path / "repo2"
    repo1.mkdir()
    repo2.mkdir()

    from src.product_registry import Product

    product = Product(
        id="ekosystem",
        title="Ekosystem",
        layout="hub-and-spoke",
        root="repo1",
        valid=True,
        repos=[{"name": "repo1", "path": str(repo1)}, {"name": "repo2", "path": str(repo2)}],
    )

    inbox = sb_dir / "work" / "ekosystem" / "inbox"
    inbox.mkdir(parents=True)
    idea_file = inbox / "cross_repo_idea.md"
    idea_file.write_text(
        "# Pomysł: Pomysł dwurepozytoriowy\n"
        "- **Projekt:** Ekosystem\n"
        "- **Status:** ZAPLANOWANY (RP1-001, RP2-002)\n\n"
        "## Opis Właściciela\nOpis.\n",
        encoding="utf-8",
    )

    # 1. Tylko RP1-001 jest CLOSED, RP2-002 jest IN_PROGRESS -> stan zostaje PLANNED
    tasks_step1 = {
        str(repo1): [{"ticket": "RP1-001", "status": "CLOSED"}],
        str(repo2): [{"ticket": "RP2-002", "status": "IN_PROGRESS"}],
    }
    import src.scanner

    monkeypatch.setattr(src.scanner, "scan_tasks", lambda p: tasks_step1.get(str(p), []))

    ideas_step1 = list_ideas("ekosystem", second_brain_dir=sb_dir, product=product)
    assert len(ideas_step1) == 1
    assert ideas_step1[0]["status_category"] == "PLANNED"
    assert "ZAPLANOWANY" in ideas_step1[0]["status"]

    # 2. RP2-002 również staje się CLOSED -> przejście do DONE
    tasks_step2 = {
        str(repo1): [{"ticket": "RP1-001", "status": "CLOSED"}],
        str(repo2): [{"ticket": "RP2-002", "status": "CLOSED"}],
    }
    monkeypatch.setattr(src.scanner, "scan_tasks", lambda p: tasks_step2.get(str(p), []))

    ideas_step2 = list_ideas("ekosystem", second_brain_dir=sb_dir, product=product)
    assert len(ideas_step2) == 1
    assert ideas_step2[0]["status_category"] == "DONE"
    assert "ZREALIZOWANY" in ideas_step2[0]["status"]
    assert "RP1-001" in ideas_step2[0]["status"]
    assert "RP2-002" in ideas_step2[0]["status"]

    # Sprawdzenie również funkcji mark_linked_ideas_completed
    idea_file.write_text(
        "# Pomysł: Pomysł dwurepozytoriowy\n"
        "- **Projekt:** Ekosystem\n"
        "- **Status:** ZAPLANOWANY (RP1-001, RP2-002)\n\n"
        "## Opis Właściciela\nOpis.\n",
        encoding="utf-8",
    )
    updated = mark_linked_ideas_completed("ekosystem", "RP2-002", second_brain_dir=sb_dir, product=product)
    assert updated == ["cross_repo_idea.md"]
    after_text = idea_file.read_text(encoding="utf-8")
    assert "ZREALIZOWANY" in after_text
