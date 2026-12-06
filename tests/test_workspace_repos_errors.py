"""Testy AGP-192: wadliwy wpis wykrywania jest pomijany z jednym ostrzeżeniem, bez przerwania listy i bez skanu `/`.

Wyrocznia: płot `docs/tasks/AGP-192.md` (pkt 1–2 „Zachowania po zmianie”), incydenty 2026-11-28 i 2026-11-30;
oczekiwane ścieżki zapisane jawnie, niezależnie od kodu. Testy nie zależą od UID (błędy wstrzykiwane przez `monkeypatch`).
"""
from __future__ import annotations

import errno
import logging
from pathlib import Path

import pytest

from src import workspace_repos
from src.workspace_repos import monitored_repos, profile_project_name


@pytest.fixture(autouse=True)
def fresh_state(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(workspace_repos, "_logged_warnings", set())
    workspace_repos.clear_cache()
    yield
    workspace_repos.clear_cache()


def _repo(path: Path) -> Path:
    (path / ".git").mkdir(parents=True)
    return path.resolve()


def _symlink_loop(base: Path) -> Path:
    a, b = base / "loop_a", base / "loop_b"
    a.symlink_to(b)
    b.symlink_to(a)
    return a


def _messages(caplog: pytest.LogCaptureFixture, fragment: str) -> list[str]:
    return [r.getMessage() for r in caplog.records if fragment in r.getMessage()]


def test_d_permission_error_on_git_of_one_repositories_entry_keeps_the_other(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    locked = tmp_path / "locked"
    (locked / ".git").mkdir(parents=True)
    good = _repo(tmp_path / "good")
    original = Path.exists
    blocked = (locked / ".git").resolve()

    def _exists(self: Path, *args: object, **kwargs: object) -> bool:
        if self == blocked:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", _exists)

    result = monitored_repos(config={"repositories": [str(locked), str(good)]}, max_age_s=0)

    assert result == [good]


@pytest.mark.parametrize("source", ["repos", "repositories", "discover_directories"])
def test_e_symlink_loop_entry_is_skipped_in_every_source(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, source: str
) -> None:
    ws = tmp_path / "ws"
    good = _repo(ws / "good")
    loop = _symlink_loop(tmp_path)
    kwargs: dict[str, object] = {"config": {}, "max_age_s": 0}
    if source == "repos":
        kwargs["repos"] = [str(loop), str(good)]
    elif source == "repositories":
        kwargs["config"] = {"repositories": [str(loop), str(good)]}
    else:
        kwargs["config"] = {"discover_directories": [str(loop), str(ws)]}

    with caplog.at_level(logging.WARNING):
        result = monitored_repos(**kwargs)

    assert result == [good]
    assert len(_messages(caplog, str(loop))) == 1


def test_f_root_entry_and_bad_entries_warn_once_per_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    loop = _symlink_loop(tmp_path)
    monkeypatch.chdir("/")
    config = {"repositories": [".", str(loop)], "discover_directories": ["../"]}

    with caplog.at_level(logging.WARNING):
        results = [monitored_repos(config=config, default_root=Path("/"), max_age_s=0) for _ in range(3)]

    assert results == [[], [], []]
    assert len(_messages(caplog, "katalogu głównym")) == 1
    assert len(_messages(caplog, "Pominięto wpis repositories '.'")) == 1
    assert len(_messages(caplog, f"'{loop}'")) == 1


def test_g_permission_error_on_profile_is_file_returns_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _repo(tmp_path / "repo")
    profile = repo / workspace_repos.PROFILE_RELATIVE_PATH
    profile.parent.mkdir(parents=True)
    profile.write_text("| ⛔ Nazwa projektu | repo |\n", encoding="utf-8")
    original = Path.is_file

    def _is_file(self: Path, *args: object, **kwargs: object) -> bool:
        if self == profile:
            raise PermissionError(errno.EACCES, "Permission denied", str(self))
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "is_file", _is_file)

    assert profile_project_name(repo) is None
