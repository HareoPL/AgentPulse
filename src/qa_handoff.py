"""Moduł orkiestracji hand-offu Dev -> QA w demonie i Herdr (AGP-051, D-09, D-15).

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Wzorzec Service z odwróceniem zależności (DIP) przez porty i wstrzykiwane funkcje
- Recenzent działa w trybie tylko do odczytu (D-09)
- Wynik weryfikacji utrwala pusty commit tworzony przez deterministyczny kod AgentPulse
- Maksymalnie 2 rundy QA_FAILED, potem eskalacja do człowieka
- Granulacja modułu ściśle 150-350 linii, brak print(), logowanie przez logging
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from src.git_ops import detect_base_branch, head_short_sha
from src.git_runner import git_output, run_git_read, run_git_write
from src.herdr_agents import AgentChannel, AgentResult
from src.prompts import build_reviewer_prompt
from src.scan_cache import invalidate as invalidate_scan_cache

logger = logging.getLogger("agentpulse.qa_handoff")


class QuestionStorePort(Protocol):
    """Port bufora/magazynu pytań zgłaszanych przez agentów."""

    def add_or_update(
        self,
        ticket: str,
        worker_name: str,
        question: str,
        raw_output: str = "",
    ) -> Any: ...


@dataclass(frozen=True)
class QAResult:
    """Niemutowalny wynik procedury weryfikacji QA zadania."""

    ticket: str
    status: str  # "pass" | "fail" | "blocked" | "escalated" | "timeout" | "error"
    verdict: str | None = None  # "PASS" | "FAIL" | None
    round: int = 1
    commit_hash: str | None = None
    message: str = ""
    output: str = ""


def _default_git_commit(worktree_dir: Path, commit_msg: str) -> str:
    """Tworzy pusty commit ze stopkami weryfikacji na gałęzi zadania w worktree."""
    res = run_git_write(worktree_dir, ["commit", "--allow-empty", "-m", commit_msg])
    if res.returncode != 0:
        raw_err = git_output(res)
        raise RuntimeError(f"Błąd tworzenia commita weryfikacji w {worktree_dir}:\n{raw_err}")
    return head_short_sha(worktree_dir)


def _default_open_tab(ticket: str, work_dir: Path, command: str) -> bool:
    """Otwiera kartę recenzenta w Herdr."""
    from src.herdr_workers import herdr_open_worker

    return herdr_open_worker(ticket, work_dir, command=command)


def _default_close_tab(ticket: str) -> bool:
    """Zamyka kartę recenzenta w Herdr."""
    from src.herdr_workers import herdr_close_worker

    return herdr_close_worker(ticket)


def _read_task_fence(repo_path: Path, worktree_dir: Path, ticket: str) -> str:
    """Wczytuje treść płotu zadania z worktree lub repozytorium bazowego."""
    for root in (worktree_dir, repo_path):
        candidate = root / "docs" / "tasks" / f"{ticket}.md"
        if candidate.is_file():
            try:
                return candidate.read_text(encoding="utf-8")
            except OSError as exc:
                logger.debug("Błąd odczytu płotu %s: %s", candidate, exc)
    return ""


def _read_diff_text(worktree_dir: Path) -> str:
    """Pobiera diff zmian wprowadzonych na gałęzi zadania."""
    try:
        base_branch = detect_base_branch(worktree_dir)
        res = run_git_read(worktree_dir, ["diff", f"{base_branch}...HEAD"])
        if res.returncode == 0 and res.stdout and res.stdout.strip():
            return res.stdout.strip()

        res_head = run_git_read(worktree_dir, ["diff", "HEAD~1"])
        if res_head.returncode == 0 and res_head.stdout and res_head.stdout.strip():
            return res_head.stdout.strip()
    except Exception as exc:
        logger.debug("Błąd pobierania diff w %s: %s", worktree_dir, exc)
    return ""


def _parse_verdict(output: str) -> str:
    """Parsuje werdykt recenzenta (PASS / FAIL) z tekstu wyjściowego."""
    m = re.search(r"WERDYKT:\s*(PASS|FAIL)\b", output, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    m_alt = re.search(r"(?:Weryfikacja|Verdict):\s*(PASS|FAIL)\b", output, re.IGNORECASE)
    if m_alt:
        return m_alt.group(1).upper()
    m_loose = re.search(r"\b(PASS|FAIL)\b", output, re.IGNORECASE)
    if m_loose:
        return m_loose.group(1).upper()
    return "FAIL"


def execute_qa_review(
    repo_path: Path | str,
    task_data: dict[str, Any],
    agent_channel: AgentChannel,
    timeout_s: float = 180.0,
    *,
    question_store: QuestionStorePort | None = None,
    open_tab_fn: Callable[[str, Path, str], bool] | None = None,
    close_tab_fn: Callable[[str], bool] | None = None,
    git_commit_fn: Callable[[Path, str], str] | None = None,
) -> QAResult:
    """Przeprowadza autonomiczną lub manualną procedurę weryfikacji QA zadania (D-09, D-15).

    Kroki:
    1. Sprawdza limit rund (jeśli runda >= 2 i stan QA_FAILED, eskaluje do człowieka).
    2. Otwiera kartę Herdr <TICKET>-qa w worktree zadania.
    3. Zleca recenzję przez AgentChannel.delegate z promptem recenzenta.
    4. W przypadku pytań (blocked), buforuje pytanie w QuestionStore.
    5. Po zakończeniu (done), odczytuje i parsuje werdykt (PASS / FAIL).
    6. Tworzy pusty commit ze stopkami na gałęzi zadania w worktree.
    7. Zamyka kartę <TICKET>-qa i zwraca niemutowalny QAResult.
    """
    resolved_repo = Path(repo_path).resolve()
    ticket = str(task_data.get("ticket", "")).strip()
    current_round = int(task_data.get("verification_round", 0) or 0)
    current_status = str(task_data.get("status", ""))
    verifier_role = task_data.get("verifier_role")

    # 1. Sprawdzenie warunku rundy (maks. 2 rundy QA_FAILED -> eskalacja)
    if current_round >= 2 and current_status == "QA_FAILED":
        logger.warning("Zadanie %s osiągnęło limit 2 rund weryfikacji QA. Wymagana interwencja człowieka.", ticket)
        return QAResult(
            ticket=ticket,
            status="escalated",
            verdict=None,
            round=current_round,
            message="Wymagana interwencja człowieka: osiągnięto limit 2 rund weryfikacji QA (QA_FAILED).",
        )

    if not verifier_role:
        msg = f"Zadanie {ticket} nie definiuje roli recenzenta (brak verifier_role w płocie)."
        logger.warning(msg)
        return QAResult(ticket=ticket, status="error", round=current_round, message=msg)

    # 2. Wyznaczenie katalogu roboczego (worktree)
    raw_worktree = task_data.get("worktree_path")
    worktree_dir = Path(raw_worktree).resolve() if raw_worktree else resolved_repo
    if not worktree_dir.exists():
        worktree_dir = resolved_repo

    task_fence = _read_task_fence(resolved_repo, worktree_dir, ticket)
    diff_text = _read_diff_text(worktree_dir)
    prompt = build_reviewer_prompt(task_fence, ticket, diff_text, str(verifier_role))

    target_tab = f"{ticket}-qa"
    cli_cmd = f"claude --agent {verifier_role}"

    open_fn = open_tab_fn or _default_open_tab
    close_fn = close_tab_fn or _default_close_tab
    commit_fn = git_commit_fn or _default_git_commit

    # 3. Otwarcie karty recenzenta w Herdr
    logger.info("Otwieranie karty recenzenta %s dla zadania %s w %s...", target_tab, ticket, worktree_dir)
    open_fn(target_tab, worktree_dir, cli_cmd)

    # 4. Zlecenie recenzji przez kanał agentów
    logger.info("Delegowanie recenzji do %s (timeout: %.1fs)...", target_tab, timeout_s)
    delegate_res: AgentResult = agent_channel.delegate(
        target=target_tab,
        text=prompt,
        until=("done", "blocked"),
        timeout_s=timeout_s,
    )

    # 5. Obsługa stanu blocked (pytanie do człowieka / Second Brain)
    if delegate_res.status == "blocked":
        raw_question = delegate_res.output or agent_channel.read(target_tab)
        logger.info("Recenzent %s zgłosił pytanie (blocked): %s", target_tab, raw_question[:120])
        store = question_store
        if store is None:
            try:
                from src.question_buffer import get_question_buffer

                store = get_question_buffer()
            except Exception as exc:
                logger.debug("Brak dostępu do QuestionBuffer: %s", exc)

        if store is not None:
            store.add_or_update(
                ticket=ticket,
                worker_name=target_tab,
                question=raw_question,
                raw_output=raw_question,
            )

        return QAResult(
            ticket=ticket,
            status="blocked",
            round=current_round,
            output=raw_question,
            message=f"Recenzent zgłosił pytanie i oczekuje na odpowiedź: {raw_question[:100]}",
        )

    # 6. Obsługa błędu lub timeoutu
    if delegate_res.status != "done":
        close_fn(target_tab)
        status_code = "timeout" if delegate_res.status == "timeout" else "error"
        err_msg = delegate_res.error or f"Recenzent zakończył pracę ze statusem: {delegate_res.status}"
        logger.warning("Niepowodzenie weryfikacji %s: %s", ticket, err_msg)
        return QAResult(ticket=ticket, status=status_code, round=current_round, message=err_msg)

    # 7. Obsługa zakończenia (done) i parsowanie werdyktu
    output_text = delegate_res.output or agent_channel.read(target_tab)
    verdict = _parse_verdict(output_text)

    # Obliczenie kolejnej rundy: runda rośnie w summarize_verification przy każdym cyklu
    new_round = current_round if current_status == "IN_VERIFICATION" else (current_round + 1)
    if new_round < 1:
        new_round = 1

    commit_msg = (
        f"docs(qa): werdykt weryfikacji zadania {ticket} ({verdict})\n\n"
        f"Etap: weryfikacja\n"
        f"Weryfikacja: {verdict}\n"
        f"Recenzent: {verifier_role}\n"
        f"Refs: {ticket}"
    )

    try:
        commit_hash = commit_fn(worktree_dir, commit_msg)
        logger.info("Utworzono pusty commit weryfikacji %s dla %s (%s).", commit_hash, ticket, verdict)
    except Exception as exc:
        logger.error("Błąd zapisu commita weryfikacji dla %s: %s", ticket, exc)
        commit_hash = None

    close_fn(target_tab)
    invalidate_scan_cache(resolved_repo)

    result_status = "pass" if verdict == "PASS" else "fail"
    return QAResult(
        ticket=ticket,
        status=result_status,
        verdict=verdict,
        round=new_round,
        commit_hash=commit_hash,
        output=output_text,
        message=f"Weryfikacja QA ukończona z werdyktem {verdict}.",
    )
