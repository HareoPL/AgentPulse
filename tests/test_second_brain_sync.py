"""Testy modułu src/second_brain_sync.py — centralny resolver ścieżki Second Brain (AGP-030).

Wyrocznia: specyfikacja z płotu docs/tasks/AGP-030.md (kolejność priorytetów, neutralizacja ścieżek
DOS na POSIX) oraz semantyka ścieżek POSIX (nazwa katalogu nie może zawierać dwukropka z prefiksu dysku).
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from src.second_brain_sync import (
    CONTAINER_SECOND_BRAIN_DIR,
    WINDOWS_SECOND_BRAIN_DIR,
    default_second_brain_dir,
    is_foreign_windows_path,
    resolve_second_brain_dir,
)

DOS_PATH = r"C:\.Code\0_AI_Workspace\secound-brain"


@pytest.mark.parametrize(
    ("raw", "platform", "expected"),
    [
        (r"C:\.Code\x", "linux", True),
        ("C:/.Code/x", "linux", True),
        ("C:", "linux", True),
        (r"workspace\secound-brain", "linux", True),
        ("/workspace/secound-brain", "linux", False),
        ("relative/dir", "linux", False),
        (r"C:\.Code\x", "win32", False),
    ],
)
def test_is_foreign_windows_path(raw: str, platform: str, expected: bool) -> None:
    assert is_foreign_windows_path(raw, platform) is expected


def test_default_dir_is_platform_specific() -> None:
    assert default_second_brain_dir("linux") == Path(CONTAINER_SECOND_BRAIN_DIR)
    assert default_second_brain_dir("win32") == Path(WINDOWS_SECOND_BRAIN_DIR)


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
    monkeypatch.chdir(tmp_path)
    # Ścieżka względna: na hoście Windows tmp_path sam ma prefiks dysku i zostałby odrzucony.
    env = {"SECOND_BRAIN_DIR": DOS_PATH, "AGENTPULSE_WORKSPACE_ROOT": "ws"}
    resolved = resolve_second_brain_dir(DOS_PATH, platform="linux", env=env)
    assert resolved == (ws / "secound-brain").resolve()
    assert ":" not in resolved.relative_to(tmp_path.resolve()).as_posix()


def test_posix_fallback_is_container_mount(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    import src.second_brain_sync as sbs

    monkeypatch.setattr(sbs, "__file__", str(tmp_path / "a" / "b" / "second_brain_sync.py"))
    resolved = resolve_second_brain_dir(platform="linux", env={"SECOND_BRAIN_DIR": DOS_PATH})
    # Szczebel `/workspace/secound-brain` lub fallback — oba to punkt montowania kontenera
    # (na hoście Windows `Path("/workspace/...")` może dostać literę dysku przy resolve()).
    assert resolved.as_posix().endswith(CONTAINER_SECOND_BRAIN_DIR)


def test_save_idea_on_posix_writes_to_resolved_dir_without_colon_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regresja AGP-030: Quick Capture w kontenerze nie tworzy katalogu `C:\\...` w cwd."""
    from src.ideas import list_ideas, save_idea

    cwd = tmp_path / "cwd"
    sb_dir = cwd / "ws" / "secound-brain"
    sb_dir.mkdir(parents=True)
    monkeypatch.chdir(cwd)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("SECOND_BRAIN_DIR", DOS_PATH)
    # Ścieżka względna: na hoście Windows tmp_path sam ma prefiks dysku i zostałby odrzucony.
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", "ws")

    saved = save_idea("DemoRepo", title="Pomysł", content="Treść pomysłu")

    inbox = sb_dir / "work" / "DemoRepo" / "inbox"
    assert Path(saved["file_path"]).resolve().parent == inbox.resolve()
    assert [i["title"] for i in list_ideas("DemoRepo")] == ["Pomysł"]
    assert [p.name for p in cwd.iterdir()] == ["ws"]
    assert not any(":" in p.name for p in tmp_path.rglob("*"))
