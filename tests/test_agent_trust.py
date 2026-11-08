"""Testy AGP-071: fasada zaufania katalogu zadania `src/agent_trust.py` dla `claude` i `agy`.

Wyrocznia: specyfikacja płotu AGP-071 (komunikat `trust_warning`, reguła sprzątania D-10) oraz formaty plików
zmierzone dla `claude` (AGP-039) i `agy` 1.5.2 (`trustedWorkspaces`). `HOME` i przestrzeń robocza leżą w `tmp_path`.
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
from pathlib import Path

import pytest

from src import agent_trust

TICKET = "AGP-777"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    home, ws = tmp_path / "home", tmp_path / "ws"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(ws.parent))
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
    agy = home / ".gemini" / "antigravity-cli" / "settings.json"
    agy.parent.mkdir(parents=True)
    return {
        "repo": repo.resolve(), "wt": wt.resolve(), "agy": agy, "claude": home / ".claude.json",
        "sessions": tmp_path.resolve() / ".apcfg" / "agent_trust" / "agy",
    }


def _trust_agy(env: dict[str, Path], trusted: list[str]) -> bytes:
    env["agy"].write_text(json.dumps({"agentMode": "auto", "trustedWorkspaces": trusted}, indent=2) + "\n", encoding="utf-8")
    return env["agy"].read_bytes()


def _trust_claude(env: dict[str, Path], root_trusted: bool) -> None:
    projects = {env["repo"].as_posix(): {"hasTrustDialogAccepted": root_trusted}}
    env["claude"].write_text(json.dumps({"projects": projects}, indent=2), encoding="utf-8")


# (a) + (c) agy: plik sesji tylko z worktree, bez ostrzeżenia
def test_a_agy_trusted_root_gives_session_file(env: dict[str, Path]) -> None:
    _trust_agy(env, [env["repo"].as_posix()])

    result = agent_trust.trust_task_dir("agy", env["wt"], env["repo"], TICKET)

    assert result.trusted is True and result.warning is None
    assert result.settings_file == env["sessions"] / f"Repo-{TICKET}.json"
    assert json.loads(result.settings_file.read_text(encoding="utf-8")) == {"trustedWorkspaces": [env["wt"].as_posix()]}


# (b) niezaufany korzeń / cudzy worktree / spoza `.worktrees/` → brak pliku, `trust_warning`, log WARNING
def test_b_agy_refusals_carry_trust_warning(env: dict[str, Path], tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="agentpulse.agent_trust")
    _trust_agy(env, ["/workspace/*"])

    untrusted = agent_trust.trust_task_dir("agy", env["wt"], env["repo"], TICKET)
    assert untrusted.settings_file is None and untrusted.trusted is False
    assert untrusted.warning == (
        f"Korzeń {env['repo'].as_posix()} nie jest zaufany w agy — agent zapyta o zaufanie folderu. "
        "Zaufaj repozytorium raz, uruchamiając agy w jego katalogu."
    )
    assert untrusted.warning in caplog.text

    _trust_agy(env, [env["repo"].as_posix()])
    outside = tmp_path / "poza"
    outside.mkdir()
    for wt, ticket in ((outside, TICKET), (env["wt"], "AGP-778")):
        refused = agent_trust.trust_task_dir("agy", wt, env["repo"], ticket)
        assert refused.settings_file is None and refused.warning and "zapyta o zaufanie" in refused.warning
    assert not env["sessions"].exists()


# tryb `sequential` na korzeniu: ostrzeżenie dla niezaufanego korzenia, brak pliku sesji
def test_sequential_root_mode_warns_without_session_file(env: dict[str, Path]) -> None:
    _trust_agy(env, [])
    assert "nie jest zaufany w agy" in (agent_trust.trust_task_dir("agy", None, env["repo"], TICKET).warning or "")
    _trust_agy(env, [env["repo"].as_posix()])
    assert agent_trust.trust_task_dir("agy", None, env["repo"], TICKET) == agent_trust.TrustResult(tool="agy", trusted=True)
    assert not env["sessions"].exists()


# (g) claude: zaufany korzeń → wpis jak w AGP-039; niezaufany → `trust_warning`, plik nietknięty
def test_g_claude_untrusted_root_warns_and_trusted_root_writes_entry(env: dict[str, Path]) -> None:
    _trust_claude(env, root_trusted=False)
    before = env["claude"].read_bytes()
    result = agent_trust.trust_task_dir("claude", env["wt"], env["repo"], TICKET)
    assert result.settings_file is None
    assert result.warning and "nie jest zaufany w claude" in result.warning
    assert env["claude"].read_bytes() == before

    _trust_claude(env, root_trusted=True)
    result = agent_trust.trust_task_dir("claude", env["wt"], env["repo"], TICKET)
    assert result == agent_trust.TrustResult(tool="claude", trusted=True)
    assert json.loads(env["claude"].read_text(encoding="utf-8"))["projects"][env["wt"].as_posix()] == {"hasTrustDialogAccepted": True}


# (d) + (e) odbiór usuwa plik sesji i wpis claude; trwały settings.json agy nietknięty bajt w bajt
def test_d_e_release_removes_traces_and_keeps_agy_settings(env: dict[str, Path]) -> None:
    before = _trust_agy(env, [env["repo"].as_posix()])
    _trust_claude(env, root_trusted=True)
    session = agent_trust.trust_task_dir("agy", env["wt"], env["repo"], TICKET).settings_file
    agent_trust.trust_task_dir("claude", env["wt"], env["repo"], TICKET)

    assert agent_trust.release_task_dir(env["wt"]) == {"claude": True, "agy": True}
    assert session is not None and not session.exists()
    assert env["wt"].as_posix() not in json.loads(env["claude"].read_text(encoding="utf-8"))["projects"]
    assert env["agy"].read_bytes() == before


# (f) + (d) zamiatanie sierot: plik sesji i wpis claude worktree bez katalogu
def test_f_sweep_orphans_removes_both_tools_traces(env: dict[str, Path]) -> None:
    before = _trust_agy(env, [env["repo"].as_posix()])
    _trust_claude(env, root_trusted=True)
    agent_trust.trust_task_dir("agy", env["wt"], env["repo"], TICKET)
    agent_trust.trust_task_dir("claude", env["wt"], env["repo"], TICKET)
    assert agent_trust.sweep_orphans() == {"claude": [], "agy": []}

    _git(env["repo"], "worktree", "remove", "--force", str(env["wt"]))
    shutil.rmtree(env["wt"], ignore_errors=True)

    assert agent_trust.sweep_orphans() == {"claude": [env["wt"].as_posix()], "agy": [f"Repo-{TICKET}.json"]}
    assert not (env["sessions"] / f"Repo-{TICKET}.json").exists()
    assert env["agy"].read_bytes() == before


def test_unknown_tool_is_noop(env: dict[str, Path]) -> None:
    assert agent_trust.trust_task_dir("inne", env["wt"], env["repo"], TICKET) == agent_trust.TrustResult(tool="inne")
