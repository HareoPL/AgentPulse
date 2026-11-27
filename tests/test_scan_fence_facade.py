"""Testy fasad `src/scanner.py` i `src/fence_parser.py` oraz pakietów warstw (AGP-174).

Wyrocznia: `02_Areas/Python_Web/Python_Architecture_Standards.md`, `02_Areas/Python_Web/kb_layer_packages.md`,
`02_Areas/Code_Quality/quality-limits.md` oraz płot `docs/tasks/AGP-174.md`.
"""
from __future__ import annotations

import ast
from collections.abc import Callable
import importlib
import inspect
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BASELINE_PATH = ROOT / "scripts" / "hooks" / "quality-baseline.txt"

DOMAIN_FENCES_MODULES: tuple[str, ...] = (
    "src.domain.fences.roles", "src.domain.fences.status",
    "src.domain.fences.receipt", "src.domain.fences.paths",
)
DOMAIN_SCAN_MODULES: tuple[str, ...] = (
    "src.domain.scan.paths", "src.domain.scan.graph", "src.domain.scan.backlog",
)
ADAPTER_SCAN_MODULES: tuple[str, ...] = ("src.adapters.scan.git_reads", "src.adapters.scan.files")
API_SCAN_MODULES: tuple[str, ...] = (
    "src.api.scan.commit_map", "src.api.scan.verifier", "src.api.scan.fence_writes",
    "src.api.scan.tasks", "src.api.scan.fence_file", "src.api.scan.repository",
)
ALL_NEW_MODULES: tuple[str, ...] = (
    DOMAIN_FENCES_MODULES + DOMAIN_SCAN_MODULES + ADAPTER_SCAN_MODULES + API_SCAN_MODULES
)
SUBPACKAGE_DIRS: tuple[Path, ...] = (
    ROOT / "src/domain/fences", ROOT / "src/domain/scan",
    ROOT / "src/adapters/scan", ROOT / "src/api/scan",
)

_SCANNER_BY_MODULE: dict[str, tuple[str, ...]] = {
    "src.adapters.scan.git_reads": (
        "DEFAULT_HISTORY_MAX_COMMITS", "scan_git_status", "scan_worktrees", "scan_task_branches",
        "scan_trailers", "scan_committed_tickets", "has_ticket_commits",
    ),
    "src.adapters.scan.files": ("scan_contracts", "discover_repositories"),
    "src.domain.scan.paths": (
        "is_fence_or_backlog_path", "extract_task_dependencies",
        "normalize_fence_path", "is_metadata_path", "paths_overlap",
    ),
    "src.domain.scan.graph": ("detect_task_cycles",),
    "src.domain.scan.backlog": ("parse_backlog_tasks",),
    "src.api.scan.commit_map": (
        "scan_commit_ticket_map", "scan_implementation_tickets", "has_implementation_commits",
    ),
    "src.api.scan.tasks": (
        "_scan_warnings", "_known_backlog_tickets", "_disappeared_backlog_tickets",
        "_last_logged_warnings", "_scan_tasks_uncached", "scan_tasks",
        "peek_scan_warnings", "_clear_scan_warnings",
    ),
    "src.api.scan.repository": ("scan_repository", "scan_and_save", "scan_multiple_repositories"),
    "src.fence_parser": (
        "ACTIVE_STATUSES", "compute_task_status", "extract_allowed_paths", "extract_receipt",
        "extract_task_role", "extract_verification_events", "parse_task_roles",
        "resolve_verifier_kind", "summarize_verification",
    ),
}
SCANNER_SYMBOLS: dict[str, str] = {n: mod for mod, names in _SCANNER_BY_MODULE.items() for n in names}

_FENCE_PARSER_BY_MODULE: dict[str, tuple[str, ...]] = {
    "src.domain.fences.status": (
        "ACTIVE_STATUSES", "EVENT_READY", "EVENT_PASS", "EVENT_FAIL",
        "_STAGE_READY_RE", "_VERDICT_RE", "_REVIEWER_RE",
        "extract_verification_events", "summarize_verification",
    ),
    "src.domain.fences.roles": (
        "_ARROW_RE", "_ROLE_TOKEN_RE", "_ROLE_LINE_RE", "_ROLE_IMPL_RE", "_ROLE_VERIFY_RE",
        "_WRITER_TOOLS", "TaskRoles", "_role_token", "parse_task_roles", "_PATH_ROLE_RULES",
        "_role_from_paths", "extract_task_role", "_frontmatter_tools",
    ),
    "src.domain.fences.receipt": (
        "TaskReceipt", "format_odbiór_section", "_RECEIPT_HEADER_RE", "_SECTION_HEADER_RE",
        "_FIELD_PATTERNS", "find_receipt_bounds", "extract_receipt", "_extract_receipt",
    ),
    "src.domain.fences.paths": ("extract_allowed_paths",),
    "src.api.scan.verifier": ("resolve_verifier_kind",),
    "src.api.scan.fence_file": (
        "_is_closed_in_backlog", "_resolve_fence_committed", "_fallback_status", "parse_task_file",
    ),
    "src.api.scan.fence_writes": ("ensure_backlog_in_task_fence", "write_task_signoff", "update_backlog"),
}
FENCE_PARSER_SYMBOLS: dict[str, str] = {n: mod for mod, names in _FENCE_PARSER_BY_MODULE.items() for n in names}

REMOVED_BASELINE_ENTRIES: tuple[str, ...] = (
    "src/fence_parser.py", "src/fence_parser.py::extract_receipt",
    "src/fence_parser.py::parse_task_file", "src/fence_parser.py::update_backlog",
    "src/scanner.py", "src/scanner.py::_scan_tasks_uncached",
    "src/scanner.py::discover_repositories._walk", "src/scanner.py::has_implementation_commits",
    "src/scanner.py::parse_backlog_tasks", "src/scanner.py::paths_overlap",
    "src/scanner.py::scan_commit_ticket_map", "src/scanner.py::scan_task_branches",
    "src/scanner.py::scan_trailers", "src/scanner.py::scan_worktrees",
)


def _module_path(module_name: str) -> Path:
    return ROOT / Path(*module_name.split(".")).with_suffix(".py")


def _imported_src_modules(path: Path) -> set[str]:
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


@pytest.mark.parametrize(("name", "target_mod"), sorted(SCANNER_SYMBOLS.items()))
def test_scanner_facade_reexports_match_defining_module(name: str, target_mod: str) -> None:
    import src.scanner as scanner

    mod = importlib.import_module(target_mod)
    assert len(SCANNER_SYMBOLS) == 39
    assert getattr(scanner, name) is getattr(mod, name), f"src.scanner.{name} != {target_mod}.{name}"


@pytest.mark.parametrize(("name", "target_mod"), sorted(FENCE_PARSER_SYMBOLS.items()))
def test_fence_parser_facade_reexports_match_defining_module(name: str, target_mod: str) -> None:
    import src.fence_parser as fp

    mod = importlib.import_module(target_mod)
    assert len(FENCE_PARSER_SYMBOLS) == 39
    assert getattr(fp, name) is getattr(mod, name), f"src.fence_parser.{name} != {target_mod}.{name}"


def test_compute_task_status_signature_and_parity_with_task_status() -> None:
    from src.domain.fences.status import EVENT_FAIL, EVENT_PASS, EVENT_READY, StatusSignals, task_status
    from src.fence_parser import compute_task_status

    sig = inspect.signature(compute_task_status)
    assert list(sig.parameters) == [
        "is_closed", "has_fence", "has_verifier", "commit_flags", "is_in_branch_or_worktree", "fence_committed",
    ]
    assert all(p.kind is inspect.Parameter.KEYWORD_ONLY for p in sig.parameters.values())
    assert sig.parameters["fence_committed"].default is True

    base_cases = (
        (False, True, None, False, False), (False, True, None, False, True),
        (False, False, None, False, False), (True, True, None, False, False),
        (False, True, None, True, False),
    )
    cases = [
        (ic, hf, hv, fl, ib, fc) for hv in (False, True) for ic, hf, fl, ib, fc in base_cases
    ] + [
        (False, True, False, {"has_impl": True}, False, False),
        (False, True, True, {"has_impl": True, "verification_events": []}, False, False),
        (False, True, True, {"has_impl": True, "verification_events": [EVENT_READY]}, False, False),
        (False, True, True, {"has_impl": True, "verification_events": [EVENT_READY, EVENT_FAIL]}, False, False),
        (False, True, True, {"has_impl": True, "verification_events": [EVENT_READY, EVENT_PASS]}, False, False),
    ]
    for is_closed, has_fence, has_verifier, flags, in_branch, committed in cases:
        signals = StatusSignals(is_closed, has_fence, has_verifier, flags, in_branch, committed)
        assert compute_task_status(
            is_closed=is_closed, has_fence=has_fence, has_verifier=has_verifier,
            commit_flags=flags, is_in_branch_or_worktree=in_branch, fence_committed=committed,
        ) == task_status(signals)


def _is_bad_domain(mod: str) -> bool:
    return not (mod.startswith("src.domain.") or mod.startswith("src.ports.") or mod == "src.task_dependencies")


def _is_bad_adapter(mod: str) -> bool:
    return not (mod.startswith("src.ports.") or mod in ("src.git_runner", "src.io_utils"))


def _is_bad_api(mod: str) -> bool:
    return mod in ("src.scanner", "src.fence_parser", "src.server", "src.api.server") or mod.startswith("src.api.server.")


@pytest.mark.parametrize(
    ("modules", "is_bad", "label"),
    [
        (DOMAIN_FENCES_MODULES + DOMAIN_SCAN_MODULES, _is_bad_domain, "Domena narusza kierunek warstw"),
        (ADAPTER_SCAN_MODULES, _is_bad_adapter, "Adapter narusza kierunek warstw"),
        (API_SCAN_MODULES, _is_bad_api, "API importuje zabroniony moduł lub fasadę"),
    ],
)
def test_layer_import_directions_and_no_facades(
    modules: tuple[str, ...], is_bad: Callable[[str], bool], label: str
) -> None:
    for mod in modules:
        bad = [m for m in _imported_src_modules(_module_path(mod)) if is_bad(m)]
        assert bad == [], f"{label} ({mod}): {bad}"


def test_acyclic_subpackages_and_no_subprocess() -> None:
    for group in (DOMAIN_FENCES_MODULES, DOMAIN_SCAN_MODULES, ADAPTER_SCAN_MODULES, API_SCAN_MODULES):
        _assert_acyclic(group)
    for pkg_dir in SUBPACKAGE_DIRS:
        for path in sorted(pkg_dir.glob("*.py")):
            assert "subprocess" not in path.read_text(encoding="utf-8"), f"Zakazane subprocess w {path.name}"
    assert "src.api.scan.fence_file" not in _imported_src_modules(_module_path("src.api.scan.tasks"))


def test_subpackage_counts_and_file_line_limits() -> None:
    for pkg_dir in SUBPACKAGE_DIRS:
        mods = [p for p in pkg_dir.glob("*.py") if p.name != "__init__.py"]
        assert len(mods) <= 8, f"Przekroczono limit 8 modułów w {pkg_dir}: {len(mods)}"

    checked = [
        ROOT / "src/scanner.py", ROOT / "src/fence_parser.py",
        *(p for pkg_dir in SUBPACKAGE_DIRS for p in sorted(pkg_dir.glob("*.py"))),
    ]
    for path in checked:
        lines = len(path.read_text(encoding="utf-8").splitlines())
        assert lines <= 400, f"{path.relative_to(ROOT)} ma {lines} linii (limit 400)"


def test_quality_baseline_cleaned_for_scanner_and_fence_parser() -> None:
    entries = {
        line.strip() for line in BASELINE_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    remaining = [entry for entry in REMOVED_BASELINE_ENTRIES if entry in entries]
    assert remaining == [], f"W quality-baseline.txt pozostały usunięte wpisy: {remaining}"
    assert "src/fence_parser.py::compute_task_status" in entries
    assert len(entries) <= 213, f"Oczekiwano ≤ 213 pozycji w quality-baseline.txt, jest {len(entries)}"
