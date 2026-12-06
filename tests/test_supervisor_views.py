"""Testy AGP-158 (Wyrocznia a, b, c): czyste widoki tekstowe `src/domain/supervisor_views.py`.

Wyrocznia: specyfikacja widoków pkt 1–7 płotu `docs/tasks/AGP-158.md` oraz parzystość zbioru
statusów z `src.product_api.STATUS_TO_COLUMN`.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from src.domain.supervisor_question_views import render_questions
from src.domain.supervisor_views import (
    MAX_OUTPUT_CHARS,
    TASK_STATUSES,
    ViewLookupError,
    render_overview,
    render_sprint,
    render_task,
    render_tasks,
    truncate_output,
)
from src.product_api import STATUS_TO_COLUMN

REPO_ROOT = Path(__file__).resolve().parent.parent
LONG_TITLE_200 = "  Tytuł   z   wieloma   spacjami  " + "x" * 166
SHORT_TITLE_50 = "Tytuł z wieloma spacjami " + "x" * 24 + "…"
assert len(LONG_TITLE_200) == 200 and len(SHORT_TITLE_50) == 50


def _agp109_task() -> dict[str, Any]:
    return {
        "ticket": "AGP-109",
        "title": "Odrzucone w QA",
        "status": "QA_FAILED",
        "allowed_paths": ["src/a.py", "tests/test_a.py"],
        "depends_on": ["AGP-100"],
        "is_blocked": False,
        "blocked_by": [],
        "path_conflicts_with": [],
        "worktree_path": "/wt/agp109",
        "primary_role": "python-backend-developer",
        "verifier_role": "contract-fence-reviewer",
        "verifier_kind": "readonly",
        "verification_round": 2,
        "dependency_warnings": [{"code": "unknown", "ticket": "X-1"}, {"code": "self", "ticket": "AGP-109"}],
        "qa_dispatch": {"state": "awaiting_fix", "round": 2, "last_error": None},
        "role": "python-backend-developer",
        "blocked_by_repo": {},
        "has_dependency_cycle": False,
        "fence_committed": True,
        "alpha_extra": "wartość",
        "empty_str": "",
        "empty_null": None,
    }


def _sample_pulse() -> dict[str, Any]:
    return {
        "status": "ok",
        "timestamp": "2026-11-24T11:08:59Z",
        "repositories": [
            {
                "name": "AgentPulse",
                "branch": "main",
                "clean": True,
                "tasks": [
                    {"ticket": "AGP-100", "title": "Zamknięte z kartą", "status": "CLOSED", "allowed_paths": ["secret/closed.py"], "worktree_path": "/wt/closed"},
                    {"ticket": "AGP-101", "title": "Brak płotu", "status": "NEED_FENCE", "allowed_paths": ["secret/nf.py"]},
                    {"ticket": "AGP-102", "title": "Szkic płotu", "status": "DRAFT"},
                    {"ticket": "AGP-103", "title": "Zablokowane ogrodzone", "status": "FENCED", "is_blocked": True, "blocked_by": ["AGP-105", "AGP-106", "AGP-107", "AGP-108"]},
                    {"ticket": "AGP-104", "title": "Gotowe do startu", "status": "FENCED", "is_blocked": False},
                    {"ticket": "AGP-105", "title": "Gotowe poza sprintem", "status": "FENCED", "is_blocked": False},
                    {"ticket": "AGP-106", "title": LONG_TITLE_200, "status": "IN_PROGRESS", "worktree_path": "/wt/agp106"},
                    {"ticket": "AGP-107", "title": "W toku bez karty", "status": "IN_PROGRESS"},
                    {"ticket": "AGP-108", "title": "Weryfikacja bez rundy", "status": "IN_VERIFICATION"},
                    _agp109_task(),
                    {"ticket": "AGP-110", "title": "Gotowe do odbioru", "status": "READY_FOR_REVIEW", "allowed_paths": ["secret/rev.py"]},
                    {"ticket": "AGP-111", "title": "Status spoza zbioru", "status": "CUSTOM_EXOTIC_STATUS_OVER_20"},
                ],
            },
            {
                "name": "monthly_report",
                "branch": "feat/long-branch-name-over-twenty",
                "clean": False,
                "tasks": [{"ticket": "MR-011", "title": "Zadanie MR", "status": "FENCED", "is_blocked": False}],
            },
        ],
    }


def _sample_agents() -> dict[str, Any]:
    return {
        "agents": [
            {"name": "supervisor", "role": "supervisor", "status": "working", "has_pending_question": False, "pending_questions_count": 0},
            {"name": "AGP-106", "role": "worker", "status": "working", "has_pending_question": True, "pending_questions_count": 2},
            {"name": "AGP-110", "role": "worker", "status": "idle", "has_pending_question": False, "pending_questions_count": 0},
            {"name": "AGP-100", "role": "worker", "status": "idle", "has_pending_question": False, "pending_questions_count": 0},
        ],
    }


def _sample_daemon() -> dict[str, Any]:
    return {
        "mode": "manual",
        "global_pause": False,
        "active_agents_count": 1,
        "max_concurrent_agents": 4,
        "repositories": {
            "AgentPulse": {"outside_sprint_skipped": ["AGP-105"]},
            "monthly_report": {"outside_sprint_skipped": ["MR-011"]},
        },
    }


def test_a_overview_exact_golden_output_and_omits_paths() -> None:
    out = render_overview(_sample_pulse(), _sample_agents(), _sample_daemon())
    expected = (
        "stan 2026-11-24T11:08:59Z · demon manual · agenci 1/4\n"
        "DO ODBIORU (1)\n"
        "  AGP-110 · karta: idle — Gotowe do odbioru\n"
        "PYTANIA (1)\n"
        "  AGP-106 — pytań: 2\n"
        "QA (2)\n"
        "  AGP-108 IN_VERIFICATION r1 — Weryfikacja bez rundy\n"
        "  AGP-109 QA_FAILED r2 qa:awaiting_fix — Odrzucone w QA\n"
        "W TOKU (2)\n"
        f"  AGP-106 · karta: working PYTANIE — {SHORT_TITLE_50}\n"
        "  AGP-107 · karta: brak — W toku bez karty\n"
        "GOTOWE DO STARTU (3)\n"
        "  AGP-104 — Gotowe do startu\n"
        "  AGP-105 (poza Sprintem) — Gotowe poza sprintem\n"
        "  MR-011 (poza Sprintem) — Zadanie MR\n"
        "INNE KARTY (2)\n"
        "  supervisor (supervisor) working\n"
        "  AGP-100 (worker) idle\n"
        "treść pytań: questions\n"
        "AgentPulse czyste main · CLOSED:1 DRAFT:1 FENCED:3 IN_PROGRESS:2 IN_VERIFICATION:1 NEED_FENCE:1 QA_FAILED:1 READY_FOR_REVIEW:1 inne:1\n"
        "monthly_report BRUDNE feat/long-branch-na… · FENCED:1\n"
    )
    assert out == expected
    assert out.endswith("\n") and not out.endswith("\n\n")
    for forbidden in ("secret/closed.py", "secret/nf.py", "secret/rev.py", "/wt/agp106", "/wt/agp109", "/wt/closed"):
        assert forbidden not in out


def test_a_overview_zero_headers_pause_and_overflow_card_not_in_other() -> None:
    tasks = [{"ticket": f"AGP-{i:03d}", "title": f"Zadanie {i}", "status": "READY_FOR_REVIEW"} for i in range(1, 10)]
    pulse = {"timestamp": "2026-11-24T12:00:00Z", "repositories": [{"name": "R", "branch": "main", "clean": True, "tasks": tasks}]}
    agents = {"agents": [{"name": "AGP-009", "role": "worker", "status": "idle", "has_pending_question": False, "pending_questions_count": 0}]}
    daemon = {"mode": "auto", "global_pause": True, "active_agents_count": 0, "max_concurrent_agents": 2, "repositories": {}}
    out = render_overview(pulse, agents, daemon)
    assert out.startswith("stan 2026-11-24T12:00:00Z · demon auto PAUZA · agenci 0/2\n")
    assert "DO ODBIORU (9)\n" in out and "\n  … +1\n" in out
    assert "PYTANIA (0)\nQA (0)\nW TOKU (0)\nGOTOWE DO STARTU (0)\nINNE KARTY (0)\n" in out
    assert "treść pytań: questions" not in out


def test_b_tasks_default_order_and_status_filter() -> None:
    out = render_tasks(_sample_pulse(), _sample_daemon(), "AgentPulse")
    expected = (
        "AgentPulse · 11 zadań\n"
        "AGP-110 READY_FOR_REVIEW — Gotowe do odbioru\n"
        "AGP-109 QA_FAILED — Odrzucone w QA\n"
        "AGP-108 IN_VERIFICATION — Weryfikacja bez rundy\n"
        f"AGP-106 IN_PROGRESS — {SHORT_TITLE_50}\n"
        "AGP-107 IN_PROGRESS — W toku bez karty\n"
        "AGP-103 FENCED blokuje: AGP-105,AGP-106,AGP-107,+1 — Zablokowane ogrodzone\n"
        "AGP-104 FENCED — Gotowe do startu\n"
        "AGP-105 FENCED (poza Sprintem) — Gotowe poza sprintem\n"
        "AGP-102 DRAFT — Szkic płotu\n"
        "AGP-101 NEED_FENCE — Brak płotu\n"
        "AGP-111 CUSTOM_EXOTIC_STATU… — Status spoza zbioru\n"
    )
    assert out == expected

    closed_out = render_tasks(_sample_pulse(), _sample_daemon(), "AgentPulse", status="CLOSED")
    assert closed_out == "AgentPulse · 1 zadań (CLOSED)\nAGP-100 CLOSED — Zamknięte z kartą\n"


def test_b_task_detail_order_types_and_full_fields() -> None:
    out = render_task(_sample_pulse(), "AgentPulse", "AGP-109")
    expected = (
        "ticket: AGP-109\n"
        "title: Odrzucone w QA\n"
        "status: QA_FAILED\n"
        "allowed_paths: src/a.py, tests/test_a.py\n"
        "depends_on: AGP-100\n"
        "is_blocked: nie\n"
        "worktree_path: /wt/agp109\n"
        "primary_role: python-backend-developer\n"
        "verifier_role: contract-fence-reviewer\n"
        "verifier_kind: readonly\n"
        "verification_round: 2\n"
        "dependency_warnings: code=unknown, ticket=X-1 | code=self, ticket=AGP-109\n"
        "qa_dispatch: state=awaiting_fix, round=2\n"
        "role: python-backend-developer\n"
        "has_dependency_cycle: nie\n"
        "alpha_extra: wartość\n"
        "fence_committed: tak\n"
    )
    assert out == expected
    full_title_out = render_task(_sample_pulse(), "AgentPulse", "AGP-106")
    assert f"title: {LONG_TITLE_200}\n" in full_title_out


def test_b_questions_view_omits_raw_output_and_answers() -> None:
    huge_raw = "RAW_SECRET_DUMP_" + ("Z" * 50_000)
    payload = {
        "total_pending_human_count": 1,
        "total_resolved_count": 4,
        "herdr_available": True,
        "pending_human": {
            "AGP-106": [{
                "id": "q-42",
                "ticket": "AGP-106",
                "question": "  Czy\n  zostawić   opcję  A?  ",
                "raw_output": huge_raw,
                "planner_answer": "PLANNER_HIDDEN_TEXT",
                "human_answer": "HUMAN_HIDDEN_TEXT",
                "created_at": 1795518539.8,  # 2026-11-24T11:08:59Z -> obcięte do 11:08Z
            }],
        },
    }
    out = render_questions(payload)
    assert out == (
        "PYTANIA (1)\n"
        "  AGP-106 q-42 2026-11-24T11:08Z — Czy zostawić opcję A?\n"
        "rozwiązane przez Planistę: 4 · czeka na Zarządcę: 0 · herdr: dostępny\n"
    )
    for forbidden in ("RAW_SECRET_DUMP_", "PLANNER_HIDDEN_TEXT", "HUMAN_HIDDEN_TEXT"):
        assert forbidden not in out


def test_b_sprint_four_selection_variants_and_empty_sprints() -> None:
    s1 = {"id": "S-01", "state": "done", "done": 2, "total": 2, "goal": "Cel jeden", "items": [{"ticket": "AGP-1", "status": "CLOSED", "blocked_by": [], "title": "Pierwsze"}]}
    s2 = {"id": "S-02", "state": "active", "done": 1, "total": 2, "goal": "Cel aktywny", "items": [{"ticket": "AGP-2", "status": "IN_PROGRESS", "blocked_by": ["AGP-1"], "title": "Aktywne"}]}
    s3 = {"id": "S-03", "state": "planned", "done": 0, "total": 1, "goal": "Cel planowany", "items": [{"ticket": "AGP-3", "status": "FENCED", "blocked_by": [], "title": "Planowane"}]}

    out_active = render_sprint({"product": {"sprints": [s1, s2, s3], "outside_sprint": [{"ticket": "AGP-9"}]}})
    assert out_active == (
        "S-01 done 2/2 — Cel jeden\nS-02 active 1/2 — Cel aktywny\nS-03 planned 0/1 — Cel planowany\n"
        "\nS-02 (active)\nAGP-2 IN_PROGRESS blokuje: AGP-1 — Aktywne\npoza Sprintem: 1\n"
    )
    out_planned = render_sprint({"product": {"sprints": [s1, s3], "outside_sprint": []}})
    assert "\n\nS-03 (planned)\nAGP-3 FENCED — Planowane\npoza Sprintem: 0\n" in out_planned

    out_last = render_sprint({"product": {"sprints": [s1], "outside_sprint": []}})
    assert out_last == "S-01 done 2/2 — Cel jeden\n\nS-01 (done)\nAGP-1 CLOSED — Pierwsze\npoza Sprintem: 0\n"

    out_arg = render_sprint({"product": {"sprints": [s1, s2, s3], "outside_sprint": []}}, sprint_id="S-01")
    assert "\n\nS-01 (done)\nAGP-1 CLOSED — Pierwsze\npoza Sprintem: 0\n" in out_arg

    assert render_sprint({"product": {"sprints": [], "outside_sprint": [{"t": 1}, {"t": 2}]}}) == "poza Sprintem: 2\n"


def test_b_row_limits_overview_and_tasks() -> None:
    tasks_41 = [{"ticket": f"T-{i}", "status": "FENCED", "is_blocked": False, "title": f"Zad {i}"} for i in range(41)]
    repos = [{"name": "R0", "branch": "main", "clean": True, "tasks": tasks_41}] + [
        {"name": f"R{r}", "branch": "main", "clean": True, "tasks": [{"ticket": f"X-{r}", "status": "FENCED", "is_blocked": False, "title": "Z"}]}
        for r in range(1, 6)
    ]
    pulse = {"timestamp": "2026-11-24T12:00:00Z", "repositories": repos}
    ov = render_overview(pulse, {"agents": []}, {"mode": "manual", "active_agents_count": 0, "max_concurrent_agents": 1, "repositories": {}})
    assert "GOTOWE DO STARTU (46)\n" in ov and "\n  … +38\n" in ov and ov.endswith("\n… +1\n")

    tk = render_tasks(pulse, {"repositories": {}}, "R0")
    tk_lines = tk.splitlines()
    assert tk_lines[0] == "R0 · 41 zadań" and tk_lines[-1] == "… +1" and len(tk_lines) == 42


def test_b_row_limits_questions_and_sprint() -> None:
    q_items = [{"id": f"q-{i}", "ticket": "AGP-1", "created_at": 1795518539, "question": f"Pyt {i}"} for i in range(16)]
    qs = render_questions({"total_pending_human_count": 16, "total_resolved_count": 0, "herdr_available": False, "pending_human": {"AGP-1": q_items}})
    q_lines = qs.splitlines()
    assert q_lines[-2] == "  … +1" and q_lines[-1] == "rozwiązane przez Planistę: 0 · czeka na Zarządcę: 0 · herdr: niedostępny" and len(q_lines) == 18

    sp_items = [{"ticket": f"AGP-{j}", "status": "FENCED", "blocked_by": [], "title": f"P {j}"} for j in range(31)]
    sprints = [{"id": f"S-{i:02d}", "state": "active" if i == 1 else "planned", "done": 0, "total": 31, "goal": "G", "items": sp_items} for i in range(1, 17)]
    lines = render_sprint({"product": {"sprints": sprints, "outside_sprint": []}}).splitlines()
    assert lines[15] == "… +1" and lines[17] == "S-01 (active)" and lines[48] == "… +1" and lines[49] == "poza Sprintem: 0"


def test_b_lookup_errors_report_up_to_20_available_values() -> None:
    pulse = {"repositories": [{"name": f"Repo{i}", "tasks": [{"ticket": f"AGP-{j}"} for j in range(25)]} for i in range(25)]}
    with pytest.raises(ViewLookupError) as e_repo:
        render_tasks(pulse, {}, "Brak")
    assert str(e_repo.value).startswith("nieznane repozytorium 'Brak'; dostępne: Repo0, ")
    assert len(str(e_repo.value).split("dostępne: ")[1].split(", ")) == 20

    with pytest.raises(ViewLookupError) as e_task:
        render_task(pulse, "Repo0", "AGP-999")
    assert str(e_task.value).startswith("nieznane zadanie 'AGP-999'; dostępne: AGP-0, ")
    assert len(str(e_task.value).split("dostępne: ")[1].split(", ")) == 20

    with pytest.raises(ViewLookupError) as e_sp:
        render_sprint({"product": {"sprints": [{"id": "S-01", "state": "active"}], "outside_sprint": []}}, sprint_id="S-99")
    assert str(e_sp.value) == "nieznane Sprint 'S-99'; dostępne: S-01"


def _synthetic_repo(repo_idx: int) -> dict[str, Any]:
    statuses = list(TASK_STATUSES)
    tasks = [
        {
            "ticket": f"R{repo_idx:02d}-{i:05d}",
            "title": f"Zadanie {i} " + "T" * 188,
            "status": statuses[i % len(statuses)],
            "is_blocked": (i % 16 == 2),
            "blocked_by": [f"B{repo_idx:02d}-{j:05d}" for j in range(6)],
            "allowed_paths": [f"src/pkg_{repo_idx}/mod_{k:02d}/" + "p" * 82 for k in range(30)],
            "verification_round": 2,
            "qa_dispatch": {"state": "running_state_" + "s" * 20},
        }
        for i in range(300)
    ]
    return {"name": f"repo-{repo_idx:02d}-" + "r" * 56, "branch": f"feat/branch-{repo_idx:02d}-" + "b" * 49, "clean": repo_idx % 2 == 0, "tasks": tasks}


def _synthetic_heavy_data() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any], dict[str, Any]]:
    repos = [_synthetic_repo(r) for r in range(10)]
    pulse = {"timestamp": "2026-11-24T11:08:59.123456Z", "repositories": repos}
    agents = {"agents": [
        {"name": f"card-{i:02d}-" + "c" * 56, "role": f"role-{i:02d}-" + "r" * 56, "status": f"stat-{i:02d}-" + "s" * 56, "has_pending_question": True, "pending_questions_count": 3}
        for i in range(20)
    ]}
    daemon = {"mode": "auto_mode_" + "m" * 20, "global_pause": True, "active_agents_count": 10, "max_concurrent_agents": 20,
              "repositories": {r["name"]: {"outside_sprint_skipped": [r["tasks"][2]["ticket"], r["tasks"][10]["ticket"]]} for r in repos}}
    questions = {"total_pending_human_count": 50, "total_resolved_count": 20, "herdr_available": True, "pending_human": {
        f"R00-{i:05d}": [{"id": f"q-{i:02d}-" + "i" * 25, "ticket": f"R00-{i:05d}", "created_at": 1795518539, "question": "Q" * 1000, "raw_output": "X" * 20_000}]
        for i in range(50)
    }}
    items_40 = [{"ticket": f"R00-{i:05d}", "status": TASK_STATUSES[i % len(TASK_STATUSES)], "blocked_by": [f"B00-{j:05d}" for j in range(6)], "title": "T" * 200} for i in range(40)]
    product = {"product": {
        "sprints": [{"id": f"S-{s:02d}", "state": "active" if s == 1 else "planned", "done": 10, "total": 40, "goal": "G" * 300, "items": items_40} for s in range(1, 16)],
        "outside_sprint": [{"ticket": f"O-{i}"} for i in range(50)],
    }}
    return pulse, agents, daemon, questions, product


def test_c_synthetic_heavy_views_fit_within_8000_chars_without_truncation() -> None:
    pulse, agents, daemon, questions, product = _synthetic_heavy_data()
    first_repo = pulse["repositories"][0]["name"]
    first_ticket = pulse["repositories"][0]["tasks"][0]["ticket"]
    views = {
        "overview": render_overview(pulse, agents, daemon),
        "tasks": render_tasks(pulse, daemon, first_repo),
        "questions": render_questions(questions),
        "sprint": render_sprint(product),
    }
    for name, out in views.items():
        assert len(out) <= MAX_OUTPUT_CHARS, f"{name} przekroczył {MAX_OUTPUT_CHARS}: {len(out)}"
        assert "… obcięto " not in out, f"{name} nie powinien być obcinany"
        assert out.endswith("\n") and not out.endswith("\n\n")
    task_out = truncate_output(render_task(pulse, first_repo, first_ticket))
    assert len(task_out) <= MAX_OUTPUT_CHARS


def test_c_truncate_output_multiline_and_singleline() -> None:
    multiline = "".join(f"linia-{i:03d}-" + ("a" * 89) + "\n" for i in range(200))
    assert len(multiline) == 20_000
    out_multi = truncate_output(multiline)
    assert len(out_multi) <= MAX_OUTPUT_CHARS
    lines = out_multi.splitlines()
    kept = "\n".join(lines[:-1]) + "\n"
    expected_n = len(multiline) - len(kept)
    assert lines[-1] == f"… obcięto {expected_n} znaków — zawęź odczyt: overview, tasks, task, questions, sprint"
    assert multiline.startswith(kept) and len(lines[-2]) == 99

    singleline = "x" * 20_000
    out_single = truncate_output(singleline)
    assert len(out_single) <= MAX_OUTPUT_CHARS
    s_lines = out_single.splitlines()
    assert len(s_lines) == 2 and singleline.startswith(s_lines[0])
    expected_single_n = len(singleline) - len(s_lines[0])
    assert s_lines[1] == f"… obcięto {expected_single_n} znaków — zawęź odczyt: overview, tasks, task, questions, sprint"


def _src_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("src"):
            found.append(node.module)
        elif isinstance(node, ast.Import):
            found.extend(alias.name for alias in node.names if alias.name.startswith("src"))
    return found


def test_domain_purity_and_status_set_parity_with_product_api() -> None:
    assert set(TASK_STATUSES) == set(STATUS_TO_COLUMN.keys())
    for mod in _src_imports(REPO_ROOT / "src" / "domain" / "supervisor_views.py"):
        assert mod.startswith("src.domain"), f"Niedozwolony import poza domeną: {mod}"
