"""Testy odporności wykrywania repozytoriów (`src/adapters/scan/files.py`) na brak uprawnień (AGP-184).

Wyrocznia: pomiar Planisty na żywym stosie 2026-11-27 (`PermissionError` dla `/root/.git`),
zachowanie sprzed `AGP-174` (`e0b2bed^:src/scanner.py:737-748`) oraz płot `docs/tasks/AGP-184.md`.
"""
from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest

from src.adapters.scan.files import discover_repositories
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
