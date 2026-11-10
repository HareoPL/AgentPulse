"""Testy jednostkowe modułu conflict_api.py (AGP-085).

Kryteria wyroczni:
(a) test_conflict_prepare_starts_rebase_and_lists_files
(b) test_conflict_file_read_and_parse_blocks
(c) test_conflict_file_save_atomic
(d) test_conflict_continue_completes_rebase
(e) test_conflict_abort_restores_clean_state
"""

import subprocess
from pathlib import Path

import pytest

from src.conflict_api import (
    count_conflict_markers,
    handle_conflicts_api,
    parse_conflict_blocks,
)


def _init_repo_with_conflict(tmp_path: Path) -> tuple[Path, Path]:
    """Tworzy repozytorium testowe z worktree i wywołanym stanem konfliktu rebase."""
    main_repo = tmp_path / "MainRepo"
    main_repo.mkdir()

    subprocess.run(["git", "init", "-b", "main"], cwd=main_repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test Committer"], cwd=main_repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=main_repo, check=True)

    base_file = main_repo / "version.py"
    base_file.write_text('__version__ = "1.0.0"\n', encoding="utf-8")
    docs_tasks = main_repo / "docs" / "tasks"
    docs_tasks.mkdir(parents=True)
    (docs_tasks / "AGP-100.md").write_text("# AGP-100\n", encoding="utf-8")

    subprocess.run(["git", "add", "."], cwd=main_repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=main_repo, check=True, capture_output=True)

    # Gałąź zadania w worktree
    wt_dir = tmp_path / ".worktrees" / "MainRepo-AGP-100"
    wt_dir.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ["git", "worktree", "add", str(wt_dir), "-b", "feat/AGP-100-test", "main"],
        cwd=main_repo,
        check=True,
        capture_output=True,
    )
    subprocess.run(["git", "config", "user.name", "Test Committer"], cwd=wt_dir, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=wt_dir, check=True)

    # Zmiana w worktree
    (wt_dir / "version.py").write_text('__version__ = "1.1.0-task"\n', encoding="utf-8")
    subprocess.run(["git", "add", "version.py"], cwd=wt_dir, check=True)
    subprocess.run(["git", "commit", "-m", "task commit"], cwd=wt_dir, check=True, capture_output=True)

    # Zmiana na main
    base_file.write_text('__version__ = "1.2.0-main"\n', encoding="utf-8")
    subprocess.run(["git", "add", "version.py"], cwd=main_repo, check=True)
    subprocess.run(["git", "commit", "-m", "main bump"], cwd=main_repo, check=True, capture_output=True)

    return main_repo, wt_dir


def test_parse_conflict_blocks_and_count():
    """Weryfikuje poprawne wyodrębnianie bloków i zliczanie markerów."""
    content = (
        'header\n'
        '<<<<<<< HEAD\n'
        'version = "1.0"\n'
        '=======\n'
        'version = "2.0"\n'
        '>>>>>>> feat\n'
        'footer\n'
    )
    assert count_conflict_markers(content) == 1
    blocks = parse_conflict_blocks(content)
    assert len(blocks) == 1
    assert blocks[0]["current_marker"] == "HEAD"
    assert blocks[0]["incoming_marker"] == "feat"
    assert blocks[0]["current_change"] == 'version = "1.0"\n'
    assert blocks[0]["incoming_change"] == 'version = "2.0"\n'
    assert blocks[0]["start_line"] == 2
    assert blocks[0]["end_line"] == 6


def test_conflict_prepare_starts_rebase_and_lists_files(tmp_path: Path):
    """(a) POST /conflicts/prepare uruchamia rebase i zwraca listę skonfliktowanych plików."""
    main_repo, wt_dir = _init_repo_with_conflict(tmp_path)

    status_code, data = handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="prepare",
        method="POST",
        query={},
        body=None,
        main_repo=main_repo,
    )

    assert status_code == 200
    assert data["status"] == "conflict"
    assert "version.py" in data["conflicted_files"]
    assert data["rebased"] is False


def test_conflict_file_read_and_parse_blocks(tmp_path: Path):
    """(b) GET /conflicts/file?path=... zwraca surowy plik i sparsowane bloki konfliktu."""
    main_repo, wt_dir = _init_repo_with_conflict(tmp_path)

    # Wywołaj najpierw prepare, aby powstał stan rebase
    handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="prepare",
        method="POST",
        query={},
        body=None,
        main_repo=main_repo,
    )

    status_code, data = handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="file",
        method="GET",
        query={"path": "version.py"},
        body=None,
        main_repo=main_repo,
    )

    assert status_code == 200
    assert data["status"] == "ok"
    assert data["path"] == "version.py"
    assert "<<<<<<< HEAD" in data["content"]
    assert data["remaining_markers_count"] == 1
    assert len(data["conflicts"]) == 1
    assert "1.2.0-main" in data["conflicts"][0]["current_change"]
    assert "1.1.0-task" in data["conflicts"][0]["incoming_change"]


def test_conflict_file_save_atomic(tmp_path: Path):
    """(c) POST /conflicts/file zapisuje zawartość i waliduje liczbę pozostałych markerów."""
    main_repo, wt_dir = _init_repo_with_conflict(tmp_path)

    handle_conflicts_api("MainRepo", "AGP-100", "prepare", "POST", {}, None, main_repo)

    resolved_content = '__version__ = "1.3.0-resolved"\n'
    status_code, data = handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="file",
        method="POST",
        query={},
        body={"path": "version.py", "content": resolved_content},
        main_repo=main_repo,
    )

    assert status_code == 200
    assert data["status"] == "ok"
    assert data["remaining_markers_count"] == 0
    assert data["staged"] is True
    assert (wt_dir / "version.py").read_text(encoding="utf-8") == resolved_content


def test_conflict_continue_completes_rebase(tmp_path: Path):
    """(d) POST /conflicts/continue zatwierdza rebase po usunięciu markerów ze wszystkich plików."""
    main_repo, wt_dir = _init_repo_with_conflict(tmp_path)

    handle_conflicts_api("MainRepo", "AGP-100", "prepare", "POST", {}, None, main_repo)

    # Próba continue z nierozwiązanym markerem -> błąd 400
    status_code_err, data_err = handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="continue",
        method="POST",
        query={},
        body=None,
        main_repo=main_repo,
    )
    assert status_code_err == 400
    assert "markerów" in data_err["message"]

    # Zapisz rozwiązany plik
    handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="file",
        method="POST",
        query={},
        body={"path": "version.py", "content": '__version__ = "1.3.0-merged"\n'},
        main_repo=main_repo,
    )

    # Continue po rozwiązaniu
    status_code, data = handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="continue",
        method="POST",
        query={},
        body=None,
        main_repo=main_repo,
    )

    assert status_code == 200
    assert data["status"] == "ok"
    assert data["rebased"] is True
    assert data["conflicted_files"] == []


def test_conflict_abort_restores_clean_state(tmp_path: Path):
    """(e) POST /conflicts/abort wycofuje rebase i przywraca czysty stan pierwotny."""
    main_repo, wt_dir = _init_repo_with_conflict(tmp_path)

    handle_conflicts_api("MainRepo", "AGP-100", "prepare", "POST", {}, None, main_repo)

    status_code, data = handle_conflicts_api(
        repo_id="MainRepo",
        ticket="AGP-100",
        action="abort",
        method="POST",
        query={},
        body=None,
        main_repo=main_repo,
    )

    assert status_code == 200
    assert data["status"] == "ok"

    # Sprawdź stan worktree — brak rebase w toku
    res = subprocess.run(["git", "status"], cwd=wt_dir, capture_output=True, text=True)
    assert "rebase in progress" not in res.stdout
