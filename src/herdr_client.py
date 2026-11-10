"""Natywny klient Herdr Socket API (herdr.dev v0.9.5, protocol 22) oraz menedżer stanów agentów (AGP-029).

Komunikuje się z lokalnym gniazdem Unix (HERDR_SOCKET_PATH lub ~/.config/herdr/herdr.sock bieżącego użytkownika)
za pomocą protokołu newline-delimited JSON (schema herdr api schema --json)
z fallbackiem do wywołań binarza herdr / hc (herdr-core) w przypadku braku otwartego gniazda.
"""
from __future__ import annotations

import json
import logging
import os
import shutil
import socket
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from src import herdr_spaces
from src.question_detector import detect_question

logger = logging.getLogger("agentpulse.herdr_client")

SOCKET_RELATIVE_PATH = Path(".config") / "herdr" / "herdr.sock"


def home_socket_path() -> str:
    """Gniazdo Herdr bieżącego użytkownika (`Path.home()`; w appliance po AGP-038 użytkownik `agent`)."""
    return str(Path.home() / SOCKET_RELATIVE_PATH)


def _has_worktree_pane(panes: list[dict[str, Any]], tab_id: str) -> bool:
    return any(
        "/.worktrees/" in str(p.get("cwd") or p.get("foreground_cwd") or "").replace("\\", "/")
        for p in panes if str(p.get("tab_id")) == tab_id
    )


def supervisor_tab_id(snap: dict[str, Any]) -> str | None:
    """Karta Zarządcy (AGP-061): etykieta `supervisor`, najpierw w przestrzeni `Supervisor`, bez kafla worktree.

    Reguła pozycyjna (pierwsza karta bez worktree / `tabs[0]`) zostaje wyłącznie dla sesji z jedną przestrzenią.
    """
    tabs = [t for t in snap.get("tabs", []) if isinstance(t, dict) and t.get("tab_id")]
    panes = [p for p in snap.get("panes", []) if isinstance(p, dict)]
    sup_space = herdr_spaces.find_space(snap, herdr_spaces.SUPERVISOR_SPACE)
    labelled = [t for t in tabs if str(t.get("label", "")).strip() == herdr_spaces.SUPERVISOR_TAB]
    labelled.sort(key=lambda t: (str(t.get("workspace_id") or "") != sup_space, _has_worktree_pane(panes, str(t["tab_id"]))))
    if labelled:
        return str(labelled[0]["tab_id"])
    if not tabs or herdr_spaces.is_multi_space(snap):
        return None
    plain = [t for t in tabs if any(str(p.get("tab_id")) == str(t["tab_id"]) for p in panes) and not _has_worktree_pane(panes, str(t["tab_id"]))]
    return str((plain or tabs)[0]["tab_id"])


def get_default_socket_path() -> str:
    """Zwraca ścieżkę gniazda Herdr: `HERDR_SOCKET_PATH`, a bez niej `~/.config/herdr/herdr.sock` (AGP-039)."""
    return os.environ.get("HERDR_SOCKET_PATH") or home_socket_path()


@dataclass
class HerdrSocketConfig:
    """Konfiguracja połączenia z gniazdem Herdr."""
    socket_path: str = field(default_factory=get_default_socket_path)
    timeout: float = 3.0


class HerdrClient:
    """Klient Socket API (protocol v22) oraz menedżer przestrzeni roboczych, kart i kafelków Herdr."""

    def __init__(self, config: HerdrSocketConfig | None = None, socket_path: str | Path | None = None) -> None:
        if config is not None:
            self.config = config
        else:
            self.config = HerdrSocketConfig(socket_path=str(socket_path)) if socket_path is not None else HerdrSocketConfig()

    def _get_hc_bin(self) -> str:
        for cmd in ("herdr", "hc", "herdr-core", "herder"):
            if shutil.which(cmd):
                return cmd
        return "hc"

    def _is_blocked_by_pytest_guard(self) -> bool:
        """Blokuje dotyk produkcyjnego gniazda Herdr podczas wykonywania testów pytest."""
        if "PYTEST_CURRENT_TEST" in os.environ and os.environ.get("AGENTPULSE_FORCE_HERDR") != "1":
            try:
                resolved = Path(self.config.socket_path).resolve()
                if str(self.config.socket_path).replace("\\", "/") == "/root/.config/herdr/herdr.sock" or resolved in (Path(home_socket_path()).resolve(), Path(get_default_socket_path()).resolve()):
                    return True
            except Exception:
                return True
        return False

    def is_socket_available(self) -> bool:
        """Sprawdza czy gniazdo Unix jest aktywne i przyjmuje połączenia."""
        if self._is_blocked_by_pytest_guard():
            return False
        sp = Path(self.config.socket_path)
        if not sp.exists():
            return False
        if not hasattr(socket, "AF_UNIX"):
            return False
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(0.5)
                s.connect(str(sp))
                return True
        except Exception:
            return False

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None, req_id: str = "req-1") -> dict[str, Any] | None:
        """Wysyła pojedyncze zapytanie RPC w formacie newline-delimited JSON do gniazda Herdr."""
        if self._is_blocked_by_pytest_guard():
            return None
        if not hasattr(socket, "AF_UNIX"):
            return None
        sp = Path(self.config.socket_path)
        if not sp.exists():
            return None

        req = {"id": req_id, "method": method, "params": params or {}}
        payload = json.dumps(req, ensure_ascii=False) + "\n"

        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(self.config.timeout)
                s.connect(str(sp))
                s.sendall(payload.encode("utf-8"))

                resp_data = b""
                while True:
                    chunk = s.recv(16384)
                    if not chunk:
                        break
                    resp_data += chunk
                    if b"\n" in resp_data:
                        break

                line = resp_data.decode("utf-8", errors="replace").strip()
                if line:
                    return json.loads(line)
                return None
        except Exception as e:
            logger.debug("Błąd komunikacji z gniazdem Herdr (%s): %s", method, e)
            return None

    def get_snapshot(self) -> dict[str, Any] | None:
        """Pobiera pełny snapshot sesji Herdr (workspaces, tabs, panes, agents) przez Socket API v22."""
        res = self.send_socket_request("session.snapshot", {})
        if res and isinstance(res.get("result"), dict):
            snap = res["result"].get("snapshot")
            if isinstance(snap, dict):
                return snap
        return None

    def resolve_tab_id(self, name_or_id: str) -> str | None:
        """Rozwiązuje nazwę karty (np. 'supervisor', 'AGP-029') lub ID ('w1:t1') do tab_id w Herdr."""
        target = (name_or_id or "").strip()
        if not target:
            return None
        snap = self.get_snapshot()
        if not snap:
            return None
        tabs = snap.get("tabs", [])
        panes = snap.get("panes", [])
        for t in tabs:
            if t.get("tab_id") == target:
                return str(t["tab_id"])
        if target == herdr_spaces.SUPERVISOR_TAB:
            return supervisor_tab_id(snap)
        for t in tabs:
            if str(t.get("label", "")).strip() == target:
                return str(t["tab_id"])
        for p in panes:
            if p.get("pane_id") == target:
                return str(p.get("tab_id", "")) or None
        return None

    def resolve_pane_id(self, name_or_id: str | None = None) -> str | None:
        """Rozwiązuje nazwę karty/agenta lub ID do konkretnego pane_id (np. 'w1:p1') w Herdr."""
        snap = self.get_snapshot()
        if not snap:
            return None
        target = (name_or_id or "").strip()
        if not target:
            return str(snap.get("focused_pane_id") or "") or None

        panes = snap.get("panes", [])
        for p in panes:
            if p.get("pane_id") == target:
                return str(p["pane_id"])

        for ag in snap.get("agents", []):
            if ag.get("agent") == target and ag.get("pane_id"):
                return str(ag["pane_id"])

        tab_id = self.resolve_tab_id(target)
        if tab_id:
            tab_panes = [p for p in panes if p.get("tab_id") == tab_id]
            if target == "supervisor" and len(tab_panes) > 1:
                non_wt = [
                    p for p in tab_panes
                    if "/.worktrees/" not in str(p.get("cwd") or p.get("foreground_cwd") or "").replace("\\", "/")
                ]
                if non_wt:
                    return str(non_wt[0]["pane_id"])
                return str(tab_panes[0]["pane_id"])
            for p in tab_panes:
                if p.get("focused"):
                    return str(p["pane_id"])
            if tab_panes:
                return str(tab_panes[0]["pane_id"])
        return None

    def list_terminals(self) -> list[dict[str, Any]]:
        """Pobiera listę wszystkich aktywnych kart i terminali zarządzanych przez Herdr."""
        # 1. Natywny snapshot Herdr Socket API v22 (session.snapshot)
        snap = self.get_snapshot()
        if snap and isinstance(snap.get("tabs"), list):
            tabs = snap.get("tabs", [])
            panes = snap.get("panes", [])
            agents_map = {a.get("pane_id"): a for a in snap.get("agents", []) if isinstance(a, dict)}
            # AGP-061: „indeks 0 ⇒ supervisor” wyłącznie w sesji z jedną przestrzenią (zgodność wstecz).
            positional = not herdr_spaces.is_multi_space(snap)
            result: list[dict[str, Any]] = []
            for idx, tab in enumerate(tabs):
                t_id = str(tab.get("tab_id", f"w1:t{idx + 1}"))
                first = positional and idx == 0
                label = str(tab.get("label") or ("supervisor" if first else t_id))
                if first and label == "1":
                    label = "supervisor"
                tab_panes = [p for p in panes if p.get("tab_id") == t_id]
                primary_pane = next((p for p in tab_panes if p.get("focused")), tab_panes[0] if tab_panes else {})
                p_id = str(primary_pane.get("pane_id", t_id))
                ag_status = str(tab.get("agent_status") or primary_pane.get("agent_status") or "unknown").lower()
                if p_id in agents_map:
                    ag_status = str(agents_map[p_id].get("agent_status") or ag_status).lower()
                state = "blocked" if ag_status == "blocked" else ("idle" if ag_status in ("idle", "done") else "working")
                result.append({
                    "id": t_id,
                    "tab_id": t_id,
                    "workspace_id": str(tab.get("workspace_id") or primary_pane.get("workspace_id") or ""),
                    "space": herdr_spaces.space_label(snap, str(tab.get("workspace_id") or primary_pane.get("workspace_id") or "")) or "",
                    "pane_id": p_id,
                    "name": label,
                    "state": state,
                    "active": bool(tab.get("focused", False)),
                    "cwd": str(primary_pane.get("cwd", "/workspace")),
                    "pane_count": int(tab.get("pane_count", max(1, len(tab_panes)))),
                })
            return result

        # 2. Legacy metoda terminals.list
        res = self.send_socket_request("terminals.list")
        if res and isinstance(res.get("result"), list):
            return res["result"]
        if res and isinstance(res.get("terminals"), list):
            return res["terminals"]

        # 3. Fallback przez CLI hc ls
        hc = self._get_hc_bin()
        try:
            proc = subprocess.run([hc, "ls"], capture_output=True, text=True, check=False, timeout=self.config.timeout)
            if proc.returncode == 0 and proc.stdout.strip():
                out = proc.stdout.strip()
                if out.startswith("{"):
                    data = json.loads(out)
                    return data.get("terminals", [])
                terminals: list[dict[str, Any]] = []
                for line in out.splitlines():
                    parts = line.split()
                    if len(parts) >= 2:
                        terminals.append({"name": parts[0], "state": parts[1]})
                return terminals
        except Exception as e:
            logger.debug("Fallback hc ls nie powiódł się: %s", e)
        return []

    def get_terminal(self, name: str) -> dict[str, Any] | None:
        """Pobiera szczegółowe metadane terminala/karty o zadanej nazwie."""
        if self.is_socket_available():
            for t in self.list_terminals():
                if t.get("name") == name or t.get("id") == name or t.get("pane_id") == name:
                    return t
            return None

        res = self.send_socket_request("terminals.get", {"name": name})
        if res and isinstance(res.get("result"), dict):
            return res["result"]

        hc = self._get_hc_bin()
        try:
            proc = subprocess.run([hc, "get", name], capture_output=True, text=True, check=False, timeout=self.config.timeout)
            if proc.returncode == 0 and proc.stdout.strip().startswith("{"):
                return json.loads(proc.stdout.strip())
            if proc.returncode == 0:
                return {"name": name, "state": "working"}
        except Exception:
            pass
        return None

    def get_blocked_terminals(self) -> list[dict[str, Any]]:
        """Zwraca terminale w stanie 'blocked' oczekujące na interakcję ze stdin."""
        all_terms = self.list_terminals()
        return [t for t in all_terms if str(t.get("state", "")).lower() == "blocked"]

    def read_terminal_output(self, name: str, lines: int = 25) -> str:
        """Odczytuje ostatnie wiersze wyjścia terminala workera (pane.read w Herdr Socket API v22)."""
        if self.is_socket_available():
            pane_id = self.resolve_pane_id(name) or name
            res_v22 = self.send_socket_request("pane.read", {"pane_id": pane_id, "source": "recent_unwrapped", "lines": lines})
            if res_v22 and isinstance(res_v22.get("result"), dict):
                read_obj = res_v22["result"].get("read")
                if isinstance(read_obj, dict) and "text" in read_obj:
                    txt = str(read_obj["text"])
                    if txt.strip():
                        return txt
            res_vis = self.send_socket_request("pane.read", {"pane_id": pane_id, "source": "visible"})
            if res_vis and isinstance(res_vis.get("result"), dict):
                read_vis = res_vis["result"].get("read")
                if isinstance(read_vis, dict) and "text" in read_vis:
                    return str(read_vis["text"])

        res = self.send_socket_request("terminals.read", {"name": name, "lines": lines})
        if res and "result" in res and isinstance(res["result"], str):
            return str(res["result"])

        hc = self._get_hc_bin()
        try:
            proc = subprocess.run([hc, "read", name, "--lines", str(lines)], capture_output=True, text=True, check=False, timeout=self.config.timeout)
            if proc.returncode == 0:
                return proc.stdout
        except Exception:
            pass
        return ""

    def send_terminal_input(self, name: str, text: str) -> bool:
        """Wstrzykuje tekst odpowiedzi do stdin procesu workera w Herdr (pane.send_input + pane.send_keys enter)."""
        if self.is_socket_available():
            pane_id = self.resolve_pane_id(name) or name
            clean_text = text.rstrip("\r\n")
            res_v22 = self.send_socket_request("pane.send_input", {"pane_id": pane_id, "text": clean_text})
            self.send_socket_request("pane.send_keys", {"pane_id": pane_id, "keys": ["enter"]})
            if res_v22 and "result" in res_v22 and "error" not in res_v22:
                return True

        if not text.endswith("\n"):
            text += "\n"

        res = self.send_socket_request("terminals.send", {"name": name, "text": text})
        if res and (res.get("status") in ("ok", "success") or ("result" in res and "error" not in res)):
            return True

        hc = self._get_hc_bin()
        try:
            proc = subprocess.run([hc, "send", name, text], capture_output=True, check=False, timeout=self.config.timeout)
            if proc.returncode == 0:
                return True
            proc_alt = subprocess.run([hc, "write", name, text], capture_output=True, check=False, timeout=self.config.timeout)
            return proc_alt.returncode == 0
        except Exception as e:
            logger.warning("Błąd wstrzykiwania wejścia do terminala %s: %s", name, e)
            return False

    def extract_question_prompt(self, output: str, cli_tool: str | None = None) -> str | None:
        """Pytanie workera z ekranu terminala albo `None` — delegacja do `detect_question` (AGP-058)."""
        return detect_question(output, cli_tool)

    def agent_list(self) -> dict[str, Any] | None:
        """Listuje zarejestrowane agenty w sesji Herdr (agent.list)."""
        return self.send_socket_request("agent.list", {})

    def agent_get(self, target: str) -> dict[str, Any] | None:
        """Pobiera stan i metadane agenta (agent.get)."""
        return self.send_socket_request("agent.get", {"target": target})

    def agent_prompt(self, target: str, text: str, *, wait: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Wysyła prompt do agenta w Herdr z opcjonalnym oczekiwaniem (agent.prompt)."""
        p: dict[str, Any] = {"target": target, "text": text, **({"wait": wait} if wait is not None else {})}
        return self.send_socket_request("agent.prompt", p)

    def agent_wait(
        self, target: str, *, until: list[str] | tuple[str, ...] | None = None, timeout_ms: int | None = None
    ) -> dict[str, Any] | None:
        """Czeka na przejście agenta w żądany stan (agent.wait)."""
        p: dict[str, Any] = {"target": target, **({"until": list(until)} if until is not None else {}), **({"timeout_ms": timeout_ms} if timeout_ms is not None else {})}
        return self.send_socket_request("agent.wait", p)

    def agent_read(
        self, target: str, *, source: str = "recent", lines: int | None = None, format: str = "text", strip_ansi: bool = True
    ) -> dict[str, Any] | None:
        """Odczytuje wyjście terminala agenta przez Socket API (agent.read)."""
        p: dict[str, Any] = {"target": target, "source": source, "format": format, "strip_ansi": strip_ansi, **({"lines": lines} if lines is not None else {})}
        return self.send_socket_request("agent.read", p)

    def agent_send_keys(self, target: str, keys: list[str] | tuple[str, ...]) -> dict[str, Any] | None:
        """Wysyła sekwencję klawiszy do agenta (agent.send_keys)."""
        return self.send_socket_request("agent.send_keys", {"target": target, "keys": list(keys)})
