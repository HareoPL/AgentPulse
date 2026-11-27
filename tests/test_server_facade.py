"""Testy fasady `src/server.py` i podpakietu `src/api/server/` (AGP-054).

Wyrocznia: `02_Areas/Python_Web/Python_Architecture_Standards.md`, `02_Areas/Python_Web/kb_layer_packages.md`,
`02_Areas/Code_Quality/quality-limits.md` oraz płot `docs/tasks/AGP-054.md`.
"""
from __future__ import annotations

import ast
import importlib
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER_PKG_DIR = ROOT / "src" / "api" / "server"
BASELINE_PATH = ROOT / "scripts" / "hooks" / "quality-baseline.txt"

SERVER_SUBMODULES: tuple[str, ...] = (
    "src.api.server.config_routes", "src.api.server.daemon_ai_routes",
    "src.api.server.background_scanner", "src.api.server.pulse_routes",
    "src.api.server.terminal_routes", "src.api.server.task_routes",
    "src.api.server.launch_routes", "src.api.server.ideas_repos_routes",
)

MOVED_TO_SUBMODULE: dict[str, str] = {
    "DEFAULT_HOST": "src.api.server.config_routes",
    "DEFAULT_PORT": "src.api.server.config_routes",
    "DEFAULT_INTERVAL_SECONDS": "src.api.server.config_routes",
    "DEFAULT_CONFIG": "src.api.server.config_routes",
    "CONFIG_WRITABLE_KEYS": "src.api.server.config_routes",
    "REASON_INVALID_CONFIG_KEY": "src.api.server.config_routes",
    "INSTANCE_TOKEN_FILE": "src.api.server.config_routes",
    "load_config": "src.api.server.config_routes",
    "get_merged_config": "src.api.server.config_routes",
    "save_config": "src.api.server.config_routes",
    "resolve_target_repositories": "src.api.server.config_routes",
    "resolve_listen_address": "src.api.server.config_routes",
    "rescan_repo_into_db": "src.api.server.config_routes",
    "SUPERVISOR_RESET_PATH": "src.api.server.daemon_ai_routes",
    "BackgroundScanner": "src.api.server.background_scanner",
    "PIPELINE_TASK_FIELDS": "src.api.server.pulse_routes",
    "PULSE_ETAG_VOLATILE_KEYS": "src.api.server.pulse_routes",
    "compute_pulse_etag": "src.api.server.pulse_routes",
    "etag_matches": "src.api.server.pulse_routes",
    "drop_missing_repositories": "src.api.server.pulse_routes",
    "_deliver_human_answer": "src.api.server.terminal_routes",
    "SIGNOFF_GENERIC_REASON": "src.api.server.task_routes",
    "BYPASS_PERMISSIONS_MODE": "src.api.server.launch_routes",
    "REASON_INVALID_MODE": "src.api.server.launch_routes",
    "REASON_INVALID_REPO_ID": "src.api.server.ideas_repos_routes",
}

FACADE_PATCHED_AND_PUBLIC: tuple[str, ...] = (
    "PulseRequestHandler", "TaskDaemon", "create_server", "install_request_guard", "run_server",
    "herdr_supervisor", "resolve_apcfg_path", "load_or_create_token", "signoff_task",
    "launch_agent_cli", "launch_planner_cli", "scan_and_save", "scan_multiple_repositories",
    "prune_unmonitored_repositories", "compute_repo_fingerprint", "handle_websocket",
    "AiSwitchService", "get_active_agents_list", "is_herdr_available", "create_terminal_tab",
)

REMOVED_BASELINE_ENTRIES: tuple[str, ...] = (
    "src/git_ops.py::merge_backlog_contents",
    "src/herdr_agents.py::HerdrAgentChannel._poll_until",
    "src/herdr_agents.py::HerdrAgentChannel.delegate",
    "src/herdr_client.py::HerdrClient.get_terminal",
    "src/herdr_client.py::HerdrClient.send_terminal_input",
    "src/qa_supervisor.py::QASupervisor._inspect",
    "src/server.py",
    "src/server.py::PulseRequestHandler._handle_get_available_models",
    "src/server.py::PulseRequestHandler._handle_get_task",
    "src/server.py::PulseRequestHandler._handle_get_task_asset",
    "src/server.py::PulseRequestHandler._handle_launch_agent",
    "src/server.py::PulseRequestHandler._handle_launch_planner",
    "src/server.py::PulseRequestHandler._handle_pulse",
    "src/server.py::PulseRequestHandler._handle_task_signoff",
    "src/server.py::PulseRequestHandler._handle_tasks",
    "src/server.py::PulseRequestHandler._handle_terminal",
    "src/server.py::PulseRequestHandler._resolve_repo_path",
    "src/server.py::PulseRequestHandler.do_POST",
    "src/server.py::drop_missing_repositories",
)


def _imported_src_modules(path: Path) -> set[str]:
    """Zwraca moduły `src.*` importowane w pliku na poziomie modułu i wewnątrz funkcji."""
    found: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(a.name for a in node.names if a.name.startswith("src."))
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "src":
                found.update(f"src.{a.name}" for a in node.names)
            elif node.module.startswith("src."):
                found.add(node.module)
    return found


@pytest.mark.parametrize(("name", "target_mod"), sorted(MOVED_TO_SUBMODULE.items()))
def test_facade_reexports_match_target_module_object(name: str, target_mod: str) -> None:
    import src.server as srv

    mod = importlib.import_module(target_mod)
    assert hasattr(srv, name), f"src.server nie re-eksportuje {name}"
    assert getattr(srv, name) is getattr(mod, name), f"src.server.{name} != {target_mod}.{name}"


@pytest.mark.parametrize("name", FACADE_PATCHED_AND_PUBLIC)
def test_facade_exposes_public_and_patched_names(name: str) -> None:
    import src.server as srv

    assert hasattr(srv, name), f"Brak symbolu {name} na module src.server"


def test_handler_methods_and_handle_terminal_monkeypatch_intercepts_get_and_post(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.server import PulseRequestHandler, create_server

    for method_name in ("_handle_terminal", "do_POST", "do_DELETE", "_rescan_repo_now"):
        assert callable(getattr(PulseRequestHandler, method_name, None)), method_name

    seen: list[tuple[str, str]] = []

    def guarded_terminal(self: PulseRequestHandler, method: str, parsed_path: str) -> bool:
        seen.append((method, parsed_path))
        self._send_json(403, {"status": "error", "message": "intercepted"})
        return True

    monkeypatch.setattr(PulseRequestHandler, "_handle_terminal", guarded_terminal)
    server = create_server("127.0.0.1", 0, repo_root=tmp_path, web_dir=tmp_path / "web")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        port = server.server_address[1]
        for method, path in (("GET", "/api/terminal/status"), ("POST", "/api/terminal/layout")):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{path}",
                data=b"{}" if method == "POST" else None,
                headers={"Content-Type": "application/json"} if method == "POST" else {},
                method=method,
            )
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(req, timeout=5)
            assert exc.value.code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2.0)

    assert seen == [("GET", "/api/terminal/status"), ("POST", "/api/terminal/layout")]


@pytest.mark.parametrize("module_name", ("src.server", *SERVER_SUBMODULES))
def test_server_and_submodules_import_cleanly_in_fresh_subprocess(module_name: str) -> None:
    res = subprocess.run(
        [sys.executable, "-c", f"import {module_name}"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=60, check=False,
    )
    assert res.returncode == 0, res.stderr


def test_submodules_are_acyclic_no_facade_import_no_popen_and_within_limits() -> None:
    sub_paths = sorted(p for p in SERVER_PKG_DIR.glob("*.py") if p.name != "__init__.py")
    assert len(sub_paths) <= 8, f"Przekroczono limit 8 modułów w src/api/server/: {len(sub_paths)}"

    graph: dict[str, set[str]] = {}
    for path in sub_paths:
        text = path.read_text(encoding="utf-8")
        assert len(text.splitlines()) <= 400, f"{path.name} przekracza 400 linii"
        assert "subprocess.Popen" not in text, f"Zakazane subprocess.Popen w {path.name}"
        imported = _imported_src_modules(path)
        assert "src.server" not in imported, f"{path.name} importuje fasadę src.server"
        graph[f"src.api.server.{path.stem}"] = imported & set(SERVER_SUBMODULES)

    server_lines = len((ROOT / "src" / "server.py").read_text(encoding="utf-8").splitlines())
    assert server_lines <= 400, f"src/server.py ma {server_lines} linii (limit 400)"

    visiting: set[str] = set()
    done: set[str] = set()

    def visit(node: str) -> None:
        assert node not in visiting, f"Cykl importów w src/api/server/: {node}"
        if node in done:
            return
        visiting.add(node)
        for dep in graph.get(node, ()):
            visit(dep)
        visiting.discard(node)
        done.add(node)

    for mod in graph:
        visit(mod)


def test_quality_baseline_cleaned_of_stale_and_decomposed_entries() -> None:
    entries = {
        line.strip() for line in BASELINE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    remaining = [entry for entry in REMOVED_BASELINE_ENTRIES if entry in entries]
    assert remaining == [], f"W quality-baseline.txt pozostały usunięte wpisy: {remaining}"
    assert len(entries) <= 238, f"Oczekiwano ≤ 238 pozycji w quality-baseline.txt, jest {len(entries)}"
