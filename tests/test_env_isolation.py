"""Testy bezwarunkowej izolacji środowiska runtime i pamięci cache w `tests/conftest.py` (AGP-120).

Wyrocznia: specyfikacja płotu `docs/tasks/AGP-120.md` (Wyrocznia (a)–(d)).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import sb_guard
from src import agy_trust, claude_trust, herdr_client, herdr_ops
from src.io_utils import resolve_apcfg_path

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
SESSION_TIMEOUT_S = 120


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _snapshot_tree(root: Path) -> dict[str, bytes | None]:
    """Migawka całego drzewa (ścieżki katalogów i surowa treść bajtowa wszystkich plików)."""
    snap: dict[str, bytes | None] = {}
    for entry in sorted(root.rglob("*")):
        rel = entry.relative_to(root).as_posix()
        snap[rel] = entry.read_bytes() if entry.is_file() else None
    return snap


def _make_cycle_repo(repo: Path) -> None:
    """Minimalne repozytorium git z cyklem zależności AGP-500 <-> AGP-501."""
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    tasks = repo / "docs" / "tasks"
    tasks.mkdir(parents=True)
    (tasks / "AGP-500.md").write_text(
        "# AGP-500 — Cykl A\n\n> **Wymaga:** AGP-501\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    (tasks / "AGP-501.md").write_text(
        "# AGP-501 — Cykl B\n\n> **Wymaga:** AGP-500\n\n## Dozwolone ścieżki\n- `src/`\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "chore: cycle tasks")


def _prepare_dirty_env(tmp_path: Path) -> tuple[Path, Path, Path]:
    """Buduje zanieczyszczone HOME, workspace (.apcfg + cykl) i plik gniazda Herdr."""
    dirty_home = tmp_path / "dirty-home"
    (dirty_home / ".gemini" / "antigravity-cli").mkdir(parents=True)
    (dirty_home / ".gemini" / "antigravity-cli" / "settings.json").write_text(
        json.dumps({"trustedWorkspaces": ["/dirty/repo"]}) + "\n", encoding="utf-8"
    )
    (dirty_home / ".claude.json").write_text(
        json.dumps({"projects": {"/dirty/repo": {"hasTrustDialogAccepted": True}}}) + "\n",
        encoding="utf-8",
    )
    dirty_socket = dirty_home / ".config" / "herdr" / "herdr.sock"
    dirty_socket.parent.mkdir(parents=True)
    dirty_socket.write_text("sentinel-socket\n", encoding="utf-8")

    dirty_ws = tmp_path / "dirty-ws"
    (dirty_ws / ".apcfg").mkdir(parents=True)
    ai_runtime = {"state": "pending", "active": {"tool": "claude"}, "requested": {"tool": "agy"}, "waiting_for": ["AGP-999"]}
    (dirty_ws / ".apcfg" / "ai_runtime.json").write_text(json.dumps(ai_runtime) + "\n", encoding="utf-8")
    (dirty_ws / ".apcfg" / "daemon_control.json").write_text(json.dumps({"mode": "manual"}) + "\n", encoding="utf-8")
    _make_cycle_repo(dirty_ws / "cycle_repo")
    return dirty_home, dirty_ws, dirty_socket


def _run_session(tmp_path: Path, test_body: str, extra_env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    """Osobny podproces pytest z kopią wyłącznie `conftest.py` i `sb_guard.py` (jak `test_sb_guard.py:131`)."""
    project = tmp_path / "session"
    project.mkdir()
    for name in ("conftest.py", "sb_guard.py"):
        shutil.copy(TESTS_DIR / name, project / name)
    (project / "test_inner.py").write_text(test_body, encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTEST_CURRENT_TEST"}
    env[sb_guard.GUARD_ENV] = "0"
    py_path = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = os.pathsep.join([str(REPO_ROOT), py_path]) if py_path else str(REPO_ROOT)
    env.update(extra_env)
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(project)],
        cwd=project, env=env, capture_output=True, text=True, timeout=SESSION_TIMEOUT_S, check=False,
    )


# (a) Bezpośrednia weryfikacja fixture `_isolate_runtime_env` w żywej sesji pytest
def test_autouse_fixture_isolates_paths_and_keeps_tmp_path_empty(
    _isolate_runtime_env: dict[str, Path], tmp_path: Path
) -> None:
    home = _isolate_runtime_env["home"].resolve()
    workspace = _isolate_runtime_env["workspace"].resolve()
    herdr_socket = _isolate_runtime_env["herdr_socket"]

    assert home.is_dir() and workspace.is_dir() and home != workspace
    assert not home.is_relative_to(tmp_path.resolve())
    assert not workspace.is_relative_to(tmp_path.resolve())
    assert list(tmp_path.iterdir()) == []

    assert Path.home().resolve() == home
    assert agy_trust.agy_settings_path().resolve() == (home / ".gemini" / "antigravity-cli" / "settings.json")
    assert claude_trust.claude_config_path().resolve() == (home / ".claude.json")
    assert herdr_ops.get_workspace_root() == workspace
    apcfg_control = resolve_apcfg_path(herdr_ops.get_workspace_root(), "daemon_control.json")
    assert apcfg_control.is_relative_to(workspace)
    assert Path(herdr_client.get_default_socket_path()) == herdr_socket
    assert not herdr_socket.exists()


def test_force_herdr_keeps_isolated_nonexistent_socket(
    _isolate_runtime_env: dict[str, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTPULSE_FORCE_HERDR", "1")
    client = herdr_client.HerdrClient()
    assert Path(client.config.socket_path) == _isolate_runtime_env["herdr_socket"]
    assert not Path(client.config.socket_path).exists()


_INNER_ISOLATION_TEMPLATE = """\
import subprocess
from pathlib import Path
from unittest.mock import patch
from src import agy_trust, ai_switch, claude_trust, herdr_client, herdr_ops
from src.io_utils import resolve_apcfg_path
from src.launcher import launch_agent_cli

DIRTY_HOME = Path({dirty_home!r}).resolve()
DIRTY_WS = Path({dirty_ws!r}).resolve()
DIRTY_SOCK = Path({dirty_socket!r}).resolve()


def test_paths_isolated(_isolate_runtime_env, tmp_path):
    home = _isolate_runtime_env["home"].resolve()
    ws = _isolate_runtime_env["workspace"].resolve()
    sock = _isolate_runtime_env["herdr_socket"]
    assert list(tmp_path.iterdir()) == []
    assert Path.home().resolve() == home and Path.home().resolve() != DIRTY_HOME
    assert agy_trust.agy_settings_path().resolve().is_relative_to(home)
    assert agy_trust.trusted_workspaces() == []
    assert claude_trust.claude_config_path().resolve().is_relative_to(home)
    assert not claude_trust.claude_config_path().exists()
    assert herdr_ops.get_workspace_root() == ws and herdr_ops.get_workspace_root() != DIRTY_WS
    assert resolve_apcfg_path(herdr_ops.get_workspace_root(), "daemon_control.json").is_relative_to(ws)
    assert ai_switch.launch_block_message(herdr_ops.get_workspace_root()) is None
    assert Path(herdr_client.get_default_socket_path()) == sock
    assert Path(herdr_client.get_default_socket_path()).resolve() != DIRTY_SOCK
    assert not sock.exists()


def test_launch_ignores_dirty_env(tmp_path):
    repo = tmp_path / "sample_repo"
    repo.mkdir()
    for args in (["init", "-b", "main"], ["config", "user.name", "T"], ["config", "user.email", "t@e.c"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    tasks = repo / "docs" / "tasks"
    tasks.mkdir(parents=True)
    (tasks / "AGP-500.md").write_text(
        "# AGP-500 — Clean\\n\\n> **Wymaga:** brak\\n\\n## Dozwolone ścieżki\\n- `src/`\\n", encoding="utf-8"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "chore: init"], check=True, capture_output=True)
    assert launch_agent_cli(repo, "AGP-500", dry_run=True)["status"] == "ok"
    assert launch_agent_cli(repo, "AGP-500", dry_run=True, ai_runtime_root=tmp_path)["status"] == "ok"
    with patch("src.launcher.is_tmux_available", return_value=True), \\
         patch("src.launcher.tmux_has_session", return_value=True), \\
         patch("src.launcher.tmux_open_worker_pane", return_value=True), \\
         patch("src.launcher.prepare_worktree", return_value=(repo, "feat/AGP-500-tmux")):
        res_tmux = launch_agent_cli(repo, "AGP-500", use_tmux=True, dry_run=False)
    assert res_tmux["status"] == "ok" and res_tmux["tmux_pane"] is True
    with patch("src.launcher.is_herdr_available", return_value=True), \\
         patch("src.launcher.herdr_open_worker", return_value=True), \\
         patch("src.launcher.prepare_worktree", return_value=(repo, "feat/AGP-500-herdr")):
        res_herdr = launch_agent_cli(repo, "AGP-500", dry_run=False)
    assert res_herdr["status"] == "ok" and res_herdr["herdr_pane"] is True
"""


def _inner_isolation_script(dirty_home: Path, dirty_ws: Path, dirty_socket: Path) -> str:
    return _INNER_ISOLATION_TEMPLATE.format(
        dirty_home=str(dirty_home), dirty_ws=str(dirty_ws), dirty_socket=str(dirty_socket)
    )


# (a)+(b)+(d1/d2) Podproces pytest z zanieczyszczonym HOME, workspace (.apcfg + cykl) i HERDR_SOCKET_PATH
def test_subprocess_isolates_launch_and_leaves_dirty_env_untouched(tmp_path: Path) -> None:
    dirty_home, dirty_ws, dirty_socket = _prepare_dirty_env(tmp_path)
    before_home = _snapshot_tree(dirty_home)
    before_ws = _snapshot_tree(dirty_ws)

    result = _run_session(
        tmp_path,
        _inner_isolation_script(dirty_home, dirty_ws, dirty_socket),
        {
            "HOME": str(dirty_home),
            "AGENTPULSE_WORKSPACE_ROOT": str(dirty_ws),
            "HERDR_SOCKET_PATH": str(dirty_socket),
        },
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
    assert _snapshot_tree(dirty_home) == before_home
    assert _snapshot_tree(dirty_ws) == before_ws


# (c)+(d3) Czyszczenie pamięci `workspace_repos._cache` między kolejnymi testami w sesji
def test_subprocess_clears_workspace_repos_cache_between_tests(tmp_path: Path) -> None:
    body = (
        "import time\n"
        "from pathlib import Path\n"
        "import src.workspace_repos as workspace_repos\n\n"
        "def test_01_populate_cache(tmp_path):\n"
        "    (tmp_path / 'demo_repo' / '.git').mkdir(parents=True)\n"
        "    repos = workspace_repos.workspace_monitored_repos(tmp_path)\n"
        "    assert len(repos) == 1\n"
        "    workspace_repos._cache[('sentinel', 'agp-120')] = (time.monotonic(), [tmp_path])\n"
        "    assert len(workspace_repos._cache) >= 2\n\n"
        "def test_02_cache_is_empty():\n"
        "    assert workspace_repos._cache == {}\n"
    )

    result = _run_session(tmp_path, body, {})

    assert result.returncode == 0, result.stdout + result.stderr
    assert "2 passed" in result.stdout
