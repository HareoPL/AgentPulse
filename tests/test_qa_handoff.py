"""Testy modułu orkiestracji hand-offu Dev -> QA (AGP-051, D-09, D-15).

Wyrocznia:
(a) Zadanie w stanie IN_VERIFICATION po udanej recenzji (PASS) otrzymuje pusty commit ze stopkami
    i przechodzi w stan READY_FOR_REVIEW.
(b) Zadanie po negatywnej recenzji (FAIL) otrzymuje commit i przechodzi w stan QA_FAILED z verification_round=1.
(c) Kolejny FAIL zwiększa rundę do 2; kolejna próba startu QA jest blokowana z komunikatem o konieczności interwencji człowieka.
(d) Detektor pytań: stan blocked buforuje pytanie w buforze pytań.
(e) Karta <TICKET>-qa jest zawsze zamykana po zakończeniu.
(f) Parzystość ze schematem kontraktu pulse-api.schema.json ($defs/task_verify_response).
"""
from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from pathlib import Path
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
if str(_ROOT) not in sys.path or sys.path[0] != str(_ROOT):
    sys.path.insert(0, str(_ROOT))

import jsonschema
import pytest

from src.herdr_agents import AgentChannel, AgentInfo, AgentResult
from src.prompts import build_reviewer_prompt
from src.qa_handoff import QAResult, execute_qa_review
from src.question_buffer import QuestionBuffer
from src.scanner import scan_tasks

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json"


class MockAgentChannel:
    """Atrapa kanału Herdr dla testów weryfikatora QA."""

    def __init__(self, delegate_result: AgentResult | None = None) -> None:
        self.delegate_result = delegate_result or AgentResult(status="done", output="WERDYKT: PASS")
        self.delegate_calls: list[dict[str, Any]] = []
        self.read_output = ""

    def delegate(
        self,
        target: str,
        text: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult:
        self.delegate_calls.append({"target": target, "text": text, "until": until, "timeout_s": timeout_s})
        return self.delegate_result

    def await_state(
        self,
        target: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult:
        return self.delegate_result

    def read(self, target: str, *, lines: int = 25, source: str = "recent") -> str:
        return self.read_output or self.delegate_result.output

    def answer(self, target: str, keys: Sequence[str]) -> bool:
        return True

    def list_agents(self) -> list[AgentInfo]:
        return []


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(repo), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Developer"], cwd=str(repo), check=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(repo), check=True)
    (repo / "docs" / "tasks").mkdir(parents=True, exist_ok=True)
    (repo / "docs" / "plans").mkdir(parents=True, exist_ok=True)
    (repo / "src").mkdir(parents=True, exist_ok=True)
    (repo / "README.md").write_text("# Test Repo\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-m", "chore: init"], cwd=str(repo), check=True)


def _setup_task_in_verification(repo: Path, ticket: str = "AGP-050") -> dict[str, Any]:
    task_file = repo / "docs" / "tasks" / f"{ticket}.md"
    task_file.write_text(
        f"# {ticket} — Zadanie wielorolowe\n\n"
        "> **Rola:** fw-core-developer ➔ qa-hil-engineer\n"
        "> **Wymaga:** brak\n\n"
        "## Cel\nCel testowy\n\n"
        "## Dozwolone ścieżki\n- `src/core.py`\n\n"
        "## Wyrocznia\nTesty zielone.\n",
        encoding="utf-8",
    )
    # Gałąź zadania z commitem implementacji
    subprocess.run(["git", "checkout", "-b", f"feat/{ticket}-test"], cwd=str(repo), check=True)
    (repo / "src" / "core.py").write_text("# implementation\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    msg = f"feat(core): implementacja {ticket}\n\nEtap: implementacja-gotowa\nRefs: {ticket}\nWyrocznia: testy"
    subprocess.run(["git", "commit", "-m", msg], cwd=str(repo), check=True)

    tasks = scan_tasks(repo)
    t_data = next(t for t in tasks if t["ticket"] == ticket)
    assert t_data["status"] == "IN_VERIFICATION"
    assert t_data["verifier_role"] == "qa-hil-engineer"
    return t_data


def test_oracle_a_pass_creates_commit_and_transitions_to_ready_for_review(tmp_path: Path) -> None:
    """Kryterium (a): PASS -> pusty commit i stan READY_FOR_REVIEW."""
    repo = tmp_path / "repo_a"
    _init_git_repo(repo)
    task_data = _setup_task_in_verification(repo, "AGP-050")

    opened_tabs: list[tuple[str, Path, str]] = []
    closed_tabs: list[str] = []

    channel = MockAgentChannel(
        AgentResult(status="done", output="Płot i wyrocznia poprawne.\nWERDYKT: PASS\nUzasadnienie: testy zielone")
    )

    result = execute_qa_review(
        repo_path=repo,
        task_data=task_data,
        agent_channel=channel,
        open_tab_fn=lambda t, d, c: opened_tabs.append((t, d, c)) or True,
        close_tab_fn=lambda t: closed_tabs.append(t) or True,
    )

    assert result.status == "pass"
    assert result.verdict == "PASS"
    assert result.commit_hash is not None
    assert ("AGP-050-qa", repo, "claude --agent qa-hil-engineer") in opened_tabs
    assert "AGP-050-qa" in closed_tabs

    # Weryfikacja commita w historii
    res_log = subprocess.run(
        ["git", "log", "-n", "1", "--pretty=format:%B"],
        cwd=str(repo),
        capture_output=True,
        text=True,
        check=True,
    )
    commit_body = res_log.stdout
    assert "Etap: weryfikacja" in commit_body
    assert "Weryfikacja: PASS" in commit_body
    assert "Recenzent: qa-hil-engineer" in commit_body
    assert "Refs: AGP-050" in commit_body

    # Skan zadań: status przeszedł deterministycznie w READY_FOR_REVIEW
    tasks_after = scan_tasks(repo)
    t_after = next(t for t in tasks_after if t["ticket"] == "AGP-050")
    assert t_after["status"] == "READY_FOR_REVIEW"


def test_oracle_b_fail_creates_commit_and_transitions_to_qa_failed(tmp_path: Path) -> None:
    """Kryterium (b): FAIL -> commit i stan QA_FAILED z round=1."""
    repo = tmp_path / "repo_b"
    _init_git_repo(repo)
    task_data = _setup_task_in_verification(repo, "AGP-051")

    channel = MockAgentChannel(
        AgentResult(status="done", output="Brak testu jednostkowego.\nWERDYKT: FAIL\nBrak pokrycia kodu.")
    )

    result = execute_qa_review(
        repo_path=repo,
        task_data=task_data,
        agent_channel=channel,
        open_tab_fn=lambda t, d, c: True,
        close_tab_fn=lambda t: True,
    )

    assert result.status == "fail"
    assert result.verdict == "FAIL"
    assert result.commit_hash is not None

    tasks_after = scan_tasks(repo)
    t_after = next(t for t in tasks_after if t["ticket"] == "AGP-051")
    assert t_after["status"] == "QA_FAILED"
    assert t_after["verification_round"] == 1


def test_oracle_c_second_fail_and_escalation(tmp_path: Path) -> None:
    """Kryterium (c): Dwa niepowodzenia (FAIL) -> blokada w 3 rundzie z eskalacją do człowieka."""
    repo = tmp_path / "repo_c"
    _init_git_repo(repo)
    task_data = _setup_task_in_verification(repo, "AGP-052")

    channel = MockAgentChannel(
        AgentResult(status="done", output="Błąd w logice.\nWERDYKT: FAIL\nTesty oblewają.")
    )

    # Runda 1: Pierwszy FAIL
    res1 = execute_qa_review(repo, task_data, channel, open_tab_fn=lambda *_: True, close_tab_fn=lambda *_: True)
    assert res1.verdict == "FAIL"

    tasks_r1 = scan_tasks(repo)
    t_r1 = next(t for t in tasks_r1 if t["ticket"] == "AGP-052")
    assert t_r1["status"] == "QA_FAILED"
    assert t_r1["verification_round"] == 1

    # Deweloper poprawia kod i zgłasza gotowość implementacji w kolejnym commicie (runda 2)
    (repo / "src" / "core.py").write_text("# fix 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=str(repo), check=True)
    msg2 = "fix(core): poprawka po r1\n\nEtap: implementacja-gotowa\nRefs: AGP-052\nWyrocznia: testy"
    subprocess.run(["git", "commit", "-m", msg2], cwd=str(repo), check=True)

    tasks_r2_ready = scan_tasks(repo)
    t_r2 = next(t for t in tasks_r2_ready if t["ticket"] == "AGP-052")
    assert t_r2["status"] == "IN_VERIFICATION"
    assert t_r2["verification_round"] == 2

    # Runda 2: Drugi FAIL
    res2 = execute_qa_review(repo, t_r2, channel, open_tab_fn=lambda *_: True, close_tab_fn=lambda *_: True)
    assert res2.verdict == "FAIL"

    tasks_r2_failed = scan_tasks(repo)
    t_r2_fail = next(t for t in tasks_r2_failed if t["ticket"] == "AGP-052")
    assert t_r2_fail["status"] == "QA_FAILED"
    assert t_r2_fail["verification_round"] == 2

    # Próba kolejnej recenzji bez interwencji człowieka -> blokada (escalated)
    channel.delegate_calls.clear()
    res3 = execute_qa_review(repo, t_r2_fail, channel, open_tab_fn=lambda *_: True, close_tab_fn=lambda *_: True)
    assert res3.status == "escalated"
    assert res3.verdict is None
    assert "interwencja człowieka" in res3.message.lower()
    # Agent nie był powoływany ani wywoływany
    assert len(channel.delegate_calls) == 0


def test_reviewer_blocked_buffers_question(tmp_path: Path) -> None:
    """Kryterium: blocked -> pytanie buforowane w buforze pytań."""
    repo = tmp_path / "repo_blocked"
    _init_git_repo(repo)
    task_data = _setup_task_in_verification(repo, "AGP-053")

    q_text = "Czy parametr timeout_s ma być konfigurowalny w pliku agentpulse.json?"
    channel = MockAgentChannel(AgentResult(status="blocked", output=q_text))
    buffer = QuestionBuffer()

    result = execute_qa_review(
        repo,
        task_data,
        channel,
        question_store=buffer,
        open_tab_fn=lambda *_: True,
        close_tab_fn=lambda *_: True,
    )

    assert result.status == "blocked"
    summary = buffer.get_grouped_summary()
    assert summary["total_pending_human_count"] == 0  # początkowo w stanie PENDING_PLANNER
    item = next(iter(buffer._items.values()))
    assert item.ticket == "AGP-053"
    assert item.worker_name == "AGP-053-qa"
    assert item.question == q_text


def test_reviewer_prompt_builder() -> None:
    """Weryfikuje strukturę promptu recenzenta budowanego przez build_reviewer_prompt."""
    prompt = build_reviewer_prompt(
        task_fence="## Cel\nTest cel\n## Dozwolone ścieżki\n- `src/`",
        ticket="AGP-054",
        diff_text="diff --git a/src/a.py b/src/a.py",
        role="qa-hil-engineer",
    )
    assert "qa-hil-engineer" in prompt
    assert "AGP-054" in prompt
    assert "TYLKO DO ODCZYTU" in prompt
    assert "Płot zadania" in prompt
    assert "Wyrocznia" in prompt
    assert "Próba mutacyjna" in prompt
    assert "Standard architektoniczny" in prompt
    assert "WERDYKT: PASS" in prompt
    assert "WERDYKT: FAIL" in prompt


def test_task_verify_response_matches_schema() -> None:
    """Weryfikacja parzystości odpowiedzi QAResult ze schematem contracts/pulse-api.schema.json."""
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    verify_schema = schema["$defs"]["task_verify_response"]

    sample_pass = {
        "status": "pass",
        "ticket": "AGP-050",
        "verdict": "PASS",
        "round": 1,
        "commit_hash": "a1b2c3d",
        "message": "Weryfikacja QA ukończona z werdyktem PASS.",
        "output": "WERDYKT: PASS",
    }
    jsonschema.validate(instance=sample_pass, schema=verify_schema)

    sample_escalated = {
        "status": "escalated",
        "ticket": "AGP-050",
        "verdict": None,
        "round": 2,
        "commit_hash": None,
        "message": "Wymagana interwencja człowieka.",
        "output": "",
    }
    jsonschema.validate(instance=sample_escalated, schema=verify_schema)


def test_mutation_sensitivity_no_commit_leaves_in_verification(tmp_path: Path) -> None:
    """Kontrola mutacyjna: brak commita weryfikacji pozostawia zadanie w IN_VERIFICATION."""
    repo = tmp_path / "repo_mut"
    _init_git_repo(repo)
    task_data = _setup_task_in_verification(repo, "AGP-055")

    channel = MockAgentChannel(AgentResult(status="done", output="WERDYKT: PASS"))

    # Symulacja błędu/mutacji: git_commit_fn niczego nie commituje (noop)
    result = execute_qa_review(
        repo_path=repo,
        task_data=task_data,
        agent_channel=channel,
        git_commit_fn=lambda _d, _m: "",
        open_tab_fn=lambda *_: True,
        close_tab_fn=lambda *_: True,
    )

    tasks_after = scan_tasks(repo)
    t_after = next(t for t in tasks_after if t["ticket"] == "AGP-055")
    # Bez commita stan NIE może przejść do READY_FOR_REVIEW — musi pozostać IN_VERIFICATION
    assert t_after["status"] == "IN_VERIFICATION"
    assert t_after["status"] != "READY_FOR_REVIEW"
