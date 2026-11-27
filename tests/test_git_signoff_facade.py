"""Testy fasad `src/git_ops.py` i `src/task_manager.py` oraz nowych pakietów warstw (AGP-173).

Wyrocznia: `02_Areas/Python_Web/Python_Architecture_Standards.md`, `02_Areas/Python_Web/kb_layer_packages.md`,
`02_Areas/Code_Quality/quality-limits.md` oraz płot `docs/tasks/AGP-173.md`.
"""
from __future__ import annotations

import ast
from collections.abc import Callable
import importlib
import inspect
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASELINE_PATH = ROOT / "scripts" / "hooks" / "quality-baseline.txt"
FORBIDDEN_FACADES: frozenset[str] = frozenset({"src.git_ops", "src.task_manager", "src.server"})

PORT_MODULES: tuple[str, ...] = ("src.ports.git", "src.ports.terminal")
ADAPTER_GIT_MODULES: tuple[str, ...] = (
    "src.adapters.git.repo_state", "src.adapters.git.worktree_registry",
    "src.adapters.git.worktrees", "src.adapters.git.integration",
)
DOMAIN_SIGNOFF_MODULES: tuple[str, ...] = ("src.domain.signoff.request", "src.domain.signoff.messages")
API_SIGNOFF_MODULES: tuple[str, ...] = (
    "src.api.signoff.steps", "src.api.signoff.worktree_flow",
    "src.api.signoff.main_tree_flow", "src.api.signoff.pipeline",
)
NEW_MODULES: tuple[str, ...] = PORT_MODULES + ADAPTER_GIT_MODULES + DOMAIN_SIGNOFF_MODULES + API_SIGNOFF_MODULES

_GIT_OPS_BY_MODULE: dict[str, tuple[str, ...]] = {
    "src.ports.git": ("GitOpsPort",),
    "src.adapters.git.repo_state": (
        "RebaseConflictError", "REBASE_FAILED_REASON", "IDENTITY_HINT", "slugify",
        "is_tree_clean", "is_repo_clean", "detect_base_branch", "find_task_branch",
        "configure_worktree_hooks", "is_ancestor", "head_short_sha",
        "get_conflicted_files", "is_rebase_in_progress", "abort_rebase",
    ),
    "src.adapters.git.worktree_registry": (
        "WorktreePathMismatchError", "WorktreePermissionError", "check_worktree_permissions",
        "list_worktrees", "ensure_worktree_usable", "resolve_task_worktree",
        "branch_checked_out_elsewhere", "safe_prune_worktrees",
    ),
    "src.adapters.git.worktrees": (
        "SubprocessGitAdapter", "cleanup_worktree", "prepare_worktree",
        "create_worktree_for_task", "prepare_branch", "resolve_base_repo",
        "snapshot_task_workspace", "rollback_task_workspace",
    ),
    "src.adapters.git.integration": (
        "merge_to_main_if_needed", "commit_task_signoff", "resolve_changelog_conflict",
        "rebase_onto_base", "merge_backlog_contents", "resolve_backlog_conflict",
    ),
    "src.git_runner": ("SignoffError", "GitLockedError", "run_git_write"),
    "src.io_utils": ("merge_changelog_contents", "parse_changelog", "render_changelog"),
    "src.domain.backlog_merge": ("BacklogMergeConflict",),
}
GIT_OPS_SYMBOLS: dict[str, str] = {
    name: mod for mod, names in _GIT_OPS_BY_MODULE.items() for name in names
}

_TASK_MANAGER_BY_MODULE: dict[str, tuple[str, ...]] = {
    "src.ports.terminal": ("TerminalPort",),
    "src.ports.git": ("GitOpsPort",),
    "src.api.signoff.steps": ("cleanup_task_worktree",),
    "src.task_manager": ("signoff_task",),
    "src.io_utils": ("atomic_write_text", "atomic_write_json", "merge_changelog_contents"),
    "src.adapters.git.repo_state": (
        "is_tree_clean", "detect_base_branch", "find_task_branch", "RebaseConflictError", "is_ancestor",
    ),
    "src.adapters.git.worktrees": (
        "SubprocessGitAdapter", "cleanup_worktree", "prepare_worktree", "prepare_branch",
    ),
    "src.adapters.git.integration": ("merge_to_main_if_needed", "commit_task_signoff", "rebase_onto_base"),
    "src.fence_parser": (
        "format_odbiór_section", "parse_task_file", "write_task_signoff",
        "ensure_backlog_in_task_fence", "update_backlog",
    ),
    "src.ideas": ("get_ideas_dir", "list_ideas", "save_idea", "delete_idea"),
    "src.prompts": ("build_idea_prompt",),
    "src.second_brain_sync": ("update_second_brain", "commit_second_brain_sync"),
    "src.agent_command": ("AgentCommandBuilder",),
    "src.launcher": ("launch_agent_cli",),
    "src.planner_launch": ("launch_planner_cli",),
}
TASK_MANAGER_SYMBOLS: dict[str, tuple[str, str]] = {
    **{name: (mod, name) for mod, names in _TASK_MANAGER_BY_MODULE.items() for name in names},
    "_is_signoff_commit": ("src.api.signoff.steps", "is_signoff_commit"),
}

REMOVED_BASELINE_ENTRIES: tuple[str, ...] = (
    "src/git_ops.py", "src/git_ops.py::check_worktree_permissions", "src/git_ops.py::cleanup_worktree",
    "src/git_ops.py::commit_task_signoff", "src/git_ops.py::ensure_worktree_usable",
    "src/git_ops.py::merge_to_main_if_needed", "src/git_ops.py::prepare_worktree",
    "src/git_ops.py::rebase_onto_base", "src/git_ops.py::resolve_base_repo",
    "src/git_ops.py::rollback_task_workspace", "src/task_manager.py",
)


def _module_path(module_name: str) -> Path:
    return ROOT / Path(*module_name.split(".")).with_suffix(".py")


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


def _assert_acyclic(modules: tuple[str, ...]) -> None:
    module_set = set(modules)
    graph = {m: _imported_src_modules(_module_path(m)) & module_set for m in modules}
    visiting: set[str] = set()
    done: set[str] = set()

    def visit(node: str) -> None:
        assert node not in visiting, f"Cykl importów: {node}"
        if node in done:
            return
        visiting.add(node)
        for dep in graph[node]:
            visit(dep)
        visiting.discard(node)
        done.add(node)

    for mod in modules:
        visit(mod)


@pytest.mark.parametrize(("name", "target_mod"), sorted(GIT_OPS_SYMBOLS.items()))
def test_git_ops_facade_reexports_match_defining_module(name: str, target_mod: str) -> None:
    import src.git_ops as git_ops

    mod = importlib.import_module(target_mod)
    assert len(GIT_OPS_SYMBOLS) == 44
    assert hasattr(git_ops, name), f"src.git_ops nie re-eksportuje {name}"
    assert getattr(git_ops, name) is getattr(mod, name), f"src.git_ops.{name} != {target_mod}.{name}"


@pytest.mark.parametrize(("name", "target"), sorted(TASK_MANAGER_SYMBOLS.items()))
def test_task_manager_facade_reexports_match_defining_module(name: str, target: tuple[str, str]) -> None:
    import src.task_manager as tm

    target_mod, target_attr = target
    mod = importlib.import_module(target_mod)
    assert len(TASK_MANAGER_SYMBOLS) == 35
    assert hasattr(tm, name), f"src.task_manager nie re-eksportuje {name}"
    assert getattr(tm, name) is getattr(mod, target_attr), f"src.task_manager.{name} != {target_mod}.{target_attr}"


def test_signoff_task_signature_preserved() -> None:
    import src.task_manager as tm

    params = list(inspect.signature(tm.signoff_task).parameters)
    assert params == [
        "repo_path", "ticket", "zmieniono", "zmierzono", "nie_uruchomiono",
        "co_by_to_obaliło", "second_brain_dir", "date_str", "terminal", "tracker",
    ]


@pytest.mark.parametrize("module_name", NEW_MODULES)
def test_new_modules_import_cleanly_in_fresh_subprocess(module_name: str) -> None:
    res = subprocess.run(
        [sys.executable, "-c", f"import {module_name}"],
        cwd=str(ROOT), capture_output=True, text=True, timeout=60, check=False,
    )
    assert res.returncode == 0, res.stderr


def test_new_modules_no_facades_no_popen_and_acyclic() -> None:
    for module_name in NEW_MODULES:
        path = _module_path(module_name)
        assert "subprocess.Popen" not in path.read_text(encoding="utf-8"), f"Zakazane subprocess.Popen w {module_name}"
        imported = _imported_src_modules(path)
        assert not (imported & FORBIDDEN_FACADES), f"{module_name} importuje fasadę: {imported & FORBIDDEN_FACADES}"
    _assert_acyclic(ADAPTER_GIT_MODULES)
    _assert_acyclic(API_SIGNOFF_MODULES)


def _is_forbidden_adapter_import(mod: str) -> bool:
    return mod.startswith("src.api") or (mod.startswith("src.domain") and mod != "src.domain.backlog_merge")


def _is_forbidden_api_import(mod: str) -> bool:
    return mod in ("src.terminal_bridge", "src.api.server") or mod.startswith("src.api.server.")


@pytest.mark.parametrize(
    ("modules", "is_bad", "label"),
    [
        (PORT_MODULES, lambda _m: True, "Port nie może importować src.*"),
        (DOMAIN_SIGNOFF_MODULES, lambda m: not m.startswith("src.ports"), "Domena importuje spoza src.ports"),
        (ADAPTER_GIT_MODULES, _is_forbidden_adapter_import, "Adapter narusza kierunek warstw"),
        (API_SIGNOFF_MODULES, _is_forbidden_api_import, "API importuje zabroniony moduł"),
    ],
)
def test_layer_import_directions_match_kb_layer_packages(
    modules: tuple[str, ...], is_bad: Callable[[str], bool], label: str
) -> None:
    for mod in modules:
        bad = [m for m in _imported_src_modules(_module_path(mod)) if is_bad(m)]
        assert bad == [], f"{label} ({mod}): {bad}"


def test_subpackage_counts_and_file_line_limits() -> None:
    for pkg_dir in (ROOT / "src/adapters/git", ROOT / "src/domain/signoff", ROOT / "src/api/signoff"):
        mods = [p for p in pkg_dir.glob("*.py") if p.name != "__init__.py"]
        assert len(mods) <= 8, f"Przekroczono limit 8 modułów w {pkg_dir}: {len(mods)}"

    checked_paths = [
        ROOT / "src/git_ops.py",
        ROOT / "src/task_manager.py",
        *(_module_path(m) for m in NEW_MODULES),
        ROOT / "src/adapters/git/__init__.py",
        ROOT / "src/domain/signoff/__init__.py",
        ROOT / "src/api/signoff/__init__.py",
    ]
    for path in checked_paths:
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= 400, f"{path.relative_to(ROOT)} ma {lines} linii (limit 400)"


def test_quality_baseline_cleaned_for_git_ops_and_task_manager() -> None:
    entries = {
        line.strip() for line in BASELINE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    remaining = [entry for entry in REMOVED_BASELINE_ENTRIES if entry in entries]
    assert remaining == [], f"W quality-baseline.txt pozostały usunięte wpisy: {remaining}"
    assert "src/task_manager.py::signoff_task" in entries
    assert len(entries) <= 227, f"Oczekiwano ≤ 227 pozycji w quality-baseline.txt, jest {len(entries)}"
