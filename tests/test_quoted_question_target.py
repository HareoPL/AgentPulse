"""Testy AGP-196: cytat pytania workera z czatu centrum decyzji trafia tylko do karty z działającym agentem CLI.

Wyrocznia: kształt migawki Herdr `session.snapshot` z pomiaru Planisty (płot AGP-196, „Stan obecny” pkt 3 —
powłoka `agent: null` bez wpisu w `agents[]`, `claude` / `agy` z `agent` i wpisem w `agents[]`), kontrakt
`contracts/pulse-api.json` 1.41.0. Atrapa Herdr dziedziczy po prawdziwym `HerdrClient` i podmienia wyłącznie I/O
gniazda (`is_socket_available`, `get_snapshot`), więc `target` rozwiązuje produkcyjne `resolve_pane_id`.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import src.server  # noqa: F401 — `server_symbol` czyta `is_herdr_available` z załadowanej fasady
from src.api.server import terminal_routes
from src.domain.agent_panes import is_agent_pane, pane_agent
from src.herdr_client import HerdrClient

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
QUESTION_KEYS = "[AGP-901] Pytanie: echo AGP196-niewykonane\nOdpowiedź / Decyzja: test AGP-196, nic nie wykonuj"
SHELL_TAB = "git·AgentPulse"
AGENT_TAB = "AGP-901"
MIXED_TAB = "AGP-902"


def _pane(pane_id: str, tab_id: str, agent: str | None, focused: bool = False) -> dict[str, Any]:
    return {"pane_id": pane_id, "tab_id": tab_id, "workspace_id": "w1", "agent": agent, "focused": focused,
            "cwd": "/workspace/AgentPulse"}


SNAPSHOT: dict[str, Any] = {
    "focused_pane_id": "w1:p1",
    "tabs": [
        {"tab_id": "w1:t1", "workspace_id": "w1", "label": SHELL_TAB},
        {"tab_id": "w1:t2", "workspace_id": "w1", "label": AGENT_TAB},
        {"tab_id": "w1:t3", "workspace_id": "w1", "label": MIXED_TAB},
    ],
    "panes": [
        _pane("w1:p1", "w1:t1", None, focused=True),
        _pane("w1:p2", "w1:t2", "claude"),
        _pane("w1:p3", "w1:t3", "claude"),
        _pane("w1:p4", "w1:t3", None, focused=True),
    ],
    "agents": [
        {"pane_id": "w1:p2", "agent": "claude", "agent_status": "idle"},
        {"pane_id": "w1:p3", "agent": "claude", "agent_status": "idle"},
    ],
}


@pytest.mark.parametrize(("snapshot", "pane_id", "expected"), [
    ({"panes": [{"pane_id": "w1:p1", "agent": None}], "agents": []}, "w1:p1", False),
    ({"panes": [{"pane_id": "w1:p1", "agent": "claude"}], "agents": [{"pane_id": "w1:p1", "agent": "claude"}]}, "w1:p1", True),
    ({"panes": [{"pane_id": "w1:p1", "agent": None}], "agents": [{"pane_id": "w1:p1", "agent": "agy"}]}, "w1:p1", True),
    ({"panes": [{"pane_id": "w1:p2", "agent": "claude"}], "agents": [{"pane_id": "w1:p2", "agent": "claude"}]}, "w1:p1", False),
    ({"panes": [{"pane_id": "w1:p1", "agent": ""}], "agents": []}, "w1:p1", False),
    ({"panes": ["w1:p1", None], "agents": "brak"}, "w1:p1", False),
    ({}, "w1:p1", False),
    (None, "w1:p1", False),
    ({"panes": [{"pane_id": "", "agent": "claude"}]}, "", False),
], ids=["powloka", "claude", "tylko-agents-agy", "inny-panel", "pusty-agent", "elementy-nie-slowniki",
        "bez-list", "none", "pusty-pane-id"])
def test_a_is_agent_pane_matches_measured_snapshot_rows(snapshot: Any, pane_id: str, expected: bool) -> None:
    assert is_agent_pane(snapshot, pane_id) is expected


class _FakeHandler:
    def __init__(self, body: dict[str, Any]) -> None:
        self.body = body
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _read_json_body(self) -> dict[str, Any]:
        return self.body

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


class _SnapshotHerdrClient(HerdrClient):
    """Prawdziwe rozwiązywanie `target` → `pane_id` na stałej migawce, bez gniazda."""

    socket_available = True

    def is_socket_available(self) -> bool:
        return self.socket_available

    def get_snapshot(self) -> dict[str, Any] | None:
        return SNAPSHOT


@pytest.fixture
def sent_keys(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake_send_keys(keys: str, target: str | None = None, enter: bool = True) -> bool:
        calls.append({"keys": keys, "target": target, "enter": enter})
        return True

    monkeypatch.setattr(terminal_routes, "tmux_send_keys", fake_send_keys)
    monkeypatch.setattr("src.server.is_herdr_available", lambda: True)
    monkeypatch.setattr("src.herdr_client.HerdrClient", _SnapshotHerdrClient)
    monkeypatch.setattr(_SnapshotHerdrClient, "socket_available", True)
    return calls


def _post(body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
    handler = _FakeHandler(body)
    terminal_routes._handle_terminal_pane_action(handler)
    assert len(handler.sent) == 1
    return handler.sent[0]


def _quoted(target: str, **extra: Any) -> dict[str, Any]:
    return {"action": "send_keys", "keys": QUESTION_KEYS, "target": target, "quoted_question": True, **extra}


def _assert_refused(code: int, payload: dict[str, Any], sent: list[dict[str, Any]]) -> None:
    assert code == 409
    assert payload["status"] == "error"
    assert payload["reason"] == "target_not_agent"
    assert "nic nie wysłano" in payload["message"]
    assert sent == []


@pytest.mark.parametrize("target", [SHELL_TAB, "nieznana-karta", ""], ids=["powloka", "nieznana", "pusty-target"])
def test_b_shell_or_unknown_target_refused_without_send(sent_keys: list[dict[str, Any]], target: str) -> None:
    code, payload = _post(_quoted(target))
    _assert_refused(code, payload, sent_keys)


def test_b_without_herdr_refused_without_send(sent_keys: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("src.server.is_herdr_available", lambda: False)
    code, payload = _post(_quoted(AGENT_TAB))
    _assert_refused(code, payload, sent_keys)


def test_b_without_socket_refused_without_send(sent_keys: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_SnapshotHerdrClient, "socket_available", False)
    code, payload = _post(_quoted(AGENT_TAB))
    _assert_refused(code, payload, sent_keys)


@pytest.mark.parametrize("enter", [True, False])
def test_c_agent_target_sends_once_to_verified_pane_id(sent_keys: list[dict[str, Any]], enter: bool) -> None:
    code, payload = _post(_quoted(AGENT_TAB, enter=enter))
    assert code == 200
    assert payload == {"status": "ok", "action": "send_keys", "applied": True, "target": AGENT_TAB}
    assert sent_keys == [{"keys": QUESTION_KEYS, "target": "w1:p2", "enter": enter}]


def test_c_prime_mixed_tab_label_resolves_to_focused_shell_and_is_refused(sent_keys: list[dict[str, Any]]) -> None:
    code, payload = _post(_quoted(MIXED_TAB))
    _assert_refused(code, payload, sent_keys)


@pytest.mark.parametrize("flag", [None, False, "true", 1], ids=["bez-flagi", "false", "napis-true", "liczba-1"])
def test_d_without_json_true_flag_sends_to_shell_as_today(sent_keys: list[dict[str, Any]], flag: Any) -> None:
    body: dict[str, Any] = {"action": "send_keys", "keys": QUESTION_KEYS, "target": SHELL_TAB}
    if flag is not None:
        body["quoted_question"] = flag
    code, payload = _post(body)
    assert code == 200
    assert payload == {"status": "ok", "action": "send_keys", "applied": True, "target": SHELL_TAB}
    assert sent_keys == [{"keys": QUESTION_KEYS, "target": SHELL_TAB, "enter": True}]


def test_e_contract_declares_quoted_question_and_409_reason() -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert contract["version"] == "1.44.3"
    endpoint = next(ep for ep in contract["additional_endpoints"]
                    if ep.get("path") == "/api/terminal/pane/action" and ep.get("method") == "POST")
    assert "quoted_question" in endpoint["request"]["optional_fields"]
    conflict = endpoint["response"]["error_responses"]["409"]
    assert conflict["reasons"] == ["target_not_agent"]
    assert "error_schema_ref" not in conflict
    assert conflict["example"]["reason"] == "target_not_agent"


# AGP-199: nazwa narzędzia panelu dla pola `agent` listy `GET /api/terminal/agents` (płot AGP-199, Wyrocznia (a) J).
@pytest.mark.parametrize(("snapshot", "pane_id", "expected"), [
    ({"panes": [{"pane_id": "w1:p1", "agent": "claude"}], "agents": []}, "w1:p1", "claude"),
    ({"panes": [{"pane_id": "w1:p1", "agent": None}], "agents": [{"pane_id": "w1:p1", "agent": "agy"}]}, "w1:p1", "agy"),
    ({"panes": [{"pane_id": "w1:p1", "agent": "Claude"}]}, "w1:p1", "claude"),
    ({"panes": [{"pane_id": "w1:p1", "agent": None}], "agents": []}, "w1:p1", None),
    ({"panes": [{"pane_id": "w1:p2", "agent": "claude"}], "agents": []}, "w1:p1", None),
    ({"panes": [{"pane_id": "", "agent": "claude"}]}, "", None),
    (None, "w1:p1", None),
], ids=["claude-panes", "agy-agents", "male-litery", "agent-null", "brak-wpisu", "pusty-pane-id", "migawka-none"])
def test_f_pane_agent_names_tool_from_snapshot(snapshot: Any, pane_id: str, expected: str | None) -> None:
    assert pane_agent(snapshot, pane_id) == expected


@pytest.mark.parametrize("pane_id", ["w1:p1", "w1:p2", "w1:p3", "w1:p4", "", None])
def test_f_is_agent_pane_unchanged_on_snapshot_rows(pane_id: str | None) -> None:
    expected = pane_id in ("w1:p2", "w1:p3")
    assert is_agent_pane(SNAPSHOT, pane_id) is expected
    assert (pane_agent(SNAPSHOT, pane_id) == "claude") is expected
