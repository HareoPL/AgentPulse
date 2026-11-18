"""Testy jednostkowe i integracyjne adaptera `src/adapters/fence_commits.py` (AGP-139, D-28)."""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import src.adapters.fence_commits as fence_commits_mod
from src.adapters.fence_commits import uncommitted_fences
from src.git_runner import run_git_read


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)


def _init_repo(path: Path, branch: str = "main") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-b", branch)
    _git(path, "config", "user.name", "Test User")
    _git(path, "config", "user.email", "test@example.com")
    (path / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    return path


def _write_fence(repo: Path, name: str, body: str = "Cel\n") -> Path:
    f = repo / "docs" / "tasks" / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"# {f.stem} — Tytuł\n\n## Cel\n{body}", encoding="utf-8")
    return f


def test_uncommitted_fences_states_and_branches(tmp_path: Path) -> None:
    """Weryfikuje plik nieśledzony, zmieniony po commicie, w indeksie, na innej gałęzi i zacommitowany w main."""
    repo = _init_repo(tmp_path / "repo", branch="main")

    f_committed = _write_fence(repo, "AGP-001.md", "wersja 1\n")
    f_modified = _write_fence(repo, "AGP-002.md", "wersja 1\n")
    f_staged = _write_fence(repo, "AGP-003.md", "wersja 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): bazowe ploty")

    # Plik zacommitowany wyłącznie na innej gałęzi (i obecny na dysku po przełączeniu na tę gałąź)
    _git(repo, "checkout", "-b", "feat/other")
    f_other_branch = _write_fence(repo, "AGP-004.md", "tylko na gałęzi\n")
    _git(repo, "add", "docs/tasks/AGP-004.md")
    _git(repo, "commit", "-m", "docs(tasks): AGP-004 na feat/other")

    # Zmiana po commicie na dysku
    f_modified.write_text("# AGP-002 — Tytuł\n\n## Cel\nzmieniona wersja\n", encoding="utf-8")

    # Zmiana dodana do indeksu (staged bez commita)
    f_staged.write_text("# AGP-003 — Tytuł\n\n## Cel\nwersja w indeksie\n", encoding="utf-8")
    _git(repo, "add", "docs/tasks/AGP-003.md")

    # Plik nieśledzony
    f_untracked = _write_fence(repo, "AGP-005.md", "nieśledzony\n")

    files = [f_committed, f_modified, f_staged, f_other_branch, f_untracked]
    res = uncommitted_fences(repo, files)
    assert res == frozenset({"AGP-002.md", "AGP-003.md", "AGP-004.md", "AGP-005.md"})
    assert "AGP-001.md" not in res

    # Cofnięcie edycji przywraca zgodność z main
    f_modified.write_text("# AGP-002 — Tytuł\n\n## Cel\nwersja 1\n", encoding="utf-8")
    res_reverted = uncommitted_fences(repo, [f_committed, f_modified])
    assert res_reverted == frozenset()


def test_uncommitted_fences_master_base_branch(tmp_path: Path) -> None:
    """Weryfikuje obsługę gałęzi bazowej `master`, gdy brak `main`."""
    repo = _init_repo(tmp_path / "repo_master", branch="master")
    f_ok = _write_fence(repo, "AGP-010.md", "ok\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): AGP-010 in master")
    f_new = _write_fence(repo, "AGP-011.md", "nowy\n")

    res = uncommitted_fences(repo, [f_ok, f_new])
    assert res == frozenset({"AGP-011.md"})


def test_uncommitted_fences_missing_base_or_no_git_returns_none(tmp_path: Path) -> None:
    """Brak `main` i `master` albo katalog bez `.git` zwraca `None`."""
    # Katalog bez .git
    no_git = tmp_path / "no_git"
    no_git.mkdir()
    f_no_git = _write_fence(no_git, "AGP-001.md")
    assert uncommitted_fences(no_git, [f_no_git]) is None

    # Repozytorium z git init bez żadnego commita (brak refs/heads/main i refs/heads/master)
    empty_git = _init_repo(tmp_path / "empty_git", branch="main")
    f_empty = _write_fence(empty_git, "AGP-001.md")
    assert uncommitted_fences(empty_git, [f_empty]) is None

    # Repozytorium wyłącznie z gałęzią develop
    dev_git = _init_repo(tmp_path / "dev_git", branch="develop")
    f_dev = _write_fence(dev_git, "AGP-001.md")
    _git(dev_git, "add", ".")
    _git(dev_git, "commit", "-m", "init develop")
    assert uncommitted_fences(dev_git, [f_dev]) is None


def test_uncommitted_fences_empty_list_does_not_call_git_and_batches_max_three_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pusta lista zwraca `frozenset()` bez wywołania gita; dla kilku plików wykonuje najwyżej 3 wywołania."""
    repo = _init_repo(tmp_path / "repo_calls", branch="main")
    files = [_write_fence(repo, f"AGP-00{i}.md", f"v{i}\n") for i in range(1, 5)]
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init 4 fences")

    calls: list[list[str]] = []

    def spy_git_read(r: Path, args: list[str], extra_env: dict[str, str] | None = None):
        calls.append(list(args))
        return run_git_read(r, args, extra_env=extra_env)

    monkeypatch.setattr(fence_commits_mod, "run_git_read", spy_git_read)

    assert uncommitted_fences(repo, []) == frozenset()
    assert calls == []

    res = uncommitted_fences(repo, files)
    assert res == frozenset()
    assert len(calls) <= 3
    assert [c[0] for c in calls] == ["for-each-ref", "ls-tree", "hash-object"]
