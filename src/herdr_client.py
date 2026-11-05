"""Natywny klient Herdr Socket API (herdr.dev) oraz menedżer stanów procesów agentów (AGP-029).

Komunikuje się z lokalnym gniazdem Unix (~/.config/herdr/herdr.sock lub HERDR_SOCKET_PATH)
za pomocą protokołu newline-delimited JSON (schema herdr api schema --json)
z fallbackiem do wywołań binarza hc (herdr-core) w przypadku braku otwartego gniazda.
"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("agentpulse.herdr_client")

DEFAULT_SOCKET_PATH = "/root/.config/herdr/herdr.sock"
FALLBACK_USER_SOCKET = Path.home() / ".config" / "herdr" / "herdr.sock"


def get_default_socket_path() -> str:
    """Zwraca aktywną ścieżkę do gniazda Herdr z uwzględnieniem zmiennych środowiskowych."""
    env_path = os.environ.get("HERDR_SOCKET_PATH")
    if env_path:
        return env_path
    if Path(DEFAULT_SOCKET_PATH).is_socket() or Path(DEFAULT_SOCKET_PATH).exists():
        return DEFAULT_SOCKET_PATH
    if FALLBACK_USER_SOCKET.exists():
        return str(FALLBACK_USER_SOCKET)
    return DEFAULT_SOCKET_PATH


@dataclass
class HerdrSocketConfig:
    """Konfiguracja połączenia z gniazdem Herdr."""
    socket_path: str = get_default_socket_path()
    timeout: float = 3.0


class HerdrClient:
    """Klient Socket API oraz menedżer terminali runtime'u Herdr."""

    def __init__(self, config: HerdrSocketConfig | None = None) -> None:
        self.config = config or HerdrSocketConfig()

    def _get_hc_bin(self) -> str:
        for cmd in ("hc", "herdr-core", "herder"):
            if shutil.which(cmd):
                return cmd
        return "hc"

    def is_socket_available(self) -> bool:
        """Sprawdza czy gniazdo Unix jest aktywne i przyjmuje połączenia."""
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

    def send_socket_request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Wysyła pojedyncze zapytanie RPC w formacie newline-delimited JSON do gniazda Herdr."""
        if not hasattr(socket, "AF_UNIX"):
            return None
        sp = Path(self.config.socket_path)
        if not sp.exists():
            return None

        req = {"method": method, "params": params or {}}
        payload = json.dumps(req, ensure_ascii=False) + "\n"

        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
                s.settimeout(self.config.timeout)
                s.connect(str(sp))
                s.sendall(payload.encode("utf-8"))
                
                resp_data = b""
                while True:
                    chunk = s.recv(4096)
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

    def list_terminals(self) -> list[dict[str, Any]]:
        """Pobiera listę wszystkich aktywnych terminali zarządzanych przez Herdr."""
        # 1. Próba przez gniazdo Unix
        res = self.send_socket_request("terminals.list")
        if res and isinstance(res.get("result"), list):
            return res["result"]
        if res and isinstance(res.get("terminals"), list):
            return res["terminals"]

        # 2. Fallback przez CLI hc ls
        hc = self._get_hc_bin()
        try:
            proc = subprocess.run([hc, "ls"], capture_output=True, text=True, check=False, timeout=self.config.timeout)
            if proc.returncode == 0 and proc.stdout.strip():
                out = proc.stdout.strip()
                if out.startswith("{"):
                    data = json.loads(out)
                    return data.get("terminals", [])
                # Prosty parser tekstowy dla starszych wersji hc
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
        """Pobiera szczegółowe metadane terminala o zadanej nazwie."""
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
        """Odczytuje ostatnie wiersze wyjścia terminala workera."""
        res = self.send_socket_request("terminals.read", {"name": name, "lines": lines})
        if res and "result" in res:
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
        """Wstrzykuje tekst odpowiedzi do stdin procesu workera w Herdr."""
        if not text.endswith("\n"):
            text += "\n"

        res = self.send_socket_request("terminals.send", {"name": name, "text": text})
        if res and res.get("status") in ("ok", "success") or (res and "result" in res):
            return True

        hc = self._get_hc_bin()
        try:
            proc = subprocess.run([hc, "send", name, text], capture_output=True, check=False, timeout=self.config.timeout)
            if proc.returncode == 0:
                return True
            # Alternatywne podpolecenie zapisu w niektórych wersjach hc
            proc_alt = subprocess.run([hc, "write", name, text], capture_output=True, check=False, timeout=self.config.timeout)
            return proc_alt.returncode == 0
        except Exception as e:
            logger.warning("Błąd wstrzykiwania wejścia do terminala %s: %s", name, e)
            return False

    def extract_question_prompt(self, output: str) -> str | None:
        """Ekstrahuje ze strumienia wyjścia ostatnie zapytanie lub prompt agenta CLI."""
        if not output or not output.strip():
            return None

        clean_lines = [re.sub(r"\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])", "", l).strip() for l in output.splitlines()]
        clean_lines = [l for l in clean_lines if l]
        if not clean_lines:
            return None

        # Szukamy od końca wiersza zawierającego znak zapytania lub znane prefiksy promptów
        prompt_patterns = [
            r"^(?:\?|\>|\#|\$)\s+(.+)",
            r".+\?\s*$",
            r".*\[(?:y\/n|tak\/nie|t\/n|y\/N|Y\/n)\].*",
            r".*(?:choose|wybierz|select|option|decyzja|pytanie).*:",
        ]

        # Sprawdzamy ostatnie 10 linii
        window = clean_lines[-10:]
        matched_lines: list[str] = []
        for line in reversed(window):
            if any(re.search(pat, line, re.IGNORECASE) for pat in prompt_patterns):
                matched_lines.insert(0, line)
                if len(matched_lines) >= 3:
                    break

        if matched_lines:
            return " ".join(matched_lines)

        # Fallback: ostatnia niepusta linia
        return clean_lines[-1]
