"""Odczyt faktów gałęzi zadania i trasa `GET /api/tasks/{repo_id}/{ticket}/signoff-draft` (AGP-195).

Wyłącznie `run_git_read` (bez zapisu, bez `--all`). Odczyt gita w `src/api/signoff/` świadomie za precedensem
`steps.py` i `worktree_flow.py`; przeniesienie do `src/adapters/git/` to osobny ticket.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from src.adapters.git.repo_state import detect_base_branch, find_task_branch
from src.domain.signoff.draft import TICKET_RE, CommitFact, DraftFacts, SignoffDraft, compose_signoff_draft
from src.git_runner import run_git_read

logger = logging.getLogger("agentpulse.signoff_draft")

RECORD_SEP = "\x1e"
FIELD_SEP = "\x00"
LOG_FORMAT = "--format=%x1e%H%x00%s%x00%B"
DRAFT_SOURCE = "agentpulse"


def _parse_log(stdout: str) -> tuple[CommitFact, ...]:
    commits: list[CommitFact] = []
    for record in stdout.split(RECORD_SEP):
        parts = record.split(FIELD_SEP, 2)
        if len(parts) < 3 or not parts[0].strip():
            continue
        commits.append(CommitFact(sha=parts[0].strip(), subject=parts[1].strip(), body=parts[2].strip()))
    return tuple(commits)


def _parse_numstat(stdout: str) -> tuple[tuple[str, str, str], ...]:
    rows: list[tuple[str, str, str]] = []
    for line in stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) == 3 and parts[2]:
            rows.append((parts[0], parts[1], parts[2]))
    return tuple(rows)


def _git_stdout(repo: Path, args: list[str]) -> str | None:
    res = run_git_read(repo, args)
    if res.returncode != 0:
        logger.debug("git %s w %s: kod %s, %s", args[0], repo, res.returncode, res.stderr.strip())
        return None
    return res.stdout


def read_draft_facts(repo: Path, ticket: str) -> DraftFacts:
    """Czyta commity, `numstat` i płot gałęzi zadania; nieprawidłowy `ticket` albo brak gałęzi — bez dalszego gita."""
    if not TICKET_RE.match(ticket):
        return DraftFacts(ticket=ticket, branch=None, commits=(), numstat=(), fence_text=None)
    branch = find_task_branch(repo, ticket)
    if branch is None:
        return DraftFacts(ticket=ticket, branch=None, commits=(), numstat=(), fence_text=None)
    base = detect_base_branch(repo)
    log = _git_stdout(repo, ["log", "--reverse", LOG_FORMAT, f"{base}..{branch}"])
    numstat = _git_stdout(
        repo, ["-c", "core.quotepath=off", "diff", "--numstat", "--no-renames", f"{base}...{branch}"]
    )
    fence = _git_stdout(repo, ["show", f"{branch}:docs/tasks/{ticket}.md"])
    return DraftFacts(
        ticket=ticket,
        branch=branch,
        commits=_parse_log(log or ""),
        numstat=_parse_numstat(numstat or ""),
        fence_text=fence,
    )


def signoff_draft_payload(ticket: str, draft: SignoffDraft) -> dict[str, Any]:
    """Odpowiedź `#/$defs/signoff_draft_response` kontraktu `pulse-api`."""
    return {
        "status": "ok",
        "ticket": ticket,
        "source": DRAFT_SOURCE,
        "available": draft.available,
        "reason": draft.reason,
        "verdict_stale": draft.verdict_stale,
        "draft": dict(draft.fields) if draft.fields is not None else None,
    }


def handle_get_signoff_draft(handler: Any, repo_id: str, ticket: str) -> None:
    """Obsługuje `GET /api/tasks/{repo_id}/{ticket}/signoff-draft` — szkic pól odbioru z faktów gałęzi."""
    repo_path = handler._resolve_repo_path(repo_id)
    if not repo_path:
        handler._send_json(404, {"status": "error", "message": f"Repozytorium '{repo_id}' nie zostało znalezione."})
        return
    draft = compose_signoff_draft(read_draft_facts(Path(repo_path), ticket))
    handler._send_json(200, signoff_draft_payload(ticket, draft))
