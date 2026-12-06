"""Testy odporności wykrywania repozytoriów (`src/adapters/scan/files.py`) na brak uprawnień (AGP-184).

Wyrocznia: pomiar Planisty na żywym stosie 2026-11-27 (`PermissionError` dla `/root/.git`),
zachowanie sprzed `AGP-174` (`e0b2bed^:src/scanner.py:737-748`) oraz płot `docs/tasks/AGP-184.md`.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from src.adapters.scan.files import discover_repositories, git_repository_state
from src.workspace_repos import monitored_repos


def _patch_path_permission_error(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    blocked_path: Path,
) -> list[Path]:
    """Podmienia `Path.<method>`, aby dla `blocked_path` rzucało `PermissionError(EACCES)`."""
    original = getattr(Path, method)
    target = blocked_path.resolve()
    hits: list[Path] = []

    def _guarded(self: Path, *args: object, **kwargs: object) -> bool:
        if self == target:
            hits.append(self)
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return bool(original(self, *args, **kwargs))

    monkeypatch.setattr(Path, method, _guarded)
    return hits


def test_a_skips_subdir_with_permission_error_on_git_exists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`PermissionError` przy sprawdzaniu `.git` katalogu `a_locked` pomija go i wykrywa resztę."""
    a_locked = tmp_path / "a_locked"
    a_locked.mkdir()
    z_repo = tmp_path / "z_repo"
    (z_repo / ".git").mkdir(parents=True)
    nested = tmp_path / "group" / "nested"
    (nested / ".git").mkdir(parents=True)

    hits = _patch_path_permission_error(monkeypatch, "exists", a_locked / ".git")

    found = discover_repositories(tmp_path)

    assert hits == [(a_locked / ".git").resolve()]
    assert found == sorted([z_repo.resolve(), nested.resolve()])


def test_b_skips_entry_with_permission_error_on_is_dir_without_losing_siblings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`PermissionError` z `is_dir` dla `a_locked` nie gubi sąsiedniego repozytorium `z_repo`."""
    a_locked = tmp_path / "a_locked"
    a_locked.mkdir()
    z_repo = tmp_path / "z_repo"
    (z_repo / ".git").mkdir(parents=True)

    hits = _patch_path_permission_error(monkeypatch, "is_dir", a_locked)

    found = discover_repositories(tmp_path)

    assert hits == [a_locked.resolve()]
    assert found == [z_repo.resolve()]


@pytest.mark.parametrize("method", ["is_dir", "exists"])
def test_c_permission_error_on_start_dir_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str
) -> None:
    """`PermissionError` z `is_dir` albo `exists` na katalogu startowym zwraca pustą listę."""
    start = tmp_path / "locked_start"
    start.mkdir()
    blocked = start if method == "is_dir" else start / ".git"

    hits = _patch_path_permission_error(monkeypatch, method, blocked)

    assert discover_repositories(start) == []
    assert hits == [blocked.resolve()]


@pytest.mark.skipif(os.geteuid() == 0, reason="AGP-184: root omija uprawnienia chmod 000")
def test_d_chmod_000_sibling_dir_is_skipped_by_discover_and_monitored_repos(tmp_path: Path) -> None:
    """Prawdziwy katalog `chmod 000` obok repozytorium jest pomijany na ścieżce startu serwera."""
    locked = tmp_path / "a_locked"
    locked.mkdir()
    repo = tmp_path / "z_repo"
    (repo / ".git").mkdir(parents=True)
    locked.chmod(0o000)
    try:
        expected = [repo.resolve()]
        assert discover_repositories(tmp_path) == expected
        assert monitored_repos(discover=[str(tmp_path)], config={}, max_age_s=0) == expected
    finally:
        locked.chmod(0o700)


def _make_symlink_loop(base: Path) -> Path:
    """Dwa symlinki wskazujące na siebie; `resolve()` rzuca `RuntimeError` (Python 3.12)."""
    a, b = base / "loop_a", base / "loop_b"
    a.symlink_to(b)
    b.symlink_to(a)
    return a


def test_e_symlink_loop_as_search_dir_returns_empty(tmp_path: Path) -> None:
    """AGP-192 (a): pętla symlinków jako `search_dir` daje `[]` bez wyjątku."""
    assert discover_repositories(_make_symlink_loop(tmp_path)) == []


def test_f_filesystem_root_is_not_walked(monkeypatch: pytest.MonkeyPatch) -> None:
    """AGP-192 (b): `discover_repositories("/")` zwraca `[]` bez przeglądania katalogów."""
    from src.adapters.scan import files

    calls: list[Path] = []
    monkeypatch.setattr(files, "_iter_visible_dirs", lambda current: calls.append(current) or [])
    monkeypatch.setattr(files, "_walk_repositories", lambda *a, **k: calls.append(a[0]))

    assert discover_repositories("/") == []
    assert calls == []


def test_g_git_repository_state_true_false_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """AGP-192 (c): `True` dla `.git`, `False` dla braku katalogu albo `.git`, `None` przy `PermissionError`."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    plain = tmp_path / "plain"
    plain.mkdir()

    assert git_repository_state(repo) is True
    assert git_repository_state(plain) is False
    assert git_repository_state(tmp_path / "brak") is False

    _patch_path_permission_error(monkeypatch, "exists", repo / ".git")
    assert git_repository_state(repo) is None
