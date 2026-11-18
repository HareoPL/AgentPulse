"""Adapter I/O dostarczania zlecenia poprawki dla wykonawcy po FAIL recenzenta QA (AGP-100, D-09, D-15, D-16).

Moduł warstwy `adapters/` realizuje operacje wejścia/wyjścia dla zlecenia poprawki:
1. Odczyt najnowszego commita werdyktu FAIL (`Weryfikacja: FAIL` + `Refs: <T>`) z historii gita drzewa zadania.
2. Wybór karty wykonawcy o etykiecie równej ticketowi (z pominięciem kart `-qa`), z agentem `claude` lub `agy`
   pracującym w katalogu drzewa zadania oraz pobranie bazowego `completion_seq` przez `channel.get`.
3. Atomowy zapis pliku zlecenia `.agentpulse/prompts/<T>-fix-r<N>.md` (z wpisem `.agentpulse/` w `info/exclude`)
   oraz wysłanie krótkiego zlecenia przez `channel.delegate(..., until=("working", "done", "blocked"), timeout_s=60)`.

Moduł nie importuje `src.domain/` wprost (pkt 3 i 6 `kb_layer_packages.md`).
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src import herdr_spaces
from src.git_runner import run_git_read
from src.herdr_agents import AgentChannel, AgentInfo, AgentResult
from src.io_utils import atomic_write_text
from src.qa_handoff import PROMPT_REL_DIR, TabPort, _ensure_agentpulse_exclude

logger = logging.getLogger("agentpulse.qa_fix_order")

SUPPORTED_EXECUTOR_TOOLS: frozenset[str] = frozenset({"claude", "agy"})
FIX_DELEGATE_UNTIL: tuple[str, ...] = ("working", "done", "blocked")
FIX_DELEGATE_TIMEOUT_S: float = 60.0
GIT_LOG_LIMIT: int = 50
QA_SUFFIX = "-qa"

STATUS_READY = "ready"
STATUS_DELIVERED = "delivered"
STATUS_BUSY = "busy"
STATUS_UNCONFIRMED = "unconfirmed"
STATUS_NO_EXECUTOR = "no_executor"
STATUS_AMBIGUOUS = "ambiguous"
STATUS_HERDR_UNAVAILABLE = "herdr_unavailable"
STATUS_ERROR = "error"

_FAIL_VERDICT_RE = re.compile(r"^Weryfikacja:[ \t]*FAIL\b", re.MULTILINE | re.IGNORECASE)


@dataclass(frozen=True)
class VerdictCommit:
    """Najnowszy commit werdyktu FAIL z historii drzewa zadania: skrót SHA oraz pełna treść (`%B`)."""

    sha: str
    body: str

    def __iter__(self) -> Iterator[str]:
        yield self.sha
        yield self.body


@dataclass(frozen=True)
class FixPreparation:
    """Wynik przygotowania karty wykonawcy w Herdr przed wysłaniem zlecenia poprawki."""

    status: str
    pane_id: str | None = None
    tool: str | None = None
    completion_seq: int | None = None


@dataclass(frozen=True)
class FixDeliveryResult:
    """Zmapowany wynik wysłania zlecenia poprawki przez `channel.delegate`."""

    status: str
    detail: str = ""


def _normalize_dir(path: Path | str | None) -> str:
    """Sprowadza ścieżkę katalogu do postaci porównywalnej POSIX bez końcowego ukośnika."""
    if not path:
        return ""
    raw = str(path).replace("\\", "/").strip().rstrip("/")
    return raw


def _same_worktree_dir(candidate: Path | str | None, expected: Path | str | None) -> bool:
    """Porównuje katalog roboczy agenta z drzewem zadania (z obsługą ścieżek względnych i `resolve()`)."""
    norm_a = _normalize_dir(candidate)
    norm_b = _normalize_dir(expected)
    if not norm_a or not norm_b:
        return False
    if norm_a == norm_b:
        return True
    try:
        return _normalize_dir(Path(norm_a).resolve()) == _normalize_dir(Path(norm_b).resolve())
    except OSError:
        return False


def _has_fail_verdict_trailers(commit_body: str, ticket: str) -> bool:
    """Sprawdza obecność stopek `^Weryfikacja: FAIL` oraz `^Refs: <T>` na początku linii w treści commita."""
    if not _FAIL_VERDICT_RE.search(commit_body):
        return False
    refs_re = re.compile(rf"^Refs:[ \t]*{re.escape(ticket)}\b", re.MULTILINE | re.IGNORECASE)
    return bool(refs_re.search(commit_body))


def find_fail_verdict_commit(
    worktree: Path | str,
    ticket: str,
    max_commits: int = GIT_LOG_LIMIT,
) -> VerdictCommit | None:
    """Zwraca najnowszy commit z `git log -n 50 HEAD` drzewa zadania z `^Weryfikacja: FAIL` i `^Refs: <T>` albo `None`."""
    wt = Path(worktree)
    if not wt.is_dir():
        return None
    res = run_git_read(wt, ["log", f"-n{max_commits}", "--format=%x1e%h%x00%B", "HEAD"])
    if res.returncode != 0 or not res.stdout:
        return None
    for raw_entry in res.stdout.split("\x1e"):
        entry = raw_entry.strip()
        if not entry:
            continue
        parts = entry.split("\x00", 1)
        if len(parts) < 2:
            continue
        sha = parts[0].strip()
        body = parts[1]
        if sha and _has_fail_verdict_trailers(body, ticket):
            return VerdictCommit(sha=sha, body=body)
    return None


def _matching_executor_tab_ids(snap: dict[str, Any], ticket: str) -> set[str]:
    """Zwraca `tab_id` kart o etykiecie równej `ticket` (pomija karty recenzenta zakończone `-qa`)."""
    wanted = ticket.strip().lower()
    if not wanted or wanted.endswith(QA_SUFFIX):
        return set()
    matched: set[str] = set()
    for tab in herdr_spaces._dicts(snap, "tabs"):
        tab_id = str(tab.get("tab_id") or "").strip()
        label = str(tab.get("label") or "").strip()
        if not tab_id or not label or label.lower().endswith(QA_SUFFIX):
            continue
        if label.lower() == wanted:
            matched.add(tab_id)
    return matched


def _pane_tab_and_cwd_maps(snap: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """Mapuje `pane_id -> tab_id` oraz `pane_id -> cwd` z listy `panes` migawki Herdr."""
    pane_to_tab: dict[str, str] = {}
    pane_to_cwd: dict[str, str] = {}
    for pane in herdr_spaces._dicts(snap, "panes"):
        pane_id = str(pane.get("pane_id") or "").strip()
        tab_id = str(pane.get("tab_id") or "").strip()
        cwd = str(pane.get("cwd") or pane.get("foreground_cwd") or "").strip()
        if pane_id and tab_id:
            pane_to_tab[pane_id] = tab_id
        if pane_id and cwd:
            pane_to_cwd[pane_id] = cwd
    return pane_to_tab, pane_to_cwd


def _filter_executor_agents(
    agents: list[AgentInfo],
    matching_tabs: set[str],
    pane_to_tab: dict[str, str],
    pane_to_cwd: dict[str, str],
    worktree: Path | str,
) -> list[AgentInfo]:
    """Wybiera agentów z kart wykonawcy o narzędziu `claude`/`agy` i `cwd` równym drzewu zadania."""
    candidates: list[AgentInfo] = []
    for ag in agents:
        if not ag.pane_id:
            continue
        tab_id = str(ag.tab_id or pane_to_tab.get(ag.pane_id) or "")
        if tab_id not in matching_tabs:
            continue
        tool = str(ag.agent or "").strip().lower()
        if tool not in SUPPORTED_EXECUTOR_TOOLS:
            continue
        ag_cwd = ag.cwd if ag.cwd is not None else pane_to_cwd.get(ag.pane_id)
        if not _same_worktree_dir(ag_cwd, worktree):
            continue
        candidates.append(ag)
    return candidates


def prepare_fix_executor(
    channel: AgentChannel,
    tabs: TabPort,
    ticket: str,
    worktree: Path | str,
) -> FixPreparation:
    """Znajduje pojedynczego wykonawcę zadania w karcie o etykiecie `ticket` i pobiera bazowy `completion_seq`."""
    snap = tabs.snapshot()
    if snap is None or not isinstance(snap, dict):
        return FixPreparation(status=STATUS_HERDR_UNAVAILABLE)
    matching_tabs = _matching_executor_tab_ids(snap, ticket)
    if not matching_tabs:
        return FixPreparation(status=STATUS_NO_EXECUTOR)
    pane_to_tab, pane_to_cwd = _pane_tab_and_cwd_maps(snap)
    candidates = _filter_executor_agents(channel.list_agents(), matching_tabs, pane_to_tab, pane_to_cwd, worktree)
    if not candidates:
        return FixPreparation(status=STATUS_NO_EXECUTOR)
    if len(candidates) > 1:
        return FixPreparation(status=STATUS_AMBIGUOUS)
    chosen = candidates[0]
    live = channel.get(chosen.pane_id)
    if live is None:
        return FixPreparation(status=STATUS_NO_EXECUTOR)
    tool = str(live.agent or chosen.agent or "").strip().lower()
    if tool not in SUPPORTED_EXECUTOR_TOOLS:
        return FixPreparation(status=STATUS_NO_EXECUTOR)
    return FixPreparation(
        status=STATUS_READY,
        pane_id=chosen.pane_id,
        tool=tool,
        completion_seq=live.completion_seq,
    )


def write_fix_prompt_file(worktree: Path | str, rel_path: str, file_content: str) -> Path:
    """Upewnia się, że `.agentpulse/` jest w `info/exclude` i zapisuje atomowo plik zlecenia poprawki."""
    wt = Path(worktree).resolve()
    _ensure_agentpulse_exclude(wt)
    rel = Path(rel_path) if rel_path else (PROMPT_REL_DIR / "fix.md")
    target = wt / rel
    normalized = file_content if file_content.endswith("\n") else f"{file_content}\n"
    atomic_write_text(target, normalized)
    return target


_SIMPLE_DELEGATE_STATUS: dict[str, str] = {
    "working": STATUS_DELIVERED,
    "done": STATUS_DELIVERED,
    "busy": STATUS_BUSY,
    "timeout": STATUS_UNCONFIRMED,
    "not_found": STATUS_NO_EXECUTOR,
    "replaced": STATUS_NO_EXECUTOR,
}


def map_delegate_result(res: AgentResult) -> FixDeliveryResult:
    """Mapuje odpowiedź `channel.delegate` na wynik dostarczenia zlecenia poprawki wg kontraktu AGP-100."""
    if res.status == "blocked":
        if not res.error:
            return FixDeliveryResult(status=STATUS_DELIVERED)
        return FixDeliveryResult(status=STATUS_BUSY, detail=str(res.error))
    mapped = _SIMPLE_DELEGATE_STATUS.get(res.status)
    if mapped is not None:
        detail = "" if mapped == STATUS_DELIVERED else str(res.error or res.status)
        return FixDeliveryResult(status=mapped, detail=detail)
    return FixDeliveryResult(status=STATUS_ERROR, detail=f"{res.status}: {res.error or 'brak szczegółów'}")


def _unpack_delivery_args(args: tuple[Any, ...], kw: dict[str, Any]) -> tuple[str, str, str, float]:
    """Rozpakowuje `(rel_path, file_content, short_prompt, timeout_s)` z obiektu zlecenia lub argumentów."""
    timeout_s = float(kw.get("timeout_s", FIX_DELEGATE_TIMEOUT_S))
    if len(args) == 1 and hasattr(args[0], "rel_path"):
        order = args[0]
        return str(order.rel_path), str(order.file_content), str(order.short_prompt), timeout_s
    if len(args) >= 3:
        if len(args) >= 4:
            timeout_s = float(args[3])
        return str(args[0]), str(args[1]), str(args[2]), timeout_s
    return (
        str(kw["rel_path"]),
        str(kw["file_content"]),
        str(kw["short_prompt"]),
        timeout_s,
    )


def deliver_fix_order(
    channel: AgentChannel,
    worktree: Path | str,
    pane_id: str,
    *args: Any,
    **kw: Any,
) -> FixDeliveryResult:
    """Zapisuje plik `.agentpulse/prompts/<T>-fix-r<N>.md` i wysyła zlecenie do panelu wykonawcy przez `delegate`."""
    rel_path, file_content, short_prompt, timeout_s = _unpack_delivery_args(args, kw)
    write_fix_prompt_file(worktree, rel_path, file_content)
    res = channel.delegate(pane_id, short_prompt, until=FIX_DELEGATE_UNTIL, timeout_s=timeout_s)
    return map_delegate_result(res)
