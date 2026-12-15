"""Testy parzystości `extract_allowed_paths` z bramką `scripts/hooks/commit-msg` (AGP-191).

Wyrocznia: specyfikacja `docs/tasks/AGP-191.md` i funkcja `fence_allowed_re`
w `scripts/hooks/commit-msg` (odczyt sekcji `## Dozwolone ścieżki`):
- (i) przypadki jednostkowe (goła ścieżka, dopiski, dwie pary backticków, brak
  zamykającego backticka, linia bez backticka, wcięcie, pusty wpis, granice sekcji);
- (ii) parzystość z `fence_allowed_re` z `scripts/hooks/commit-msg` na wszystkich
  płotach `docs/tasks/*.md` (bez `TEMPLATE.md`);
- (iii) gołe ścieżki dla zniekształconych wcześniej wpisów w `AGP-167.md` i `AGP-174.md`.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from src.domain.fences.paths import extract_allowed_paths

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMIT_MSG_HOOK = REPO_ROOT / "scripts" / "hooks" / "commit-msg"
TASKS_DIR = REPO_ROOT / "docs" / "tasks"


def _load_hook_fence_allowed_re() -> str:
    """Wyciąga definicję `fence_allowed_re()` z `scripts/hooks/commit-msg` bez kopiowania awk."""
    for line in COMMIT_MSG_HOOK.read_text(encoding="utf-8").splitlines():
        if line.startswith("fence_allowed_re()"):
            return line
    raise AssertionError(f"Brak definicji fence_allowed_re() w {COMMIT_MSG_HOOK}")


def _run_hook_fence_allowed_re(hook_fn_line: str, fence_text: str) -> str:
    """Uruchamia funkcję `fence_allowed_re` z hooka w `bash` na treści płotu."""
    proc = subprocess.run(
        ["bash", "-c", f"{hook_fn_line}\nfence_allowed_re"],
        input=fence_text,
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=True,
    )
    return proc.stdout.rstrip("\r\n")


# (i) Przypadki jednostkowe
@pytest.mark.parametrize(
    ("section_lines", "expected"),
    [
        pytest.param(
            ["- `src/domain/fences/paths\\.py`"],
            ["src/domain/fences/paths\\.py"],
            id="bare_path",
        ),
        pytest.param(
            ["- `web/index\\.html` — wyłącznie ramka i skrypt"],
            ["web/index\\.html"],
            id="dash_annotation",
        ),
        pytest.param(
            ["- `docs/CHANGELOG\\.md` (wpis dla AGP-191)"],
            ["docs/CHANGELOG\\.md"],
            id="paren_annotation",
        ),
        pytest.param(
            ["- `src/api/server/task_routes\\.py` — wyłącznie `handle_get_launch_progress` i `launch-progress`"],
            ["src/api/server/task_routes\\.py"],
            id="two_backtick_pairs_takes_first",
        ),
        pytest.param(
            ["- `src/unclosed\\.py"],
            ["src/unclosed\\.py"],
            id="missing_closing_backtick",
        ),
        pytest.param(
            ["- src/no_backticks\\.py"],
            [],
            id="line_without_backtick_skipped",
        ),
        pytest.param(
            ["  - `src/indented_spaces\\.py`", "\t- `src/indented_tab\\.py`"],
            [],
            id="indented_lines_skipped",
        ),
        pytest.param(
            ["- ``", "- `` — komentarz", "- `"],
            [],
            id="empty_backtick_entry_skipped",
        ),
    ],
)
def test_i_extract_allowed_paths_cases(section_lines: list[str], expected: list[str]) -> None:
    lines = ["# AGP-999 — Test", "", "## Dozwolone ścieżki", *section_lines, "", "## Wyrocznia", "- `poza\\.py`"]
    assert extract_allowed_paths(lines) == expected


def test_i_section_boundaries_subheading_continues_h2_ends() -> None:
    lines = [
        "# AGP-999 — Granice sekcji",
        "- `before/section\\.py`",
        "## Dozwolone ścieżki",
        "- `src/first\\.py`",
        "### Dokumentacja",
        "- `docs/CHANGELOG\\.md` — podnagłówek h3 nie kończy sekcji",
        "## Decyzje, których asystent nie podejmuje",
        "- `src/after_h2\\.py`",
    ]
    assert extract_allowed_paths(lines) == ["src/first\\.py", "docs/CHANGELOG\\.md"]


# (ii) Parzystość z bramką `scripts/hooks/commit-msg` na wszystkich płotach repozytorium
def test_ii_parity_with_commit_msg_hook_on_all_repo_fences() -> None:
    hook_fn_line = _load_hook_fence_allowed_re()
    fence_files = sorted(p for p in TASKS_DIR.glob("*.md") if p.name != "TEMPLATE.md")
    assert fence_files, f"Nie znaleziono płotów w {TASKS_DIR}"

    mismatches: list[str] = []
    for fence_file in fence_files:
        text = fence_file.read_text(encoding="utf-8")
        domain_joined = "|".join(extract_allowed_paths(text.splitlines()))
        hook_result = _run_hook_fence_allowed_re(hook_fn_line, text)
        if domain_joined != hook_result:
            mismatches.append(f"{fence_file.name}:\n  domain: {domain_joined!r}\n  hook:   {hook_result!r}")

    assert not mismatches, "Rozbieżność z bramką commit-msg:\n" + "\n".join(mismatches)


# (iii) Konkretne płoty AGP-167 i AGP-174 dają gołe ścieżki dla wpisów z dopiskami
def test_iii_agp167_and_agp174_yield_bare_paths_without_annotations() -> None:
    agp167_paths = extract_allowed_paths((TASKS_DIR / "AGP-167.md").read_text(encoding="utf-8").splitlines())
    assert "src/api/server/task_routes\\.py" in agp167_paths
    assert "web/index\\.html" in agp167_paths
    assert all("—" not in p and "`" not in p for p in agp167_paths)

    agp174_paths = extract_allowed_paths((TASKS_DIR / "AGP-174.md").read_text(encoding="utf-8").splitlines())
    assert "tests/test_scanner\\.py" in agp174_paths
    assert "tests/test_scan_cache\\.py" in agp174_paths
    assert "tests/contract/test_pulse_contract\\.py" in agp174_paths
    assert all("—" not in p and "`" not in p for p in agp174_paths)
