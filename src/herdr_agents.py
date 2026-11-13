"""Port orkiestracji agentów w kartach Herdr: zlecenia, stany, odczyt i sterowanie (AGP-083, D-15).

Metody gniazda Herdr Socket API v22 (pomiar 2026-11-09):
- agent.list: params {} -> {type: "agent_list", agents: [AgentInfo, ...]}
- agent.get: params {target: str} -> {type: "agent_info", agent: AgentInfo}
- agent.prompt: params {target: str, text: str, wait?: {until?: [...], timeout_ms?: int}}
- agent.wait: params {target: str, until?: [...], timeout_ms?: int}
- agent.read: params {target: str, source: str, lines?: int, format?: str, strip_ansi?: bool}
- agent.send_keys: params {target: str, keys: list[str]}

Plan zapasowy (gdy brak metod agent.* w gnieździe):
- oczekiwanie: pętla agent.get z odstępem <= 500 ms
- odczyt: pane.read (Herdr Socket API v22)
- klawisze: pane.send_keys (Herdr Socket API v22)
- prompt: pane.send_input + pane.send_keys ["enter"] + await_state
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

logger = logging.getLogger("agentpulse.herdr_agents")


@dataclass(frozen=True)
class AgentResult:
    """Niemutowalny wynik operacji na kanale agenta."""

    status: str  # done | idle | blocked | working | unknown | timeout | not_found | not_ready | error
    output: str = ""
    error: str | None = None
    elapsed_s: float = 0.0


@dataclass(frozen=True)
class AgentInfo:
    """Metadane agenta zarejestrowanego w Herdr."""

    pane_id: str
    status: str
    name: str | None = None
    agent: str | None = None
    tab_id: str | None = None
    workspace_id: str | None = None
    terminal_id: str | None = None
    cwd: str | None = None
    state_change_seq: int = 0
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentInfo:
        status = data.get("agent_status") or data.get("status") or "unknown"
        pane_id = data.get("pane_id") or data.get("target") or ""
        return cls(
            pane_id=str(pane_id),
            status=str(status).lower(),
            name=data.get("name"),
            agent=data.get("agent"),
            tab_id=data.get("tab_id"),
            workspace_id=data.get("workspace_id"),
            terminal_id=data.get("terminal_id"),
            cwd=data.get("cwd") or data.get("foreground_cwd"),
            state_change_seq=int(data.get("state_change_seq") or 0),
            raw=data,
        )


@runtime_checkable
class AgentChannel(Protocol):
    """Port komunikacji z agentami w kartach Herdr (D-15)."""

    def delegate(
        self,
        target: str,
        text: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult: ...

    def await_state(
        self,
        target: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult: ...

    def read(
        self,
        target: str,
        *,
        lines: int = 25,
        source: str = "recent",
    ) -> str: ...

    def answer(self, target: str, keys: Sequence[str]) -> bool: ...

    def list_agents(self) -> list[AgentInfo]: ...

    def get(self, target: str) -> AgentInfo | None: ...


@runtime_checkable
class HerdrSocketClient(Protocol):
    """Port gniazda Herdr dla adaptera kanału agentów (wzór SpaceClient)."""

    def send_socket_request(
        self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1"
    ) -> dict[str, Any] | None: ...


def _map_error_to_status(err: Any) -> tuple[str, str]:
    """Mapuje błąd gniazda Herdr na (status, komunikat)."""
    if isinstance(err, dict):
        code = str(err.get("code") or "")
        msg = str(err.get("message") or code)
    else:
        code = str(err or "")
        msg = code

    if code == "agent_not_found":
        return "not_found", msg
    if code == "agent_not_ready":
        return "not_ready", msg
    if code == "agent_blocked":
        return "blocked", msg
    if code == "timeout":
        return "timeout", msg
    return "error", msg


def _extract_read_text(res: dict[str, Any] | None) -> str:
    """Wyciąga tekst wyjścia terminala z odpowiedzi gniazda."""
    if not res or not isinstance(res, dict):
        return ""
    result = res.get("result") if isinstance(res.get("result"), dict) else res
    read_obj = result.get("read")
    if isinstance(read_obj, dict) and "text" in read_obj:
        return str(read_obj["text"])
    if "text" in result and isinstance(result["text"], str):
        return result["text"]
    return ""


class HerdrAgentChannel:
    """Adapter kanału agentów oparty na Socket API Herdr v22 (D-15)."""

    def __init__(
        self,
        client: HerdrSocketClient,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        poll_interval: float = 0.1,
    ) -> None:
        self.client = client
        self._clock = clock
        self._sleep = sleep
        self._poll_interval = poll_interval

    def list_agents(self) -> list[AgentInfo]:
        """Listuje agenty zarejestrowane w sesji Herdr."""
        try:
            res = self.client.send_socket_request("agent.list", {})
            if not res or not isinstance(res, dict) or "error" in res:
                return []
            result = res.get("result") if isinstance(res.get("result"), dict) else res
            agents_raw = result.get("agents", []) if isinstance(result, dict) else []
            if not isinstance(agents_raw, list):
                return []
            return [AgentInfo.from_dict(item) for item in agents_raw if isinstance(item, dict)]
        except Exception as e:
            logger.debug("Błąd list_agents: %s", e)
            return []

    def get(self, target: str) -> AgentInfo | None:
        """Metadane agenta panelu `target` (`pane_id`); brak agenta albo błąd gniazda ⇒ None."""
        try:
            info, _status, _msg = self._fetch_agent(target)
        except Exception as e:
            logger.debug("Błąd get dla %s: %s", target, e)
            return None
        return info

    def read(self, target: str, *, lines: int = 25, source: str = "recent") -> str:
        """Odczytuje wyjście terminala agenta (agent.read z planem zapasowym pane.read)."""
        try:
            res = self.client.send_socket_request(
                "agent.read", {"target": target, "source": source, "lines": lines}
            )
            txt = _extract_read_text(res)
            if txt:
                return txt
            res_pane = self.client.send_socket_request(
                "pane.read", {"pane_id": target, "source": source, "lines": lines}
            )
            return _extract_read_text(res_pane)
        except Exception as e:
            logger.debug("Błąd odczytu agenta %s: %s", target, e)
            return ""

    def answer(self, target: str, keys: Sequence[str]) -> bool:
        """Wysyła sekwencję klawiszy (normalizowanych do małych liter) do agenta."""
        norm_keys = [str(k).strip().lower() for k in keys]
        try:
            res = self.client.send_socket_request(
                "agent.send_keys", {"target": target, "keys": norm_keys}
            )
            if res and "error" not in res:
                return True
            res_pane = self.client.send_socket_request(
                "pane.send_keys", {"pane_id": target, "keys": norm_keys}
            )
            return bool(res_pane and "error" not in res_pane)
        except Exception as e:
            logger.debug("Błąd answer dla %s: %s", target, e)
            return False

    def _fetch_agent(self, target: str) -> tuple[AgentInfo | None, str | None, str | None]:
        """Pobiera stan agenta przez agent.get. Zwraca (info, status_code, error_msg)."""
        res = self.client.send_socket_request("agent.get", {"target": target})
        if res is None:
            return None, "no_response", "No response from socket"
        if "error" in res:
            status, msg = _map_error_to_status(res["error"])
            return None, status, msg
        result = res.get("result") if isinstance(res.get("result"), dict) else res
        agent_data = result.get("agent") if isinstance(result, dict) else None
        if isinstance(agent_data, dict):
            return AgentInfo.from_dict(agent_data), None, None
        return None, "unknown", None

    def _poll_until(
        self,
        target: str,
        until_set: set[str],
        timeout_s: float,
        start_time: float,
        *,
        initial_status: str | None = None,
        initial_seq: int | None = None,
        require_change: bool = False,
    ) -> AgentResult:
        saw_working = False
        while True:
            elapsed = self._clock() - start_time
            if elapsed >= timeout_s:
                return AgentResult(status="timeout", output=self.read(target), error="Timeout waiting for state", elapsed_s=elapsed)

            info, cur_err, cur_msg = self._fetch_agent(target)
            if cur_err in ("not_found", "not_ready", "error"):
                return AgentResult(status=cur_err, output="", error=cur_msg, elapsed_s=elapsed)

            current_status = info.status if info else None
            current_seq = info.state_change_seq if info else None
            if current_status == "working":
                saw_working = True

            state_changed = not require_change or (
                saw_working
                or (current_seq is not None and initial_seq is not None and current_seq != initial_seq)
                or (current_status is not None and initial_status is not None and current_status != initial_status)
                or (initial_status is None)
            )

            if state_changed and current_status in until_set:
                return AgentResult(
                    status=current_status, output=self.read(target), error=None, elapsed_s=self._clock() - start_time
                )

            remaining = timeout_s - (self._clock() - start_time)
            if remaining <= 0:
                return AgentResult(
                    status="timeout", output=self.read(target), error="Timeout waiting for state", elapsed_s=timeout_s
                )

            self._sleep(min(self._poll_interval, remaining))

    def await_state(
        self,
        target: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult:
        """Czeka na osiągnięcie przez agenta jednego ze stanów w 'until'."""
        start_time = self._clock()
        try:
            return self._poll_until(
                target=target,
                until_set={s.lower() for s in until},
                timeout_s=timeout_s,
                start_time=start_time,
                require_change=False,
            )
        except Exception as e:
            logger.warning("Błąd w await_state: %s", e)
            return AgentResult(status="error", output="", error=str(e), elapsed_s=self._clock() - start_time)

    def delegate(
        self,
        target: str,
        text: str,
        *,
        until: Sequence[str] = ("done", "idle", "blocked"),
        timeout_s: float = 60.0,
    ) -> AgentResult:
        """Zleca zadanie agentowi i czeka na zmianę stanu oraz osiągnięcie stanu z 'until'."""
        start_time = self._clock()
        try:
            initial_info, init_err, init_msg = self._fetch_agent(target)
            if init_err in ("not_found", "not_ready"):
                return AgentResult(status=init_err, output="", error=init_msg, elapsed_s=self._clock() - start_time)

            initial_status = initial_info.status if initial_info else None
            initial_seq = initial_info.state_change_seq if initial_info else None

            prompt_res = self.client.send_socket_request(
                "agent.prompt", {"target": target, "text": text}
            )
            if prompt_res is None:
                return AgentResult(
                    status="error", output="", error="No response from socket", elapsed_s=self._clock() - start_time
                )

            if "error" in prompt_res:
                err_status, err_msg = _map_error_to_status(prompt_res["error"])
                if err_status in ("not_found", "not_ready"):
                    return AgentResult(status=err_status, output="", error=err_msg, elapsed_s=self._clock() - start_time)
                if err_status == "blocked":
                    return AgentResult(status="blocked", output=self.read(target), error=err_msg, elapsed_s=self._clock() - start_time)

                # Plan zapasowy: pane.send_input + pane.send_keys ["enter"]
                p_in = self.client.send_socket_request(
                    "pane.send_input", {"pane_id": target, "text": text.rstrip("\r\n")}
                )
                self.client.send_socket_request("pane.send_keys", {"pane_id": target, "keys": ["enter"]})
                if not p_in or "error" in p_in:
                    return AgentResult(status=err_status, output="", error=err_msg, elapsed_s=self._clock() - start_time)

            return self._poll_until(
                target=target,
                until_set={s.lower() for s in until},
                timeout_s=timeout_s,
                start_time=start_time,
                initial_status=initial_status,
                initial_seq=initial_seq,
                require_change=True,
            )
        except Exception as e:
            logger.warning("Błąd w delegate: %s", e)
            return AgentResult(status="error", output="", error=str(e), elapsed_s=self._clock() - start_time)
