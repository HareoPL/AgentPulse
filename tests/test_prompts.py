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
