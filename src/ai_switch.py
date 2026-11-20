"""Globalne przełączenie AI (agy / claude) dla całego systemu (AGP-035).

Stan przełączenia żyje w `.apcfg/ai_runtime.json` (zapis atomowy):
- `active`    — narzędzie, model, effort i tryb, na których naprawdę działa Zarządca (Planer i Konsultant
  biorą z niego narzędzie i model),
- `requested` — wybór z Ustawień Globalnych (`default_ai_tool`, `default_model`, `effort`, `agent_mode`; AGP-055),
- `state`     — idle | pending | switching | failed,
- `requested_at`, `waiting_for` (karty workerów w Herdr), `last_error`.

Zmiana AI czeka, aż w Herdr nie będzie kart workerów; w tym czasie nowe starty agentów
są blokowane (HTTP 409 `ai_switch_pending`). Herdr jest za portem `SupervisorPort`
(typing.Protocol) — moduł nie importuje `src.terminal_bridge` ani `src.launcher` na poziomie
modułu, więc korzystają z niego cli_tool, launcher, daemon i server bez cyklu importów.
"""
from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from src.io_utils import atomic_read_json, atomic_write_json, resolve_apcfg_path

logger = logging.getLogger("agentpulse.ai_switch")

RUNTIME_FILENAME = "ai_runtime.json"
STATES: tuple[str, ...] = ("idle", "pending", "switching", "failed")
# Stany, w których nowe uruchomienia agentów są blokowane.
BLOCKING_STATES: frozenset[str] = frozenset({"pending", "switching", "failed"})
# Stany, w których Planer i Konsultant pracują na `active` (przełączenie jeszcze nie nastąpiło).
ACTIVE_OVERLAY_STATES: frozenset[str] = frozenset({"pending", "failed"})
PENDING_REASON = "ai_switch_pending"
HERDR_NOT_READY = "gniazdo Herdr Socket API jest niedostępne, ponowię w kolejnym cyklu Demona."
SUPPORTED_TOOLS: tuple[str, ...] = ("agy", "claude")
FALLBACK_TOOL = "agy"

# Jeden zamek na proces: zapis ustawień (wątek HTTP) i cykl Demona nie przełączają równocześnie.
_SWITCH_LOCK = threading.RLock()


class SupervisorPort(Protocol):
    """Port do runtime'u terminali (Herdr): gotowość gniazda, karty workerów i restart karty `supervisor`."""

    def ensure_ready(self) -> bool:
        """Runtime terminali przyjmuje polecenia; Herdr: gniazdo, w razie potrzeby nowy `herdr server`."""
        ...

    def list_workers(self) -> list[str]:
        """Nazwy otwartych kart workerów (bez `supervisor`)."""
        ...

    def restart_supervisor(self) -> tuple[bool, str]:
        """Zastępuje kartę `supervisor` nową sesją bieżącego CLI; zwraca (sukces, opis błędu)."""
        ...


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Pole wyboru AI ↔ klucz `agentpulse.json` (AGP-055: effort i tryb też restartują Zarządcę).
SELECTION_KEYS: dict[str, str] = {"tool": "default_ai_tool", "model": "default_model", "effort": "effort", "mode": "agent_mode"}


def selection_from_config(cfg: dict[str, Any] | None) -> dict[str, str]:
    """Wybór AI z konfiguracji: `{"tool": agy|claude, "model", "effort", "mode"}` (puste = domyślne CLI)."""
    data = cfg or {}
    sel = {field: str(data.get(key) or "").strip() for field, key in SELECTION_KEYS.items()}
    tool = sel["tool"].lower()
    sel["tool"] = tool if tool in SUPPORTED_TOOLS else FALLBACK_TOOL
    return sel


def _selection(value: Any, fallback: dict[str, str]) -> dict[str, str]:
    """Wybór z `ai_runtime.json`; pole nieobecne w pliku (zapis sprzed AGP-055) bierze wartość z `fallback`."""
    if not isinstance(value, dict):
        return dict(fallback)
    return selection_from_config({key: value.get(field, fallback.get(field)) for field, key in SELECTION_KEYS.items()})


def runtime_path(root: Path | str | None) -> Path:
    """Ścieżka `ai_runtime.json` (ta sama reguła `.apcfg` co `agentpulse.json`)."""
    return resolve_apcfg_path(Path(root) if root else None, RUNTIME_FILENAME)


def _read_config(root: Path | str | None) -> dict[str, Any]:
    from src.cli_tool import load_raw_ai_config  # import leniwy: cli_tool importuje ai_switch

    return load_raw_ai_config(Path(root) if root else None)


def default_state(cfg: dict[str, Any] | None) -> dict[str, Any]:
    """Stan początkowy: działa to, co wybrano w konfiguracji (brak zaległego przełączenia)."""
    sel = selection_from_config(cfg)
    return {
        "active": dict(sel),
        "requested": dict(sel),
        "state": "idle",
        "requested_at": None,
        "waiting_for": [],
        "last_error": None,
    }


def load_state(root: Path | str | None, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Czyta stan z `ai_runtime.json`; brak/uszkodzenie pliku ⇒ `default_state` (bez zapisu)."""
    raw = atomic_read_json(runtime_path(root), default=None)
    if not isinstance(raw, dict):
        return default_state(cfg if cfg is not None else _read_config(root))
    base = default_state(cfg if cfg is not None else _read_config(root))
    active = _selection(raw.get("active"), base["active"])
    state = str(raw.get("state") or "idle")
    waiting = raw.get("waiting_for")
    return {
        "active": active,
        "requested": _selection(raw.get("requested"), active),
        "state": state if state in STATES else "idle",
        "requested_at": raw.get("requested_at") or None,
        "waiting_for": [str(w) for w in waiting] if isinstance(waiting, list) else [],
        "last_error": raw.get("last_error") or None,
    }


def save_state(root: Path | str | None, state: dict[str, Any]) -> dict[str, Any]:
    """Atomowy zapis stanu (`.tmp` + `os.replace`, io_utils)."""
    atomic_write_json(runtime_path(root), state)
    return state


def apply_effective_config(cfg: dict[str, Any], root: Path | str | None) -> dict[str, Any]:
    """Konfiguracja widziana przez Planera/Konsultanta: w `pending`/`failed` narzędzie i model z `active`."""
    state = load_state(root, cfg)
    if state["state"] not in ACTIVE_OVERLAY_STATES:
        return cfg
    return {**cfg, "default_ai_tool": state["active"]["tool"], "default_model": state["active"]["model"]}


def _label(sel: dict[str, str]) -> str:
    return f"{sel['tool']}/{sel['model']}" if sel.get("model") else sel["tool"]


def block_message(state: dict[str, Any]) -> str | None:
    """Komunikat blokady nowych startów albo None, gdy przełączenie nie trwa."""
    if state["state"] not in BLOCKING_STATES:
        return None
    target = _label(state["requested"])
    if state["state"] == "failed":
        return f"Zmiana AI na {target} nieudana: {state.get('last_error') or 'nieznany błąd'} — ponów w Ustawieniach (POST /api/ai-switch/retry)."
    if state["state"] == "pending" and state.get("last_error"):
        return f"Trwa zmiana AI na {target} — {state['last_error']}"
    waiting = ", ".join(state.get("waiting_for") or []) or "restart Agenta Zarządcy"
    return f"Trwa zmiana AI na {target} — czekam na zakończenie: {waiting}."


def launch_block_message(root: Path | str | None) -> str | None:
    """Blokada startu agenta dla katalogu `.apcfg` w `root` (launcher, Demon)."""
    return block_message(load_state(root))


def _default_port(root: Path | str | None) -> SupervisorPort:
    from src.terminal_bridge import HerdrSupervisorPort  # import leniwy: terminal_bridge -> cli_tool -> ai_switch

    return HerdrSupervisorPort(root)


class AiSwitchService:
    """Automat przełączenia AI: idle → pending → switching → idle | failed (AGP-035)."""

    def __init__(self, root: Path | str | None, port: SupervisorPort | None = None) -> None:
        self.root = Path(root).resolve() if root else Path.cwd().resolve()
        self._port = port

    @property
    def port(self) -> SupervisorPort:
        if self._port is None:
            self._port = _default_port(self.root)
        return self._port

    def status(self) -> dict[str, Any]:
        """Odpowiedź `GET /api/ai-switch` (`$defs/ai_switch_status_response`)."""
        state = load_state(self.root)
        return {"status": "ok", **state, "message": block_message(state)}

    def launch_block_message(self) -> str | None:
        return block_message(load_state(self.root))

    def on_config_saved(self, previous_cfg: dict[str, Any], new_cfg: dict[str, Any]) -> dict[str, Any]:
        """Po `POST /api/config`: zmiana narzędzia, modelu, effort lub trybu względem `active` ⇒ `pending`; powrót ⇒ `idle`."""
        with _SWITCH_LOCK:
            state = load_state(self.root, previous_cfg)
            requested = selection_from_config(new_cfg)
            if requested == state["active"]:
                if state["state"] != "idle":
                    logger.info("Zmiana AI anulowana — ustawienie wróciło do %s.", _label(requested))
                state.update(requested=requested, state="idle", requested_at=None, waiting_for=[], last_error=None)
            elif requested != state["requested"] or state["state"] == "idle":
                logger.info("Zmiana AI zlecona: %s -> %s.", _label(state["active"]), _label(requested))
                state.update(requested=requested, state="pending", requested_at=_now(), last_error=None)
            save_state(self.root, state)
        return self.try_switch()

    def try_switch(self) -> dict[str, Any]:
        """Jeden krok automatu (cykl Demona / po zapisie ustawień): przełącza przy 0 workerów."""
        with _SWITCH_LOCK:
            state = load_state(self.root)
            if state["state"] == "switching":
                # Pod zamkiem procesu `switching` może zostać tylko po przerwanym procesie — ponawiamy.
                state["state"] = "pending"
            if state["state"] != "pending":
                return self.status()
            if not self.port.ensure_ready():
                state.update(waiting_for=[], last_error=HERDR_NOT_READY)
                save_state(self.root, state)
                return self.status()
            state["last_error"] = None
            workers = list(self.port.list_workers())
            state["waiting_for"] = workers
            if workers:
                save_state(self.root, state)
                return self.status()
            save_state(self.root, {**state, "state": "switching"})
            try:
                ok, error = self.port.restart_supervisor()
            except Exception as e:  # port Herdr nie może zostawić stanu `switching`
                logger.exception("Restart Agenta Zarządcy nie powiódł się.")
                ok, error = False, str(e)
            if ok:
                logger.info("Przełączono AI na %s.", _label(state["requested"]))
                state.update(active=dict(state["requested"]), state="idle", requested_at=None, waiting_for=[], last_error=None)
            else:
                logger.warning("Zmiana AI na %s nieudana: %s", _label(state["requested"]), error)
                state.update(state="failed", last_error=error or "Restart Agenta Zarządcy nie powiódł się.")
            save_state(self.root, state)
        return self.status()

    def reset_supervisor(self) -> tuple[bool, str]:
        """`POST /api/herdr/supervisor/reset` (AGP-055): nowa sesja Zarządcy bez czekania na workerów.

        Karty workerów nie są ruszane, więc oczekiwanie na nie nie jest potrzebne; zamek procesu wyklucza
        równoległe przełączenie AI. Stan przełączenia zostaje bez zmian.
        """
        with _SWITCH_LOCK:
            try:
                if not self.port.ensure_ready():
                    ok, error = False, "Gniazdo Herdr Socket API jest niedostępne — serwer Herdr nie wystartował."
                else:
                    ok, error = self.port.restart_supervisor()
            except Exception as e:  # błąd portu Herdr wraca do GUI jako komunikat, nie 500 bez treści
                logger.exception("Reset sesji Agenta Zarządcy nie powiódł się.")
                ok, error = False, str(e)
        if ok:
            logger.info("Sesja Agenta Zarządcy zresetowana na żądanie Właściciela.")
        else:
            logger.warning("Reset sesji Agenta Zarządcy nieudany: %s", error)
        return ok, error or ("" if ok else "Reset sesji Agenta Zarządcy nie powiódł się.")

    def retry(self) -> dict[str, Any]:
        """`POST /api/ai-switch/retry`: `failed` ⇒ `pending` i ponowna próba przełączenia."""
        with _SWITCH_LOCK:
            state = load_state(self.root)
            if state["state"] == "failed":
                state.update(state="pending", last_error=None)
                save_state(self.root, state)
        return self.try_switch()
