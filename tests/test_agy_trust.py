"""Testy AGP-071: zaufanie folderu `agy` przez plik ustawień sesji `--settings` (`src/agy_trust.py`).

Wyrocznia: `agy --help` 1.5.2 (`--settings` — „Settings for this session only, never saved”) i pomiar w Docker
Appliance 2026-11-08 (lista sesji zastępuje zapisaną, dopasowanie wyłącznie dokładnej ścieżki).
Trwały `settings.json` i katalog sesji leżą w `tmp_path`; worktree tworzy prawdziwy git.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from src import agy_trust
from src.agent_command import AgentCommandBuilder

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


def _settings(path: Path, trusted: list[str]) -> bytes:
    data = {"agentMode": "accept-edits", "toolPermission": "always-proceed", "trustedWorkspaces": trusted}
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path.read_bytes()


@pytest.fixture
def env(tmp_path: Path) -> dict[str, Path]:
    repo, wt = _repo_with_worktree(tmp_path / "ws")
    return {"repo": repo, "wt": wt, "settings": tmp_path / "settings.json", "sessions": tmp_path / "sessions"}


# (a) plik sesji tylko dla worktree zadania z zaufanym korzeniem; zawiera wyłącznie ten worktree
def test_a_session_file_contains_only_task_worktree(env: dict[str, Path]) -> None:
    _settings(env["settings"], ["/workspace/*", env["repo"].as_posix()])

    path = agy_trust.write_session_settings(env["wt"], env["repo"], TICKET, settings=env["settings"], session_dir=env["sessions"])

    assert path == env["sessions"] / f"Repo-{TICKET}.json"
    assert json.loads(path.read_text(encoding="utf-8")) == {"trustedWorkspaces": [env["wt"].as_posix()]}
    assert [p.name for p in env["sessions"].iterdir()] == [f"Repo-{TICKET}.json"]  # brak pozostałości `.tmp`


# (b) odmowa: ścieżka spoza `.worktrees/`, cudzy worktree, niezaufany korzeń (wzorzec `*` nie obejmuje korzenia)
def test_b_refusals_write_nothing(env: dict[str, Path], tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    _settings(env["settings"], [env["repo"].as_posix()])
    outside = tmp_path / "ws" / "inny-katalog"
    outside.mkdir()
    kw = {"settings": env["settings"], "session_dir": env["sessions"]}

    assert agy_trust.write_session_settings(outside, env["repo"], TICKET, **kw) is None
    assert agy_trust.write_session_settings(env["wt"], env["repo"], "AGP-778", **kw) is None

    _settings(env["settings"], [f"{env['repo'].parent.as_posix()}/*", f"{env['repo'].as_posix()}/sub"])
    assert agy_trust.write_session_settings(env["wt"], env["repo"], TICKET, **kw) is None

    assert not env["sessions"].exists()
    assert "nie jest zaufany w agy" in caplog.text


def test_root_trust_is_exact_path_match(env: dict[str, Path]) -> None:
    _settings(env["settings"], ["/workspace/*", env["repo"].as_posix() + "/"])
    assert agy_trust.is_root_trusted(env["repo"], env["settings"]) is True
    assert agy_trust.is_root_trusted(env["wt"], env["settings"]) is False
    env["settings"].write_text("{uszkodzony", encoding="utf-8")
    assert agy_trust.is_root_trusted(env["repo"], env["settings"]) is False


# (c) `--settings <plik>` tylko dla agy; claude bez zmian; ścieżka ze spacją pominięta
def test_c_settings_flag_only_for_agy(tmp_path: Path) -> None:
    session = "/workspace/.apcfg/agent_trust/agy/Repo-AGP-777.json"
    agy_cmd = AgentCommandBuilder("agy").with_mode("auto").with_settings_file(session).build_worker_cli_command()
    claude = AgentCommandBuilder("claude").with_mode("auto")

    assert agy_cmd == f"agy --mode auto --settings {session}"
    assert claude.with_settings_file(session).build_worker_cli_command() == AgentCommandBuilder("claude").with_mode("auto").build_worker_cli_command()
    assert "--settings" not in AgentCommandBuilder("agy").with_settings_file("/x y/s.json").build_flags()
    assert "--settings" not in AgentCommandBuilder("agy").with_settings_file('/x/"s".json').build_flags()
    posix = AgentCommandBuilder("agy").with_settings_file(session).build_posix_shell_command(tmp_path)
    assert posix[-1].endswith(f"agy --settings {session}")


# (d) trwały settings.json nietknięty bajt w bajt po zapisie, usunięciu i zamiataniu
def test_d_persistent_settings_untouched(env: dict[str, Path]) -> None:
    before = _settings(env["settings"], [env["repo"].as_posix()])
    kw = {"session_dir": env["sessions"]}

    assert agy_trust.write_session_settings(env["wt"], env["repo"], TICKET, settings=env["settings"], **kw) is not None
    assert agy_trust.remove_session_settings(env["wt"], **kw) is True
    assert agy_trust.sweep_orphan_sessions(**kw) == []

    assert env["settings"].read_bytes() == before
    assert {p.name for p in env["settings"].parent.iterdir()} == {"settings.json", "sessions", "ws"}


# (e) usunięcie pliku sesji; korzeń i ścieżki spoza `.worktrees/` nigdy nie są dotykane
def test_e_remove_session_file(env: dict[str, Path]) -> None:
    _settings(env["settings"], [env["repo"].as_posix()])
    kw = {"session_dir": env["sessions"]}
    path = agy_trust.write_session_settings(env["wt"], env["repo"], TICKET, settings=env["settings"], **kw)

    assert agy_trust.remove_session_settings(env["repo"], **kw) is False
    assert path is not None and path.is_file()
    assert agy_trust.remove_session_settings(env["wt"], **kw) is True
    assert not path.exists()
    assert agy_trust.remove_session_settings(env["wt"], **kw) is False


# (f) zamiatanie sierot usuwa pliki sesji bez worktree, zostawia żywe
def test_f_sweep_removes_orphan_session_files(env: dict[str, Path]) -> None:
    _settings(env["settings"], [env["repo"].as_posix()])
    sessions = env["sessions"]
    alive = agy_trust.write_session_settings(env["wt"], env["repo"], TICKET, settings=env["settings"], session_dir=sessions)
    gone = sessions / "Repo-AGP-700.json"
    gone.write_text(json.dumps({"trustedWorkspaces": [(env["wt"].parent / "Repo-AGP-700").as_posix()]}), encoding="utf-8")
    broken = sessions / "Repo-AGP-701.json"
    broken.write_text("{", encoding="utf-8")

    assert agy_trust.sweep_orphan_sessions(session_dir=sessions) == ["Repo-AGP-700.json", "Repo-AGP-701.json"]
    assert not gone.exists() and not broken.exists()
    assert alive is not None and alive.is_file()
    assert agy_trust.sweep_orphan_sessions(session_dir=sessions / "brak-katalogu") == []


def test_unsafe_session_dir_is_refused(env: dict[str, Path], tmp_path: Path) -> None:
    _settings(env["settings"], [env["repo"].as_posix()])
    spaced = tmp_path / "z spacją"
    assert agy_trust.write_session_settings(env["wt"], env["repo"], TICKET, settings=env["settings"], session_dir=spaced) is None
    assert not spaced.exists()


def test_default_session_dir_under_workspace_apcfg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(tmp_path))
    assert agy_trust.session_settings_dir() == tmp_path.resolve() / ".apcfg" / "agent_trust" / "agy"
    monkeypatch.setenv("HOME", str(tmp_path))
    assert agy_trust.agy_settings_path() == tmp_path / ".gemini" / "antigravity-cli" / "settings.json"
