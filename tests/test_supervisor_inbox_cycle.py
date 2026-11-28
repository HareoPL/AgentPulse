"""Testy AGP-048 (Wyrocznia b, d2): cykl skrzynki Zarządcy `src/api/supervisor/inbox_cycle.py`.

Wyrocznia: płot `docs/tasks/AGP-048.md` („Zachowanie po zmianie” pkt 2–4) i pomiar DZ-43 (budzik przy `idle` albo
`done`, nigdy sam Enter, `pane.send_input` + `pane.send_keys ["enter"]`). Herdr działa na atrapie gniazda
z kartą Zarządcy i kartą workera, zegar jest wstrzykiwany, konsultacje Planisty liczy atrapa `spawn`
(zadanie zapisane, nieuruchomione), więc żadna odpowiedź nie trafia do karty workera.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Callable

import pytest

import src.herdr_agents as herdr_agents_mod
import src.herdr_client as herdr_client_mod
from src.api.server import terminal_routes
from src.api.supervisor.inbox_cycle import CycleDeps, WakeMemory, run_question_cycle
from src.domain.supervisor_inbox import WORKER_NOT_WAITING_REASON
from src.herdr_agents import AgentResult
from src.question_buffer import QuestionBuffer, get_question_buffer, reset_global_question_buffer
from src.question_store import (
    STATE_CONSULTING,
    STATE_PENDING_HUMAN,
    STATE_PENDING_PLANNER,
    STATE_PENDING_SUPERVISOR,
    STATE_RESOLVED_BY_HUMAN,
)

WORKER = "AGP-900"
QUESTION = "Czy zmiana ma dotyczyć także trybu manual?"
SUP_TAB = "w1:t1"
SUP_PANE = "w1:p1"


class FakeHerdr:
    """Atrapa klienta Herdr: karta workera `blocked` z pytaniem, karta Zarządcy z `claude`, zapis żądań gniazda."""

    def __init__(self) -> None:
        self.blocked: list[dict[str, Any]] = [{"name": WORKER, "cwd": f"/wt/{WORKER}", "state": "blocked"}]
        self.screens: dict[str, str] = {WORKER: QUESTION}
        self.supervisor_panes: list[dict[str, Any]] = [{"pane_id": SUP_PANE, "tab_id": SUP_TAB}]
        self.has_supervisor_tab = True
        self.agent_name = "claude"
        self.statuses: list[str] = []
        self.default_status = "idle"
        self.calls: list[tuple[str, Any]] = []

    def get_blocked_terminals(self) -> list[dict[str, Any]]:
        self.calls.append(("get_blocked_terminals", None))
        return [dict(t) for t in self.blocked]

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        self.calls.append(("read_terminal_output", name))
        return self.screens.get(name, "")

    def extract_question_prompt(self, output: str, cli_tool: str | None = None) -> str | None:
        return output or None

    def get_snapshot(self) -> dict[str, Any]:
        self.calls.append(("get_snapshot", None))
        tabs = [{"tab_id": SUP_TAB, "label": "supervisor", "workspace_id": "w1"}] if self.has_supervisor_tab else []
        tabs.append({"tab_id": "w2:t1", "label": WORKER, "workspace_id": "w2"})
        worker_pane = {"pane_id": "w2:p1", "tab_id": "w2:t1", "cwd": f"/ws/.worktrees/AgentPulse-{WORKER}"}
        panes = [*self.supervisor_panes, worker_pane]
        workspaces = [{"workspace_id": "w1", "label": "Supervisor"}, {"workspace_id": "w2", "label": "AgentPulse"}]
        return {"workspaces": workspaces, "tabs": tabs, "panes": panes}

    def agent_get(self, target: str) -> dict[str, Any]:
        self.calls.append(("agent_get", target))
        status = self.statuses.pop(0) if self.statuses else self.default_status
        return {"result": {"type": "agent_info", "agent": {"pane_id": target, "agent": self.agent_name, "agent_status": status}}}

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any]:
        self.calls.append((method, dict(params or {})))
        return {"id": req_id, "result": {}}

    def methods(self) -> list[str]:
        return [name for name, _ in self.calls]

    def wake_requests(self) -> list[tuple[str, dict[str, Any]]]:
        return [(m, p) for m, p in self.calls if m in ("pane.send_input", "pane.send_keys")]


class Env:
    """Przestrzeń z `supervisor_level`, bufor w pamięci, zegar wstrzykiwany i atrapa `spawn` konsultacji."""

    def __init__(self, ws: Path) -> None:
        self.ws = ws
        self.hc = FakeHerdr()
        self.buf = QuestionBuffer()
        self.now = 1_000_000.0
        self.jobs: list[Callable[[], None]] = []
        self.memory = WakeMemory()

    def set_level(self, level: str | None) -> None:
        cfg = {} if level is None else {"supervisor_level": level}
        (self.ws / ".apcfg" / "agentpulse.json").write_text(json.dumps(cfg), encoding="utf-8")

    def cycle(self) -> int:
        deps = CycleDeps(
            ws=self.ws, clock=lambda: self.now, memory=self.memory,
            consult=lambda **_: (True, "odpowiedź"), spawn=self.jobs.append,
        )
        return run_question_cycle(self.hc, self.buf, deps)

    def only_item(self) -> Any:
        items = list(self.buf._items.values())
        assert len(items) == 1
        return items[0]

    def age_item_to(self, age_s: float) -> None:
        self.now = self.only_item().created_at + age_s


@pytest.fixture
def env(tmp_path: Path) -> Env:
    ws = tmp_path / "ws"
    (ws / ".apcfg").mkdir(parents=True)
    e = Env(ws)
    e.set_level("Z2")
    return e


# --- routing ---------------------------------------------------------------------------------------------------


def test_b_z2_with_supervisor_card_puts_question_in_inbox_without_consultation(env: Env) -> None:
    assert env.cycle() == 0
    assert env.only_item().state == STATE_PENDING_SUPERVISOR
    assert env.jobs == []


@pytest.mark.parametrize("level", [None, "Z1"])
def test_b_z1_consults_as_today_without_new_herdr_calls(env: Env, level: str | None) -> None:
    env.set_level(level)
    assert env.cycle() == 1
    assert env.only_item().state == STATE_CONSULTING
    assert len(env.jobs) == 1
    assert env.hc.methods() == ["get_blocked_terminals", "read_terminal_output"]


@pytest.mark.parametrize("variant", ["no_tab", "two_panes", "no_pane", "not_claude"])
def test_b_z2_without_supervisor_card_consults_as_today(env: Env, variant: str) -> None:
    if variant == "no_tab":
        env.hc.has_supervisor_tab = False
    elif variant == "two_panes":
        env.hc.supervisor_panes.append({"pane_id": "w1:p9", "tab_id": SUP_TAB})
    elif variant == "no_pane":
        env.hc.supervisor_panes = []
    else:
        env.hc.agent_name = "bash"
    assert env.cycle() == 1
    assert env.only_item().state == STATE_CONSULTING
    assert len(env.jobs) == 1
    assert env.hc.wake_requests() == []


def test_b_z2_repeated_question_over_several_cycles_before_timeout_never_consults(env: Env) -> None:
    for _ in range(5):
        assert env.cycle() == 0
        env.now += 30.0
    env.age_item_to(299.0)
    assert env.cycle() == 0
    assert env.only_item().state == STATE_PENDING_SUPERVISOR
    assert env.jobs == []


# --- zapas -----------------------------------------------------------------------------------------------------


def test_b_fallback_after_300_s_consults_once(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env.cycle()
    env.age_item_to(299.0)
    assert env.cycle() == 0 and env.jobs == []
    env.age_item_to(300.0)
    with caplog.at_level("INFO", logger="agentpulse.supervisor_inbox"):
        assert env.cycle() == 1
    assert env.only_item().state == STATE_CONSULTING
    assert len(env.jobs) == 1
    assert any("powód: timeout" in r.getMessage() for r in caplog.records)
    env.age_item_to(400.0)
    assert env.cycle() == 0 and len(env.jobs) == 1


def test_b_fallback_without_supervisor_card_consults_in_same_cycle(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env.cycle()
    assert env.only_item().state == STATE_PENDING_SUPERVISOR
    env.hc.has_supervisor_tab = False
    with caplog.at_level("INFO", logger="agentpulse.supervisor_inbox"):
        assert env.cycle() == 1
    assert env.only_item().state == STATE_CONSULTING
    assert any("powód: no_supervisor" in r.getMessage() for r in caplog.records)


def test_b_fallback_after_level_change_to_z1_consults_next_cycle(env: Env, caplog: pytest.LogCaptureFixture) -> None:
    env.cycle()
    assert env.only_item().state == STATE_PENDING_SUPERVISOR
    env.set_level("Z1")
    with caplog.at_level("INFO", logger="agentpulse.supervisor_inbox"):
        assert env.cycle() == 1
    assert env.only_item().state == STATE_CONSULTING
    assert len(env.jobs) == 1
    assert any("powód: level_z1" in r.getMessage() for r in caplog.records)


def test_b_fallback_when_worker_no_longer_blocked_goes_to_owner_without_reply(env: Env) -> None:
    env.cycle()
    env.hc.blocked = []
    env.age_item_to(300.0)
    env.hc.calls.clear()

    assert env.cycle() == 0

    item = env.only_item()
    assert item.state == STATE_PENDING_HUMAN
    assert WORKER_NOT_WAITING_REASON in (item.planner_answer or "")
    assert env.jobs == []
    assert not any(m in ("agent.prompt", "pane.send_input", "pane.send_keys") for m in env.hc.methods())


def test_b_z1_without_inbox_questions_makes_no_new_calls(env: Env) -> None:
    env.set_level("Z1")
    env.hc.blocked = []
    assert env.cycle() == 0
    assert env.hc.methods() == ["get_blocked_terminals"]


# --- przejęcie atomowe -----------------------------------------------------------------------------------------


def test_b_parallel_claims_of_inbox_question_give_exactly_one_true(env: Env) -> None:
    env.cycle()
    item_id = env.only_item().id
    barrier = threading.Barrier(2)
    results: list[bool] = []
    lock = threading.Lock()

    def claim() -> None:
        barrier.wait()
        ok = env.buf.claim_for_consultation(item_id, from_states=(STATE_PENDING_SUPERVISOR,))
        with lock:
            results.append(ok)

    threads = [threading.Thread(target=claim) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5.0)
    assert sorted(results) == [False, True]
    assert env.only_item().state == STATE_CONSULTING


def test_b_single_argument_claim_works_as_today(env: Env) -> None:
    env.cycle()
    assert env.buf.claim_for_consultation(env.only_item().id) is False
    other = env.buf.add_or_update("AGP-901", "AGP-901", "Inne pytanie?", initial_state=STATE_PENDING_PLANNER)
    assert env.buf.claim_for_consultation(other.id) is True
    assert env.buf.claim_for_consultation(other.id) is False
    assert env.buf.get_item(other.id).state == STATE_CONSULTING


# --- budzik ----------------------------------------------------------------------------------------------------


def _wake_lines(env: Env) -> list[str]:
    return [p["text"] for m, p in env.hc.wake_requests() if m == "pane.send_input"]


def _enters(env: Env) -> int:
    return sum(1 for m, p in env.hc.wake_requests() if m == "pane.send_keys" and p["keys"] == ["enter"])


@pytest.mark.parametrize("status", ["idle", "done"])
def test_b_wake_writes_one_line_with_event_count_for_idle_and_done(env: Env, status: str) -> None:
    env.hc.default_status = status
    env.cycle()
    expected = f"📥 1 nowych zdarzeń — sprawdź: {env.ws.as_posix()}/AgentPulse/scripts/ap-read inbox"
    assert _wake_lines(env) == [expected]
    assert _enters(env) == 1
    assert env.hc.wake_requests() == [
        ("pane.send_input", {"pane_id": SUP_PANE, "text": expected}),
        ("pane.send_keys", {"pane_id": SUP_PANE, "keys": ["enter"]}),
    ]


@pytest.mark.parametrize("status", ["working", "blocked", "unknown", "lunch"])
def test_b_wake_never_writes_for_busy_or_unknown_card(env: Env, status: str) -> None:
    env.hc.default_status = status
    for _ in range(3):
        env.cycle()
        env.now += 60.0
    assert env.hc.wake_requests() == []
    assert env.only_item().state == STATE_PENDING_SUPERVISOR


def test_b_wake_debounce_30_s_and_no_repeat_for_same_events(env: Env) -> None:
    env.cycle()
    assert len(_wake_lines(env)) == 1
    env.now += 10.0
    env.hc.blocked.append({"name": "AGP-901", "cwd": "/wt/AGP-901", "state": "blocked"})
    env.hc.screens["AGP-901"] = "Drugie pytanie?"
    env.cycle()
    assert len(_wake_lines(env)) == 1
    env.now += 19.0
    env.cycle()
    assert len(_wake_lines(env)) == 1
    env.now += 1.0
    env.cycle()
    lines = _wake_lines(env)
    assert len(lines) == 2 and lines[1].startswith("📥 1 nowych zdarzeń")
    for _ in range(3):
        env.now += 60.0
        env.cycle()
    assert len(_wake_lines(env)) == 2
    assert _enters(env) == 2


def test_b_wake_state_change_between_text_and_enter_sends_no_enter(env: Env) -> None:
    env.hc.statuses = ["idle", "idle", "working"]  # karta w cyklu: obecność, przed tekstem, przed Enter
    env.cycle()
    assert len(_wake_lines(env)) == 1
    assert _enters(env) == 0
    env.hc.default_status = "idle"
    env.cycle()
    assert len(_wake_lines(env)) == 2
    assert _enters(env) == 1


def test_b_enter_always_follows_nonempty_text_in_same_wake(env: Env) -> None:
    scripts = [["idle"], ["done"], ["idle", "idle", "working"], ["working"], ["idle", "done", "blocked"]]
    for statuses in scripts:
        env.hc.statuses = list(statuses)
        env.hc.blocked.append({"name": f"AGP-9{len(env.hc.blocked):02d}", "cwd": "/wt", "state": "blocked"})
        env.hc.screens[env.hc.blocked[-1]["name"]] = f"Pytanie {len(env.hc.blocked)}?"
        env.cycle()
        env.now += 31.0
    previous: tuple[str, dict[str, Any]] | None = None
    for method, params in env.hc.wake_requests():
        if method == "pane.send_keys":
            assert previous is not None and previous[0] == "pane.send_input" and previous[1]["text"].strip()
        previous = (method, params)
    assert _enters(env) >= 1


# --- odpowiedź Właściciela przed zapasem (d2) ------------------------------------------------------------------


class _OwnerHerdr:
    def resolve_pane_id(self, name: str | None = None) -> str:
        return "w1:p2"


class _SentChannel:
    def __init__(self, client: Any) -> None:
        self.client = client

    def reply(self, target: str, text: str, *, allow_option: bool = False) -> AgentResult:
        return AgentResult(status="sent")


class _AnswerHandler:
    def __init__(self, body: dict[str, Any]) -> None:
        self._body = body
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> dict[str, Any]:
        return self._body

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


def test_d2_owner_answer_before_fallback_resolves_and_blocks_consultation(
    env: Env, monkeypatch: pytest.MonkeyPatch,
) -> None:
    reset_global_question_buffer()
    try:
        env.buf = get_question_buffer()
        env.buf.clear()
        env.cycle()
        item = env.only_item()
        assert item.state == STATE_PENDING_SUPERVISOR
        monkeypatch.setattr(herdr_client_mod, "HerdrClient", _OwnerHerdr)
        monkeypatch.setattr(herdr_agents_mod, "HerdrAgentChannel", _SentChannel)
        handler = _AnswerHandler({"ticket": WORKER, "question_id": item.id, "answer": "Tak, także manual."})

        terminal_routes._handle_herdr_questions_answer(handler)

        assert handler.sent[0][0] == 200 and handler.sent[0][1]["sent_to_terminal"] is True
        assert env.buf.get_item(item.id).state == STATE_RESOLVED_BY_HUMAN
        env.age_item_to(300.0)
        assert env.cycle() == 0
        assert env.jobs == []
        assert env.buf.get_item(item.id).state == STATE_RESOLVED_BY_HUMAN
    finally:
        reset_global_question_buffer()
