"""Migawki promptów (AGP-040): każdy builder promptu daje tekst identyczny bajt w bajt z `tests/snapshots/prompts/`.

Wyrocznia: migawki Planera i pomysłów zapisane na kodzie sprzed dekompozycji (`main` po AGP-058, 2026-11-07),
zdjęcia `agent_*` pochodzą z AGP-081 (pre-flight płotu); przez `render_cases` wywołane przez fasady
(`src.launcher`, `src.ideas`, `src.planner_consultant`). Ścieżki tymczasowe w promptach Planera zastępuje
znacznik `<TMP>`, więc migawki nie zależą od maszyny. Plik migawki kończy się dokładnie jednym `\n` (higiena EOF,
CLAUDE.md reguła 10): prompt bez końcowego `\n` ma go dopisanego w pliku.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from src import prompts
from src.ideas import build_idea_prompt
from src.launcher import build_agent_prompt, launch_planner_cli
from src.planner_consultant import build_planner_consultation_prompt
from src.product_prompts import build_sprint_planning_prompt
from src.product_registry import Product

SNAPSHOT_DIR = Path(__file__).parent / "snapshots" / "prompts"
TMP_MARK = "<TMP>"
FEATURE = "Eksport raportu odbioru do PDF z podpisem 'Właściciela'\nwraz z historią zmian."

PLANNER_CASES: dict[str, dict[str, object]] = {
    "planner_feature_target_claude": {"feature_description": FEATURE, "ai_tool": "claude", "repo_name": "AgentPulse", "repo_key": "AGP", "target": True},
    "planner_feature_hub_agy": {"feature_description": FEATURE, "ai_tool": "agy", "repo_name": "AgentPulse", "repo_key": "", "target": False},
    "planner_ticket_target_claude": {"ticket": "AGP-040", "ai_tool": "claude", "repo_name": "AgentPulse", "repo_key": "AGP", "target": True},
    "planner_ticket_hub_agy": {"ticket": "AGP-040", "ai_tool": "agy", "repo_name": "", "repo_key": "", "target": False},
    "planner_next_target_agy": {"ai_tool": "agy", "repo_name": "AgentPulse", "repo_key": "AGP", "target": True},
    "planner_next_hub_claude": {"ai_tool": "claude", "repo_name": "AgentPulse", "repo_key": "", "target": False},
}


def _planner_prompt(tmp: Path, case: dict[str, object]) -> str:
    args = {k: v for k, v in case.items() if k != "target"}
    target = tmp / "repo" if case["target"] else None
    result = launch_planner_cli(second_brain_dir=tmp / "sb", target_repo_path=target, dry_run=True, **args)  # type: ignore[arg-type]
    return str(result["prompt"]).replace(tmp.resolve().as_posix(), TMP_MARK)


def render_cases(tmp: Path) -> dict[str, str]:
    """Wszystkie prompty dla ustalonych argumentów (nazwa migawki → tekst)."""
    rendered = {
        "agent_with_paths": build_agent_prompt(
            "AGP-040", "feat/AGP-040-dekompozycja", "python-backend-developer",
            ".claude/agents/python-backend-developer.md", "CLAUDE.md", ["src/launcher\\.py", "docs/CHANGELOG\\.md"],
        ),
        "agent_without_paths": build_agent_prompt("MR-007", "fix/MR-007-x", "ui-developer", ".claude/agents/ui-developer.md", "GEMINI.md"),
        "agent_with_sprint_context": build_agent_prompt(
            "AGP-070", "feat/AGP-070-planista-w-kontekscie-produktu", "python-backend-developer",
            ".claude/agents/python-backend-developer.md", "GEMINI.md", ["src/prompts\\.py", "docs/CHANGELOG\\.md"],
            sprint_context={"sprint": "SPRINT-1", "goal": "Wdrożenie modułu produktów i planisty", "epic": "EPIC-1 (Produkty & Scrum)"},
        ),
        "idea": build_idea_prompt("AgentPulse", "Eksport PDF", "2026-11-07-eksport-pdf.md"),
        "consultation_with_context": build_planner_consultation_prompt(
            "AGP-040", "Czy fasada może reeksportować prywatne nazwy?", {"rola": "python-backend-developer", "pusty": "", "gałąź": "feat/AGP-040"},
        ),
        "consultation_without_context": build_planner_consultation_prompt("MR-007", "Który port?"),
    }
    rendered.update({name: _planner_prompt(tmp, case) for name, case in PLANNER_CASES.items()})
    return rendered


def _snapshot(name: str) -> str:
    return (SNAPSHOT_DIR / f"{name}.txt").read_bytes().decode("utf-8")


def _as_snapshot(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def test_c_every_prompt_matches_snapshot_byte_for_byte(tmp_path: Path) -> None:
    rendered = render_cases(tmp_path)
    assert sorted(p.stem for p in SNAPSHOT_DIR.glob("*.txt")) == sorted(rendered)
    for name, text in rendered.items():
        assert _as_snapshot(text) == _snapshot(name), name


@pytest.mark.parametrize("name", sorted(PLANNER_CASES))
def test_c_planner_builders_in_prompts_module_match_snapshot(tmp_path: Path, name: str) -> None:
    case = PLANNER_CASES[name]
    ctx = prompts.planner_prompt_context(
        sb_dir=(tmp_path / "sb").resolve(),
        target_path=(tmp_path / "repo").resolve() if case["target"] else None,
        canon_file="CLAUDE.md" if case["ai_tool"] == "claude" else "GEMINI.md",
        repo_name=str(case["repo_name"]),
        repo_key=str(case["repo_key"]),
    )
    text = prompts.build_planner_prompt(ctx, ticket=str(case.get("ticket", "")), feature_description=str(case.get("feature_description", "")))
    assert _as_snapshot(text.replace(tmp_path.resolve().as_posix(), TMP_MARK)) == _snapshot(name)


def test_c_facades_reexport_prompt_builders_from_prompts_module() -> None:
    assert build_agent_prompt is prompts.build_agent_prompt
    assert build_idea_prompt is prompts.build_idea_prompt
    assert build_planner_consultation_prompt is prompts.build_planner_consultation_prompt
    assert build_sprint_planning_prompt is prompts.build_sprint_planning_prompt


@pytest.mark.parametrize("allowed_paths", [["src/launcher\\.py", "docs/CHANGELOG\\.md"], None])
def test_c_agent_prompt_pre_flight_order_and_cases(allowed_paths: list[str] | None) -> None:
    text = build_agent_prompt(
        "AGP-081", "feat/AGP-081-pre-flight", "python-backend-developer",
        ".claude/agents/python-backend-developer.md", "CLAUDE.md", allowed_paths,
    )
    # (a) kolejność sekcji: INSTRUKCJE ROLI < 0. PRE-FLIGHT PŁOTU < 1. Twoja rola
    idx_instr = text.index("INSTRUKCJE ROLI I ZASADY:")
    idx_step0 = text.index("0. PRE-FLIGHT PŁOTU (przed pierwszą zmianą pliku)")
    idx_step1 = text.index("1. Twoja rola")
    assert idx_instr < idx_step0 < idx_step1

    # (b) krok wymienia cztery przypadki (a)–(d) i nakaz zatrzymania bez zmian w plikach
    assert "zatrzymaj się bez zmian w plikach" in text
    assert "(a)" in text and "(b)" in text and "(c)" in text and "(d)" in text
    assert "Dozwolonych ścieżek" in text
    assert "Decyzje, których asystent nie podejmuje" in text
    assert "Stan obecny" in text
    assert "Wymaga" in text
    assert "Pre-flight: płot spójny" in text


# --- AGP-070: Planista w kontekście produktu (Wyrocznia a, b, d) ---------------


def test_agp070_a_sprint_planning_prompt_contains_all_repo_paths_and_manifest(tmp_path: Path) -> None:
    """AGP-070 (a): prompt planowania zawiera ścieżki wszystkich repozytoriów produktu i product.json."""
    sb_dir = tmp_path / "secound-brain"
    proj_dir = sb_dir / "01_Projects" / "multirepo_prod"
    proj_dir.mkdir(parents=True)
    manifest_file = proj_dir / "product.json"
    manifest_file.write_text("{}", encoding="utf-8")

    ws = tmp_path / "workspace"
    repo1 = ws / "Repo1"
    repo2 = ws / "Repo2"
    repo1.mkdir(parents=True)
    repo2.mkdir(parents=True)

    product = Product(
        id="multirepo_prod",
        title="Multirepo Produkt",
        layout="flat",
        root=None,
        valid=True,
        repos=[
            {"name": "Repo1", "key": "R1", "domain": "HW", "present": True, "path": repo1},
            {"name": "Repo2", "key": "R2", "domain": "FW", "present": True, "path": repo2},
        ],
        contracts=[],
        epics=[{"id": "EPIC-1", "title": "Inicjalizacja", "kind": "product"}],
        sprints=[{"id": "SPRINT-1", "goal": "Uruchomienie styków HW/FW", "state": "active", "start": "2026-11-01", "end": "2026-11-15", "items": []}],
        warnings=[],
        manifest_path=manifest_file,
    )

    prompt_text = build_sprint_planning_prompt(product, second_brain_dir=sb_dir, workspace=ws)
    assert manifest_file.resolve().as_posix() in prompt_text
    assert repo1.resolve().as_posix() in prompt_text
    assert repo2.resolve().as_posix() in prompt_text
    assert f"{repo1.resolve().as_posix()}/docs/tasks/" in prompt_text
    assert f"{repo1.resolve().as_posix()}/docs/plans/backlog.md" in prompt_text
    assert f"{repo1.resolve().as_posix()}/contracts/" in prompt_text
    assert f"{repo2.resolve().as_posix()}/docs/tasks/" in prompt_text
    assert f"{repo2.resolve().as_posix()}/docs/plans/backlog.md" in prompt_text
    assert f"{repo2.resolve().as_posix()}/contracts/" in prompt_text


def test_agp070_b_sprint_planning_prompt_contains_scrum_and_fence_rules(tmp_path: Path) -> None:
    """AGP-070 (b): zawiera reguły Story / Given-When-Then, Just-in-Time, Wymaga, zakaz statusów w manifeście i zakaz Odbioru."""
    sb_dir = tmp_path / "secound-brain"
    proj_dir = sb_dir / "01_Projects" / "scrum_prod"
    proj_dir.mkdir(parents=True)
    (proj_dir / "product.json").write_text("{}", encoding="utf-8")

    product = Product(
        id="scrum_prod",
        title="Scrum Produkt",
        layout="flat",
        root=None,
        valid=True,
        repos=[],
        contracts=[],
        epics=[],
        sprints=[],
        warnings=[],
    )

    prompt_text = build_sprint_planning_prompt(product, second_brain_dir=sb_dir, workspace=tmp_path)
    assert "Story" in prompt_text
    assert "Given-When-Then" in prompt_text
    assert "Just-in-Time" in prompt_text
    assert "Wymaga" in prompt_text
    assert "ZAKAZ ZAPISU STATUSÓW W MANIFEŚCIE" in prompt_text
    assert "ZAKAZ WYPEŁNIANIA SEKCJI ODBIORU" in prompt_text
    assert "Refs:" in prompt_text and "-001" in prompt_text


def test_agp070_d_build_agent_prompt_sprint_context_presence_and_absence() -> None:
    """AGP-070 (d): build_agent_prompt dla zadania ze Sprintu ma sekcję „KONTEKST SPRINTU”, a dla zadania spoza produktu nie ma."""
    # Ze Sprintem:
    prompt_sprint = build_agent_prompt(
        ticket="AGP-070",
        target_branch="feat/AGP-070",
        effective_role="python-backend-developer",
        agent_file_path=".claude/agents/python-backend-developer.md",
        canon_file="GEMINI.md",
        sprint_context={
            "sprint": "SPRINT-1",
            "goal": "Wdrożenie kontekstu Sprintu",
            "epic": "EPIC-1 — Produkty i Scrum",
        },
    )
    assert "KONTEKST SPRINTU:" in prompt_sprint
    assert "- Sprint: SPRINT-1" in prompt_sprint
    assert "- Sprint Goal: Wdrożenie kontekstu Sprintu" in prompt_sprint
    assert "- Epik: EPIC-1 — Produkty i Scrum" in prompt_sprint

    # Bez kontekstu (spoza produktu / poza aktywnym sprintem):
    prompt_no_sprint = build_agent_prompt(
        ticket="MR-007",
        target_branch="fix/MR-007",
        effective_role="ui-developer",
        agent_file_path=".claude/agents/ui-developer.md",
        canon_file="GEMINI.md",
        sprint_context=None,
    )
    assert "KONTEKST SPRINTU" not in prompt_no_sprint
    assert "Sprint Goal" not in prompt_no_sprint


def test_agp070_scrum_procedure_reference_conditional(tmp_path: Path) -> None:
    """AGP-070: odwołanie do 00_System/Product_Scrum_Procedure.md, gdy plik istnieje."""
    sb_dir = tmp_path / "secound-brain"
    proj_dir = sb_dir / "01_Projects" / "scrum_prod"
    proj_dir.mkdir(parents=True)
    (proj_dir / "product.json").write_text("{}", encoding="utf-8")

    product = Product(
        id="scrum_prod",
        title="Scrum Produkt",
        layout="flat",
        root=None,
        valid=True,
        repos=[],
        contracts=[],
        epics=[],
        sprints=[],
        warnings=[],
    )

    # 1. Gdy plik nie istnieje:
    prompt_no_file = build_sprint_planning_prompt(product, second_brain_dir=sb_dir, workspace=tmp_path)
    assert "Product_Scrum_Procedure.md" not in prompt_no_file

    # 2. Gdy plik istnieje:
    proc_file = sb_dir / "00_System" / "Product_Scrum_Procedure.md"
    proc_file.parent.mkdir(parents=True, exist_ok=True)
    proc_file.write_text("# Procedura Scrum", encoding="utf-8")

    prompt_with_file = build_sprint_planning_prompt(product, second_brain_dir=sb_dir, workspace=tmp_path)
    assert "Product_Scrum_Procedure.md" in prompt_with_file


# --- AGP-073: Ustawienia Demona i „Nowy pomysł” per projekt -----------------


def test_agp073_h_product_idea_prompt_contains_all_repo_paths(tmp_path: Path) -> None:
    """(h) prompt pomysłu produktu zawiera ścieżki wszystkich repozytoriów; migawki bez zmian."""
    sb_dir = tmp_path / "second-brain"
    sb_dir.mkdir(parents=True)
    repo1 = tmp_path / "repo1"
    repo2 = tmp_path / "repo2"
    repo1.mkdir()
    repo2.mkdir()

    product = Product(
        id="ekosystem",
        title="Ekosystem",
        layout="hub-and-spoke",
        root="repo1",
        valid=True,
        repos=[
            {"name": "repo1", "path": str(repo1), "domain": "core"},
            {"name": "repo2", "path": str(repo2), "domain": "web"},
        ],
    )

    # 1. Cały projekt (target_repo="wszystkie" lub None) zawiera ścieżki repozytoriów
    prompt_all = build_idea_prompt(
        "ekosystem",
        "Nowa funkcja",
        "2026-11-10-nowa-funkcja.md",
        product=product,
        target_repo="wszystkie",
        second_brain_dir=sb_dir,
        workspace=tmp_path,
    )
    assert "repo1" in prompt_all
    assert "repo2" in prompt_all
    assert "Nowa funkcja" in prompt_all
    assert "work/ekosystem/inbox/2026-11-10-nowa-funkcja.md" in prompt_all

    # 2. Wybrane konkretne repozytorium wskazuje repozytorium docelowe
    prompt_single = build_idea_prompt(
        "ekosystem",
        "Nowa funkcja",
        "2026-11-10-nowa-funkcja.md",
        product=product,
        target_repo="repo2",
        second_brain_dir=sb_dir,
        workspace=tmp_path,
    )
    assert "Repozytorium docelowe dla realizacji: 'repo2'." in prompt_single
