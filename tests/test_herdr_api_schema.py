"""Testy AGP-106: metody API Herdr wołane z `src/` istnieją w API przypiętej wersji Herdr (kontrakt zewnętrzny).

Wyrocznia: migawka `herdr api schema --json` z Herdr przypiętego w `docker/appliance.Dockerfile` (`HERDR_VERSION`,
plik binarny o sumie `HERDR_SHA256`), zapisana bez zmian w `tests/snapshots/`; specyfikacja płotu
`docs/tasks/AGP-106.md` (punkt 4). Nazwy metod z `src/*.py` czytane przez `ast` — bez importu modułów.
Gdy `herdr` jest na `PATH` (kontener `appliance`), migawka jest porównywana z żywym Herdr.
"""
from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
SNAPSHOT_DIR = REPO_ROOT / "tests" / "snapshots"
APPLIANCE_DOCKERFILE = REPO_ROOT / "docker" / "appliance.Dockerfile"
SNAPSHOT_GLOB = "herdr-api-schema-*.json"
EXPECTED_PROTOCOL = 22
SOCKET_CALL = "send_socket_request"
QA_HANDOFF = "qa_handoff.py"
QA_CLOSE = "_close"
HERDR_CLI_TIMEOUT_S = 30
# Ścieżki zapasowe sprzed protokołu 22 w src/herdr_client.py (wołane tylko po porażce session.snapshot / pane.*,
# za nimi jest jeszcze `hc`); nieznane Herdr 0.9.5. Usunięcie osobnym ticketem — ta lista nie rośnie.
LEGACY_FALLBACK_METHODS = frozenset({"terminals.list", "terminals.get", "terminals.read", "terminals.send"})
REQUIRED_METHODS = ("workspace.close", "pane.send_input", "agent.prompt", "session.snapshot")
REMOVED_METHODS = ("workspace.destroy",)


def herdr_version() -> str:
    match = re.search(r"^ARG HERDR_VERSION=(\S+)$", APPLIANCE_DOCKERFILE.read_text(encoding="utf-8"), re.MULTILINE)
    assert match, "brak ARG HERDR_VERSION w docker/appliance.Dockerfile"
    return match.group(1)


def snapshot_path() -> Path:
    snapshots = sorted(SNAPSHOT_DIR.glob(SNAPSHOT_GLOB))
    assert len(snapshots) == 1, f"oczekiwano jednej migawki API Herdr, są: {[p.name for p in snapshots]}"
    return snapshots[0]


def schema_methods(schema: dict) -> set[str]:
    """Nazwy metod: `const` pola `method` w każdym wariancie `schemas.request.oneOf`."""
    variants = schema["schemas"]["request"]["oneOf"]
    return {variant["properties"]["method"]["const"] for variant in variants}


def snapshot_schema() -> dict:
    return json.loads(snapshot_path().read_text(encoding="utf-8"))


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return node.func.id if isinstance(node.func, ast.Name) else None


def _literal_first_arg(node: ast.Call) -> str | None:
    if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
        return node.args[0].value
    return None


def _calls_with_owner(tree: ast.AST) -> list[tuple[ast.Call, str]]:
    """Wywołania wraz z nazwą najbliższej funkcji, która je zawiera (`<moduł>` poza funkcjami)."""
    found: list[tuple[ast.Call, str]] = []

    def visit(node: ast.AST, owner: str) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = node.name
        if isinstance(node, ast.Call):
            found.append((node, owner))
        for child in ast.iter_child_nodes(node):
            visit(child, owner)

    visit(tree, "<moduł>")
    return found


def source_methods(src_dir: Path = SRC_DIR) -> tuple[dict[str, list[str]], list[str]]:
    """(metoda → miejsca wywołań, wywołania z nazwą metody spoza literału) dla `src/*.py`."""
    methods: dict[str, list[str]] = {}
    dynamic: list[str] = []
    for path in sorted(src_dir.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for call, owner in _calls_with_owner(tree):
            name = _call_name(call)
            is_qa_close = path.name == QA_HANDOFF and name == QA_CLOSE
            if name != SOCKET_CALL and not is_qa_close:
                continue
            where = f"{path.name}:{call.lineno}"
            literal = _literal_first_arg(call)
            if literal is not None:
                methods.setdefault(literal, []).append(where)
            elif not (path.name == QA_HANDOFF and owner == QA_CLOSE):
                dynamic.append(where)
    return methods, dynamic


def test_snapshot_matches_pinned_herdr_version_and_protocol():
    assert herdr_version() in snapshot_path().name
    assert snapshot_schema()["protocol"] == EXPECTED_PROTOCOL


def test_snapshot_methods_contain_used_and_not_removed_methods():
    methods = schema_methods(snapshot_schema())
    for method in REQUIRED_METHODS:
        assert method in methods
    for method in REMOVED_METHODS:
        assert method not in methods


def test_source_calls_use_literal_method_names():
    _, dynamic = source_methods()
    assert dynamic == [], f"wywołania {SOCKET_CALL} z nazwą metody spoza literału: {dynamic}"


def test_source_methods_exist_in_herdr_api():
    methods, _ = source_methods()
    unknown = {m: where for m, where in methods.items()
               if m not in schema_methods(snapshot_schema()) and m not in LEGACY_FALLBACK_METHODS}
    assert unknown == {}, f"metody nieznane API Herdr {herdr_version()}: {unknown}"


def test_legacy_fallback_exceptions_are_still_used():
    methods, _ = source_methods()
    assert LEGACY_FALLBACK_METHODS <= set(methods), LEGACY_FALLBACK_METHODS - set(methods)


def test_source_methods_reader_on_synthetic_module(tmp_path: Path):
    (tmp_path / "mod.py").write_text(
        'def f(client):\n    client.send_socket_request("tab.close", {})\n'
        '    m = "pane.close"\n    client.send_socket_request(m, {})\n',
        encoding="utf-8",
    )
    methods, dynamic = source_methods(tmp_path)
    assert methods == {"tab.close": ["mod.py:2"]}
    assert dynamic == ["mod.py:4"]


def test_live_herdr_matches_snapshot():
    herdr = shutil.which("herdr")
    if herdr is None:
        pytest.skip("brak herdr na PATH (obraz testowy) — porównanie z żywym Herdr tylko w appliance, AGP-106")
    version = subprocess.run([herdr, "--version"], capture_output=True, text=True, check=True,
                             timeout=HERDR_CLI_TIMEOUT_S).stdout
    assert herdr_version() in version
    live = json.loads(subprocess.run([herdr, "api", "schema", "--json"], capture_output=True, text=True,
                                     check=True, timeout=HERDR_CLI_TIMEOUT_S).stdout)
    snapshot = snapshot_schema()
    assert live["protocol"] == snapshot["protocol"]
    assert schema_methods(live) == schema_methods(snapshot)
