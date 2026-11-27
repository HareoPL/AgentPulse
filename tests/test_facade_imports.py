"""Fasady po dekompozycji AGP-040: dotychczasowe importy działają i wskazują jeden obiekt w module docelowym.

Wyrocznia: migawka `tests/snapshots/facade_names.json` — nazwy importowane z `src.terminal_bridge`, `src.launcher`,
`src.ideas` i `src.planner_consultant` w `src/` i `tests/` (from-import, atrybuty aliasu modułu, cele `patch` /
`setattr`), zebrane `ast` na kodzie sprzed pierwszego przeniesienia (`main` po AGP-058, 2026-11-07). Pominięta jedyna
nazwa, której nie było już wtedy w fasadzie: `_resolve_quick_actions_file` (znany czerwony test, AGP-040 „Decyzje”).
Od AGP-173 `SOURCE_MODULES` obejmuje całe drzewo `src/**/*.py` (z pakietami warstw, bez `__init__.py`).
"""
from __future__ import annotations

import ast
import importlib
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = Path(__file__).parent / "snapshots" / "facade_names.json"
FACADES: frozenset[str] = frozenset({"src.terminal_bridge", "src.launcher", "src.ideas", "src.planner_consultant"})
NEW_MODULES: tuple[str, ...] = (
    "src.herdr_ops",
    "src.herdr_layout",
    "src.tmux_ops",
    "src.herdr_supervisor",
    "src.herdr_workers",
    "src.herder_tui",
    "src.pty_ws",
    "src.agent_command",
    "src.model_catalog",
    "src.planner_launch",
    "src.prompts",
)
SOURCE_MODULES: list[str] = sorted(
    ".".join(p.relative_to(ROOT).with_suffix("").parts)
    for p in (ROOT / "src").rglob("*.py")
    if p.stem != "__init__"
)
SNAPSHOT_NAMES: list[tuple[str, str]] = [
    (facade, name) for facade, names in json.loads(SNAPSHOT.read_text(encoding="utf-8")).items() for name in names
]


def _owner_modules(facade: str, name: str) -> list[str]:
    """Moduły spoza fasad, w których `name` jest tym samym obiektem co w fasadzie."""
    obj = getattr(importlib.import_module(facade), name)
    owners = []
    for mod_name in SOURCE_MODULES:
        if mod_name in FACADES and mod_name != facade:
            continue
        mod = importlib.import_module(mod_name)
        if mod_name != facade and getattr(mod, name, None) is obj:
            owners.append(mod_name)
    return owners


@pytest.mark.parametrize(("facade", "name"), SNAPSHOT_NAMES, ids=[f"{f}.{n}" for f, n in SNAPSHOT_NAMES])
def test_a_snapshot_name_is_importable_from_facade(facade: str, name: str) -> None:
    module = importlib.import_module(facade)
    assert hasattr(module, name), f"{facade} nie reeksportuje {name}"


def _defined_names(module_name: str) -> set[str]:
    """Nazwy zdefiniowane w samym pliku modułu (def / class / przypisanie na poziomie modułu)."""
    path = ROOT / Path(*module_name.split(".")).with_suffix(".py")
    names: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, (ast.FunctionDef, ast.ClassDef)):
            names.add(node.name)
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        names.update(t.id for t in targets if isinstance(t, ast.Name))
    return names


@pytest.mark.parametrize(("facade", "name"), SNAPSHOT_NAMES, ids=[f"{f}.{n}" for f, n in SNAPSHOT_NAMES])
def test_a_facade_name_is_the_same_object_as_in_its_defining_module(facade: str, name: str) -> None:
    if name in _defined_names(facade):
        return  # kod zostaje w fasadzie (np. `launch_agent_cli`, `TaskBlockedError` w `src.launcher`)
    obj = getattr(importlib.import_module(facade), name)
    owners = _owner_modules(facade, name)
    assert owners, f"{facade}.{name}: brak modułu docelowego z tym samym obiektem"
    defined_in = getattr(obj, "__module__", None)
    if not isinstance(obj, ModuleType) and isinstance(defined_in, str) and defined_in.startswith("src."):
        assert defined_in in owners, f"{facade}.{name} nie jest obiektem z {defined_in}"


def test_a_shared_state_exists_once() -> None:
    import src.herdr_layout as layout
    import src.herdr_supervisor as supervisor
    import src.herdr_workers as workers
    import src.pty_ws as pty_ws
    import src.terminal_bridge as bridge

    assert bridge._HERDR_OPEN_LOCK is workers._HERDR_OPEN_LOCK
    assert bridge._PANE_TAB_LABELS is layout._PANE_TAB_LABELS
    assert bridge._SUPERVISOR_BOOTSTRAPPED_PANES is supervisor._SUPERVISOR_BOOTSTRAPPED_PANES
    assert bridge.bridge_manager is pty_ws.bridge_manager


@pytest.mark.parametrize("module_name", SOURCE_MODULES)
def test_b_every_source_module_imports_in_fresh_process(module_name: str) -> None:
    res = subprocess.run(
        [sys.executable, "-c", f"import {module_name}"], cwd=str(ROOT), capture_output=True, text=True, timeout=60, check=False,
    )
    assert res.returncode == 0, res.stderr


def _imported_src_modules(module_name: str) -> set[str]:
    """Moduły `src.*` importowane na poziomie modułu i w funkcjach (także `from src import x`)."""
    path = ROOT / Path(*module_name.split(".")).with_suffix(".py")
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


@pytest.mark.parametrize("module_name", NEW_MODULES)
def test_b_new_module_does_not_import_a_facade(module_name: str) -> None:
    assert not (_imported_src_modules(module_name) & FACADES)


def test_b_new_modules_form_an_acyclic_import_graph() -> None:
    graph = {m: _imported_src_modules(m) & set(NEW_MODULES) for m in NEW_MODULES}
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(node: str, path: tuple[str, ...]) -> None:
        assert node not in visiting, f"cykl importów: {' -> '.join(path + (node,))}"
        if node in done:
            return
        visiting.add(node)
        for dep in graph[node]:
            visit(dep, path + (node,))
        visiting.discard(node)
        done.add(node)

    for module_name in NEW_MODULES:
        visit(module_name, ())
