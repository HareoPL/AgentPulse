"""Moduł budowania poleceń CLI oraz uruchamiania procesów Agenta i Planera.

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Wzorzec AgentCommandBuilder dla bezpiecznego składania argumentów CLI
- Odblokowanie równoległości w odizolowanych git worktree (AGP-025)
- Brak print(), logowanie wyłącznie przez moduł logging
"""
from __future__ import annotations

import json
import logging
import os
import shlex
import shutil
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any

from src.ai_switch import PENDING_REASON, launch_block_message
from src.claude_trust import trust_worktree, untrust_worktree
from src.cli_tool import build_tool_flags, prompt_args, resolve_cli_tool
from src.fence_parser import parse_task_file
from src.git_ops import detect_base_branch, prepare_branch, prepare_worktree, rollback_task_workspace, snapshot_task_workspace
from src.scanner import extract_task_role
from src.second_brain_sync import resolve_second_brain_dir
from src.terminal_bridge import (
    count_active_herdr_workers,
    get_max_concurrent_agents_limit,
    get_workspace_root,
    herdr_close_task_tab,
    herdr_focus_task_tab,
    herdr_open_worker,
    is_herdr_available,
    is_tmux_available,
    tmux_has_session,
    tmux_open_worker_pane,
)

logger = logging.getLogger("agentpulse.launcher")

DEFAULT_AGY_MODELS: list[dict[str, str]] = [
    {"id": "gemini-4-argon-medium", "name": "Gemini 4 Argon (Medium)"}, {"id": "gemini-4-argon-high", "name": "Gemini 4 Argon (High)"},
    {"id": "gemini-4-argon-low", "name": "Gemini 4 Argon (Low)"}, {"id": "gemini-3.8-flash-high", "name": "Gemini 3.8 Flash (High)"},
    {"id": "gemini-3.8-flash-medium", "name": "Gemini 3.8 Flash (Medium)"}, {"id": "gemini-3.8-flash-low", "name": "Gemini 3.8 Flash (Low)"},
    {"id": "claude-sonnet-5-5-high", "name": "Claude Sonnet 5.5 (High)"}, {"id": "claude-opus-5-5-high", "name": "Claude Opus 5.5 (High)"},
]

# AGP-031: aliasy Claude Code rozwiązywane przez CLI do najnowszego modelu w subskrypcji (nie starzeją się).
CLAUDE_MODEL_ALIASES: list[dict[str, str]] = [
    {"id": "default", "name": "Domyślny — model zalecany dla konta (alias)"},
    {"id": "opus", "name": "Opus — najnowszy dostępny w subskrypcji (alias)"},
    {"id": "sonnet", "name": "Sonnet — najnowszy dostępny w subskrypcji (alias)"},
    {"id": "haiku", "name": "Haiku — najnowszy, najszybszy (alias)"},
    {"id": "opusplan", "name": "Opus w planowaniu, Sonnet w wykonaniu (alias)"},
    {"id": "sonnet[1m]", "name": "Sonnet z kontekstem 1M tokenów (alias)"},
    {"id": "opus[1m]", "name": "Opus z kontekstem 1M tokenów (alias)"},
]

DEFAULT_CLAUDE_MODELS: list[dict[str, str]] = [
    {"id": "claude-fable-5-1", "name": "Claude Fable 5.1"}, {"id": "claude-opus-5-5", "name": "Claude Opus 5.5"},
    {"id": "claude-sonnet-5-5", "name": "Claude Sonnet 5.5"}, {"id": "claude-haiku-5-5", "name": "Claude Haiku 5.5"},
]

ANTHROPIC_MODELS_URL = "https://api.anthropic.com/v1/models?limit=1000"
ANTHROPIC_API_VERSION = "2023-06-01"
MODELS_API_TIMEOUT_S = 5.0

ROLE_ALIASES: dict[str, str] = {
    "studio-backend-developer": "fw-core-developer", "backend-developer": "fw-core-developer",
    "studio-ui-developer": "studio-ui-developer", "frontend-developer": "ui-developer",
    "embedded-developer": "fw-core-developer", "bsp-developer": "fw-bsp-developer",
    "qa-engineer": "qa-hil-engineer", "hil-engineer": "qa-hil-engineer",
    "planner": "architect-planner", "reviewer": "contract-fence-reviewer",
}


class TaskBlockedError(RuntimeError):
    """Zadanie nie może wystartować (HTTP 409): zależności DAG, cykl, limit agentów lub trwająca zmiana AI."""

    def __init__(self, message: str, reason: str = "dependency_blocked") -> None:
        super().__init__(message)
        self.reason = reason


def ensure_ai_switch_allows_launch(ai_runtime_root: Path | str | None = None) -> None:
    """AGP-035: w trakcie zmiany AI (pending / switching / failed) nowe starty agentów ⇒ HTTP 409."""
    message = launch_block_message(ai_runtime_root or get_workspace_root())
    if message:
        raise TaskBlockedError(message, reason=PENDING_REASON)


LAUNCH_IN_PROGRESS_REASON = "launch_in_progress"


class LaunchGuard:
    """Blokada startu per (repo, ticket): worktree, limit i karta jako jedna operacja (AGP-039).

    Wspólna dla serwera i Demona (ten sam proces); drugie żądanie w trakcie nie czeka — od razu HTTP 409.
    """

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._active: set[tuple[str, str]] = set()

    def try_acquire(self, repo: Path, ticket: str) -> tuple[str, str] | None:
        key = (str(repo).lower(), ticket.strip().upper())
        with self._guard:
            if key in self._active:
                return None
            self._active.add(key)
            return key

    def release(self, key: tuple[str, str]) -> None:
        with self._guard:
            self._active.discard(key)


LAUNCH_GUARD = LaunchGuard()


class TerminalUnavailableError(RuntimeError):
    """Terminal agenta nie powstał (HTTP 503, AGP-034); `rollback` opisuje wycofanie miejsca pracy."""

    reason = "terminal_unavailable"

    def __init__(self, message: str, rollback: dict[str, bool] | None = None) -> None:
        super().__init__(message)
        self.rollback = rollback or {}


class AgentCommandBuilder:
    """Wzorzec Builder do ustandaryzowanego składania poleceń CLI agentów i terminala."""

    def __init__(self, tool: str = "agy") -> None:
        self.tool = (tool or "agy").strip().lower()
        self.model: str | None = None; self.effort: str | None = None; self.mode: str | None = None
        self.sandbox: bool = False; self.skip_permissions: bool = False; self.interactive: bool = True
        self.prompt: str = ""; self.work_dir: Path | None = None

    def with_model(self, model: str | None) -> AgentCommandBuilder:
        if model: self.model = model.strip()
        return self

    def with_effort(self, effort: str | None) -> AgentCommandBuilder:
        if effort: self.effort = effort.strip()
        return self

    def with_mode(self, mode: str | None) -> AgentCommandBuilder:
        if mode: self.mode = mode.strip()
        return self

    def with_sandbox(self, sandbox: bool) -> AgentCommandBuilder:
        self.sandbox = bool(sandbox); return self

    def with_skip_permissions(self, skip: bool) -> AgentCommandBuilder:
        self.skip_permissions = bool(skip); return self

    def with_interactive(self, interactive: bool) -> AgentCommandBuilder:
        self.interactive = bool(interactive); return self

    def with_prompt(self, prompt: str) -> AgentCommandBuilder:
        self.prompt = prompt.replace('"', "'"); return self

    def with_work_dir(self, work_dir: Path | str | None) -> AgentCommandBuilder:
        self.work_dir = Path(work_dir).resolve() if work_dir else None; return self

    def build_flags(self) -> list[str]:
        """Flagi zgodne ze składnią narzędzia (AGP-032): agy `--mode/--sandbox`, claude `--permission-mode`."""
        return build_tool_flags(self.tool, self.model, self.effort, self.mode, self.sandbox, self.skip_permissions)

    def _shell_line(self, quote: Any) -> str:
        """Linia polecenia CLI dla powłoki; cytowany jest wyłącznie prompt (ostatni argument)."""
        p_args = prompt_args(self.tool, self.interactive, self.prompt)
        if p_args:
            p_args = p_args[:-1] + [quote(p_args[-1])]
        return " ".join([self.tool] + self.build_flags() + p_args)

    def build_terminal_command(self) -> list[str]:
        target_dir = self.work_dir or Path.cwd()
        wt_path = shutil.which("wt.exe") or shutil.which("wt")

        if wt_path:
            return [wt_path, "-d", str(target_dir), self.tool] + self.build_flags() + prompt_args(self.tool, self.interactive, self.prompt)

        if sys.platform != "win32":
            return self.build_posix_shell_command(target_dir)

        ps_path = shutil.which("powershell.exe") or "powershell"
        line = self._shell_line(lambda text: "'" + text.replace("'", "''") + "'")
        return [ps_path, "-NoExit", "-Command", f"cd '{target_dir}'; {line}"]

    def build_posix_shell_command(self, target_dir: Path) -> list[str]:
        """Polecenie terminala na Linux/POSIX (kontener Docker Appliance): `$SHELL -c` zamiast powershell.exe."""
        shell = os.environ.get("SHELL") or shutil.which("bash") or "/bin/sh"
        return [shell, "-c", f"cd {shlex.quote(target_dir.as_posix())} && {self.build_worker_cli_command()}"]

    def build_worker_cli_command(self) -> str:
        """Buduje polecenie CLI agenta (agy / claude) dla kafelka tmux / Herdr; bez promptu — samo CLI z flagami."""
        return self._shell_line(lambda text: "'" + text.replace("'", "'\\''") + "'")


def merge_models(base: list[dict[str, str]], extra: list[Any] | None) -> list[dict[str, str]]:
    """Scala listy modeli bez duplikatów (klucz: id), zachowując kolejność pierwszego wystąpienia."""
    merged = list(base)
    seen = {m["id"] for m in merged}
    for item in extra or []:
        if not isinstance(item, dict): continue
        m_id = str(item.get("id") or "").strip()
        if not m_id or m_id in seen: continue
        seen.add(m_id)
        merged.append({"id": m_id, "name": str(item.get("name") or m_id).strip() or m_id})
    return merged


def fetch_anthropic_api_models(timeout: float = MODELS_API_TIMEOUT_S) -> list[dict[str, str]] | None:
    """Odpytuje GET /v1/models Anthropic API, gdy jest ANTHROPIC_API_KEY; None przy braku klucza lub błędzie."""
    api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not api_key:
        return None
    req = urllib.request.Request(ANTHROPIC_MODELS_URL, headers={"x-api-key": api_key, "anthropic-version": ANTHROPIC_API_VERSION})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                logger.warning("Anthropic Models API zwróciło HTTP %s — użycie listy wbudowanej.", resp.status)
                return None
            payload = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as e:
        # Celowo bez treści żądania/nagłówków — klucz API nie trafia do logów.
        logger.warning("Anthropic Models API niedostępne (%s) — użycie listy wbudowanej.", type(e).__name__)
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    models = [{"id": str(d["id"]), "name": str(d.get("display_name") or d["id"])} for d in data or [] if isinstance(d, dict) and d.get("id")]
    return models or None


def discover_available_models(cli_tool: str = "agy", extra_models: dict[str, Any] | None = None) -> tuple[list[dict[str, str]], str]:
    """Wykrywa modele dla narzędzia CLI i zwraca (lista, źródło ∈ cli|api|static, z sufiksem +config)."""
    tool = (cli_tool or "agy").strip().lower()
    if tool == "claude":
        api_models = fetch_anthropic_api_models()
        models = merge_models(CLAUDE_MODEL_ALIASES + DEFAULT_CLAUDE_MODELS, api_models)
        source = "api" if api_models else "static"
    else:
        agy_models = _fetch_agy_cli_models()
        models, source = (agy_models, "cli") if agy_models else (list(DEFAULT_AGY_MODELS), "static")
    extra = (extra_models or {}).get(tool) if isinstance(extra_models, dict) else None
    with_extra = merge_models(models, extra if isinstance(extra, list) else None)
    if len(with_extra) > len(models):
        source += "+config"
    return with_extra, source


def fetch_available_models(cli_tool: str = "agy", extra_models: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """Zwraca listę dostępnych modeli AI dla wskazanego narzędzia CLI (agy / claude)."""
    return discover_available_models(cli_tool, extra_models)[0]


def _fetch_agy_cli_models() -> list[dict[str, str]] | None:
    """Odczytuje listę modeli z `agy models`; None, gdy narzędzia brak lub wynik pusty."""
    agy_path = shutil.which("agy")
    if not agy_path:
        return None
    try:
        res = subprocess.run([agy_path, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, check=False)
        if res.returncode == 0 and res.stdout:
            models = []
            for line in res.stdout.splitlines():
                l = line.strip()
                if not l or l.startswith(("Fetching", "Loading")): continue
                parts = l.split("\t", 1) if "\t" in l else l.split(None, 1)
                if parts:
                    m_id = parts[0].strip()
                    models.append({"id": m_id, "name": parts[1].strip() if len(parts) > 1 else m_id})
            if models: return models
    except Exception as e:
        logger.warning("Błąd podczas pobierania modeli agy: %s", e)
    return None


def resolve_agent_file(repo: Path, role: str, second_brain_dir: Path | str | None = None) -> tuple[str, str]:
    """Rozwiązuje nazwę roli do efektywnej roli oraz czytelnej ścieżki do profilu agenta."""
    clean_role = role.strip().strip("`* ") or "ui-developer"
    alias_role = ROLE_ALIASES.get(clean_role.lower(), clean_role)

    repo_dir = repo / ".claude" / "agents"
    sb_dir = resolve_second_brain_dir(second_brain_dir) / ".claude" / "agents"
    candidates = [(clean_role, repo_dir / f"{clean_role}.md"), (alias_role, repo_dir / f"{alias_role}.md"), (clean_role, sb_dir / f"{clean_role}.md"), (alias_role, sb_dir / f"{alias_role}.md")]
    if clean_role == "studio-ui-developer":
        candidates.extend([("ui-developer", repo_dir / "ui-developer.md"), ("ui-developer", sb_dir / "ui-developer.md")])

    for eff, p in candidates:
        if p.is_file():
            try:
                return eff, (p.relative_to(repo).as_posix() if repo in p.parents else f".claude/agents/{p.name}")
            except ValueError:
                return eff, p.as_posix()

    effective = alias_role or clean_role or "ui-developer"
    return effective, f".claude/agents/{effective}.md"


def build_agent_prompt(ticket: str, target_branch: str, effective_role: str, agent_file_path: str, canon_file: str, allowed_paths: list[str] | None = None) -> str:
    """Buduje ustrukturyzowany prompt dla agenta wykonawczego zgodny ze Standardem 1.8.5."""
    paths_str = ", ".join(f"`{p}`" for p in allowed_paths) if allowed_paths else f"zadeklarowanych w docs/tasks/{ticket}.md"
    return (
        f"Zrealizuj zadanie zdefiniowane w płocie docs/tasks/{ticket}.md zgodnie ze Standardem 1.8.5.\n\n"
        f"INSTRUKCJE ROLI I ZASADY:\n"
        f"1. Twoja rola to '{effective_role}'. Bezwzględnie załaduj i stosuj instrukcje z pliku profilu agenta: {agent_file_path} oraz nadrzędne zasady z pliku kanonu: {canon_file}.\n"
        f"2. Płot zadania: Realizuj wyłącznie zadanie techniczne w ramach dozwolonych ścieżek: {paths_str}. Zmiany poza płotem zostaną odrzucone przez bramkę git!\n"
        f"3. Wyrocznia i testy: Upewnij się, że wszystkie testy jednostkowe/kontraktowe są w 100% zielone ('Wyrocznia').\n"
        f"4. Dokumentacja i Changelog: Przed wykonaniem commita bezwzględnie zaktualizuj `docs/CHANGELOG.md`, opisując wprowadzone zmiany wraz z identyfikatorem ticketu ({ticket}).\n"
        f"5. Commit: Wykonaj commit zmian na gałęzi {target_branch} ze sprawdzalnymi stopkami:\n"
        f"   - Refs: {ticket}\n   - Wyrocznia: <kontrakt | pomiar | norma | specyfikacja>\n"
        f"   - Mutacja: <opis próby zepsucia kodu i zachowania testu> (jeśli dodano lub zmodyfikowano testy)\n\n"
        f"BEZWZGLĘDNE ZAKAZY DLA AGENTA WYKONAWCZEGO (STANDARD 1.8.5, REGUŁA 8):\n"
        f"- ZAKAZ wypełniania sekcji '## Odbiór (po zmianie, pisze człowiek)' w docs/tasks/{ticket}.md — tę sekcję wypełnia WYŁĄCZNIE CZŁOWIEK w panelu GUI AgentPulse!\n"
        f"- ZAKAZ oznaczania zadania jako ZAMKNIĘTY w docs/plans/backlog.md — zamknięcia dokonuje wyłącznie Właściciel podczas odbioru technicznego w AgentPulse!\n"
        f"- ZAKAZ wykonywania commita ze stopką 'Wyrocznia: odbiór właściciela' — to prawo przysługuje wyłącznie człowiekowi.\n"
        f"- ZAKAZ wychodzenia poza dozwolone ścieżki płotu zadania."
    )


def launch_planner_cli(
    ticket: str = "",
    feature_description: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    repo_name: str = "",
    repo_key: str = "",
    second_brain_dir: Path | str | None = None,
    target_repo_path: Path | str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Uruchamia terminal Planera Second Brain (CLI) w oparciu o wzorzec AgentCommandBuilder."""
    sb_dir = resolve_second_brain_dir(second_brain_dir)
    target_path = Path(target_repo_path).resolve() if target_repo_path else None
    t_str = target_path.as_posix() if target_path else ""
    sb_str = sb_dir.as_posix()

    req_tool = (ai_tool or "").strip().lower()
    cli_tool = resolve_cli_tool(req_tool)
    canon_file = "GEMINI.md" if cli_tool == "agy" else "CLAUDE.md"

    if not dry_run:
        if not shutil.which(cli_tool):
            raise RuntimeError(f"Narzędzie CLI '{cli_tool}' nie zostało odnalezione w zmiennej PATH systemu.")
        if not sb_dir.is_dir():
            raise RuntimeError(f"Katalog Second Brain '{sb_dir}' nie istnieje.")

    target_repo = repo_name or "projektu"
    key_info = f" (klucz: {repo_key})" if repo_key else ""
    sb_note = f"{sb_str}/01_Projects/{target_repo}/README.md"
    task_target = f"{t_str}/docs/tasks/{repo_key or 'KLUCZ'}-NNN.md" if target_path else f"docs/tasks/{repo_key or 'KLUCZ'}-NNN.md"
    backlog_target = f"{t_str}/docs/plans/backlog.md" if target_path else "docs/plans/backlog.md"
    contracts_target = f"{t_str}/contracts/*.json" if target_path else "contracts/*.json"
    decisions_target = f"{t_str}/docs/decisions.md" if target_path else "docs/decisions.md"

    if target_path:
        spoke_section = (
            f"WZORZEC HUB-AND-SPOKE (ŚCIEŻKI BEZWZGLĘDNE):\n"
            f"- HUB (Centrala Second Brain): '{sb_str}'\n"
            f"- NOTATKA ARCHITEKTONICZNA PROJEKTU: '{sb_note}'\n"
            f"- REPOZYTORIUM DOCELOWE (SPOKE): '{t_str}'\n"
            f"- DOCELOWY PŁOT ZADANIA: '{task_target}'\n"
            f"- DOCELOWY BACKLOG: '{backlog_target}'\n"
            f"- DOCELOWE KONTRAKTY: '{contracts_target}'\n"
            f"- DOCELOWY REJESTR DECYZJI: '{decisions_target}'\n\n"
        )
    else:
        spoke_section = f"KONTEKST PROJEKTU:\n- Centrala Second Brain: '{sb_str}'\n- Profil projektu: '{sb_note}'\n\n"

    if feature_description.strip():
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md.\n\n"
            f"{spoke_section}Właściciel zgłasza nowy pomysł / feature dla projektu '{target_repo}'{key_info}:\n\n"
            f"POMYSŁ WŁAŚCICIELA:\n{feature_description.strip()}\n\n"
            f"Twoim zadaniem jest przeprowadzenie z Właścicielem ustrukturyzowanego wywiadu metodą 3 Warstw (DLACZEGO -> CO -> JAK):\n"
            f"1. WARSTWA 1 (DLACZEGO): Ustal cel biznesowy i kryteria sukcesu. Wpis D-NN w {decisions_target} zaproponuj WYŁĄCZNIE, jeśli feature wymaga nietrywialnego wyboru technologicznego (alternatywy o wysokim koszcie zmiany), nowego kontraktu lub zmiany procesu Git. Zwykłe zadania i ulepszenia NIE wymagają wpisu D-NN.\n"
            f"2. WARSTWA 2 (CO): Zaprojektuj lub zaktualizuj kontrakty maszynowe w {contracts_target} i ich schematy JSON Schema wraz z testami parzystości.\n"
            f"3. WARSTWA 3 (JAK): Dokonaj dekompozycji na zadania w {backlog_target} i przygotuj Płot Zadania {task_target} z przypisaniem roli agenta wykonawczego (> **Rola:** <rola>), zależności (> **Wymaga:** <!-- WYPEŁNIJ: TICKET lub brak -->), bezwzględnym wpisaniem do sekcji '## Dozwolone ścieżki' ścieżek `docs/CHANGELOG\\.md` oraz `docs/plans/backlog\\.md` (ponieważ procedura odbioru w AgentPulse aktualizuje status w backlogu pod stopką Refs: <TICKET>) oraz pustą sekcją odbioru.\n\n"
            f"KONTRAKT WYWIADU ARCHITEKTONICZNEGO:\n"
            f"- Zadając pytania doprecyzowujące, KAŻDE pytanie techniczne i UX sformatuj jako pole wyboru (opcje A, B, C...). Przy najbardziej optymalnej technicznie opcji ZAWSZE dodaj adnotację `(Zalecane)` wraz z 1-zdaniowym uzasadnieniem dlaczego.\n"
            f"- Pytania otwarte umieszczaj na samym końcu i tylko jeśli są absolutnie niezbędne.\n\n"
            f"KROK ZATWIERDZENIA I OBUSTRONNY COMMIT PLANISTY (ZASADA REFS: <KLUCZ>-001):\n"
            f"1. Czekaj na człowieka: W trakcie wywiadu NIE commituj samowolnie. Zaproponuj architekturę i czekaj, aż Właściciel napisze 'Zatwierdzam' (lub wskaże wybrane opcje).\n"
            f"2. Zapis dyskowy: Po uzyskaniu zatwierdzenia FIZYCZNIE zapisz pliki na dysku przy użyciu narzędzi zapisu (nie tylko wyświetl markdown w czacie!):\n"
            f"   * Płot zadania: {task_target}\n"
            f"   * Backlog projektu: {backlog_target}\n"
            f"   * Rejestr w Second Brain: {sb_note} (sekcja Warstwa 3)\n"
            f"   * Rejestr decyzji: {decisions_target} (jeśli dotyczy).\n"
            f"3. Obustronny commit planistyczny (Hub & Spoke):\n"
            f"   a) W docelowym repozytorium (Spoke) wykonaj commit planowania na gałęzi main ze stopką bazową projektu:\n"
            f"      git -C '{t_str or '.'}' add docs/tasks/ docs/plans/backlog.md {('docs/decisions.md' if t_str else '')}\n"
            f"      git -C '{t_str or '.'}' commit -m 'docs(tasks): definicja zadan dla nowego feature oraz aktualizacja backlogu' --trailer 'Refs: {repo_key or 'KLUCZ'}-001' --trailer 'Wyrocznia: standard-prowadzenia-projektu-1.8.5'\n"
            f"      (PAMIĘTAJ: Commit planowania ZAWSZE ma stopkę Refs: {repo_key or 'KLUCZ'}-001, niezależnie od tego ile zadań powołał naraz).\n"
            f"   b) W repozytorium Second Brain (Hub) wykonaj commit aktualizacji notatki projektu:\n"
            f"      git -C '{sb_str}' add '01_Projects/{target_repo}/README.md'\n"
            f"      git -C '{sb_str}' commit -m 'docs(projects): synchronizacja zadan {target_repo} w Second Brain'\n"
            f"   (Dzięki temu oba repozytoria pozostają czyste i zsynchronizowane, bez niescommitowanych zmian!).\n\n"
            f"Zadaj Właścicielowi pierwsze ustrukturyzowane pytania precyzujące i rozpocznij wywiad architektoniczny."
        )
    elif ticket:
        repo_ctx = f" dla projektu '{target_repo}'" if target_repo else ""
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md.\n\n"
            f"{spoke_section}Zadanie {ticket} zostało zamknięte{repo_ctx}. Zaplanujmy kolejny krok i następne zadanie w backlogu metodą 3 Warstw."
        )
    else:
        prompt_text = (
            f"Działasz jako Główny Architekt i Planista Second Brain (.claude/agents/architect-planner.md) zgodnie ze Standardem 1.8.5. "
            f"Przeczytaj najpierw {canon_file} w repozytorium Second Brain oraz profil projektu 01_Projects/{target_repo}/README.md.\n\n"
            f"{spoke_section}Zaplanujmy kolejny krok i zadanie architektoniczne dla projektu '{target_repo}'{key_info} metodą 3 Warstw (DLACZEGO -> CO -> JAK)."
        )

    builder = AgentCommandBuilder(cli_tool).with_model(model).with_effort(effort).with_mode(mode).with_sandbox(sandbox).with_skip_permissions(skip_permissions).with_interactive(interactive).with_prompt(prompt_text).with_work_dir(sb_dir)

    backup_sb = sb_dir / "docs" / "plans" / ".last_planner_prompt.md"
    backup_target_f = (target_path / "docs" / "plans" / ".last_planner_prompt.md") if target_path and target_path.is_dir() else None
    if not dry_run:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        content = (
            f"# Ostatni prompt Planera Second Brain\n\n"
            f"- **Data:** {ts}\n- **Projekt:** {target_repo}\n- **Narzędzie:** {cli_tool}\n- **Ticket:** {ticket or 'Nowy feature'}\n\n"
            f"## Oryginalny opis Właściciela\n\n{feature_description.strip() or '(brak dodatkowego opisu)'}\n\n"
            f"## Pełny wygenerowany prompt CLI\n\n```markdown\n{builder.prompt}\n```\n"
        )
        try:
            backup_sb.parent.mkdir(parents=True, exist_ok=True)
            backup_sb.write_text(content, encoding="utf-8")
            if backup_target_f:
                backup_target_f.parent.mkdir(parents=True, exist_ok=True)
                backup_target_f.write_text(content, encoding="utf-8")
        except Exception as e:
            logger.warning("Nie udało się zapisać backupu promptu: %s", e)

    cmd = builder.build_terminal_command()
    if not dry_run:
        try:
            proc = subprocess.Popen(cmd, cwd=str(sb_dir))
            try:
                if proc.wait(timeout=0.2) != 0:
                    raise RuntimeError(f"Terminal zakończył się błędem (kod: {proc.returncode}).")
            except subprocess.TimeoutExpired:
                pass
        except Exception as e:
            logger.warning("Nie udało się uruchomić terminala planera: %s", e)
            return {"status": "warning", "command": cmd, "prompt": builder.prompt, "saved_to": str(backup_sb), "message": f"Błąd otwarcia terminala: {e}"}

    return {"status": "ok", "verified": True, "command": cmd, "prompt": builder.prompt, "saved_to": str(backup_sb), "message": f"Uruchomiono terminal Planera dla {ticket or target_repo}."}


def launch_agent_cli(
    repo_path: Path | str,
    ticket: str,
    role: str = "",
    ai_tool: str = "",
    model: str = "",
    mode: str = "",
    effort: str = "",
    interactive: bool = True,
    sandbox: bool = False,
    skip_permissions: bool = False,
    second_brain_dir: Path | str | None = None,
    dry_run: bool = False,
    use_worktree: bool = True,
    use_tmux: bool | None = None,
    ai_runtime_root: Path | str | None = None,
) -> dict[str, Any]:
    """Weryfikuje stan zadania, izoluje w git worktree lub gałęzi roboczej i uruchamia terminal agenta.

    `ai_runtime_root` — katalog z `.apcfg/ai_runtime.json` (domyślnie przestrzeń robocza, AGP-035).
    Równoległy start tego samego zadania ⇒ TaskBlockedError(`launch_in_progress`), bez żadnych zmian (AGP-039).
    """
    repo = Path(repo_path).resolve()
    if not repo.is_dir():
        raise FileNotFoundError(f"Katalog repozytorium nie istnieje: {repo}")
    key = LAUNCH_GUARD.try_acquire(repo, ticket) if not dry_run else None
    if key is None and not dry_run:
        raise TaskBlockedError(f"Start zadania {ticket} już trwa — poczekaj na jego wynik.", reason=LAUNCH_IN_PROGRESS_REASON)
    try:
        return _launch_agent_locked(
            repo, ticket, role, ai_tool, model, mode, effort, interactive, sandbox, skip_permissions,
            second_brain_dir, dry_run, use_worktree, use_tmux, ai_runtime_root,
        )
    finally:
        if key is not None:
            LAUNCH_GUARD.release(key)


def _launch_agent_locked(
    repo: Path, ticket: str, role: str, ai_tool: str, model: str, mode: str, effort: str, interactive: bool,
    sandbox: bool, skip_permissions: bool, second_brain_dir: Path | str | None, dry_run: bool,
    use_worktree: bool, use_tmux: bool | None, ai_runtime_root: Path | str | None,
) -> dict[str, Any]:
    """Właściwy start agenta pod blokadą `LAUNCH_GUARD`."""

    tasks_dir = repo / "docs" / "tasks"
    task_file = tasks_dir / f"{ticket}.md"
    if not task_file.is_file():
        candidates = list(tasks_dir.glob(f"*{ticket}*.md")) if tasks_dir.is_dir() else []
        if candidates:
            task_file = candidates[0]
        else:
            raise RuntimeError(f"Zadanie {ticket} nie posiada pliku płotu (stan: NEED_FENCE).")

    task_data = parse_task_file(task_file, repo_path=repo)
    if task_data.get("status") == "CLOSED":
        raise RuntimeError(f"Zadanie {ticket} posiada już status CLOSED. Nie można uruchomić agenta.")
    if task_data.get("has_dependency_cycle"):
        raise TaskBlockedError(f"Zadanie {ticket} posiada cykl w grafie zależności. Nie można uruchomić agenta.", reason="dependency_cycle")
    if task_data.get("is_blocked"):
        blocked_by = task_data.get("blocked_by", [])
        raise TaskBlockedError(f"Zadanie {ticket} jest zablokowane przez niezamknięte zadania: {', '.join(blocked_by) or 'poprzednicy'}.")
    ensure_ai_switch_allows_launch(ai_runtime_root)

    conflicts = task_data.get("path_conflicts_with", [])
    if conflicts:
        logger.warning("Zadanie %s współdzieli ścieżki z aktywnym zadaniem: %s. Izolacja worktree odblokowana.", ticket, ", ".join(conflicts))

    title = task_data.get("title", ticket)
    allowed_paths = task_data.get("allowed_paths", [])
    task_role = role or task_data.get("role") or extract_task_role(task_file.read_text(encoding="utf-8"), allowed_paths) or "ui-developer"
    effective_role, agent_file = resolve_agent_file(repo, task_role, second_brain_dir=second_brain_dir)
    base_branch = detect_base_branch(repo)

    should_use_herdr = is_herdr_available()
    max_agents: int | None = None
    if should_use_herdr and not dry_run and herdr_focus_task_tab(ticket, _expected_worktree(repo, ticket, use_worktree)):
        return _already_running_result(repo, ticket, effective_role)
    if should_use_herdr and not dry_run:
        # AGP-034: jedno sprawdzenie limitu dla repozytorium bazowego, ZANIM powstanie gałąź i worktree.
        max_agents = get_max_concurrent_agents_limit(repo)
        active_workers = count_active_herdr_workers(exclude_ticket=ticket)
        if active_workers >= max_agents:
            raise TaskBlockedError(
                f"Osiągnięto limit równoległych agentów ({active_workers}/{max_agents}) dla {repo.name} — "
                f"zamknij kartę innego agenta w Herdr albo zwiększ „Max agentów” w ustawieniach Demona.",
                reason="agent_limit",
            )

    snapshot = snapshot_task_workspace(repo, ticket) if not dry_run else {}
    should_worktree = use_worktree is not False
    if should_worktree:
        target_dir, target_branch = prepare_worktree(repo, ticket, title, base_branch, dry_run=dry_run)
        worktree_path: Path | None = target_dir
    else:
        worktree_path, target_dir = None, repo
        target_branch = prepare_branch(repo, ticket, title, base_branch, dry_run=dry_run)

    req_tool = (ai_tool or "").strip().lower()
    cli_tool = resolve_cli_tool(req_tool)
    if cli_tool == "claude" and worktree_path is not None and not dry_run:
        trust_worktree(worktree_path, repo, ticket)
    canon = "GEMINI.md" if (cli_tool == "agy" and (target_dir / "GEMINI.md").is_file()) else ("CLAUDE.md" if (target_dir / "CLAUDE.md").is_file() else "GEMINI.md")

    prompt_text = build_agent_prompt(ticket, target_branch, effective_role, agent_file, canon, allowed_paths)
    builder = AgentCommandBuilder(cli_tool).with_model(model).with_effort(effort).with_mode(mode).with_sandbox(sandbox).with_skip_permissions(skip_permissions).with_interactive(interactive).with_prompt(prompt_text).with_work_dir(target_dir)

    cmd = builder.build_terminal_command()
    should_use_tmux = use_tmux is True or (
        use_tmux is None
        and is_tmux_available()
        and (tmux_has_session("herder-grid") or os.environ.get("AGENTPULSE_HERDER_GRID") == "1")
    )
    opened_via = "dry_run"
    if not dry_run:
        try:
            opened_via = _open_agent_terminal(ticket, target_dir, cmd, builder.build_worker_cli_command(), should_use_herdr, should_use_tmux, max_agents)
        except TerminalUnavailableError as e:
            rollback = rollback_task_workspace(repo, ticket, snapshot, target_branch, base_branch)
            if rollback.get("worktree_removed") and worktree_path is not None:
                _release_worker_traces(ticket, worktree_path, should_use_herdr)
            logger.warning("Terminal agenta %s nie powstał (%s); wycofanie miejsca pracy: %s", ticket, e, rollback)
            raise TerminalUnavailableError(f"{e} Zadanie zostaje w stanie „Ogrodzone”.", rollback=rollback) from e

    messages = {
        "herdr": f"Uruchomiono terminal w Herdr dla Agenta Wykonawczego ({effective_role}) dla zadania {ticket}.",
        "tmux": f"Otwarto kafelek tmux dla Agenta Wykonawczego ({effective_role}) dla zadania {ticket} w siatce herder-grid.",
    }
    msg = messages.get(opened_via, f"Uruchomiono terminal Agenta Wykonawczego ({effective_role}) dla zadania {ticket}.")

    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "branch": target_branch,
        "role": effective_role,
        "agent_file": agent_file,
        "canon_file": canon,
        "cli_tool": cli_tool,
        "prompt": prompt_text,
        "command": cmd,
        "worktree_path": str(worktree_path.as_posix()) if worktree_path else None,
        "herdr_pane": opened_via == "herdr",
        "tmux_pane": opened_via == "tmux",
        "already_running": False,
        "message": msg,
    }


def _expected_worktree(repo: Path, ticket: str, use_worktree: bool) -> Path | None:
    """Katalog worktree zadania wg konwencji `prepare_worktree` (bez jego tworzenia)."""
    return (repo.parent / ".worktrees" / f"{repo.name}-{ticket}") if use_worktree is not False else None


def _already_running_result(repo: Path, ticket: str, role: str) -> dict[str, Any]:
    """Odpowiedź dla działającej już karty zadania: fokus zamiast nowego startu (AGP-039)."""
    logger.info("Agent %s już działa w karcie Herdr — przełączono fokus.", ticket)
    return {
        "status": "ok",
        "ticket": ticket,
        "repo": repo.name,
        "role": role,
        "herdr_pane": True,
        "tmux_pane": False,
        "already_running": True,
        "message": f"Agent {ticket} już działa w karcie Herdr — przełączono na nią fokus.",
    }


def _release_worker_traces(ticket: str, worktree_path: Path, use_herdr: bool) -> None:
    """Wycofanie pustego worktree (AGP-034) zamyka kartę, jeśli powstała, i usuwa wpis zaufania (AGP-039)."""
    if use_herdr and not herdr_close_task_tab(ticket, worktree_path):
        logger.warning("Nie udało się zamknąć karty Herdr wycofanego zadania %s.", ticket)
    untrust_worktree(worktree_path)


def _open_agent_terminal(
    ticket: str, target_dir: Path, cmd: list[str], worker_cmd: str, use_herdr: bool, use_tmux: bool, max_agents: int | None
) -> str:
    """Otwiera terminal agenta i zwraca kanał (herdr | tmux | terminal); TerminalUnavailableError, gdy nic nie powstało."""
    if use_herdr:
        if herdr_open_worker(ticket=ticket, work_dir=target_dir, command=worker_cmd, max_agents=max_agents):
            return "herdr"
        if use_tmux and tmux_open_worker_pane(ticket=ticket, work_dir=target_dir, command=worker_cmd):
            return "tmux"
        raise TerminalUnavailableError(f"Herdr nie utworzył karty terminala dla {ticket} (sprawdź `hc ls` i log serwera).")
    if use_tmux and tmux_open_worker_pane(ticket=ticket, work_dir=target_dir, command=worker_cmd):
        return "tmux"
    try:
        subprocess.Popen(cmd, cwd=str(target_dir))
    except Exception as e:
        raise TerminalUnavailableError(f"Nie udało się otworzyć terminala agenta dla {ticket}: {e}.") from e
    return "terminal"
