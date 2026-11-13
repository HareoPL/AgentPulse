"""Testy izolacji i strażnika prawdziwego Second Brain (AGP-091).

Wyrocznia: specyfikacja płotu `docs/tasks/AGP-091.md` (punkty 1–3 „Zachowania po zmianie”), testy (a)–(c).
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import sb_guard
from src.second_brain_sync import resolve_second_brain_dir

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SESSION_TIMEOUT_S = 120


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _make_repo(path: Path) -> Path:
    path.mkdir(parents=True)
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.name", "Tester")
    _git(path, "config", "user.email", "tester@example.com")
    (path / "tracked.md").write_text("pierwotna treść\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-m", "chore: init")
    return path


# (a) kontener: SECOND_BRAIN_DIR wskazuje istniejący (prawdziwy) katalog
def test_isolation_overrides_existing_second_brain_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_sb = tmp_path / "real-sb"
    real_sb.mkdir()
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(real_sb))

    isolated = sb_guard.isolate_second_brain(monkeypatch, tmp_path / "iso")

    resolved = resolve_second_brain_dir()
    assert resolved.is_dir()
    assert resolved == isolated.resolve()
    assert resolved != real_sb.resolve()


# (b) jak (a) + AGENTPULSE_WORKSPACE_ROOT/secound-brain istnieje — brak spadku na kolejny szczebel
def test_isolation_creates_dir_so_resolver_never_falls_back(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real_sb = tmp_path / "real-sb"
    real_sb.mkdir()
    workspace = tmp_path / "workspace"
    (workspace / "secound-brain").mkdir(parents=True)
    monkeypatch.setenv("SECOND_BRAIN_DIR", str(real_sb))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(workspace))

    isolated = sb_guard.isolate_second_brain(monkeypatch, tmp_path / "iso")

    resolved = resolve_second_brain_dir()
    assert resolved == isolated.resolve()
    assert resolved != (workspace / "secound-brain").resolve()
    assert resolved != real_sb.resolve()


def test_autouse_fixture_returns_existing_isolated_dir(_isolate_second_brain: Path, tmp_path: Path) -> None:
    assert _isolate_second_brain.is_dir()
    assert not _isolate_second_brain.is_relative_to(tmp_path)
    assert list(tmp_path.iterdir()) == []
    assert resolve_second_brain_dir() == _isolate_second_brain.resolve()


# (c) snapshot/diff na tymczasowym repozytorium git
def test_snapshot_and_diff_detect_untracked_and_modified(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path / "sb-repo")
    before = sb_guard.snapshot(repo)
    assert not (repo / ".git" / "index.lock").exists()

    assert sb_guard.diff(before, sb_guard.snapshot(repo)) == []

    (repo / "tracked.md").write_text("zmieniona treść\n", encoding="utf-8")
    (repo / "04_Archive").mkdir()
    (repo / "04_Archive" / "README.md").write_text("| demo_repo |\n", encoding="utf-8")
    after = sb_guard.snapshot(repo)

    changed = sb_guard.diff(before, after)
    assert any(entry.endswith("tracked.md") and entry.startswith(" M") for entry in changed)
    assert any(entry.endswith("04_Archive/README.md") and entry.startswith("??") for entry in changed)
    assert len(changed) == 2
    assert not (repo / ".git" / "index.lock").exists()


def test_start_guard_disabled_by_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _make_repo(tmp_path / "sb-repo")
    monkeypatch.setenv(sb_guard.GUARD_ENV, "0")
    assert sb_guard.start_guard(lambda: repo) is None


def test_start_guard_disabled_without_git_or_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(sb_guard.GUARD_ENV, raising=False)
    plain = tmp_path / "plain"
    plain.mkdir()
    assert sb_guard.start_guard(lambda: plain) is None
    assert sb_guard.start_guard(lambda: tmp_path / "missing") is None


def test_start_guard_takes_snapshot_of_git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(sb_guard.GUARD_ENV, raising=False)
    repo = _make_repo(tmp_path / "sb-repo")
    (repo / "dirty.md").write_text("x\n", encoding="utf-8")
    state = sb_guard.start_guard(lambda: repo)
    assert state is not None
    assert state[0] == repo
    assert state[1] == frozenset({"?? dirty.md"})


def test_finish_message_lists_paths_and_foreign_process_hint(tmp_path: Path) -> None:
    message = sb_guard.finish_message(tmp_path, ["?? 04_Archive/demo_repo/README.md"])
    assert "04_Archive/demo_repo/README.md" in message
    assert "zmiany mogły pochodzić z innego procesu (synchronizacja odbioru, commit Planisty)" in message
    assert sb_guard.GUARD_ENV in message


def _run_session(tmp_path: Path, real_sb: Path, test_body: str) -> subprocess.CompletedProcess[str]:
    """Osobny proces pytest z kopią `conftest.py` i `sb_guard.py` (haki sesji są globalne dla procesu)."""
    project = tmp_path / "session"
    project.mkdir()
    for name in ("conftest.py", "sb_guard.py"):
        shutil.copy(TESTS_DIR / name, project / name)
    (project / "test_inner.py").write_text(test_body, encoding="utf-8")
    env = {key: value for key, value in os.environ.items() if key != sb_guard.GUARD_ENV}
    env["SECOND_BRAIN_DIR"] = str(real_sb)
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), env.get("PYTHONPATH", "")])
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(project)],
        cwd=project, env=env, capture_output=True, text=True, timeout=SESSION_TIMEOUT_S, check=False,
    )


def test_session_guard_fails_session_on_leak(tmp_path: Path) -> None:
    """Haki sesji w `conftest.py`: wyciek do prawdziwego Second Brain ⇒ kod wyjścia 1 i lista ścieżek."""
    real_sb = _make_repo(tmp_path / "real-sb")
    body = (
        "from pathlib import Path\n\n"
        "def test_leak():\n"
        f"    Path({str(real_sb)!r}, 'leak.md').write_text('x', encoding='utf-8')\n"
    )

    result = _run_session(tmp_path, real_sb, body)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "1 passed" in result.stdout
    assert "?? leak.md" in result.stdout
    assert "zmiany mogły pochodzić z innego procesu" in result.stdout


def test_session_guard_passes_without_leak(tmp_path: Path) -> None:
    real_sb = _make_repo(tmp_path / "real-sb")

    result = _run_session(tmp_path, real_sb, "def test_ok():\n    assert True\n")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "sb_guard" not in result.stdout
