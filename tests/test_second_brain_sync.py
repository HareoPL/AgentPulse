"""Testy modułu src/second_brain_sync.py — centralny resolver ścieżki Second Brain (AGP-030, AGP-075).

Wyrocznia: specyfikacja z płotu docs/tasks/AGP-030.md i docs/tasks/AGP-075.md (kolejność priorytetów,
odrzucanie ścieżek DOS na POSIX) oraz semantyka ścieżek POSIX (nazwa katalogu nie może zawierać
dwukropka z prefiksu dysku).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src.second_brain_sync import (
    CONTAINER_SECOND_BRAIN_DIR,
    default_second_brain_dir,
    is_dos_path,
    resolve_second_brain_dir,
)

DOS_PATH = r"C:\.Code\0_AI_Workspace\secound-brain"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (r"C:\.Code\x", True),
        ("C:/.Code/x", True),
        ("C:", True),
        (r"workspace\secound-brain", True),
        ("/workspace/secound-brain", False),
        ("relative/dir", False),
    ],
)
def test_is_dos_path(raw: str, expected: bool) -> None:
    assert is_dos_path(raw) is expected


def test_default_dir_is_container_mount() -> None:
    assert default_second_brain_dir() == Path(CONTAINER_SECOND_BRAIN_DIR)
    assert default_second_brain_dir() == Path("/workspace/secound-brain")


def test_explicit_path_wins_even_if_missing(tmp_path: Path) -> None:
    missing = tmp_path / "izolowany-sb"
    env = {"SECOND_BRAIN_DIR": str(tmp_path)}
    assert resolve_second_brain_dir(missing, env=env) == missing.resolve()


def test_env_second_brain_dir_before_workspace_root(tmp_path: Path) -> None:
    sb_env = tmp_path / "sb-env"
    sb_env.mkdir()
    ws = tmp_path / "ws"
    (ws / "secound-brain").mkdir(parents=True)
    env = {"SECOND_BRAIN_DIR": str(sb_env), "AGENTPULSE_WORKSPACE_ROOT": str(ws)}
    assert resolve_second_brain_dir(env=env) == sb_env.resolve()


def test_workspace_root_used_when_env_dir_missing(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    (ws / "secound-brain").mkdir(parents=True)
    env = {"SECOND_BRAIN_DIR": str(tmp_path / "nie-istnieje"), "AGENTPULSE_WORKSPACE_ROOT": str(ws)}
    assert resolve_second_brain_dir(env=env) == (ws / "secound-brain").resolve()


def test_posix_rejects_dos_paths_on_every_level(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = tmp_path / "ws"
    (ws / "secound-brain").mkdir(parents=True)
    # Katalog-pułapka `C:/x` w cwd: gdyby kandydat SECOND_BRAIN_DIR ominął `_sanitize`, `is_dir()` byłoby True.
    (tmp_path / "C:" / "x").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)

    env = {"SECOND_BRAIN_DIR": "C:/x", "AGENTPULSE_WORKSPACE_ROOT": str(ws)}
    resolved_custom = resolve_second_brain_dir(custom_path=r"C:\.Code\x", env=env)
    assert resolved_custom == (ws / "secound-brain").resolve()
    assert "C:" not in resolved_custom.as_posix()

    resolved_env = resolve_second_brain_dir(env=env)
    assert resolved_env == (ws / "secound-brain").resolve()
    assert "C:" not in resolved_env.as_posix()


def test_posix_fallback_is_container_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    import src.second_brain_sync as sbs

    monkeypatch.setattr(sbs, "__file__", str(tmp_path / "a" / "b" / "second_brain_sync.py"))
    resolved = resolve_second_brain_dir(env={"SECOND_BRAIN_DIR": DOS_PATH})
    assert resolved == Path(CONTAINER_SECOND_BRAIN_DIR)


def test_save_idea_on_posix_writes_to_resolved_dir_without_colon_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regresja AGP-030: Quick Capture w kontenerze nie tworzy katalogu `C:\\...` w cwd."""
    from src.ideas import list_ideas, save_idea

    cwd = tmp_path / "cwd"
    sb_dir = cwd / "ws" / "secound-brain"
    sb_dir.mkdir(parents=True)
    monkeypatch.chdir(cwd)
    monkeypatch.setenv("SECOND_BRAIN_DIR", DOS_PATH)
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", "ws")

    saved = save_idea("DemoRepo", title="Pomysł", content="Treść pomysłu")

    inbox = sb_dir / "work" / "DemoRepo" / "inbox"
    assert Path(saved["file_path"]).resolve().parent == inbox.resolve()
    assert [i["title"] for i in list_ideas("DemoRepo")] == ["Pomysł"]
    assert [p.name for p in cwd.iterdir()] == ["ws"]
    assert not any(":" in p.name for p in tmp_path.rglob("*"))
