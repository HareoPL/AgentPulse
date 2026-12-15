"""Wspólne fixture testów AgentPulse.

Strażnik terminala (AGP-033): żaden test nie może otworzyć prawdziwego terminala ani
procesu `agy` / `claude` / `herdr`. Podmieniany jest wyłącznie `subprocess` widziany przez
moduły `GUARDED_MODULES` (dynamiczny shim modułu) — git, `subprocess.run` i sesje PTY zwykłej
powłoki działają naprawdę. Wyłącznik: `AGENTPULSE_ALLOW_REAL_TERMINAL=1`.
Po dekompozycji AGP-040 lista obejmuje fasady i każdy moduł `src/`, który importuje `subprocess`
po wydzieleniu z `terminal_bridge` / `launcher` (test statyczny w `tests/test_terminal_guard.py`).
"""
from __future__ import annotations

import os
import re
import shlex
import subprocess
import sys
import types
import urllib.parse
import urllib.request
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any

import pytest

# `tests/` nie jest pakietem (brak `__init__.py`): moduły pomocnicze importujemy przez sys.path.
_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

import sb_guard  # noqa: E402 — wymaga wpisu `tests/` w sys.path powyżej

ALLOW_ENV = "AGENTPULSE_ALLOW_REAL_TERMINAL"
GUARDED_MODULES: tuple[str, ...] = (
    "src.launcher",
    "src.terminal_bridge",
    "src.herdr_ops",
    "src.herdr_layout",
    "src.herdr_supervisor",
    "src.herdr_workers",
    "src.herder_tui",
    "src.model_catalog",
    "src.planner_launch",
    "src.pty_ws",
    "src.tmux_ops",
)
BLOCKED_PROGRAMS: frozenset[str] = frozenset({"wt", "agy", "claude", "herdr", "hc"})
SHELL_PROGRAMS: frozenset[str] = frozenset({"bash", "sh", "zsh", "dash"})
_AGENT_IN_COMMAND = re.compile(r"(?<![\w.-])(agy|claude)(?![\w-])", re.IGNORECASE)
_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".ps1")


def _argv(cmd: Any) -> list[str]:
    if isinstance(cmd, (str, bytes)):
        text = cmd.decode() if isinstance(cmd, bytes) else cmd
        try:
            return shlex.split(text, posix=False)
        except ValueError:
            return text.split()
    return [os.fspath(c) if not isinstance(c, str) else c for c in cmd]


def _program_name(arg0: str) -> str:
    name = Path(arg0.strip('"\'')).name.lower()
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def is_blocked_command(cmd: Any) -> bool:
    """True dla `wt`/`agy`/`claude`/`herdr`/`hc` oraz powłoki, której polecenie uruchamia `agy`/`claude`."""
    argv = _argv(cmd)
    if not argv:
        return False
    program = _program_name(argv[0])
    if program in BLOCKED_PROGRAMS:
        return True
    shells = SHELL_PROGRAMS | {_program_name(os.environ.get("SHELL", ""))} - {""}
    return program in shells and any(_AGENT_IN_COMMAND.search(a) for a in argv[1:])


class FakeTerminalProcess:
    """Atrapa procesu terminala: udaje działający proces, który nigdy się nie kończy."""

    pid = 0
    returncode = None
    stdin = stdout = stderr = None

    def __init__(self, cmd: list[str]) -> None:
        self.args = cmd

    def poll(self) -> None:
        return None

    def wait(self, timeout: float | None = None) -> int:
        raise subprocess.TimeoutExpired(cmd=self.args, timeout=timeout or 0)

    def communicate(self, *args: Any, **kwargs: Any) -> tuple[None, None]:
        return None, None

    def terminate(self) -> None:
        return None

    kill = terminate


class _SubprocessShim(types.ModuleType):
    """Przekazuje dynamicznie wszystkie atrybuty `subprocess` (także mocki testów), poza Popen."""

    def __init__(self, guarded_popen: Callable[..., Any]) -> None:
        super().__init__("subprocess_terminal_guard")
        self._guarded_popen = guarded_popen

    def __getattr__(self, name: str) -> Any:
        return self._guarded_popen if name == "Popen" else getattr(subprocess, name)


def install_terminal_guard(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Instaluje strażnika w modułach `GUARDED_MODULES`; zwraca listę przechwyconych poleceń.

    Przy `AGENTPULSE_ALLOW_REAL_TERMINAL=1` nic nie podmienia (lista zostaje pusta).
    """
    spawned: list[list[str]] = []
    if os.environ.get(ALLOW_ENV) == "1":
        return spawned

    import importlib

    real_popen = subprocess.Popen

    def guarded_popen(cmd: Any, *args: Any, **kwargs: Any) -> Any:
        current = subprocess.Popen
        if current is not real_popen:  # test sam zamockował Popen — oddajemy mu wywołanie bez zmian
            return current(cmd, *args, **kwargs)
        if is_blocked_command(cmd):
            argv = _argv(cmd)
            spawned.append(argv)
            return FakeTerminalProcess(argv)
        return real_popen(cmd, *args, **kwargs)

    shim = _SubprocessShim(guarded_popen)
    for mod_name in GUARDED_MODULES:
        monkeypatch.setattr(importlib.import_module(mod_name), "subprocess", shim)
    return spawned


@pytest.fixture(autouse=True)
def _no_real_terminal_spawn(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """Autouse dla każdego testu w `tests/`: blokuje prawdziwe okna terminala i procesy agentów."""
    return install_terminal_guard(monkeypatch)


@pytest.fixture(autouse=True)
def _reset_herdr_server_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """AGP-141: izoluje okno przerwy startu serwera Herdr między testami."""
    import src.herdr_supervisor

    monkeypatch.setattr(src.herdr_supervisor, "_HERDR_SERVER_FAILED_AT", [])


@pytest.fixture(autouse=True)
def _no_real_supervisor_workspace_prepare(monkeypatch: pytest.MonkeyPatch) -> None:
    """AGP-123: izoluje zapis `<ws>/.apcfg/supervisor` i `$HOME/.claude.json` w testach poza dedykowanymi."""
    import src.herdr_supervisor

    monkeypatch.setattr(src.herdr_supervisor, "prepare_supervisor_workspace", lambda *a, **k: True)


# AGP-104 (D-19): stały sekret instancji serwerów testowych — fikcyjny, nigdy nie trafia do `.apcfg`.
TEST_INSTANCE_TOKEN = "agentpulse-test-token-fikcyjny-AGP-104"
LOCAL_TEST_HOSTS: frozenset[str] = frozenset({"127.0.0.1", "localhost"})


class LocalBearerHandler(urllib.request.BaseHandler):
    """Dokłada `Authorization: Bearer <token testowy>` wyłącznie do żądań na `127.0.0.1` / `localhost`."""

    def http_request(self, req: urllib.request.Request) -> urllib.request.Request:
        host = urllib.parse.urlsplit(req.full_url).hostname
        if host in LOCAL_TEST_HOSTS and not req.has_header("Authorization"):
            req.add_unredirected_header("Authorization", f"Bearer {TEST_INSTANCE_TOKEN}")
        return req

    https_request = http_request


@pytest.fixture(autouse=True)
def _test_instance_session(monkeypatch: pytest.MonkeyPatch) -> Generator[str, None, None]:
    """AGP-104: serwer testowy dostaje stały sekret, a `urlopen` testów — nagłówek `Authorization: Bearer`."""
    import src.server

    monkeypatch.setattr(src.server, "load_or_create_token", lambda path: TEST_INSTANCE_TOKEN)
    urllib.request.install_opener(urllib.request.build_opener(LocalBearerHandler()))
    try:
        yield TEST_INSTANCE_TOKEN
    finally:
        urllib.request.install_opener(None)


@pytest.fixture(autouse=True)
def _isolate_second_brain(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """AGP-073/AGP-091: bezwarunkowa izolacja SECOND_BRAIN_DIR na istniejący katalog.

    Katalog powstaje poza `tmp_path` testu, żeby izolacja nie zmieniała jego zawartości.
    """
    return sb_guard.isolate_second_brain(monkeypatch, tmp_path_factory.mktemp("sb-iso"))


@pytest.fixture(autouse=True)
def _isolate_runtime_env(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    """AGP-120: bezwarunkowa izolacja HOME, przestrzeni roboczej i gniazda Herdr.

    Katalogi powstają poza `tmp_path` testu, żeby izolacja nie zmieniała jego zawartości.
    """
    home = tmp_path_factory.mktemp("home-iso")
    workspace = tmp_path_factory.mktemp("ws-iso")
    herdr_socket = home / ".config" / "herdr" / "herdr.sock"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("AGENTPULSE_WORKSPACE_ROOT", str(workspace))
    monkeypatch.setenv("HERDR_SOCKET_PATH", str(herdr_socket))
    return {"home": home, "workspace": workspace, "herdr_socket": herdr_socket}


@pytest.fixture(autouse=True)
def _isolate_runtime_guard_tmp(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> Path:
    """AGP-201: domyślny katalog Strażnika wskazuje katalog izolacji, nie żywy `/tmp` kontenera.

    Jeden katalog na sesję, poza `tmp_path` testu; jawne `RuntimeGuardDeps.tmp_dir` nadal wygrywa.
    """
    import src.api.runtime_guard as runtime_guard

    iso = tmp_path_factory.getbasetemp() / "guard-tmp-iso"
    iso.mkdir(exist_ok=True)
    monkeypatch.setattr(runtime_guard, "default_tmp_dir", lambda: iso)
    return iso


@pytest.fixture(autouse=True)
def _isolate_review_store(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """AGP-180: magazyn zdarzeń Zarządcy na pliku poza katalogiem roboczym — żaden test nie otwiera `./agentpulse.db`.

    Baza otwiera się leniwie, więc testy, które magazynu nie dotykają, nie tworzą pliku.
    """
    from src.adapters import review_store

    path = tmp_path_factory.mktemp("review-store-iso") / "agentpulse.db"
    review_store.reset_review_store(path)
    return path


@pytest.fixture(autouse=True)
def _isolate_escalation_store(tmp_path_factory: pytest.TempPathFactory) -> Path:
    from src.adapters import escalation_store

    path = tmp_path_factory.mktemp("escalation-store-iso") / "agentpulse.db"
    escalation_store.reset_escalation_store(path)
    return path


@pytest.fixture(autouse=True)
def _reset_merge_gate_service() -> Generator[None, None, None]:
    """AGP-111: odpina serwis bramki scalenia między testami."""
    from src.api.merge_gate.service import reset_merge_gate_service

    reset_merge_gate_service()
    try:
        yield
    finally:
        reset_merge_gate_service()


@pytest.fixture(autouse=True)
def _clear_workspace_repos_cache() -> Generator[None, None, None]:
    """AGP-120: czyści 5-sekundową pamięć `workspace_repos._cache` przed i po każdym teście."""
    import src.workspace_repos as workspace_repos

    workspace_repos.clear_cache()
    try:
        yield
    finally:
        workspace_repos.clear_cache()


_SB_GUARD_KEY = pytest.StashKey[tuple[Path, frozenset[str]] | None]()


def _is_controller(config: pytest.Config) -> bool:
    """Przy pytest-xdist haki strażnika działają tylko w procesie kontrolnym."""
    return not hasattr(config, "workerinput")


def pytest_sessionstart(session: pytest.Session) -> None:
    """AGP-091: migawka prawdziwego Second Brain z pierwotnego środowiska procesu (przed fixture)."""
    if not _is_controller(session.config):
        return
    from src.second_brain_sync import resolve_second_brain_dir

    session.config.stash[_SB_GUARD_KEY] = sb_guard.start_guard(resolve_second_brain_dir)


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """AGP-091: sesja czerwona, gdy testy zmieniły `git status` prawdziwego Second Brain."""
    if not _is_controller(session.config):
        return
    state = session.config.stash.get(_SB_GUARD_KEY, None)
    if state is None:
        return
    real_sb, before = state
    changed = sb_guard.diff(before, sb_guard.snapshot(real_sb))
    if not changed:
        return
    message = sb_guard.finish_message(real_sb, changed)
    sb_guard.logger.error("%s", message)
    # Logger pytesta połyka logi poza fazą testu, więc komunikat idzie też do raportu terminala.
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None:
        reporter.write_line(message, red=True, bold=True)
    session.exitstatus = 1
