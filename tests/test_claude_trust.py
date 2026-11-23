"""Testy AGP-039: zaufanie folderu `claude` dla worktree zadań (`src/claude_trust.py`).

Wyrocznia: format `~/.claude.json` zmierzony dla `claude` 2.1.318 (`projects["<ścieżka>"].hasTrustDialogAccepted`)
i katalog sesji `~/.claude/projects/<ścieżka z „/” i „.” → „-”>` — porównanie JSON przed/po na pliku w `tmp_path`,
prawdziwy git dla worktree.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest

from src.claude_trust import (
    purge_agent_sessions,
    session_dir_slug,
    sweep_orphan_trust,
    trust_supervisor_dir,
    trust_worktree,
    untrust_worktree,
)

TICKET = "AGP-777"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo_with_worktree(ws: Path) -> tuple[Path, Path]:
    repo = ws / "Repo"
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "README.md").write_text("# Repo\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: init")
    wt = ws / ".worktrees" / f"Repo-{TICKET}"
    _git(repo, "worktree", "add", "-b", f"feat/{TICKET}-x", str(wt), "main")
    return repo.resolve(), wt.resolve()


def _write_config(path: Path, projects: dict[str, Any]) -> dict[str, Any]:
    data = {"numStartups": 3, "theme": "dark", "projects": projects, "oauthAccount": {"emailAddress": "fikcyjny@example.invalid"}}
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def _trusted() -> dict[str, Any]:
    return {"allowedTools": [], "hasTrustDialogAccepted": True}


# (h) wpis dopisany tylko dla worktree zaufanego repozytorium
def test_trust_written_only_for_worktree_of_trusted_repo(tmp_path: Path) -> None:
    repo, wt = _repo_with_worktree(tmp_path / "ws")
    cfg = tmp_path / ".claude.json"
    before = _write_config(cfg, {str(repo.as_posix()): _trusted()})

    assert trust_worktree(wt, repo, TICKET, config=cfg) is True

    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after["projects"][wt.as_posix()] == {"hasTrustDialogAccepted": True}
    assert {k: v for k, v in after.items() if k != "projects"} == {k: v for k, v in before.items() if k != "projects"}
    assert after["projects"][repo.as_posix()] == before["projects"][repo.as_posix()]
    assert (tmp_path / ".claude.json.bak").is_file()


def test_trust_refused_for_untrusted_repo_and_paths_outside_worktrees(tmp_path: Path) -> None:
    repo, wt = _repo_with_worktree(tmp_path / "ws")
    cfg = tmp_path / ".claude.json"
    _write_config(cfg, {repo.as_posix(): {"hasTrustDialogAccepted": False}})
    original = cfg.read_text(encoding="utf-8")

    assert trust_worktree(wt, repo, TICKET, config=cfg) is False
    assert cfg.read_text(encoding="utf-8") == original

    _write_config(cfg, {repo.as_posix(): _trusted()})
    original = cfg.read_text(encoding="utf-8")
    outside = tmp_path / "ws" / "inny-katalog"
    outside.mkdir()
    assert trust_worktree(outside, repo, TICKET, config=cfg) is False
    assert trust_worktree(wt, repo, "AGP-778", config=cfg) is False  # nie jest worktree tego zadania
    assert cfg.read_text(encoding="utf-8") == original


# (i) untrust usuwa cały wpis i nie rusza innych kluczy
def test_untrust_removes_whole_entry_and_keeps_other_keys(tmp_path: Path) -> None:
    repo, wt = _repo_with_worktree(tmp_path / "ws")
    cfg = tmp_path / ".claude.json"
    before = _write_config(cfg, {repo.as_posix(): _trusted(), wt.as_posix(): {"hasTrustDialogAccepted": True, "history": ["x"]}})

    assert untrust_worktree(wt, config=cfg) is True

    after = json.loads(cfg.read_text(encoding="utf-8"))
    expected = json.loads(json.dumps(before))
    del expected["projects"][wt.as_posix()]
    assert after == expected
    assert untrust_worktree(wt, config=cfg) is False
    assert untrust_worktree(repo, config=cfg) is False  # korzeń repozytorium nigdy nie jest usuwany
    assert repo.as_posix() in json.loads(cfg.read_text(encoding="utf-8"))["projects"]


# (j) uszkodzony JSON ⇒ brak zapisu, ostrzeżenie
def test_corrupted_config_is_never_written(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo, wt = _repo_with_worktree(tmp_path / "ws")
    cfg = tmp_path / ".claude.json"
    broken = '{"projects": {"' + repo.as_posix() + '": {"hasTrustDialogAccepted": true}'
    cfg.write_text(broken, encoding="utf-8")

    assert trust_worktree(wt, repo, TICKET, config=cfg) is False
    assert untrust_worktree(wt, config=cfg) is False
    assert sweep_orphan_trust(config=cfg) == []

    assert cfg.read_text(encoding="utf-8") == broken
    assert not (tmp_path / ".claude.json.tmp").exists()
    assert "uszkodzony" in caplog.text


# (k) zamiatanie usuwa wpis worktree bez katalogu i zostawia wpis repozytorium
def test_sweep_removes_orphan_worktree_entries_only(tmp_path: Path) -> None:
    repo, wt = _repo_with_worktree(tmp_path / "ws")
    gone = (tmp_path / "ws" / ".worktrees" / "Repo-AGP-700").as_posix()
    elsewhere_gone = (tmp_path / "nieistniejacy-projekt").as_posix()
    cfg = tmp_path / ".claude.json"
    _write_config(cfg, {repo.as_posix(): _trusted(), wt.as_posix(): _trusted(), gone: _trusted(), elsewhere_gone: _trusted()})

    assert sweep_orphan_trust(config=cfg) == [gone]

    projects = json.loads(cfg.read_text(encoding="utf-8"))["projects"]
    assert set(projects) == {repo.as_posix(), wt.as_posix(), elsewhere_gone}


def test_session_slug_matches_claude_layout() -> None:
    assert session_dir_slug("/workspace/.worktrees/AgentPulse-AGP-039") == "-workspace--worktrees-AgentPulse-AGP-039"


def test_purge_agent_sessions_respects_retention_and_live_worktrees(tmp_path: Path) -> None:
    root = tmp_path / "ws" / ".worktrees"
    (root / "Repo-AGP-001").mkdir(parents=True)
    projects = tmp_path / "projects"
    live = projects / session_dir_slug(root / "Repo-AGP-001")
    old = projects / session_dir_slug(root / "Repo-AGP-002")
    fresh = projects / session_dir_slug(root / "Repo-AGP-003")
    repo_sessions = projects / session_dir_slug(tmp_path / "ws" / "Repo")
    for d in (live, old, fresh, repo_sessions):
        d.mkdir(parents=True)
    now = 1_000_000_000.0
    for d in (live, old, repo_sessions):
        os.utime(d, (now - 8 * 86400, now - 8 * 86400))
    os.utime(fresh, (now - 86400, now - 86400))

    assert purge_agent_sessions(root, retention_days=7, projects_dir=projects, now=now) == [old.name]
    assert purge_agent_sessions(root, retention_days=0, projects_dir=projects, now=now) == [fresh.name]
    assert live.is_dir() and repo_sessions.is_dir()


# --- AGP-123: zaufanie katalogu Zarządcy `<ws>/.apcfg/supervisor` ---
def test_agp123_trust_supervisor_dir_creates_projects_key_and_survives_sweep(tmp_path: Path) -> None:
    sup_dir = (tmp_path / "ws" / ".apcfg" / "supervisor").resolve()
    sup_dir.mkdir(parents=True)
    cfg = tmp_path / ".claude.json"
    cfg.write_text(json.dumps({"numStartups": 4, "theme": "dark"}, indent=2) + "\n", encoding="utf-8")

    assert trust_supervisor_dir(sup_dir, config=cfg) is True

    after = json.loads(cfg.read_text(encoding="utf-8"))
    assert after["numStartups"] == 4 and after["theme"] == "dark"
    assert after["projects"][sup_dir.as_posix()] == {"hasTrustDialogAccepted": True}
    assert (tmp_path / ".claude.json.bak").is_file()

    # Ponowne wywołanie (wpis już obecny) zwraca True bez nadpisywania istniejących kluczy
    after["projects"][sup_dir.as_posix()]["history"] = ["ok"]
    cfg.write_text(json.dumps(after, indent=2) + "\n", encoding="utf-8")
    assert trust_supervisor_dir(sup_dir, config=cfg) is True
    assert json.loads(cfg.read_text(encoding="utf-8"))["projects"][sup_dir.as_posix()]["history"] == ["ok"]

    # Zamiatanie sierot .worktrees/ nie usuwa wpisu Zarządcy
    assert sweep_orphan_trust(config=cfg) == []
    assert json.loads(cfg.read_text(encoding="utf-8"))["projects"][sup_dir.as_posix()]["hasTrustDialogAccepted"] is True


def test_agp123_trust_supervisor_dir_rejects_other_paths_and_missing_or_corrupt_config(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = tmp_path / ".claude.json"
    _write_config(cfg, {})
    other_dir = tmp_path / "ws" / "inny"
    other_dir.mkdir(parents=True)
    assert trust_supervisor_dir(other_dir, config=cfg) is False
    assert json.loads(cfg.read_text(encoding="utf-8"))["projects"] == {}

    sup_dir = tmp_path / "ws" / ".apcfg" / "supervisor"
    sup_dir.mkdir(parents=True)
    cfg.unlink()
    assert trust_supervisor_dir(sup_dir, config=cfg) is False
    assert not cfg.exists()

    cfg.write_text("{broken json", encoding="utf-8")
    assert trust_supervisor_dir(sup_dir, config=cfg) is False
    assert "uszkodzony" in caplog.text
