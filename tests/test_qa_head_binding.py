"""Testy wiązania werdyktu QA z ocenionym HEAD i odbioru bez brudnego worktree (AGP-182).

Wyrocznia: płot AGP-182 („Zachowanie po zmianie” pkt 1–8), kontrakt `pulse-api` 1.37.0 i jego schemat.
(i) status z prawdziwej historii git; (ii) `start` zapisuje pełny SHA HEAD, brudny worktree ⇒ bez karty;
(iii) `finish` przy innym HEAD ⇒ `head_changed` bez commita, przy tym samym ⇒ `Recenzja-HEAD:` przed `Refs:`;
(iv) nadzór: błędy nieaktualnej recenzji nie liczą się do prób; (v) odbiór odmawia przy brudnym worktree zadania;
(vi) kontrakt i schemat; (vii) prompt workera i notatka okna zadania.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.domain.fences.status import keep_impl_after_pass, summarize_verification
from src.domain.qa_head import stale_record_fields, with_reviewed_head
from src.herdr_agents import AgentResult
from src.prompts import build_agent_prompt
from src.qa_dispatch_state import format_time
from src.qa_handoff import STATUS_CONFIG_ERROR, AttemptOutcome
from src.scan_cache import invalidate
from src.scanner import scan_tasks
from tests.test_qa_handoff import NONCE, ROLE, TAB, TICKET, FakeChannel, FakeTabs, build_repo, head, idle_info, make_run, reply, run_git, task_of
from tests.test_qa_handoff import fixed_nonce  # noqa: F401  fixture stałego kodu próby
from tests.test_qa_pipeline_js import NODE, _call, _qa
from tests.test_qa_supervisor import FakeClock, make_deps, make_supervisor, make_task, poll, seed_running_record
from tests.test_qa_supervisor import repo_dir  # noqa: F401  fixture pustego katalogu repozytorium
from tests.test_task_manager import _repo_with_task_worktree, _signoff_agp056

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = json.loads((ROOT / "contracts" / "pulse-api.json").read_text(encoding="utf-8"))
SCHEMA = json.loads((ROOT / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))
SHA = "0123456789abcdef0123456789abcdef01234567"
WORKER_SENTENCE = "   - Stopkę 'Etap: implementacja-gotowa' dajesz wyłącznie na ostatnim commicie zadania; po nim nie zmieniasz już plików w worktree."


def status_of(repo: Path) -> tuple[str, int]:
    invalidate(repo)
    task = next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)
    return task["status"], int(task.get("verification_round") or 0)


def commit_file(repo: Path, rel: str, text: str, message: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    run_git(repo, "add", rel)
    run_git(repo, "commit", "-q", "-m", f"{message}\n\nRefs: {TICKET}")
    return head(repo)


def commit_pass(repo: Path) -> None:
    run_git(repo, "commit", "-q", "--allow-empty", "-m",
            f"docs(qa): werdykt\n\nEtap: weryfikacja\nWeryfikacja: PASS\nRecenzent: {ROLE}\nRefs: {TICKET}")


def validator(name: str) -> jsonschema.Draft202012Validator:
    return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": SCHEMA["$defs"]})


# ---------------------------------------------------------------- (i) status

def test_i_code_commit_after_pass_opens_next_round_fence_commit_does_not(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    commit_pass(repo)
    assert status_of(repo) == ("READY_FOR_REVIEW", 1)
    fence = (repo / "docs" / "tasks" / f"{TICKET}.md").read_text(encoding="utf-8")
    commit_file(repo, f"docs/tasks/{TICKET}.md", fence + "\nDopisek po PASS.\n", "docs(tasks): płot")
    assert status_of(repo) == ("READY_FOR_REVIEW", 1), "commit samego płotu nie daje impl"
    commit_file(repo, "src/core.py", "# poprawka po PASS\n", "fix(core): po PASS")
    assert status_of(repo) == ("IN_VERIFICATION", 2)


def test_i_impl_changes_nothing_in_verification_and_qa_failed() -> None:
    assert summarize_verification(["ready", "impl"]) == ("IN_VERIFICATION", 1)
    assert summarize_verification(["ready", "fail", "impl"]) == ("QA_FAILED", 1)
    assert summarize_verification(["ready", "pass", "impl", "impl"]) == ("IN_VERIFICATION", 2)
    assert keep_impl_after_pass(["impl", "ready", "impl", "pass", "impl"]) == ["ready", "pass", "impl"]


# ---------------------------------------------------------------- (ii) (iii) próba recenzji

def test_ii_iii_start_records_full_head_and_verdict_commit_carries_it(tmp_path: Path, fixed_nonce: str) -> None:
    repo = build_repo(tmp_path / "Repo")
    reviewed = head(repo)
    reports: list[dict[str, Any]] = []
    run, _deps, _buf = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{fixed_nonce}: PASS")), FakeTabs(), reports=reports)
    outcome = run.start()
    assert outcome.status == "pass"
    starting = next(r for r in reports if r.get("state") == "starting")
    assert starting["reviewed_head"] == reviewed and len(reviewed) == 40
    body = run_git(repo, "log", "-1", "--pretty=%B").strip().splitlines()
    assert body[-2:] == [f"Recenzja-HEAD: {reviewed}", f"Refs: {TICKET}"]
    assert run_git(repo, "rev-parse", "HEAD~1").strip() == reviewed


def test_ii_dirty_worktree_blocks_start_without_card(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    (repo / "src" / "wip.py").write_text("# praca workera\n", encoding="utf-8")
    tabs = FakeTabs()
    run, _deps, _buf = make_run(repo, FakeChannel(), tabs)
    outcome = run.start()
    assert outcome.status == STATUS_CONFIG_ERROR and outcome.error.startswith("worktree_dirty")
    assert tabs.opened == []


def test_iii_finish_after_new_commit_is_head_changed_and_closes_card(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    tabs = FakeTabs()
    run, _deps, _buf = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs, nonce=NONCE)
    run.reviewed_head = head(repo)
    after = commit_file(repo, "src/core.py", "# zmiana po starcie recenzji\n", "feat(core): dalsza praca")
    outcome = run.finish("w1:p9")
    assert outcome.status == STATUS_CONFIG_ERROR and outcome.error.startswith("head_changed")
    assert head(repo) == after, "brak commita werdyktu"
    assert tabs.closed_tabs == [TAB]


def test_iii_finish_without_reviewed_head_keeps_old_message(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    run, _deps, _buf = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), FakeTabs(), nonce=NONCE)
    assert run.finish("w1:p9").status == "pass"
    assert "Recenzja-HEAD" not in run_git(repo, "log", "-1", "--pretty=%B")


def test_with_reviewed_head_inserts_before_last_refs_only() -> None:
    message = "tytuł\n\nRefs: AGP-1 w treści\nEtap: weryfikacja\nRefs: AGP-1"
    assert with_reviewed_head(message, SHA) == f"tytuł\n\nRefs: AGP-1 w treści\nEtap: weryfikacja\nRecenzja-HEAD: {SHA}\nRefs: AGP-1"


# ---------------------------------------------------------------- (iv) nadzór

def test_iv_resume_with_done_card_and_new_head_is_head_changed_then_new_start(tmp_path: Path) -> None:
    repo = build_repo(tmp_path / "Repo")
    clock = FakeClock()
    seed_running_record(tmp_path, repo.name, nonce=NONCE, reviewed_head=head(repo))
    after = commit_file(repo, "src/core.py", "# zmiana po PASS na ekranie\n", "feat(core): dalsza praca")
    tabs = FakeTabs()
    channel = FakeChannel(infos=[idle_info("done", cwd=str(repo))], screen=reply(f"WERDYKT-{NONCE}: PASS"))
    sup = make_supervisor(tmp_path, deps=make_deps(channel, tabs), clock=clock, scan=lambda _r: [task_of(repo)])
    assert sup.request(repo, TICKET, force=True).accepted and sup.wait_idle(20.0)
    assert head(repo) == after, "„Wznów” nie zapisuje starego werdyktu na nowym HEAD"
    rec = sup.store.get(repo.name, TICKET)
    assert rec["state"] == "cooldown" and rec["last_error"].startswith("head_changed")
    assert rec["next_retry_at"] == format_time(clock.now) and rec["attempts"] == 0
    assert rec["pane_id"] is None and rec["reviewed_head"] is None and tabs.closed_tabs == [TAB]
    channel._infos = [idle_info("idle", cwd=str(repo)), idle_info("working", cwd=str(repo))]
    channel._delegate = [AgentResult("timeout")]
    entries = poll(sup, repo, [task_of(repo)])
    assert entries and entries[0]["launch_result"]["mode"] == "start" and sup.wait_idle(20.0)


def test_iv_head_changed_from_review_fn_keeps_attempts(tmp_path: Path, repo_dir: Path) -> None:
    clock = FakeClock()
    outcome = AttemptOutcome(STATUS_CONFIG_ERROR, "head_changed: nowy HEAD")
    sup = make_supervisor(tmp_path, review_fn=lambda **_kw: outcome, clock=clock)
    sup.store.update(repo_dir.name, TICKET, round=1, state="cooldown", attempts=2, reviewed_head=SHA)
    poll(sup, repo_dir, [make_task()])
    assert sup.wait_idle(10.0)
    rec = sup.store.get(repo_dir.name, TICKET)
    assert rec["state"] == "cooldown" and rec["attempts"] == 2 and rec["next_retry_at"] == format_time(clock.now)
    assert rec["reviewed_head"] is None


def test_iv_three_dirty_worktrees_never_exhaust(tmp_path: Path, repo_dir: Path) -> None:
    clock = FakeClock()
    calls: list[int] = []

    def review(**_kw: Any) -> AttemptOutcome:
        calls.append(1)
        return AttemptOutcome(STATUS_CONFIG_ERROR, "worktree_dirty: niezatwierdzone zmiany")

    sup = make_supervisor(tmp_path, review_fn=review, clock=clock)
    for _ in range(4):
        poll(sup, repo_dir, [make_task()])
        assert sup.wait_idle(10.0)
        rec = sup.store.get(repo_dir.name, TICKET)
        assert rec["state"] == "cooldown" and rec["attempts"] == 0
        clock.advance(sup.config().retry_cooldown_s + 1)
    assert len(calls) == 4


@pytest.mark.parametrize("result", [{"status": "fail", "verdict": "FAIL"}, {"status": "error", "message": "agent_not_found"}])
def test_iv_fail_and_cleared_failure_reset_reviewed_head(tmp_path: Path, repo_dir: Path, result: dict[str, Any]) -> None:
    sup = make_supervisor(tmp_path, review_fn=lambda **_kw: result)
    sup.store.update(repo_dir.name, TICKET, round=1, state="cooldown", attempts=0, reviewed_head=SHA)
    poll(sup, repo_dir, [make_task()])
    assert sup.wait_idle(10.0)
    assert sup.store.get(repo_dir.name, TICKET)["reviewed_head"] is None


def test_iv_vi_snapshot_has_reviewed_head_only_when_known_and_matches_schema(tmp_path: Path) -> None:
    sup = make_supervisor(tmp_path)
    sup.store.update("Repo", TICKET, round=1, state="running")
    assert "reviewed_head" not in sup.snapshot("Repo")[TICKET]
    sup.store.update("Repo", TICKET, reviewed_head=SHA)
    entry = sup.snapshot("Repo")[TICKET]
    assert entry["reviewed_head"] == SHA
    validator("qa_dispatch").validate(entry)
    with pytest.raises(jsonschema.ValidationError):
        validator("qa_dispatch").validate({**entry, "reviewed_head": "787551c"})
    validator("qa_dispatch").validate({**entry, "reviewed_head": None})


def test_stale_record_fields_delay_depends_on_error() -> None:
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    dirty = stale_record_fields("worktree_dirty: x", now, 300.0)
    assert (dirty["next_retry_at"] - now).total_seconds() == 300.0 and "attempts" not in dirty
    assert stale_record_fields("head_changed: x", now, 300.0)["next_retry_at"] == now


# ---------------------------------------------------------------- (v) odbiór

def test_v_signoff_refuses_dirty_task_worktree_without_touching_it(tmp_path: Path) -> None:
    from src.task_manager import SignoffError

    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-911")
    (wt / "notatka.txt").write_text("praca workera\n", encoding="utf-8")
    branch_head = run_git(wt, "rev-parse", "HEAD")
    task_text = (wt / "docs" / "tasks" / "AGP-911.md").read_text(encoding="utf-8")
    with pytest.raises(SignoffError) as exc_info:
        _signoff_agp056(repo, "AGP-911", tmp_path / "sb")
    assert exc_info.value.reason == "dirty_task_worktree"
    assert "notatka.txt" in str(exc_info.value) and "repo-AGP-911" in str(exc_info.value)
    assert wt.is_dir() and (wt / "notatka.txt").is_file()
    assert run_git(wt, "rev-parse", "--abbrev-ref", "HEAD").strip() == "feat/AGP-911-odbior"
    assert run_git(wt, "rev-parse", "HEAD") == branch_head
    assert (wt / "docs" / "tasks" / "AGP-911.md").read_text(encoding="utf-8") == task_text


def test_v_signoff_ignores_own_files_of_signoff(tmp_path: Path) -> None:
    repo, wt = _repo_with_task_worktree(tmp_path, "AGP-912")
    run_git(repo, "reset", "-q", "--hard", "HEAD~1")  # Recovery Mode bez rozjazdu main (bez rebase)
    task_file = wt / "docs" / "tasks" / "AGP-912.md"
    closed = task_file.read_text(encoding="utf-8").split("## Odbiór")[0]
    task_file.write_text(closed + "## Odbiór (po zmianie, pisze człowiek)\n- zmieniono: z\n- zmierzono: m\n"
                         "- nie uruchomiono: n\n- co by to obaliło: o\n", encoding="utf-8")
    (wt / "docs" / "plans").mkdir(parents=True)
    (wt / "docs" / "plans" / "backlog.md").write_text(
        "# Backlog\n| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n| `AGP-912` | T | src/ | **ZAMKNIĘTY 2026-11-28** |\n",
        encoding="utf-8")
    assert _signoff_agp056(repo, "AGP-912", tmp_path / "sb")["status"] == "ok"


# ---------------------------------------------------------------- (vi) kontrakt

def _signoff_409_reasons() -> list[str]:
    found: list[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            reasons = node.get("reasons")
            if isinstance(reasons, list) and "dirty_main_tree" in reasons:
                found.extend(reasons)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(CONTRACT)
    return found


def test_vi_contract_version_and_reasons() -> None:
    assert tuple(int(p) for p in CONTRACT["version"].split(".")) >= (1, 37, 0)
    prop = SCHEMA["$defs"]["qa_dispatch"]["properties"]["reviewed_head"]
    assert prop["pattern"] == "^[0-9a-f]{40}$" and "null" in prop["type"]
    assert "reviewed_head" not in SCHEMA["$defs"]["qa_dispatch"]["required"]
    assert "dirty_task_worktree" in _signoff_409_reasons()
    assert "dirty_task_worktree" in SCHEMA["$defs"]["signoff_error_response"]["properties"]["reason"]["enum"]


# ---------------------------------------------------------------- (vii) prompt i GUI

def test_vii_worker_prompt_forbids_changes_after_stage_footer() -> None:
    prompt = build_agent_prompt(TICKET, f"feat/{TICKET}-x", "python-backend-developer", ".claude/agents/x.md", "CLAUDE.md", verifier_role=ROLE)
    lines = prompt.splitlines()
    stage = next(i for i, line in enumerate(lines) if line.startswith("   - Etap: implementacja-gotowa ("))
    assert lines[stage + 1] == WORKER_SENTENCE
    assert WORKER_SENTENCE not in build_agent_prompt(TICKET, f"feat/{TICKET}-x", "python-backend-developer", ".claude/agents/x.md", "CLAUDE.md")


@pytest.mark.skipif(NODE is None, reason="brak node — AGP-182: pomiar w agentpulse-appliance")
def test_vii_modal_note_shows_last_error_when_review_stalled() -> None:
    task = {"ticket": TICKET, "status": "IN_VERIFICATION", "verifier_role": ROLE, "verification_round": 1}
    stalled = _call("modalStageNote", {**task, "qa_dispatch": _qa("exhausted", last_error="worktree_dirty: zmiany")})
    assert "Ostatni błąd: worktree_dirty: zmiany" in stalled
    assert "Ostatni błąd" not in _call("modalStageNote", {**task, "qa_dispatch": _qa("running")})
