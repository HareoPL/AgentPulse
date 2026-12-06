"""Testy jednej próby przekazania zadania recenzentowi QA (src/qa_handoff.py, AGP-051, AGP-092, D-09, D-15, D-16).

Wyrocznia (atrapy kanału Herdr, kart i zegara; prawdziwe repozytorium git):
(f) wszystkie wywołania `agent.*` niosą `target` = `pane_id` z utworzenia karty, nigdy etykietę;
(d) `open_tab_in_space` zwraca None ⇒ brak zlecenia; (g) limit czasu przy `working` ⇒ karta niezamknięta;
(h) `blocked` ⇒ jedno pytanie i jeden prompt, potem werdykt i commit; (k) ostatnia linia werdyktu po ostatnim znaczniku;
(k2) samo echo promptu ⇒ `no_verdict` bez commita; (k3) bez znacznika (zwinięty prompt) werdykt z całego ekranu; (l) gałąź, brudny worktree, zmiana stanu ⇒ `config_error` bez commita;
(m2) zamknięcie karty: jeden kafel ⇒ `tab.close`, wiele ⇒ `pane.close` samego recenzenta;
(n) `claude --agent <rola>`, zaufanie przed kartą, inne narzędzie albo brak profilu ⇒ `config_error` bez karty.
"""
from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

from src.agent_command import in_task_dir
from src.herdr_agents import AgentInfo, AgentResult
from src.prompts import NONCE_VERDICT_LINE_RE, REVIEW_END_MARKER, VERDICT_LINE_RE
from src.qa_handoff import HerdrTabPort, QAConfig, ReviewDeps, ReviewRun, parse_verdict
from src.question_buffer import QuestionBuffer
from src.scanner import scan_tasks

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json"
TICKET = "AGP-201"
ROLE = "contract-fence-reviewer"
PANE = "w1:p9"
TAB = "w1:t9"
NONCE = "3fa91c07"


@pytest.fixture
def fixed_nonce(monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setattr("src.qa_handoff.new_verdict_nonce", lambda: NONCE)
    return NONCE


class FakeMono:
    """Zegar monotoniczny, którego `sleep` przesuwa czas (bez prawdziwego czekania)."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def idle_info(status: str = "idle", cwd: str | None = None, terminal_id: str = "term-1", session_id: str | None = None) -> AgentInfo:
    return AgentInfo(pane_id=PANE, status=status, agent="claude", terminal_id=terminal_id, cwd=cwd, session_id=session_id)


class FakeChannel:
    """Atrapa `AgentChannel`: zapisuje każde wywołanie z `target`, odpowiedzi ze skryptu (ostatnia się powtarza)."""

    def __init__(self, *, screen: str = "", infos: Sequence[AgentInfo | None] | None = None,
                 delegate: Sequence[AgentResult] = (), await_: Sequence[AgentResult] = ()) -> None:
        self.calls: list[tuple[str, str]] = []
        self.prompts: list[str] = []
        self.screen = screen
        self._infos = list(infos if infos is not None else [idle_info()])
        self._delegate = list(delegate or [AgentResult("done")])
        self._await = list(await_ or [AgentResult("done")])

    @staticmethod
    def _next(items: list[Any]) -> Any:
        return items.pop(0) if len(items) > 1 else items[0]

    def get(self, target: str) -> AgentInfo | None:
        self.calls.append(("get", target))
        return self._next(self._infos)

    def delegate(self, target: str, text: str, *, until: Sequence[str] = (), timeout_s: float = 60.0) -> AgentResult:
        self.calls.append(("delegate", target))
        self.prompts.append(text)
        assert tuple(until) == ("done", "blocked")
        return self._next(self._delegate)

    def await_state(self, target: str, *, until: Sequence[str] = (), timeout_s: float = 60.0) -> AgentResult:
        self.calls.append(("await_state", target))
        return self._next(self._await)

    def read(self, target: str, *, lines: int = 25, source: str = "recent") -> str:
        self.calls.append(("read", target))
        return self.screen

    def answer(self, target: str, keys: Sequence[str]) -> bool:
        self.calls.append(("answer", target))
        return True

    def reply(self, target: str, text: str, *, allow_option: bool = False) -> AgentResult:
        self.calls.append(("reply", target))
        return AgentResult("sent")

    def list_agents(self) -> list[AgentInfo]:
        return []


class FakeTabs:
    """Atrapa `TabPort`: karta recenzenta, snapshot i zamknięcia."""

    def __init__(self, order: list[str] | None = None, *, extra_panes: int = 0) -> None:
        self.order = order if order is not None else []
        self.open_result: dict[str, Any] | None = {"tab": {"tab_id": TAB}, "root_pane": {"pane_id": PANE, "terminal_id": "term-1"}}
        self.opened: list[tuple[str, Path]] = []
        self.commands: list[tuple[str, str]] = []
        self.closed_tabs: list[str] = []
        self.closed_panes: list[str] = []
        self.panes = [{"pane_id": PANE, "tab_id": TAB}] + [{"pane_id": f"w1:p{i}", "tab_id": TAB} for i in range(extra_panes)]

    def open_tab(self, label: str, cwd: Path) -> dict[str, Any] | None:
        self.order.append("open_tab")
        self.opened.append((label, cwd))
        return self.open_result

    def send_command(self, pane_id: str, command: str) -> bool:
        self.commands.append((pane_id, command))
        return True

    def snapshot(self) -> dict[str, Any] | None:
        return {"panes": self.panes}

    def close_tab(self, tab_id: str) -> bool:
        self.closed_tabs.append(tab_id)
        return True

    def close_pane(self, pane_id: str) -> bool:
        self.closed_panes.append(pane_id)
        return True


def reply(*lines: str, echo: bool = True, nonce: str | None = NONCE) -> str:
    """Ekran recenzenta: echo promptu z markerem końca zlecenia, potem odpowiedź."""
    rule = (
        f"słowo WERDYKT, łącznik, kod próby `{nonce}`, dwukropek, spacja i jedno ze słów PASS albo FAIL"
        if nonce is not None
        else "słowo WERDYKT, dwukropek, spacja i jedno ze słów PASS albo FAIL"
    )
    head = f"> Działasz jako niezależny Recenzent... ({rule}).\n{REVIEW_END_MARKER}\n" if echo else ""
    return head + "\n".join(lines) + "\n"


def run_git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True).stdout


def head(repo: Path) -> str:
    return run_git(repo, "rev-parse", "HEAD").strip()


def build_repo(root: Path, ticket: str = TICKET, role: str = ROLE) -> Path:
    """Repozytorium na gałęzi `feat/<ticket>-test` z zadaniem A ➔ recenzent w IN_VERIFICATION (katalog = worktree)."""
    (root / "docs" / "tasks").mkdir(parents=True)
    (root / "docs" / "plans").mkdir(parents=True)
    (root / ".claude" / "agents").mkdir(parents=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    run_git(root, "config", "user.name", "Test")
    run_git(root, "config", "user.email", "test@example.com")
    (root / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Zadanie wielorolowe\n\n> **Rola:** python-backend-developer ➔ {role}\n> **Wymaga:** brak\n\n"
        "## Cel\nCel testowy\n\n## Dozwolone ścieżki\n- `src/core.py`\n",
        encoding="utf-8",
    )
    (root / ".claude" / "agents" / f"{role}.md").write_text(f"---\nname: {role}\ntools: Read, Grep, Glob\n---\nRecenzent.\n", encoding="utf-8")
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", "chore: init")
    run_git(root, "checkout", "-b", f"feat/{ticket}-test")
    (root / "src").mkdir()
    (root / "src" / "core.py").write_text("# implementacja\n", encoding="utf-8")
    run_git(root, "add", ".")
    run_git(root, "commit", "-m", f"feat(core): implementacja {ticket}\n\nEtap: implementacja-gotowa\nRefs: {ticket}\nWyrocznia: test")
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return build_repo(tmp_path / "Repo")


def task_of(repo: Path, ticket: str = TICKET, **overrides: Any) -> dict[str, Any]:
    task = next(t for t in scan_tasks(repo) if t["ticket"] == ticket)
    assert task["status"] == "IN_VERIFICATION" and task["verifier_role"]
    return {**task, "worktree_path": str(repo), **overrides}


def make_run(repo: Path, channel: FakeChannel, tabs: FakeTabs, *, cfg: QAConfig | None = None, reports: list[dict[str, Any]] | None = None,
             order: list[str] | None = None, task: dict[str, Any] | None = None, nonce: str | None = None, **deps_kw: Any) -> tuple[ReviewRun, ReviewDeps, QuestionBuffer]:
    mono = FakeMono()
    buffer = QuestionBuffer()
    trust_log = order if order is not None else []

    def trust(tool: str, worktree: Path, repo_path: Path, ticket: str) -> Any:
        trust_log.append(f"trust:{tool}")
        return SimpleNamespace(warning=None)

    deps = ReviewDeps(
        channel=channel, tabs=tabs, question_store=buffer, trust_fn=deps_kw.pop("trust_fn", trust),
        profile_fn=deps_kw.pop("profile_fn", lambda r, role: (role, f".claude/agents/{role}.md")), clock=mono, sleep=mono.sleep, **deps_kw,
    )
    sink = reports if reports is not None else []
    run = ReviewRun(repo, task or task_of(repo), deps, cfg or QAConfig(), lambda **fields: sink.append(fields), nonce=nonce)
    return run, deps, buffer


def targets(channel: FakeChannel) -> set[str]:
    return {target for _method, target in channel.calls}


# ---------------------------------------------------------------- werdykt (k, k2)

def test_k_last_verdict_line_after_last_marker_wins() -> None:
    screen = reply("Analiza...", f"WERDYKT-{NONCE}: PASS", "Jednak po namyśle:", f"**WERDYKT-{NONCE}: FAIL**")
    assert parse_verdict(screen, NONCE) == "FAIL"


def test_k_verdict_before_last_marker_is_ignored() -> None:
    screen = f"WERDYKT-{NONCE}: PASS\n{REVIEW_END_MARKER}\n● Odpowiedź bez werdyktu\n"
    assert parse_verdict(screen, NONCE) is None
    two_markers = f"{REVIEW_END_MARKER}\nWERDYKT-{NONCE}: PASS\n{REVIEW_END_MARKER}\nWERDYKT-{NONCE}: FAIL\n"
    assert parse_verdict(two_markers, NONCE) == "FAIL"


@pytest.mark.parametrize("screen", ["", reply(), reply("Prawie PASS, ale bez linii werdyktu")])
def test_k2_echo_only_gives_no_verdict(screen: str) -> None:
    assert parse_verdict(screen, NONCE) is None


PASTED = "> [Pasted text #1 +412 lines]\n"


def test_k3_collapsed_prompt_without_marker_uses_whole_screen() -> None:
    assert parse_verdict(PASTED + f"● Analiza kryteriów.\n● WERDYKT-{NONCE}: PASS\n", NONCE) == "PASS"
    assert parse_verdict(PASTED + f"WERDYKT-{NONCE}: PASS\nPo namyśle:\nWERDYKT-{NONCE}: FAIL\n", NONCE) == "FAIL"


@pytest.mark.parametrize("screen", [PASTED + "● Analiza bez werdyktu\n", PASTED + f"● WERDYKT-{NONCE} (cytat): PASS\n"])
def test_k3_collapsed_prompt_without_verdict_or_with_quote_gives_none(screen: str) -> None:
    assert parse_verdict(screen, NONCE) is None


def test_k3_collapsed_prompt_pass_commits_and_no_verdict_does_not(repo: Path, fixed_nonce: str) -> None:
    run, _d, _b = make_run(repo, FakeChannel(screen=PASTED + f"● Wszystko spełnione.\n● WERDYKT-{NONCE}: PASS\n"), FakeTabs())
    assert run.start().status == "pass"
    assert "Weryfikacja: PASS" in run_git(repo, "log", "-n", "1", "--pretty=format:%B")


def test_k3_collapsed_prompt_without_verdict_gives_no_verdict_without_commit(repo: Path, fixed_nonce: str) -> None:
    before = head(repo)
    run, _d, _b = make_run(repo, FakeChannel(screen=PASTED + f"● WERDYKT-{NONCE} (cytat): PASS\n"), FakeTabs())
    outcome = run.start()
    assert outcome.status == "failed" and outcome.error.startswith("no_verdict") and head(repo) == before


@pytest.mark.parametrize(
    "line,expected",
    [
        (f"● WERDYKT-{NONCE}: PASS", "PASS"),
        (f"  - WERDYKT-{NONCE}: FAIL", "FAIL"),
        (f"**WERDYKT-{NONCE}:** PASS", "PASS"),
        (f"WERDYKT-{NONCE}: PASSED", None),
    ],
)
def test_verdict_line_markers(line: str, expected: str | None) -> None:
    assert parse_verdict(f"{REVIEW_END_MARKER}\n{line}\n", NONCE) == expected


# ---------------------------------------------------------------- przebieg próby

def test_start_pass_writes_verdict_commit_and_closes_single_tile_tab(repo: Path, fixed_nonce: str) -> None:
    order: list[str] = []
    channel = FakeChannel(screen=reply("Płot spełniony.", f"WERDYKT-{NONCE}: PASS"))
    tabs = FakeTabs(order)
    reports: list[dict[str, Any]] = []
    run, _deps, _buf = make_run(repo, channel, tabs, reports=reports, order=order)

    outcome = run.start()

    assert outcome.status == "pass" and outcome.verdict == "PASS" and outcome.commit_hash
    assert order == ["trust:claude", "open_tab"], "zaufanie katalogu przed utworzeniem karty (n)"
    assert tabs.opened == [(f"{TICKET}-qa", repo.resolve())]
    assert tabs.commands == [(PANE, in_task_dir(f"claude --agent {ROLE}", repo))]
    assert targets(channel) == {PANE}, "(f) agent.* zawsze po pane_id, nigdy po etykiecie karty"
    assert tabs.closed_tabs == [TAB] and tabs.closed_panes == []
    body = run_git(repo, "log", "-n", "1", "--pretty=format:%B")
    for line in ("Etap: weryfikacja", "Weryfikacja: PASS", f"Recenzent: {ROLE}", f"Refs: {TICKET}"):
        assert line in body
    assert next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)["status"] == "READY_FOR_REVIEW"
    saved = [r for r in reports if "pane_id" in r]
    assert saved and saved[0]["pane_id"] == PANE and saved[0]["tab_id"] == TAB and saved[0]["terminal_id"] == "term-1"


def test_start_fail_verdict_moves_task_to_qa_failed(repo: Path, fixed_nonce: str) -> None:
    run, _d, _b = make_run(repo, FakeChannel(screen=reply("Poza płotem.", f"WERDYKT-{NONCE}: FAIL")), FakeTabs())
    outcome = run.start()
    assert outcome.status == "fail" and outcome.verdict == "FAIL"
    task = next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)
    assert task["status"] == "QA_FAILED" and task["verification_round"] == 1


def test_k2_echo_only_leaves_task_in_verification_without_commit(repo: Path) -> None:
    before = head(repo)
    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(screen=reply()), tabs)
    outcome = run.start()
    assert outcome.status == "failed" and outcome.error.startswith("no_verdict")
    assert head(repo) == before and tabs.closed_tabs == []
    assert next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)["status"] == "IN_VERIFICATION"


def test_d_open_tab_none_means_no_delegate(repo: Path) -> None:
    channel, tabs = FakeChannel(), FakeTabs()
    tabs.open_result = None
    run, _d, _b = make_run(repo, channel, tabs)
    outcome = run.start()
    assert outcome.status == "failed" and outcome.error.startswith("open_failed")
    assert channel.calls == [] and tabs.commands == []


def test_reviewer_not_started_keeps_card_and_reports_screen_tail(repo: Path) -> None:
    tabs = FakeTabs()
    channel = FakeChannel(infos=[AgentInfo(pane_id=PANE, status="working", agent="bash")], screen="$ claude --agent x\nclaude: command not found")
    run, _d, _b = make_run(repo, channel, tabs, cfg=QAConfig(start_timeout_s=3.0))
    outcome = run.start()
    assert outcome.error.startswith("reviewer_not_started") and "command not found" in outcome.error
    assert tabs.closed_tabs == [] and ("delegate", PANE) not in channel.calls


def test_h_blocked_registers_one_question_one_prompt_then_commits(repo: Path, fixed_nonce: str) -> None:
    question = "Read outside the working directories? (y/n)"
    channel = FakeChannel(
        screen=reply(f"WERDYKT-{NONCE}: PASS"),
        delegate=[AgentResult("blocked", output=question)],
        await_=[AgentResult("blocked", output=question), AgentResult("blocked", output=question), AgentResult("done")],
    )
    reports: list[dict[str, Any]] = []
    run, _d, buffer = make_run(repo, channel, FakeTabs(), reports=reports)
    outcome = run.start()
    assert outcome.status == "pass"
    assert len(buffer._items) == 1 and next(iter(buffer._items.values())).question == question
    assert len(channel.prompts) == 1, "po odpowiedzi człowieka recenzent nie dostaje drugiego promptu"
    assert {"state": "blocked", "reviewer_status": "blocked"} in reports
    assert reports.index({"state": "running", "reviewer_status": "working"}, reports.index({"state": "blocked", "reviewer_status": "blocked"})) > 0


def test_g_review_timeout_with_working_reviewer_keeps_card_and_state_running(repo: Path) -> None:
    channel = FakeChannel(
        delegate=[AgentResult("timeout", error="Timeout waiting for state")],
        infos=[idle_info("idle"), idle_info("working")],
    )
    tabs = FakeTabs()
    reports: list[dict[str, Any]] = []
    run, _d, _b = make_run(repo, channel, tabs, reports=reports)
    outcome = run.start()
    assert outcome.status == "running"
    assert tabs.closed_tabs == [] and tabs.closed_panes == []
    assert reports[-1] == {"state": "running", "reviewer_status": "working"}


def test_timeout_with_idle_reviewer_reads_verdict_from_screen(repo: Path, fixed_nonce: str) -> None:
    channel = FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS"), delegate=[AgentResult("timeout")], infos=[idle_info("idle")])
    run, _d, _b = make_run(repo, channel, FakeTabs())
    assert run.start().status == "pass"


def test_watch_adopts_without_new_prompt(repo: Path) -> None:
    channel = FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS"), await_=[AgentResult("done")])
    tabs = FakeTabs()
    run, _d, _b = make_run(repo, channel, tabs, nonce=NONCE)
    assert run.watch(PANE).status == "pass"
    assert channel.prompts == [] and tabs.opened == []


def test_delegate_not_found_is_reviewer_missing(repo: Path) -> None:
    run, _d, _b = make_run(repo, FakeChannel(delegate=[AgentResult("not_found", error="agent_not_found")]), FakeTabs())
    outcome = run.start()
    assert outcome.status == "failed" and outcome.error.startswith("reviewer_missing")


# ---------------------------------------------------------------- bramki konfiguracji i commita (l, n)

def test_n_other_reviewer_tool_is_config_error_without_card(repo: Path) -> None:
    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(), tabs, cfg=QAConfig.from_mapping({"qa_reviewer_tool": "codex"}))
    outcome = run.start()
    assert outcome.status == "config_error" and "nieobsługiwane narzędzie recenzenta" in outcome.error
    assert tabs.opened == []


def test_n_missing_profile_in_worktree_is_config_error(repo: Path) -> None:
    run, _d, _b = make_run(repo, FakeChannel(), tabs := FakeTabs())
    (repo / ".claude" / "agents" / f"{ROLE}.md").unlink()
    outcome = run.start()
    assert outcome.status == "config_error" and "brak profilu recenzenta w worktree" in outcome.error and tabs.opened == []


def test_n_profile_role_comes_from_resolve_agent_file(repo: Path, fixed_nonce: str) -> None:
    seen: list[str] = []

    def profile(repo_path: Path, role: str) -> tuple[str, str]:
        seen.append(role)
        return ROLE, f".claude/agents/{ROLE}.md"

    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs, profile_fn=profile)
    run.start()
    assert seen == [ROLE] and tabs.commands[0][1] == in_task_dir(f"claude --agent {ROLE}", repo)


def test_n_trust_warning_is_config_error_with_message(repo: Path) -> None:
    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(), tabs, trust_fn=lambda *_a: SimpleNamespace(warning="Folder nie jest zaufany"))
    outcome = run.start()
    assert outcome.status == "config_error" and "Folder nie jest zaufany" in outcome.error and tabs.opened == []


def test_l_wrong_branch_never_commits_on_main(repo: Path, fixed_nonce: str) -> None:
    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs)
    run_git(repo, "checkout", "main")
    before = head(repo)
    outcome = run.start()
    assert outcome.status == "config_error" and outcome.error.startswith("branch_mismatch")
    assert head(repo) == before and tabs.opened == []


@pytest.mark.parametrize("branch,ok", [
    ("fix/AGP-201-x", True), ("feat/AGP-201", True), ("chore/AGP-201-porzadki", True),
    ("feat/AGP-2010-x", False), ("wip/AGP-201-x", False), ("release/AGP-201-x", False), ("AGP-201-x", False),
])
def test_l_branch_pattern_type_ticket_with_optional_suffix(repo: Path, branch: str, ok: bool, fixed_nonce: str) -> None:
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs := FakeTabs())
    run_git(repo, "branch", "-m", branch)
    outcome = run.start()
    if ok:
        assert outcome.status == "pass", outcome.error
    else:
        assert outcome.status == "config_error" and outcome.error.startswith("branch_mismatch") and tabs.opened == []


def test_l_missing_worktree_is_config_error_without_card(repo: Path) -> None:
    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(), tabs, task=task_of(repo, worktree_path=None))
    outcome = run.start()
    assert outcome.status == "config_error" and outcome.error.startswith("no_worktree") and tabs.opened == []


def test_l_dirty_worktree_blocks_commit(repo: Path) -> None:
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), FakeTabs(), nonce=NONCE)
    (repo / "src" / "brudy.py").write_text("x = 1\n", encoding="utf-8")
    before = head(repo)
    outcome = run.finish(PANE)
    assert outcome.status == "config_error" and outcome.error.startswith("worktree_dirty") and head(repo) == before


def test_l_state_change_before_commit_blocks_it(repo: Path) -> None:
    run, deps, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), FakeTabs(), nonce=NONCE)
    deps.scan_fn = lambda _repo: [{"ticket": TICKET, "status": "READY_FOR_REVIEW", "verification_round": 1}]
    before = head(repo)
    outcome = run.finish(PANE)
    assert outcome.status == "config_error" and outcome.error.startswith("state_changed") and head(repo) == before


def test_commit_failure_is_failed_attempt_not_pass_and_keeps_card(repo: Path) -> None:
    def boom(_wt: Path, _msg: str) -> str:
        raise RuntimeError("hook odrzucił commit")

    tabs = FakeTabs()
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs, nonce=NONCE, commit_fn=boom)
    outcome = run.finish(PANE)
    assert outcome.status == "failed" and outcome.error.startswith("commit_failed") and tabs.closed_tabs == []


# ---------------------------------------------------------------- zamknięcie karty (m2) i prompt

def test_m2_multi_tile_card_closes_only_reviewer_pane(repo: Path) -> None:
    tabs = FakeTabs(extra_panes=2)
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS")), tabs, nonce=NONCE)
    assert run.finish(PANE).status == "pass"
    assert tabs.closed_panes == [PANE] and tabs.closed_tabs == []


def test_prompt_sent_to_reviewer_carries_commits_and_ends_with_marker(repo: Path, fixed_nonce: str) -> None:
    channel = FakeChannel(screen=reply(f"WERDYKT-{NONCE}: PASS"))
    run, _d, _b = make_run(repo, channel, FakeTabs())
    run.start()
    short_order = channel.prompts[0]
    rel_file = f".agentpulse/prompts/{TICKET}-qa.md"
    assert rel_file in short_order
    assert short_order.rstrip("\n").endswith(REVIEW_END_MARKER)
    assert not VERDICT_LINE_RE.findall(short_order)
    prompt_file = repo / rel_file
    assert prompt_file.is_file()
    full_prompt = prompt_file.read_text(encoding="utf-8")
    assert "Etap: implementacja-gotowa" in full_prompt and "Wyrocznia: test" in full_prompt
    assert full_prompt.rstrip("\n").endswith(REVIEW_END_MARKER)
    assert not VERDICT_LINE_RE.findall(full_prompt), "(o2) prompt nie zawiera linii pasującej do wzorca werdyktu"
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude.count(".agentpulse/") == 1
    assert run_git(repo, "status", "--porcelain") == ""


def test_agp108_replaced_busy_and_worktree_prompt_file(tmp_path: Path, repo: Path, fixed_nonce: str) -> None:
    """`replaced` ⇒ `reviewer_missing`, `busy` ⇒ `reviewer_error`, `agent_session` raportowany, worktree exclude raz."""
    r_rep, _d, _b = make_run(repo, FakeChannel(delegate=[AgentResult("replaced", error="swapped")]), FakeTabs())
    o_rep = r_rep.start()
    assert o_rep.status == "failed" and o_rep.error.startswith("reviewer_missing")

    r_busy, _d, _b = make_run(repo, FakeChannel(delegate=[AgentResult("busy", error="working")]), FakeTabs())
    o_busy = r_busy.start()
    assert o_busy.status == "failed" and o_busy.error.startswith("reviewer_error")

    reports: list[dict[str, Any]] = []
    wt = tmp_path / "wt-agp201"
    run_git(repo, "worktree", "add", "-b", f"feat/{TICKET}-wt", str(wt))
    r_wt, _d, _b = make_run(
        repo, FakeChannel(infos=[idle_info("idle", session_id="sess-99")], screen=reply(f"WERDYKT-{NONCE}: PASS")),
        FakeTabs(), reports=reports, task=task_of(repo, worktree_path=str(wt)),
    )
    assert r_wt.start().status == "pass"
    assert any(rep.get("agent_session") == "sess-99" for rep in reports)
    assert (wt / ".agentpulse" / "prompts" / f"{TICKET}-qa.md").is_file()
    from src.qa_handoff import _ensure_agentpulse_exclude
    _ensure_agentpulse_exclude(wt)
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert exclude.count(".agentpulse/") == 1 and run_git(wt, "status", "--porcelain") == ""


def test_qa_config_defaults_and_invalid_values() -> None:
    cfg = QAConfig.from_mapping(None)
    assert (cfg.tool, cfg.max_attempts, cfg.retry_cooldown_s, cfg.start_timeout_s, cfg.review_timeout_s, cfg.diff_max_chars) == ("claude", 3, 300.0, 120.0, 1800.0, 40_000)
    custom = QAConfig.from_mapping({"qa_max_attempts": "5", "qa_review_timeout_s": "bzdura", "qa_retry_cooldown_s": -1, "qa_reviewer_tool": " AGY "})
    assert custom.max_attempts == 5 and custom.review_timeout_s == 1800.0 and custom.retry_cooldown_s == 300.0 and custom.tool == "agy"


def test_herdr_tab_port_uses_socket_methods() -> None:
    sent: list[tuple[str, dict[str, Any]]] = []

    class Client:
        def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "r") -> dict[str, Any]:
            sent.append((method, params or {}))
            return {"result": {"ok": True}}

        def get_snapshot(self) -> dict[str, Any]:
            return {"panes": []}

        def send_terminal_input(self, name: str, text: str) -> bool:
            sent.append(("input", {"name": name, "text": text}))
            return True

    port = HerdrTabPort(Client())
    assert port.close_tab(TAB) and port.close_pane(PANE) and port.send_command(PANE, "claude --agent x")
    assert sent == [("tab.close", {"tab_id": TAB}), ("pane.close", {"pane_id": PANE}), ("input", {"name": PANE, "text": "claude --agent x"})]


# ---------------------------------------------------------------- kontrakt

def test_task_verify_and_qa_dispatch_defs_match_schema() -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    assert "task_verify_response" not in schema["$defs"]

    def validator(name: str) -> jsonschema.Draft202012Validator:
        return jsonschema.Draft202012Validator({"$ref": f"#/$defs/{name}", "$defs": schema["$defs"]})

    validator("task_verify_accepted").validate({"status": "accepted", "ticket": TICKET, "state": "queued", "attempt": 1})
    validator("task_verify_rejected").validate({"status": "rejected", "ticket": TICKET, "reason": "already_running", "state": "running", "message": "w toku"})
    with pytest.raises(jsonschema.ValidationError):
        validator("task_verify_rejected").validate({"status": "rejected", "ticket": TICKET, "reason": "bzdura", "state": "x", "message": "m"})
    dispatch = {
        "state": "cooldown", "round": 1, "attempts": 1, "max_attempts": 3, "reviewer_status": None, "last_error": "open_failed: x",
        "next_retry_at": "2026-11-13T12:05:00Z", "started_at": "2026-11-13T12:00:00Z", "updated_at": "2026-11-13T12:00:01Z",
    }
    validator("qa_dispatch").validate(dispatch)
    with pytest.raises(jsonschema.ValidationError):
        validator("qa_dispatch").validate({**dispatch, "state": "zawieszony"})
    with pytest.raises(jsonschema.ValidationError):
        validator("qa_dispatch").validate({**dispatch, "extra": 1})


# ---------------------------------------------------------------- AGP-109 (nonce próby)

def test_agp109_parse_verdict_rejects_echo_legacy_and_foreign_nonce() -> None:
    order_echo = (
        f"Przeczytaj plik i wykonaj instrukcje "
        f"(ostatnia linia odpowiedzi: słowo WERDYKT, łącznik, kod próby `{NONCE}`, dwukropek, spacja i jedno ze słów PASS albo FAIL)."
    )
    assert parse_verdict(f"{order_echo}\n{REVIEW_END_MARKER}\n", NONCE) is None
    assert parse_verdict(f"{PASTED}{order_echo}\n", NONCE) is None
    assert parse_verdict(reply("WERDYKT: PASS", "● WERDYKT: FAIL"), NONCE) is None
    assert parse_verdict(reply("WERDYKT-deadbeef: PASS"), NONCE) is None
    assert parse_verdict(reply(f"WERDYKT-{NONCE}: PASS", "WERDYKT-deadbeef: FAIL"), NONCE) == "PASS"


@pytest.mark.parametrize(
    "line,expected",
    [
        (f"WERDYKT-{NONCE}: PASS", "PASS"),
        (f"WERDYKT-{NONCE}: FAIL", "FAIL"),
        (f"● WERDYKT-{NONCE}: FAIL", "FAIL"),
        (f"  - **WERDYKT-{NONCE}:** PASS", "PASS"),
        (f"`WERDYKT-{NONCE}: PASS`", "PASS"),
        (f"● `WERDYKT-{NONCE}: FAIL`", "FAIL"),
        (f"**`WERDYKT-{NONCE}: PASS`**", "PASS"),
        (f"`**WERDYKT-{NONCE}: FAIL**`", "FAIL"),
    ],
)
def test_agp109_parse_verdict_accepts_nonce_formats_and_last_wins(line: str, expected: str) -> None:
    assert parse_verdict(f"{REVIEW_END_MARKER}\n{line}\n", NONCE) == expected
    assert parse_verdict(reply(f"WERDYKT-{NONCE}: PASS", f"WERDYKT-{NONCE}: FAIL"), NONCE) == "FAIL"


def _assert_no_verdict_pattern(text: str) -> None:
    assert not VERDICT_LINE_RE.findall(text)
    assert not NONCE_VERDICT_LINE_RE.findall(text)


def test_agp109_two_starts_generate_distinct_nonces_and_no_verdict_pattern(repo: Path) -> None:
    reports1: list[dict[str, Any]] = []
    ch1 = FakeChannel(delegate=[AgentResult("timeout")], infos=[idle_info("idle"), idle_info("working")])
    run1, _d, _b = make_run(repo, ch1, FakeTabs(), reports=reports1)
    assert run1.start().status == "running"

    reports2: list[dict[str, Any]] = []
    ch2 = FakeChannel(delegate=[AgentResult("timeout")], infos=[idle_info("idle"), idle_info("working")])
    run2, _d, _b = make_run(repo, ch2, FakeTabs(), reports=reports2, nonce="00000000")
    assert run2.start().status == "running"

    assert reports1[0]["state"] == "starting" and "nonce" in reports1[0] and "pane_id" not in reports1[0]
    assert all("nonce" not in r for r in reports1[1:]) and all("nonce" not in r for r in reports2[1:])
    n1, n2 = reports1[0]["nonce"], reports2[0]["nonce"]
    assert re.fullmatch(r"[0-9a-f]{8}", n1) and re.fullmatch(r"[0-9a-f]{8}", n2)
    assert n1 != n2 and n2 != "00000000"
    assert n1 in ch1.prompts[0] and n2 in ch2.prompts[0]
    _assert_no_verdict_pattern(ch2.prompts[0])
    full_prompt = (repo / f".agentpulse/prompts/{TICKET}-qa.md").read_text(encoding="utf-8")
    assert n2 in full_prompt
    _assert_no_verdict_pattern(full_prompt)


def test_agp109_no_verdict_hides_nonce_and_legacy_none_warns(repo: Path, caplog: pytest.LogCaptureFixture) -> None:
    run, _d, _b = make_run(repo, FakeChannel(screen=reply("WERDYKT-deadbeef: PASS")), FakeTabs(), nonce=NONCE)
    outcome = run.finish(PANE)
    assert outcome.status == "failed" and outcome.error.startswith("no_verdict")
    assert NONCE not in outcome.error and "deadbeef" not in outcome.error

    legacy, _d, _b = make_run(repo, FakeChannel(screen=reply("WERDYKT: PASS", nonce=None)), FakeTabs(), nonce=None)
    with caplog.at_level("WARNING"):
        assert legacy.finish(PANE).status == "pass"
    assert any("nonce" in rec.message.lower() for rec in caplog.records)


def test_agp100_default_review_run_writes_trailers_only_and_reads_screen_once(repo: Path) -> None:
    channel = FakeChannel(screen=reply("Ustalenie P1: brak testu.", f"WERDYKT-{NONCE}: FAIL"))
    run, _d, _b = make_run(repo, channel, FakeTabs(), nonce=NONCE)
    outcome = run.finish(PANE)
    assert outcome.status == "fail"
    assert [m for m, _t in channel.calls].count("read") == 1
    body = run_git(repo, "log", "-n", "1", "--pretty=format:%B").strip()
    assert body == (
        f"docs(qa): werdykt weryfikacji zadania {TICKET} (FAIL)\n\n"
        f"Etap: weryfikacja\nWeryfikacja: FAIL\nRecenzent: {ROLE}\nRefs: {TICKET}"
    )


def test_agp100_supervisor_injects_report_builder_unless_custom_provided(tmp_path: Path, repo: Path) -> None:
    from src.qa_supervisor import QASupervisor

    channel = FakeChannel(
        infos=[idle_info("idle", cwd=str(repo))],
        screen=reply("Ustalenie P1: błąd w kodzie.", f"WERDYKT-{NONCE}: FAIL"),
    )
    mono = FakeMono()
    deps = ReviewDeps(
        channel=channel,
        tabs=FakeTabs(),
        trust_fn=lambda *_a: SimpleNamespace(warning=None),
        profile_fn=lambda r, role: (role, f".claude/agents/{role}.md"),
        clock=mono,
        sleep=mono.sleep,
    )
    sup = QASupervisor(tmp_path / "qa_dispatch.json", deps_factory=lambda: deps)
    sup.store.update(repo.name, TICKET, round=1, state="running", attempts=1, pane_id=PANE, terminal_id="term-1", tab_id=TAB, nonce=NONCE)
    sup.poll(repo, [task_of(repo)], allow_auto=True)
    assert sup.wait_idle(20.0)
    body = run_git(repo, "log", "-n", "1", "--pretty=format:%B")
    assert f"Raport recenzenta (cytat z ekranu karty {TICKET}-qa):" in body
    assert "> Ustalenie P1: błąd w kodzie." in body
    assert body.strip().endswith(f"Etap: weryfikacja\nWeryfikacja: FAIL\nRecenzent: {ROLE}\nRefs: {TICKET}")

    custom_fn = lambda t, v, r, s, n: f"docs(qa): custom {t} ({v})\n\nEtap: weryfikacja\nWeryfikacja: {v}\nRecenzent: {r}\nRefs: {t}"
    custom_deps = ReviewDeps(channel=channel, tabs=FakeTabs(), commit_msg_fn=custom_fn)
    sup_custom = QASupervisor(tmp_path / "custom.json", deps_factory=lambda: custom_deps)
    assert sup_custom._get_deps().commit_msg_fn is custom_fn


# ---------------------------------------------------------------- AGP-137 (limit konta narzędzia)

LIMIT_SCREEN_LINE = "You've hit your 5-hour limit · resets 4:20pm (UTC)"
LIMIT_RESET_ISO = "2026-11-18T16:20:00Z"


class LimitFnSpy:
    """Atrapa funkcji limitu: zapisuje (ekran, sesja) i zwraca zadany wynik."""

    def __init__(self, result: tuple[str | None, str] | None) -> None:
        self.result = result
        self.calls: list[tuple[str, str | None]] = []

    def __call__(self, screen: str, session_id: str | None) -> tuple[str | None, str] | None:
        self.calls.append((screen, session_id))
        return self.result


def test_agp137_finish_with_limit_is_limit_outcome_without_commit(repo: Path) -> None:
    before = head(repo)
    screen = reply(LIMIT_SCREEN_LINE)
    spy = LimitFnSpy((LIMIT_RESET_ISO, "five_hour"))
    channel = FakeChannel(screen=screen, infos=[idle_info(session_id="sess-137")])
    run, _deps, _buf = make_run(repo, channel, FakeTabs(), nonce=NONCE, limit_fn=spy)
    outcome = run.finish(PANE)
    assert outcome.status == "limit" and outcome.reset_at == LIMIT_RESET_ISO and outcome.limit_kind == "five_hour"
    assert outcome.error.startswith("usage_limit:") and LIMIT_SCREEN_LINE not in outcome.error
    assert spy.calls == [(screen, "sess-137")]
    assert head(repo) == before


def test_agp137_finish_with_limit_in_past_or_without_time_is_still_limit(repo: Path) -> None:
    for result in (("2020-01-01T00:00:00Z", "five_hour"), (None, "")):
        run, _d, _b = make_run(repo, FakeChannel(screen=reply(LIMIT_SCREEN_LINE)), FakeTabs(), nonce=NONCE, limit_fn=LimitFnSpy(result))
        outcome = run.finish(PANE)
        assert outcome.status == "limit" and outcome.reset_at == result[0]


def test_agp137_finish_no_limit_and_default_deps_give_no_verdict(repo: Path) -> None:
    run_spy, _d, _b = make_run(repo, FakeChannel(screen=reply("bez werdyktu")), FakeTabs(), nonce=NONCE, limit_fn=LimitFnSpy(None))
    assert run_spy.finish(PANE).error.startswith("no_verdict")
    channel = FakeChannel(screen=reply(LIMIT_SCREEN_LINE))
    run_default, _d2, _b2 = make_run(repo, channel, FakeTabs(), nonce=NONCE)
    outcome = run_default.finish(PANE)
    assert outcome.status == "failed" and outcome.error.startswith("no_verdict")
    assert ("get", PANE) not in channel.calls, "domyślna funkcja limitu nie pyta o sesję"


def test_agp137_finish_with_verdict_ignores_limit_fn(repo: Path) -> None:
    spy = LimitFnSpy((LIMIT_RESET_ISO, "five_hour"))
    run, _d, _b = make_run(repo, FakeChannel(screen=reply(LIMIT_SCREEN_LINE, f"WERDYKT-{NONCE}: PASS")), FakeTabs(), nonce=NONCE, limit_fn=spy)
    assert run.finish(PANE).status == "pass" and spy.calls == []


def test_agp137_resume_reports_running_delegates_once_and_commits_verdict(repo: Path) -> None:
    channel = FakeChannel(screen=reply(LIMIT_SCREEN_LINE, f"WERDYKT-{NONCE}: PASS"), delegate=[AgentResult("done")])
    tabs = FakeTabs()
    reports: list[dict[str, Any]] = []
    run, _d, _b = make_run(repo, channel, tabs, reports=reports, nonce=NONCE, limit_fn=LimitFnSpy(None))
    outcome = run.resume(PANE, "Limit konta się odnowił. Dokończ zlecenie.")
    assert outcome.status == "pass" and outcome.commit_hash
    assert reports[0] == {"state": "running", "reviewer_status": "working"}
    assert channel.prompts == ["Limit konta się odnowił. Dokończ zlecenie."]
    assert tabs.opened == [] and targets(channel) == {PANE}
    assert "Weryfikacja: PASS" in run_git(repo, "log", "-n", "1", "--pretty=format:%B")


def test_agp137_resume_with_limit_again_is_limit_outcome(repo: Path) -> None:
    run, _d, _b = make_run(
        repo, FakeChannel(screen=reply(LIMIT_SCREEN_LINE)), FakeTabs(), nonce=NONCE, limit_fn=LimitFnSpy((LIMIT_RESET_ISO, "five_hour")),
    )
    assert run.resume(PANE, "wznowienie").status == "limit"
