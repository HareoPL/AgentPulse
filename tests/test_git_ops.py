"""Zestaw testów jednostkowych modułu src/git_ops.py oraz semantycznego scalania (AGP-017)."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from src.git_ops import (
    BacklogMergeConflict,
    RebaseConflictError,
    WorktreePermissionError,
    abort_rebase,
    check_worktree_permissions,
    detect_base_branch,
    ensure_worktree_usable,
    find_task_branch,
    get_conflicted_files,
    is_ancestor,
    is_rebase_in_progress,
    is_tree_clean,
    merge_changelog_contents,
    merge_backlog_contents,
    parse_changelog,
    rebase_onto_base,
    render_changelog,
    resolve_backlog_conflict,
    resolve_changelog_conflict,
    slugify,
)


def _init_repo(path: Path) -> None:
    """Helper tworzący lokalne repozytorium git w ścieżce tymczasowej."""
    subprocess.run(["git", "init", str(path)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.name", "Tester"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "user.email", "tester@example.com"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "commit.gpgsign", "false"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(path), "config", "core.hooksPath", "no-hooks"], check=True, capture_output=True)


def test_slugify():
    """Weryfikuje bezpieczne konwertowanie tytułu na slug gałęzi."""
    assert slugify("Automatyczny Rebase i Scalanie") == "automatyczny-rebase-i-scalanie"
    assert slugify("Zażółć gęślą jaźń") == "zazolc-gesla-jazn"
    assert slugify("   ") == "work"
    assert len(slugify("Bardzo długi tytuł zadania z wieloma wyrazami w tekście", max_len=20)) <= 20


def test_is_tree_clean_and_base_branch(tmp_path: Path):
    """Weryfikuje wykrywanie czystości drzewa roboczego oraz gałęzi bazowej."""
    _init_repo(tmp_path)
    (tmp_path / "README.md").write_text("# Hello\n", encoding="utf-8")
    assert not is_tree_clean(tmp_path)

    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)
    assert is_tree_clean(tmp_path)
    assert detect_base_branch(tmp_path) == "main"


def test_find_task_branch(tmp_path: Path):
    """Weryfikuje wyszukiwanie gałęzi zadaniowej po tickecie."""
    _init_repo(tmp_path)
    (tmp_path / "init.txt").write_text("x", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "feat/AGP-017-rebase"], check=True)

    assert find_task_branch(tmp_path, "AGP-017") == "feat/AGP-017-rebase"
    assert find_task_branch(tmp_path, "AGP-999") is None


def test_is_ancestor(tmp_path: Path):
    """Weryfikuje badanie relacji przodka (merge-base --is-ancestor)."""
    _init_repo(tmp_path)
    (tmp_path / "init.txt").write_text("1", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "commit 1"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/branch-1"], check=True)
    (tmp_path / "feat.txt").write_text("f1", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "feat commit"], check=True)

    # main jest przodkiem feat/branch-1
    assert is_ancestor(tmp_path, "main", "feat/branch-1") is True
    # feat/branch-1 NIE jest przodkiem main
    assert is_ancestor(tmp_path, "feat/branch-1", "main") is False

    # Nowy commit na main powoduje, że main nie jest przodkiem dopóki nie ma rebase
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    (tmp_path / "main2.txt").write_text("2", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "main commit 2"], check=True)

    assert is_ancestor(tmp_path, "main", "feat/branch-1") is False


def test_parse_and_render_changelog():
    """Weryfikuje parsowanie i rekonstrukcję changeloga bez utraty danych."""
    sample = (
        "# Historia zmian\n\n"
        "Wstęp do pliku zmian.\n\n"
        "## AgentPulse 0.2.0 — 2026-11-04\n\n"
        "### Dodano\n"
        "- Nowy feature (`AGP-001`):\n"
        "  - Podpunkt A\n"
        "  - Podpunkt B\n\n"
        "### Zmieniono\n"
        "- Zmiana konfiguracji (`AGP-002`)\n"
    )
    preamble, versions = parse_changelog(sample)
    assert "Wstęp do pliku zmian." in preamble
    assert len(versions) == 1
    assert versions[0]["version_key"] == "0.2.0"
    assert len(versions[0]["categories"]) == 2

    rendered = render_changelog(preamble, versions)
    assert rendered.endswith("\n")
    assert "## AgentPulse 0.2.0 — 2026-11-04" in rendered
    assert "- Nowy feature (`AGP-001`):" in rendered
    assert "  - Podpunkt A" in rendered
    assert "### Zmieniono" in rendered


def test_merge_changelog_contents_different_categories():
    """Weryfikuje łączenie changelogów z różnymi kategoriami w tej samej wersji."""
    base_text = (
        "# Historia zmian\n\n"
        "## AgentPulse 0.2.0 — 2026-11-04\n\n"
        "### Dodano\n"
        "- Feature z bazy (`AGP-010`)\n"
    )
    task_text = (
        "# Historia zmian\n\n"
        "## AgentPulse 0.2.0 — 2026-11-04\n\n"
        "### Zmieniono\n"
        "- Zmiana z gałęzi zadania (`AGP-017`)\n"
    )
    merged = merge_changelog_contents(base_text, task_text)
    assert "### Dodano" in merged
    assert "- Feature z bazy (`AGP-010`)" in merged
    assert "### Zmieniono" in merged
    assert "- Zmiana z gałęzi zadania (`AGP-017`)" in merged


def test_merge_changelog_contents_same_category_distinct_and_duplicate_entries():
    """Weryfikuje zachowanie unikalnych wpisów i deduplikację identycznych w tej samej sekcji."""
    base_text = (
        "# Historia zmian\n\n"
        "## AgentPulse 0.2.0 — 2026-11-04\n\n"
        "### Dodano\n"
        "- Wspólny wpis (`AGP-001`)\n"
        "- Wpis z main (`AGP-015`):\n"
        "  - Detale A\n"
    )
    task_text = (
        "# Historia zmian\n\n"
        "## AgentPulse 0.2.0 — 2026-11-04\n\n"
        "### Dodano\n"
        "- Wspólny wpis (`AGP-001`)\n"
        "- Wpis z feat (`AGP-017`):\n"
        "  - Detale B\n"
    )
    merged = merge_changelog_contents(base_text, task_text)

    # Obie unikalne pozycje obecne
    assert "- Wpis z main (`AGP-015`):" in merged
    assert "  - Detale A" in merged
    assert "- Wpis z feat (`AGP-017`):" in merged
    assert "  - Detale B" in merged
    # Zduplikowana pozycja występuje tylko raz
    assert merged.count("- Wspólny wpis (`AGP-001`)") == 1


def test_merge_changelog_contents_semver_sorting():
    """Weryfikuje sortowanie wersji semver malejąco (najnowsze na górze)."""
    base_text = (
        "# Historia\n\n"
        "## Wersja 0.2.0 — 2026-11-01\n\n"
        "### Dodano\n"
        "- V0.2\n"
    )
    task_text = (
        "# Historia\n\n"
        "## Wersja 0.2.1 — 2026-11-04\n\n"
        "### Dodano\n"
        "- V0.2.1\n"
    )
    merged = merge_changelog_contents(base_text, task_text)
    idx_021 = merged.find("0.2.1")
    idx_020 = merged.find("0.2.0")
    assert idx_021 != -1 and idx_020 != -1
    assert idx_021 < idx_020, "Wersja 0.2.1 musi pojawić się przed 0.2.0"


def test_rebase_onto_base_clean(tmp_path: Path):
    """Weryfikuje rebase gałęzi zadania gdy baza poszła do przodu bez konfliktów."""
    _init_repo(tmp_path)
    (tmp_path / "base.txt").write_text("b1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "base 1"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    # Gałąź zadaniowa
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/AGP-001"], check=True)
    (tmp_path / "feat.txt").write_text("f1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "feat commit"], check=True)

    # Commit na main w międzyczasie
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    (tmp_path / "other.txt").write_text("o1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "other commit"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/AGP-001"], check=True)
    res = rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/AGP-001", ticket="AGP-001")
    assert res["rebased"] is True
    assert (tmp_path / "other.txt").exists()


def test_rebase_onto_base_auto_merges_changelog(tmp_path: Path):
    """Weryfikuje automatyczne semantyczne scalenie przy kolizji w docs/CHANGELOG.md (AGP-017)."""
    _init_repo(tmp_path)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)
    cl_path = docs_dir / "CHANGELOG.md"

    cl_path.write_text("# Historia zmian\n\n## 0.1.0 — 2026-10-01\n### Dodano\n- Init\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    # Gałąź zadania AGP-017
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/AGP-017"], check=True)
    cl_path.write_text(
        "# Historia zmian\n\n## 0.2.0 — 2026-11-04\n### Dodano\n- Feat AGP-017 semantyczny rebase\n\n## 0.1.0 — 2026-10-01\n### Dodano\n- Init\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "feat: changelog AGP-017"], check=True)

    # W międzyczasie inne zadanie weszło do main
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    cl_path.write_text(
        "# Historia zmian\n\n## 0.2.0 — 2026-11-04\n### Dodano\n- Feat AGP-015 worktree isolation\n\n## 0.1.0 — 2026-10-01\n### Dodano\n- Init\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "feat: changelog AGP-015 on main"], check=True)

    # Przełączamy na gałąź zadania i wykonujemy rebase
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/AGP-017"], check=True)
    res = rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/AGP-017", ticket="AGP-017")

    assert res["rebased"] is True
    assert "docs/CHANGELOG.md" in res["conflicts_resolved"]
    assert not is_rebase_in_progress(tmp_path)

    # Sprawdzenie zawartości scalonego pliku changeloga
    merged_content = cl_path.read_text(encoding="utf-8")
    assert "- Feat AGP-017 semantyczny rebase" in merged_content
    assert "- Feat AGP-015 worktree isolation" in merged_content


def test_rebase_onto_base_aborts_on_code_conflict(tmp_path: Path):
    """Weryfikuje bezpieczne wycofanie rebase (abort) i rzucenie RebaseConflictError przy konflikcie w kodzie."""
    _init_repo(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True)
    code_file = src_dir / "calc.py"
    code_file.write_text("def add(a, b): return a + b\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init calc"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    # Gałąź zadania
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/AGP-050"], check=True)
    code_file.write_text("def add(a, b): return a + b + 10\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "task mod calc"], check=True)

    # Commit na main w tej samej linii
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    code_file.write_text("def add(a, b): return a + b + 99\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "main mod calc"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/AGP-050"], check=True)

    with pytest.raises(RebaseConflictError) as exc_info:
        rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/AGP-050", ticket="AGP-050")

    err = exc_info.value
    assert "AGP-050" in err.message
    assert any("calc.py" in f for f in err.conflicted_files)
    # Rebase musi być wycofany (abort)
    assert not is_rebase_in_progress(tmp_path)
    assert is_tree_clean(tmp_path)


def test_rebase_onto_base_aborts_on_mixed_conflicts(tmp_path: Path):
    """Weryfikuje wycofanie rebase, gdy konflikt wystąpił w CHANGELOG.md ORAZ w pliku kodu."""
    _init_repo(tmp_path)
    docs_dir = tmp_path / "docs"
    docs_dir.mkdir(parents=True)
    cl_path = docs_dir / "CHANGELOG.md"
    cl_path.write_text("# Changelog\n\n## 0.1\n- Initial\n", encoding="utf-8")

    src_dir = tmp_path / "src"
    src_dir.mkdir(parents=True)
    code_file = src_dir / "module.py"
    code_file.write_text("VAL = 1\n", encoding="utf-8")

    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    # Gałąź zadania
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/AGP-060"], check=True)
    cl_path.write_text("# Changelog\n\n## 0.2\n- AGP-060\n\n## 0.1\n- Initial\n", encoding="utf-8")
    code_file.write_text("VAL = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "task changes"], check=True)

    # Main commit
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    cl_path.write_text("# Changelog\n\n## 0.2\n- Main change\n\n## 0.1\n- Initial\n", encoding="utf-8")
    code_file.write_text("VAL = 99\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "main changes"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/AGP-060"], check=True)

    with pytest.raises(RebaseConflictError) as exc_info:
        rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/AGP-060", ticket="AGP-060")

    assert not is_rebase_in_progress(tmp_path)
    assert is_tree_clean(tmp_path)
    assert any("module.py" in f for f in exc_info.value.conflicted_files)


def test_merge_backlog_contents_preserves_closures():
    """Weryfikuje AGP-026: semantyczne scalanie wierszy docs/plans/backlog.md z zachowaniem statusów ZAMKNIĘTY."""
    base_text = (
        "# Backlog\n\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-024` | Zadanie 24 | web/ | **ZAMKNIĘTY 2026-11-04** (commit aaa) |\n"
        "| `AGP-026` | Zadanie 26 | src/ | Oczekuje na realizację |\n"
    )
    task_text = (
        "# Backlog\n\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-024` | Zadanie 24 | web/ | W toku prac |\n"
        "| `AGP-026` | Zadanie 26 | src/ | **ZAMKNIĘTY 2026-11-04** (commit bbb) |\n"
    )

    merged = merge_backlog_contents(base_text, task_text)

    # Obie gałęzie zamknęły inne zadania — obie zamknięte wartości muszą znaleźć się w wyniku!
    assert "**ZAMKNIĘTY 2026-11-04** (commit aaa)" in merged
    assert "**ZAMKNIĘTY 2026-11-04** (commit bbb)" in merged
    assert "| `AGP-024` |" in merged
    assert "| `AGP-026` |" in merged


def test_rebase_auto_resolves_backlog_and_changelog_conflicts(tmp_path: Path):
    """Weryfikuje AGP-026: bezkonfliktowy rebase z automatycznym łączeniem CHANGELOG i backlog.md."""
    _init_repo(tmp_path)
    docs_dir = tmp_path / "docs"
    plans_dir = docs_dir / "plans"
    plans_dir.mkdir(parents=True)

    cl_path = docs_dir / "CHANGELOG.md"
    cl_path.write_text("# Changelog\n\n## 0.1\n- Initial\n", encoding="utf-8")

    bl_path = plans_dir / "backlog.md"
    bl_path.write_text(
        "# Backlog\n\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-024` | Zadanie 24 | web/ | W toku |\n"
        "| `AGP-026` | Zadanie 26 | src/ | W toku |\n",
        encoding="utf-8",
    )

    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    # Gałąź feat/AGP-026: zamyka AGP-026
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/AGP-026"], check=True)
    cl_path.write_text("# Changelog\n\n## [0.2.0] - 2026-11-04\n### Added\n- AGP-026: funkcjonalnosc B\n\n## 0.1\n- Initial\n", encoding="utf-8")
    bl_path.write_text(
        "# Backlog\n\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-024` | Zadanie 24 | web/ | W toku |\n"
        "| `AGP-026` | Zadanie 26 | src/ | **ZAMKNIĘTY 2026-11-04** (commit 2626262) |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "close AGP-026"], check=True)

    # Gałąź main: zamyka AGP-024
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    cl_path.write_text("# Changelog\n\n## [0.2.0] - 2026-11-04\n### Added\n- AGP-024: funkcjonalnosc A\n\n## 0.1\n- Initial\n", encoding="utf-8")
    bl_path.write_text(
        "# Backlog\n\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-024` | Zadanie 24 | web/ | **ZAMKNIĘTY 2026-11-04** (commit 2424242) |\n"
        "| `AGP-026` | Zadanie 26 | src/ | W toku |\n",
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "close AGP-024"], check=True)

    # Rebase na feat/AGP-026 powinien automatycznie scalić oba pliki metadanych bez rzucania błędu konfliktu
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/AGP-026"], check=True)

    result = rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/AGP-026", ticket="AGP-026")

    assert result["rebased"] is True
    assert not is_rebase_in_progress(tmp_path)
    assert is_tree_clean(tmp_path)

    merged_bl = bl_path.read_text(encoding="utf-8")
    assert "**ZAMKNIĘTY 2026-11-04** (commit 2424242)" in merged_bl
    assert "**ZAMKNIĘTY 2026-11-04** (commit 2626262)" in merged_bl

    merged_cl = cl_path.read_text(encoding="utf-8")
    assert "AGP-024" in merged_cl
    assert "AGP-026" in merged_cl



# --- AGP-056: uczciwy błąd zatrzymanego rebase (bez fałszywego „konfliktu”) ---

IDENTITY_ENV_VARS = ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL", "GIT_CONFIG_GLOBAL")


def _without_git_identity(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Proces bez tożsamości gita: pusty `HOME`, bez konfiguracji systemowej i zmiennych tożsamości."""
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in IDENTITY_ENV_VARS:
        monkeypatch.delenv(var, raising=False)


def _diverged_repo_without_identity(repo: Path) -> None:
    """main i feat/AGP-056 rozjechane w różnych plikach; repozytorium bez user.name/user.email.

    `user.useConfigOnly=true` wyłącza zgadywanie e-maila z nazwy hosta — wynik nie zależy od maszyny.
    """
    who = ["-c", "user.name=Setup", "-c", "user.email=setup@example.com"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    for key, value in (("commit.gpgsign", "false"), ("core.hooksPath", "no-hooks"), ("user.useConfigOnly", "true")):
        subprocess.run(["git", "-C", str(repo), "config", key, value], check=True)
    (repo / "README.md").write_text("# r\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), *who, "commit", "-q", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "-b", "feat/AGP-056"], check=True)
    (repo / "task.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), *who, "commit", "-q", "-m", "task"], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], check=True)
    (repo / "main.py").write_text("y = 2\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), *who, "commit", "-q", "-m", "main"], check=True)
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "feat/AGP-056"], check=True)


# (e) rebase zatrzymany bez konfliktów (brak tożsamości) ⇒ SignoffError rebase_failed z treścią gita, czysty stan
def test_e_rebase_without_identity_raises_rebase_failed_not_conflict(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.git_ops import IDENTITY_HINT, SignoffError

    repo = tmp_path / "repo"
    _diverged_repo_without_identity(repo)
    _without_git_identity(monkeypatch, tmp_path / "home")
    head_before = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout

    with pytest.raises(SignoffError) as exc_info:
        rebase_onto_base(repo, base_branch="main", task_branch="feat/AGP-056", ticket="AGP-056")

    err = exc_info.value
    assert not isinstance(err, RebaseConflictError)
    assert err.reason == "rebase_failed"
    assert "Please tell me who you are" in str(err) or "identity unknown" in str(err).lower(), "treść gita w komunikacie"
    assert IDENTITY_HINT == "Ustaw nazwę i e-mail do commitów w Ustawieniach → Git / Tożsamość."
    assert IDENTITY_HINT in str(err)
    assert "do zatwierdzenia przez człowieka" not in str(err) and "plikach kodu" not in str(err)
    assert not is_rebase_in_progress(repo)
    assert is_tree_clean(repo)
    head_after = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True, check=True).stdout
    assert head_after == head_before
    branch = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert branch == "feat/AGP-056"


# (f) prawdziwy konflikt w pliku kodu nadal daje RebaseConflictError z listą plików
def test_f_code_conflict_still_raises_rebase_conflict_with_files(tmp_path: Path):
    repo = tmp_path / "repo"
    _diverged_repo_without_identity(repo)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Tester"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "tester@example.com"], check=True)
    who = ["-c", "user.name=Setup", "-c", "user.email=setup@example.com"]
    (repo / "main.py").write_text("y = 'zadanie'\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), *who, "commit", "-q", "-m", "task touches main.py"], check=True)
    # main.py powstał na main i na gałęzi zadania z inną treścią ⇒ konflikt add/add

    with pytest.raises(RebaseConflictError) as exc_info:
        rebase_onto_base(repo, base_branch="main", task_branch="feat/AGP-056", ticket="AGP-056")

    assert exc_info.value.conflicted_files == ["main.py"]
    assert not is_rebase_in_progress(repo)


# --- AGP-079: gałąź i worktree startu zadania przez kolejkę git (`run_git_write`) ------------------------------
import src.adapters.git.worktrees as git_worktrees_mod  # noqa: E402
import src.git_ops as git_ops_mod  # noqa: E402
import src.git_runner as git_runner_mod  # noqa: E402
from src.git_runner import GitLockedError  # noqa: E402

AGP079_TICKET = "AGP-905"
LOCK_STDERR = "fatal: Unable to create '/x/.git/index.lock': File exists."


def _agp079_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "AgentPulse"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _init_repo(repo)
    (repo / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)
    return repo


def _branches(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "branch", "--list"], capture_output=True, text=True, check=True).stdout


def _worktree_list(repo: Path) -> str:
    return subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True, text=True, check=True).stdout


def _spy_writes(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    writes: list[list[str]] = []
    real = git_worktrees_mod.run_git_write

    def spy(repo, args, extra_env=None):  # type: ignore[no-untyped-def]
        writes.append(list(args))
        return real(repo, args, extra_env)

    monkeypatch.setattr(git_worktrees_mod, "run_git_write", spy)
    return writes


# (e) prepare_worktree / prepare_branch zapisują przez run_git_write
def test_agp079_e_prepare_worktree_and_branch_write_through_queue(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _agp079_repo(tmp_path)
    writes = _spy_writes(monkeypatch)

    wt, branch = git_ops_mod.prepare_worktree(repo, AGP079_TICKET, "Kolejka git", "main")
    assert (wt / ".git").is_file() and branch == f"feat/{AGP079_TICKET}-kolejka-git"
    assert ["worktree", "add", "-b", branch, str(wt), "main"] in writes

    other = "AGP-906"
    writes.clear()
    branch2 = git_ops_mod.prepare_branch(repo, other, "Galaz", "main")
    assert ["checkout", "-b", branch2, "main"] in writes
    subprocess.run(["git", "-C", str(repo), "checkout", "-q", "main"], check=True)
    writes.clear()
    assert git_ops_mod.prepare_branch(repo, other, "Galaz", "main") == branch2
    assert ["checkout", branch2] in writes


# (e) atrapa index.lock ⇒ ponowienia, po wyczerpaniu git_locked; częściowa gałąź z `worktree add -b` wycofana
def test_agp079_e_worktree_add_lock_retries_then_git_locked_without_partial_state(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _agp079_repo(tmp_path)
    waited: list[float] = []
    monkeypatch.setattr(git_runner_mod, "_sleep", waited.append)
    real_run = git_runner_mod._run
    attempts: list[int] = []

    def locked_worktree_add(repo_arg, args, env):  # type: ignore[no-untyped-def]
        if list(args[:2]) == ["worktree", "add"]:
            attempts.append(1)
            # Częściowy stan: gałąź zdążyła powstać, zanim git trafił na blokadę.
            real_run(repo_arg, ["branch", "-f", args[3], args[5]], env)
            return subprocess.CompletedProcess(["git", *args], 128, "", LOCK_STDERR)
        return real_run(repo_arg, args, env)

    monkeypatch.setattr(git_runner_mod, "_run", locked_worktree_add)

    with pytest.raises(GitLockedError) as exc_info:
        git_ops_mod.prepare_worktree(repo, AGP079_TICKET, "Kolejka git", "main")

    assert exc_info.value.reason == "git_locked"
    assert len(attempts) == len(git_runner_mod.LOCK_RETRY_DELAYS_S) + 1, "ponowienia kolejki AGP-056"
    assert waited == list(git_runner_mod.LOCK_RETRY_DELAYS_S)
    assert AGP079_TICKET not in _branches(repo)
    assert AGP079_TICKET not in _worktree_list(repo)
    assert not (repo.parent / ".worktrees" / f"AgentPulse-{AGP079_TICKET}").exists()


# (e) prawdziwy index.lock w trybie gałęzi ⇒ git_locked, HEAD i gałęzie bez zmian, blokada nietknięta
def test_agp079_e_prepare_branch_real_index_lock_raises_git_locked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _agp079_repo(tmp_path)
    monkeypatch.setattr(git_runner_mod, "_sleep", lambda delay: None)
    lock = repo / ".git" / "index.lock"
    lock.write_text("cudzy proces", encoding="utf-8")

    with pytest.raises(GitLockedError):
        git_ops_mod.prepare_branch(repo, AGP079_TICKET, "Kolejka git", "main")

    assert lock.read_text(encoding="utf-8") == "cudzy proces"
    assert AGP079_TICKET not in _branches(repo)
    head = subprocess.run(["git", "-C", str(repo), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
    assert head == "main"


# --- AGP-086: Testy uprawnień worktree i defensywnej obsługi ---


def _setup_repo_with_worktree(tmp_path: Path, ticket: str = "AGP-086") -> tuple[Path, Path]:
    repo = tmp_path / "repo"
    _init_repo(repo)
    (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(repo), "branch", "-M", "main"], check=True)

    wt_parent = tmp_path / ".worktrees"
    wt_parent.mkdir(parents=True, exist_ok=True)
    wt_dir = wt_parent / f"{repo.name}-{ticket}"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-b", f"feat/{ticket}-work", str(wt_dir), "main"], check=True)
    return repo, wt_dir


def test_check_worktree_permissions_valid(tmp_path: Path) -> None:
    """(a) Poprawny, zapisywalny katalog worktree zwraca (True, '') (AGP-086)."""
    repo, wt_dir = _setup_repo_with_worktree(tmp_path)
    ok, msg = check_worktree_permissions(wt_dir, repo)
    assert ok is True
    assert msg == ""


def test_check_worktree_permissions_denied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(b) Symulacja braku praw zapisu do worktree lub .git/worktrees/<wt> zwraca (False, komunikat_z_chown) (AGP-086)."""
    repo, wt_dir = _setup_repo_with_worktree(tmp_path)

    orig_access = os.access
    monkeypatch.setattr(os, "access", lambda p, m: False if Path(p).resolve() == wt_dir.resolve() and m == os.W_OK else orig_access(p, m))
    ok, msg = check_worktree_permissions(wt_dir, repo)
    assert ok is False
    assert "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent" in msg
    assert str(wt_dir.as_posix()) in msg

    monkeypatch.setattr(os, "access", lambda p, m: False if "worktrees" in str(p) and m == os.W_OK else orig_access(p, m))
    ok2, msg2 = check_worktree_permissions(wt_dir, repo)
    assert ok2 is False
    assert "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent" in msg2


def test_ensure_worktree_usable_raises_on_permission_denied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """(c) Wywołanie ensure_worktree_usable na katalogu bez uprawnień zapisu rzuca WorktreePermissionError (AGP-086)."""
    repo, wt_dir = _setup_repo_with_worktree(tmp_path)

    orig_access = os.access
    monkeypatch.setattr(os, "access", lambda p, m: False if Path(p).resolve() == wt_dir.resolve() and m == os.W_OK else orig_access(p, m))
    with pytest.raises(WorktreePermissionError) as exc_info:
        ensure_worktree_usable(repo, wt_dir)

    assert exc_info.value.reason == "worktree_permission_denied"
    assert "docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent" in str(exc_info.value)


# --- AGP-125: scalanie trójstronne backlogu podczas rebase ---


def _backlog_doc(*rows: str) -> str:
    header = "# Backlog\n\n| Ticket | Temat | Zakres | Status |\n|---|---|---|---|\n"
    return header + "\n".join(rows) + "\n"


def _setup_three_row_backlog_repo(tmp_path: Path) -> Path:
    _init_repo(tmp_path)
    bl_path = tmp_path / "docs" / "plans" / "backlog.md"
    bl_path.parent.mkdir(parents=True, exist_ok=True)
    bl_path.write_text(
        _backlog_doc(
            "| `TST-001` | Pierwszy | src/ | Otwarty |",
            "| `TST-002` | Drugi | src/ | Otwarty |",
            "| `TST-003` | Trzeci | src/ | Otwarty |",
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)
    return bl_path


def test_rebase_preserves_main_backlog_rows_during_conflict(tmp_path: Path) -> None:
    """(b) Odtwarza pomiar Planisty: konflikt w backlogu zachowuje zmiany z `main` i gałęzi zadania (AGP-125)."""
    bl_path = _setup_three_row_backlog_repo(tmp_path)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/TST-002"], check=True)
    bl_path.write_text(
        _backlog_doc(
            "| `TST-001` | Pierwszy | src/ | Otwarty |",
            "| `TST-002` | Drugi | src/ | **W REALIZACJI** |",
            "| `TST-003` | Trzeci | src/ | Otwarty |",
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "task updates TST-002"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    bl_path.write_text(
        _backlog_doc(
            "| `TST-001` | Pierwszy | src/ | Otwarty — Sprint S-05, Gotowość: tak |",
            "| `TST-002` | Drugi | src/ | Otwarty |",
            "| `TST-003` | Trzeci | src/ | Otwarty — Sprint S-05, Gotowość: tak |",
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "planner updates TST-001 and TST-003"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/TST-002"], check=True)
    result = rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/TST-002", ticket="TST-002")

    assert result == {"rebased": True, "conflicts_resolved": ["docs/plans/backlog.md"]}
    assert not is_rebase_in_progress(tmp_path)
    assert is_tree_clean(tmp_path)
    merged = bl_path.read_text(encoding="utf-8")
    assert "| `TST-001` | Pierwszy | src/ | Otwarty — Sprint S-05, Gotowość: tak |" in merged
    assert "| `TST-002` | Drugi | src/ | **W REALIZACJI** |" in merged
    assert "| `TST-003` | Trzeci | src/ | Otwarty — Sprint S-05, Gotowość: tak |" in merged


def test_rebase_aborts_on_both_sides_row_conflict(tmp_path: Path) -> None:
    """(c) Zmiana tego samego wiersza po obu stronach bez `**ZAMKNIĘT` rzuca `RebaseConflictError` (AGP-125)."""
    bl_path = _setup_three_row_backlog_repo(tmp_path)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/TST-002"], check=True)
    bl_path.write_text(
        _backlog_doc(
            "| `TST-001` | Pierwszy | src/ | Otwarty |",
            "| `TST-002` | Drugi | src/ | **W REALIZACJI** |",
            "| `TST-003` | Trzeci | src/ | Otwarty |",
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "task updates TST-002"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    bl_path.write_text(
        _backlog_doc(
            "| `TST-001` | Pierwszy | src/ | Otwarty |",
            "| `TST-002` | Drugi | src/ | Otwarty — Sprint S-05 |",
            "| `TST-003` | Trzeci | src/ | Otwarty |",
        ),
        encoding="utf-8",
    )
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-am", "main also updates TST-002"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/TST-002"], check=True)
    with pytest.raises(RebaseConflictError) as exc_info:
        rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/TST-002", ticket="TST-002")

    assert "docs/plans/backlog.md" in exc_info.value.conflicted_files
    assert not is_rebase_in_progress(tmp_path)
    assert is_tree_clean(tmp_path)


def test_rebase_backlog_without_ancestor_stage_uses_two_way(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """Gdy `backlog.md` dodano po obu stronach (brak etapu `:1`), działa fallback dwustronny z logiem (AGP-125)."""
    _init_repo(tmp_path)
    (tmp_path / "README.md").write_text("# Repo\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "init"], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "branch", "-M", "main"], check=True)

    bl_path = tmp_path / "docs" / "plans" / "backlog.md"
    subprocess.run(["git", "-C", str(tmp_path), "checkout", "-b", "feat/TST-004"], check=True)
    bl_path.parent.mkdir(parents=True, exist_ok=True)
    bl_path.write_text(_backlog_doc("| `TST-004` | Z zadania | src/ | **ZAMKNIĘTY** |"), encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "add backlog on task"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "main"], check=True)
    bl_path.parent.mkdir(parents=True, exist_ok=True)
    bl_path.write_text(_backlog_doc("| `TST-001` | Z main | src/ | Otwarty |"), encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "commit", "-m", "add backlog on main"], check=True)

    subprocess.run(["git", "-C", str(tmp_path), "checkout", "feat/TST-004"], check=True)
    with caplog.at_level("WARNING"):
        result = rebase_onto_base(tmp_path, base_branch="main", task_branch="feat/TST-004", ticket="TST-004")

    assert result == {"rebased": True, "conflicts_resolved": ["docs/plans/backlog.md"]}
    assert "Brak etapu :1" in caplog.text
    merged = bl_path.read_text(encoding="utf-8")
    assert "`TST-001`" in merged and "`TST-004`" in merged


def test_merge_backlog_contents_three_way_and_conflict() -> None:
    """Fasada `merge_backlog_contents` z `ancestor_text` scala trójstronnie i rzuca `BacklogMergeConflict`."""
    ancestor = _backlog_doc("| `TST-001` | A | src/ | Otwarty |", "| `TST-002` | B | src/ | Otwarty |")
    base = _backlog_doc("| `TST-001` | A | src/ | Sprint S-05 |", "| `TST-002` | B | src/ | Otwarty |")
    task = _backlog_doc("| `TST-001` | A | src/ | Otwarty |", "| `TST-002` | B | src/ | W toku |")

    merged = merge_backlog_contents(base, task, ancestor_text=ancestor)
    assert "| `TST-001` | A | src/ | Sprint S-05 |" in merged
    assert "| `TST-002` | B | src/ | W toku |" in merged

    task_conflict = _backlog_doc("| `TST-001` | A | src/ | Inna zmiana |", "| `TST-002` | B | src/ | W toku |")
    with pytest.raises(BacklogMergeConflict) as exc_info:
        merge_backlog_contents(base, task_conflict, ancestor_text=ancestor)
    assert exc_info.value.conflicts == ("TST-001",)
