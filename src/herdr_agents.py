"""Port orkiestracji agentów w kartach Herdr: zlecenia, odpowiedzi, stany i odczyt (AGP-083, AGP-108, D-15).

Metody gniazda Herdr Socket API v22 (Herdr 0.9.5):
- agent.list: params {} -> {type: "agent_list", agents: [AgentInfo, ...]}
- agent.get: params {target: str} -> {type: "agent_info", agent: AgentInfo}
- agent.prompt: params {target: str, text: str} (zlecenie i odpowiedź przy `idle`/`done`, bez `wait`)
- agent.read: params {target: str, source: str, lines?: int, format?: str, strip_ansi?: bool}
- agent.send_keys: params {target: str, keys: list[str]}

Plan zapasowy (gdy brak metod `agent.read` / `agent.send_keys` oraz zapis w stanie `blocked`):
- oczekiwanie: pętla `agent.get` z regułą `completion_seq` (także `idle` przy karcie z fokusem) i `agent_session`
- odczyt: `pane.read` (Herdr Socket API v22)
- klawisze: `pane.send_keys` (Herdr Socket API v22)
- odpowiedź przy `blocked` (`reply`): klawisz cyfry przez `pane.send_keys` (bez Enter), tekst słowny w polu wolnego tekstu przez `pane.send_input` + `pane.send_keys ["enter"]` (bez zapasowego wpisu w `delegate`)
- okno narzędzia pytania `agy` (`question_tool`, AGP-187): cyfra opcji przez `pane.send_keys` także od Planisty; tekst w jednej
  linii jednym wywołaniem bez ponownego sprawdzania stanu: `pane.send_keys [<numer Write-in...>]`, `pane.send_input <tekst>`,
  `pane.send_keys ["enter"]` (po numerze Herdr zgłasza `done`); sama cyfra `Write-in...` i tekst wieloliniowy ⇒ `needs_human`
"""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from src.domain.question_windows import classify_blocked_screen as _classify_blocked_screen
from src.domain.question_windows import SCREEN_READ_LINES, write_in_option

logger = logging.getLogger("agentpulse.herdr_agents")
_SINGLE_DIGIT_RE = re.compile(r"^[1-9]$")


@dataclass(frozen=True)
class AgentResult:
    """Niemutowalny wynik operacji na kanale agenta."""

    status: str  # done | idle | blocked | working | unknown | busy | replaced | needs_human | sent | timeout | not_found | not_ready | error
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
    completion_seq: int | None = None
    session_id: str | None = None
    focused: bool = False
    raw: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AgentInfo:
        status = data.get("agent_status") or data.get("status") or "unknown"
        pane_id = data.get("pane_id") or data.get("target") or ""
        raw_comp = data.get("completion_seq")
        completion_seq = int(raw_comp) if raw_comp is not None else None
        sess = data.get("agent_session")
        raw_sess_id = sess.get("value") if isinstance(sess, dict) else None
        session_id = str(raw_sess_id) if raw_sess_id else None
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
            completion_seq=completion_seq,
            session_id=session_id,
            focused=bool(data.get("focused", False)),
            raw=data,
        )


@runtime_checkable
class AgentChannel(Protocol):
    """Port komunikacji z agentami w kartach Herdr (D-15)."""

    def delegate(self, target: str, text: str, *, until: Sequence[str] = ("done", "idle", "blocked"), timeout_s: float = 60.0) -> AgentResult: ...
    def await_state(self, target: str, *, until: Sequence[str] = ("done", "idle", "blocked"), timeout_s: float = 60.0) -> AgentResult: ...
    def read(self, target: str, *, lines: int = 25, source: str = "recent") -> str: ...
    def answer(self, target: str, keys: Sequence[str]) -> bool: ...
    def reply(self, target: str, text: str, *, allow_option: bool = False) -> AgentResult: ...
    def list_agents(self) -> list[AgentInfo]: ...
    def get(self, target: str) -> AgentInfo | None: ...


@runtime_checkable
class HerdrSocketClient(Protocol):
    """Port gniazda Herdr dla adaptera kanału agentów (wzór SpaceClient)."""

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any] | None: ...


_ERROR_STATUS_MAP = {
    "agent_not_found": "not_found",
    "agent_not_ready": "not_ready",
    "agent_blocked": "blocked",
    "timeout": "timeout",
}


def _map_error_to_status(err: Any) -> tuple[str, str]:
    """Mapuje błąd gniazda Herdr na (status, komunikat)."""
    code = str(err.get("code") or "") if isinstance(err, dict) else str(err or "")
    msg = str(err.get("message") or code) if isinstance(err, dict) else code
    return _ERROR_STATUS_MAP.get(code, "error"), msg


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


@dataclass
class _PollCursor:
    """Stan śledzenia jednego oczekiwania `_poll_until` (granica `completion_seq`, sesja, praca)."""

    until_set: set[str]
    initial: AgentInfo | None = None
    require_change: bool = False
    session_id: str | None = None
    saw_working: bool = False


def _is_session_replaced(remembered: str | None, current: str | None) -> bool:
    """True tylko, gdy oba identyfikatory sesji są znane (różne od None) i różne."""
    return remembered is not None and current is not None and remembered != current


def _completion_finished(info: AgentInfo, cursor: _PollCursor) -> bool:
    """Koniec odpowiedzi przy `idle`: `done` w `until`, niepusty `completion_seq` i (przy zleceniu) jego zmiana."""
    if "done" not in cursor.until_set or info.status != "idle" or info.completion_seq is None:
        return False
    if not cursor.require_change:
        return True
    initial_comp = cursor.initial.completion_seq if cursor.initial is not None else None
    return info.completion_seq != initial_comp


def _poll_match_status(info: AgentInfo, cursor: _PollCursor) -> str | None:
    """Zwraca status końcowy kroku odpytywania albo None, gdy oczekiwanie trwa."""
    if _completion_finished(info, cursor):
        return "done"
    if info.status not in cursor.until_set:
        return None
    if not cursor.require_change or cursor.saw_working or cursor.initial is None:
        return info.status
    if info.state_change_seq != cursor.initial.state_change_seq or info.status != cursor.initial.status:
        return info.status
    return None


def _eval_poll_info(info: AgentInfo | None, cursor: _PollCursor) -> str | None:
    """Aktualizuje kursor sesji/pracy i zwraca status końcowy kroku albo None."""
    if info is None:
        return None
    if _is_session_replaced(cursor.session_id, info.session_id):
        return "replaced"
    if cursor.session_id is None and info.session_id is not None:
        cursor.session_id = info.session_id
    if info.status == "working":
        cursor.saw_working = True
    return _poll_match_status(info, cursor)


class HerdrAgentChannel:
    """Adapter kanału agentów oparty na Socket API Herdr v22 (D-15)."""

    def __init__(self, client: HerdrSocketClient, *, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep, poll_interval: float = 0.1) -> None:
        self.client, self._clock, self._sleep, self._poll_interval = client, clock, sleep, poll_interval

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
            res = self.client.send_socket_request("agent.read", {"target": target, "source": source, "lines": lines})
            txt = _extract_read_text(res)
            if txt:
                return txt
            res_pane = self.client.send_socket_request("pane.read", {"pane_id": target, "source": source, "lines": lines})
            return _extract_read_text(res_pane)
        except Exception as e:
            logger.debug("Błąd odczytu agenta %s: %s", target, e)
            return ""

    def answer(self, target: str, keys: Sequence[str]) -> bool:
        """Wysyła sekwencję klawiszy (normalizowanych do małych liter) do agenta."""
        norm_keys = [str(k).strip().lower() for k in keys]
        try:
            res = self.client.send_socket_request("agent.send_keys", {"target": target, "keys": norm_keys})
            if res and "error" not in res:
                return True
            res_pane = self.client.send_socket_request("pane.send_keys", {"pane_id": target, "keys": norm_keys})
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

    def _poll_until(self, target: str, cursor: _PollCursor, timeout_s: float, start_time: float) -> AgentResult:
        while True:
            elapsed = self._clock() - start_time
            if elapsed >= timeout_s:
                return AgentResult(status="timeout", output=self.read(target), error="Timeout waiting for state", elapsed_s=elapsed)
            info, cur_err, cur_msg = self._fetch_agent(target)
            if cur_err == "not_found":
                return AgentResult(status="replaced", output="", error=cur_msg or "agent_not_found", elapsed_s=elapsed)
            if cur_err in ("not_ready", "error"):
                return AgentResult(status=cur_err, output="", error=cur_msg, elapsed_s=elapsed)
            outcome = _eval_poll_info(info, cursor)
            if outcome is not None:
                if outcome == "replaced":
                    return AgentResult(status="replaced", output="", error="Agent session replaced", elapsed_s=elapsed)
                return AgentResult(status=outcome, output=self.read(target), error=None, elapsed_s=self._clock() - start_time)
            remaining = timeout_s - (self._clock() - start_time)
            if remaining <= 0:
                return AgentResult(status="timeout", output=self.read(target), error="Timeout waiting for state", elapsed_s=timeout_s)
            self._sleep(min(self._poll_interval, remaining))

    def await_state(self, target: str, *, until: Sequence[str] = ("done", "idle", "blocked"), timeout_s: float = 60.0) -> AgentResult:
        """Czeka na osiągnięcie przez agenta jednego ze stanów w 'until'."""
        start_time = self._clock()
        try:
            return self._poll_until(target, _PollCursor(until_set={s.lower() for s in until}), timeout_s, start_time)
        except Exception as e:
            logger.warning("Błąd w await_state: %s", e)
            return AgentResult(status="error", output="", error=str(e), elapsed_s=self._clock() - start_time)

    def _fetch_err_result(self, err: str | None, msg: str | None, start_time: float) -> AgentResult | None:
        if err not in ("not_found", "not_ready", "error", "timeout", "no_response"):
            return None
        return AgentResult(status=("error" if err == "no_response" else err), error=msg, elapsed_s=self._clock() - start_time)

    def _socket_err(self, res: dict[str, Any] | None, fallback: str, start_time: float, *, read_target: str = "") -> AgentResult | None:
        if res is None:
            return AgentResult(status="error", error=fallback, elapsed_s=self._clock() - start_time)
        if "error" not in res:
            return None
        err_status, err_msg = _map_error_to_status(res["error"])
        output = self.read(read_target) if read_target and err_status == "blocked" else ""
        return AgentResult(status=err_status, output=output, error=err_msg, elapsed_s=self._clock() - start_time)

    def delegate(self, target: str, text: str, *, until: Sequence[str] = ("done", "idle", "blocked"), timeout_s: float = 60.0) -> AgentResult:
        """Zleca zadanie agentowi przez `agent.prompt` przy stanie `idle`/`done` i czeka na zakończenie."""
        start_time = self._clock()
        try:
            initial_info, init_err, init_msg = self._fetch_agent(target)
            err_res = self._fetch_err_result(init_err, init_msg, start_time)
            if err_res is not None:
                return err_res
            status = initial_info.status if initial_info is not None else "unknown"
            if status not in ("idle", "done"):
                return AgentResult(status="busy", error=f"Agent is {status}", elapsed_s=self._clock() - start_time)
            prompt_res = self.client.send_socket_request("agent.prompt", {"target": target, "text": text})
            prompt_err = self._socket_err(prompt_res, "No response from socket", start_time, read_target=target)
            if prompt_err is not None:
                return prompt_err
            cursor = _PollCursor({s.lower() for s in until}, initial_info, True, initial_info.session_id if initial_info else None)
            return self._poll_until(target, cursor, timeout_s, start_time)
        except Exception as e:
            logger.warning("Błąd w delegate: %s", e)
            return AgentResult(status="error", error=str(e), elapsed_s=self._clock() - start_time)

    def _needs_human(self, error: str, start_time: float) -> AgentResult:
        return AgentResult(status="needs_human", error=error, elapsed_s=self._clock() - start_time)

    def _send_keys_step(self, target: str, keys: list[str], start_time: float) -> AgentResult | None:
        res = self.client.send_socket_request("pane.send_keys", {"pane_id": target, "keys": keys})
        return self._socket_err(res, "pane.send_keys failed", start_time)

    def _reply_question_tool(self, target: str, text: str, write_in: str, start_time: float) -> AgentResult:
        """Okno narzędzia pytania `agy`: cyfra opcji albo tekst przez opcję `Write-in...` (pomiar DZ-46 M3c, W2, W3)."""
        stripped = text.strip()
        if _SINGLE_DIGIT_RE.match(stripped):
            if stripped == write_in:
                return self._needs_human("okno pytania agy — opcja Write-in wymaga tekstu odpowiedzi", start_time)
            err_key = self._send_keys_step(target, [stripped], start_time)
            return err_key if err_key is not None else AgentResult(status="sent", elapsed_s=self._clock() - start_time)
        if not stripped or "\n" in stripped or "\r" in stripped:
            return self._needs_human("okno pytania agy — odpowiedź: numer opcji albo jedna linia tekstu", start_time)
        err_pick = self._send_keys_step(target, [write_in], start_time)
        if err_pick is not None:
            return err_pick
        res_in = self.client.send_socket_request("pane.send_input", {"pane_id": target, "text": stripped})
        err_in = self._socket_err(res_in, "pane.send_input failed", start_time)
        if err_in is not None:
            return err_in
        err_enter = self._send_keys_step(target, ["enter"], start_time)
        return err_enter if err_enter is not None else AgentResult(status="sent", elapsed_s=self._clock() - start_time)

    def _reply_blocked(self, target: str, text: str, start_time: float, *, allow_option: bool) -> AgentResult:
        screen = self.read(target, source="visible", lines=SCREEN_READ_LINES)
        kind = _classify_blocked_screen(screen)
        if kind == "question_tool":
            return self._reply_question_tool(target, text, write_in_option(screen) or "", start_time)
        if kind == "none":
            return self._needs_human("brak rozpoznanego bloku opcji na ekranie", start_time)
        return self._reply_option_window(target, text, kind, start_time, allow_option=allow_option)

    def _reply_option_window(self, target: str, text: str, kind: str, start_time: float, *, allow_option: bool) -> AgentResult:
        """Okno `free_text` (`AskUserQuestion` `claude`) albo `options` (zgoda na narzędzie) — zachowanie AGP-108."""
        stripped = text.strip()
        if _SINGLE_DIGIT_RE.match(stripped):
            if kind == "options" and not allow_option:
                return self._needs_human("okno zgody na narzędzie — wymagany numer opcji od człowieka", start_time)
            err_key = self._send_keys_step(target, [stripped], start_time)
            return err_key if err_key is not None else AgentResult(status="sent", elapsed_s=self._clock() - start_time)
        if kind == "options":
            return self._needs_human("okno zgody na narzędzie — wymagany numer opcji od człowieka", start_time)
        res_in = self.client.send_socket_request("pane.send_input", {"pane_id": target, "text": text.rstrip("\r\n")})
        err_in = self._socket_err(res_in, "pane.send_input failed", start_time)
        if err_in is not None:
            return err_in
        err_keys = self._send_keys_step(target, ["enter"], start_time)
        return err_keys if err_keys is not None else AgentResult(status="sent", elapsed_s=self._clock() - start_time)

    def reply(self, target: str, text: str, *, allow_option: bool = False) -> AgentResult:
        """Dostarcza odpowiedź do agenta po sprawdzeniu stanu tuż przed zapisem i klasyfikacji okna w `blocked`."""
        start_time = self._clock()
        try:
            info, err_status, err_msg = self._fetch_agent(target)
            err_res = self._fetch_err_result(err_status, err_msg, start_time)
            if err_res is not None:
                return err_res
            status = info.status if info is not None else "unknown"
            if status in ("idle", "done"):
                res = self.client.send_socket_request("agent.prompt", {"target": target, "text": text})
                err = self._socket_err(res, "No response from socket", start_time)
                return err if err is not None else AgentResult(status="sent", elapsed_s=self._clock() - start_time)
            if status == "blocked":
                return self._reply_blocked(target, text, start_time, allow_option=allow_option)
            return AgentResult(status="busy", error=f"Agent is {status}", elapsed_s=self._clock() - start_time)
        except Exception as e:
            logger.warning("Błąd w reply: %s", e)
            return AgentResult(status="error", error=str(e), elapsed_s=self._clock() - start_time)
