"""Testy adaptera zlecenia poprawki dla wykonawcy (src/adapters/qa_fix_order.py, AGP-100).

Wyrocznia:
- wybór karty wykonawcy o etykiecie równej ticketowi (karty `-qa`, obcy `cwd` i obce narzędzia pominięte);
- dokładnie jeden pasujący agent ⇒ `ready` z `pane_id`, narzędziem i bazowym `completion_seq` z `channel.get`;
- zero pasujących ⇒ `no_executor`, więcej niż jeden ⇒ `ambiguous`, migawka `None` ⇒ `herdr_unavailable`;
- wyszukanie najnowszego commita werdyktu FAIL (`^Weryfikacja: FAIL` + `^Refs: <T>`) z `git log -n 50 HEAD`;
- zapis pliku zlecenia `.agentpulse/prompts/<T>-fix-r<N>.md` w drzewie zadania z `.agentpulse/` w `info/exclude`
  oraz mapowanie odpowiedzi `channel.delegate(..., until=("working", "done", "blocked"), timeout_s=60)`, w tym
  `blocked` z `error` ⇒ `busy` i `blocked` bez `error` ⇒ `delivered`.
"""
from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from src.adapters.qa_fix_order import (
    FIX_DELEGATE_TIMEOUT_S,
    FIX_DELEGATE_UNTIL,
    STATUS_AMBIGUOUS,
    STATUS_BUSY,
    STATUS_DELIVERED,
    STATUS_ERROR,
    STATUS_HERDR_UNAVAILABLE,
    STATUS_NO_EXECUTOR,
    STATUS_READY,
    STATUS_UNCONFIRMED,
    deliver_fix_order,
    find_fail_verdict_commit,
    map_delegate_result,
    prepare_fix_executor,
)
from src.herdr_agents import AgentInfo, AgentResult

TICKET = "AGP-100"


class StubFixChannel:
    """Atrapa `AgentChannel` dla adaptera `qa_fix_order`."""

    def __init__(
        self,
        *,
        agents: Sequence[AgentInfo] = (),
        get_map: dict[str, AgentInfo | None] | None = None,
        delegate_result: AgentResult | None = None,
    ) -> None:
        self._agents = list(agents)
        self._get_map = dict(get_map or {})
        self._delegate_result = delegate_result or AgentResult("working")
        self.delegate_calls: list[tuple[str, str, tuple[str, ...], float]] = []

    def list_agents(self) -> list[AgentInfo]:
        return list(self._agents)

    def get(self, target: str) -> AgentInfo | None:
        if target in self._get_map:
            return self._get_map[target]
        return next((a for a in self._agents if a.pane_id == target), None)

    def delegate(
        self,
        target: str,
        text: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult:
        self.delegate_calls.append((target, text, tuple(until), timeout_s))
        return self._delegate_result

    def await_state(self, target: str, *, until: Sequence[str] = (), timeout_s: float = 60.0) -> AgentResult:
        return AgentResult("done")

    def read(self, target: str, *, lines: int = 25, source: str = "recent") -> str:
        return ""

    def answer(self, target: str, keys: Sequence[str]) -> bool:
        return True

    def reply(self, target: str, text: str, *, allow_option: bool = False) -> AgentResult:
        return AgentResult("sent")


class StubFixTabs:
    """Atrapa `TabPort` zwracająca zadaną migawkę sesji Herdr."""

    def __init__(self, snap: dict[str, Any] | None) -> None:
        self._snap = snap

    def snapshot(self) -> dict[str, Any] | None:
        return self._snap

    def open_tab(self, label: str, cwd: Path) -> dict[str, Any] | None:
        return None

    def send_command(self, pane_id: str, command: str) -> bool:
        return True

    def close_tab(self, tab_id: str) -> bool:
        return True

    def close_pane(self, pane_id: str) -> bool:
        return True


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=str(repo), check=True, capture_output=True, text=True).stdout


def _init_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=str(root), check=True, capture_output=True)
    _git(root, "config", "user.name", "Tester")
    _git(root, "config", "user.email", "tester@example.com")
    return root


# ---------------------------------------------------------------- przygotowanie (karta wykonawcy)

@pytest.mark.parametrize("tool", ["claude", "agy"])
def test_prepare_selects_executor_card_and_skips_qa_foreign_cwd_and_other_tools(
    tmp_path: Path, tool: str
) -> None:
    wt = tmp_path / "wt-agp100"
    wt.mkdir()
    other_wt = tmp_path / "wt-other"
    other_wt.mkdir()
    snap = {
        "tabs": [
            {"tab_id": "t-qa", "label": f"{TICKET}-qa"},
            {"tab_id": "t-exec", "label": TICKET},
            {"tab_id": "t-other", "label": "AGP-999"},
        ],
        "panes": [
            {"pane_id": "p-qa", "tab_id": "t-qa", "cwd": str(wt)},
            {"pane_id": "p-foreign", "tab_id": "t-exec", "cwd": str(other_wt)},
            {"pane_id": "p-bash", "tab_id": "t-exec", "cwd": str(wt)},
            {"pane_id": "p-exec", "tab_id": "t-exec", "cwd": str(wt)},
        ],
    }
    agents = [
        AgentInfo(pane_id="p-qa", status="idle", agent="claude", tab_id="t-qa", cwd=str(wt), completion_seq=1),
        AgentInfo(pane_id="p-foreign", status="idle", agent=tool, tab_id="t-exec", cwd=str(other_wt), completion_seq=2),
        AgentInfo(pane_id="p-bash", status="idle", agent="bash", tab_id="t-exec", cwd=str(wt), completion_seq=3),
        AgentInfo(pane_id="p-exec", status="idle", agent=tool, tab_id="t-exec", cwd=str(wt), completion_seq=7),
    ]
    live_info = AgentInfo(pane_id="p-exec", status="idle", agent=tool, tab_id="t-exec", cwd=str(wt), completion_seq=12)
    channel = StubFixChannel(agents=agents, get_map={"p-exec": live_info})
    prep = prepare_fix_executor(channel, StubFixTabs(snap), TICKET, wt)
    assert prep.status == STATUS_READY
    assert prep.pane_id == "p-exec" and prep.tool == tool and prep.completion_seq == 12


def test_prepare_handles_unavailable_no_executor_and_ambiguous(tmp_path: Path) -> None:
    wt = tmp_path / "wt"
    wt.mkdir()
    ch_empty = StubFixChannel()
    assert prepare_fix_executor(ch_empty, StubFixTabs(None), TICKET, wt).status == STATUS_HERDR_UNAVAILABLE

    snap = {
        "tabs": [{"tab_id": "t-exec", "label": TICKET}],
        "panes": [{"pane_id": "p1", "tab_id": "t-exec"}, {"pane_id": "p2", "tab_id": "t-exec"}],
    }
    assert prepare_fix_executor(ch_empty, StubFixTabs(snap), TICKET, wt).status == STATUS_NO_EXECUTOR

    two_agents = [
        AgentInfo(pane_id="p1", status="idle", agent="claude", tab_id="t-exec", cwd=str(wt)),
        AgentInfo(pane_id="p2", status="idle", agent="agy", tab_id="t-exec", cwd=str(wt)),
    ]
    ch_amb = StubFixChannel(agents=two_agents)
    assert prepare_fix_executor(ch_amb, StubFixTabs(snap), TICKET, wt).status == STATUS_AMBIGUOUS

    ch_gone = StubFixChannel(agents=[two_agents[0]], get_map={"p1": None})
    assert prepare_fix_executor(ch_gone, StubFixTabs(snap), TICKET, wt).status == STATUS_NO_EXECUTOR


# ---------------------------------------------------------------- commit werdyktu FAIL

def test_find_fail_verdict_commit_returns_latest_matching_and_ignores_pass_or_quotes(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    assert find_fail_verdict_commit(repo, TICKET) is None

    _git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        f"docs(qa): stary FAIL\n\n> Raport 1\n\nEtap: weryfikacja\nWeryfikacja: FAIL\nRecenzent: r\nRefs: {TICKET}",
    )
    first_sha = _git(repo, "rev-parse", "--short", "HEAD").strip()
    found_first = find_fail_verdict_commit(repo, TICKET)
    assert found_first is not None and found_first.sha == first_sha and "> Raport 1" in found_first.body

    _git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        f"docs(qa): nowy FAIL\n\n> Raport 2\n\nEtap: weryfikacja\nWeryfikacja: FAIL\nRecenzent: r\nRefs: {TICKET}",
    )
    second_sha = _git(repo, "rev-parse", "--short", "HEAD").strip()
    _git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        f"docs(qa): PASS\n\n> Weryfikacja: FAIL\n\nEtap: weryfikacja\nWeryfikacja: PASS\nRecenzent: r\nRefs: {TICKET}",
    )
    _git(
        repo,
        "commit",
        "--allow-empty",
        "-m",
        "docs(qa): obcy ticket\n\nEtap: weryfikacja\nWeryfikacja: FAIL\nRecenzent: r\nRefs: AGP-999",
    )
    found_latest = find_fail_verdict_commit(repo, TICKET)
    assert found_latest is not None and found_latest.sha == second_sha and "> Raport 2" in found_latest.body


# ---------------------------------------------------------------- wysłanie i mapowanie delegate

@pytest.mark.parametrize(
    "agent_res,expected_status",
    [
        (AgentResult("working"), STATUS_DELIVERED),
        (AgentResult("done"), STATUS_DELIVERED),
        (AgentResult("blocked", error=None), STATUS_DELIVERED),
        (AgentResult("blocked", error="agent_blocked"), STATUS_BUSY),
        (AgentResult("busy", error="Agent is working"), STATUS_BUSY),
        (AgentResult("timeout", error="Timeout waiting for state"), STATUS_UNCONFIRMED),
        (AgentResult("not_found", error="agent_not_found"), STATUS_NO_EXECUTOR),
        (AgentResult("replaced", error="Agent session replaced"), STATUS_NO_EXECUTOR),
        (AgentResult("error", error="socket broken"), STATUS_ERROR),
        (AgentResult("unknown", error="unexpected"), STATUS_ERROR),
    ],
)
def test_map_delegate_result_all_outcomes(agent_res: AgentResult, expected_status: str) -> None:
    mapped = map_delegate_result(agent_res)
    assert mapped.status == expected_status
    if expected_status == STATUS_ERROR:
        assert mapped.detail


def test_deliver_fix_order_writes_prompt_file_and_delegates(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "wt")
    channel = StubFixChannel(delegate_result=AgentResult("working"))
    rel_path = f".agentpulse/prompts/{TICKET}-fix-r1.md"
    file_text = "# Zlecenie poprawki\nUstalenie P1\n"
    short_prompt = f"Recenzent QA zgłosił FAIL zadania {TICKET}. Przeczytaj plik {rel_path}."

    res = deliver_fix_order(channel, repo, "w1:p5", rel_path, file_text, short_prompt)
    assert res.status == STATUS_DELIVERED
    saved = repo / rel_path
    assert saved.is_file() and saved.read_text(encoding="utf-8") == file_text
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8").splitlines()
    assert ".agentpulse/" in exclude
    assert channel.delegate_calls == [("w1:p5", short_prompt, FIX_DELEGATE_UNTIL, FIX_DELEGATE_TIMEOUT_S)]
