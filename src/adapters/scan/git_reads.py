"""Adapter I/O odczytów Git wyłącznie do odczytu dla skanera AgentPulse (AGP-174).

Wszystkie wywołania poleceń Git przechodzą przez `run_git_read` (`GIT_OPTIONAL_LOCKS=0`),
bez zależności od warstwy `domain` i `api`.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from src.git_runner import run_git_read

logger = logging.getLogger("agentpulse.scanner")
DEFAULT_HISTORY_MAX_COMMITS = 2000

_TICKET_RE = re.compile(r"([A-Z][A-Z0-9]+-\d+)")
_COMMIT_TYPE_RE = re.compile(r"^([a-z]+)")
_ORACLE_RE = re.compile(r"^Wyrocznia:\s*.{6,}", re.MULTILINE)
_MUTATION_RE = re.compile(r"^Mutacja:\s*.{10,}", re.MULTILINE)
_BENCH_RE = re.compile(r"^(Na-stanowisku|Nie-na-urządzeniu):\s*.{10,}", re.MULTILINE)
_REFS_TICKET_RE = re.compile(r"Refs:\s*([A-Za-z0-9_-]+)", re.IGNORECASE)
_FUNCTIONAL_TYPES: frozenset[str] = frozenset({"feat", "fix", "perf"})


def _read_fallback_branch(repo_path: Path) -> str:
    """Odczytuje nazwę gałęzi bezpośrednio z `.git/HEAD` jako fallback po błędzie git."""
    head_file = repo_path / ".git" / "HEAD"
    if not head_file.is_file():
        return "unknown"
    content = head_file.read_text(encoding="utf-8").strip()
    if content.startswith("ref: refs/heads/"):
        return content.replace("ref: refs/heads/", "")
    return "unknown"


def scan_git_status(repo_path: Path) -> tuple[str, bool]:
    """Pobiera aktualną gałąź oraz informację o czystości drzewa roboczego Git."""
    branch = "unknown"
    clean = True

    try:
        res_branch = run_git_read(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"])
        if res_branch.returncode == 0 and res_branch.stdout and res_branch.stdout.strip():
            branch = res_branch.stdout.strip()
    except Exception:
        branch = _read_fallback_branch(repo_path)

    try:
        res_status = run_git_read(repo_path, ["status", "--porcelain"])
        if res_status.returncode == 0 and res_status.stdout is not None:
            clean = len(res_status.stdout.strip()) == 0
    except Exception:
        clean = True

    return branch, clean


def _parse_worktree_block(block: str) -> tuple[str, str]:
    """Ekstrahuje parę `(wt_path_str, branch_ref)` z pojedynczego bloku `git worktree list --porcelain`."""
    wt_path_str = ""
    branch_ref = ""
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if line.startswith("worktree "):
            wt_path_str = line[len("worktree "):].strip()
        elif line.startswith("branch "):
            branch_ref = line[len("branch "):].strip()
    return wt_path_str, branch_ref


def _resolve_worktree_entry(
    wt_path_str: str,
    branch_ref: str,
    main_repo_resolved: Path,
) -> tuple[str, str] | None:
    """Mapuje blok worktree na `(ticket, ścieżka_posix)` z przenośnością ścieżek `.worktrees/` (AGP-036)."""
    if not wt_path_str:
        return None
    wt_path = Path(wt_path_str).resolve()
    if wt_path == main_repo_resolved:
        return None
    if not wt_path.is_dir():
        # AGP-036: ścieżka zapisana w innym środowisku (host vs kontener `/workspace/...`) —
        # skaner (tylko odczyt, bez `git worktree repair`) mapuje ją na katalog konwencji `.worktrees/<nazwa>`.
        local = main_repo_resolved.parent / ".worktrees" / Path(wt_path_str).name
        if (local / ".git").is_file():
            wt_path = local.resolve()
    ticket_match = _TICKET_RE.search(branch_ref) or _TICKET_RE.search(wt_path.name)
    if not ticket_match:
        return None
    return ticket_match.group(1), wt_path.as_posix()


def _collect_worktrees(stdout: str, main_repo_resolved: Path) -> dict[str, str]:
    """Przetwarza pełne wyjście `git worktree list --porcelain` na mapę `ticket -> ścieżka`."""
    worktrees: dict[str, str] = {}
    for block in stdout.strip().split("\n\n"):
        wt_path_str, branch_ref = _parse_worktree_block(block)
        entry = _resolve_worktree_entry(wt_path_str, branch_ref, main_repo_resolved)
        if entry is not None:
            worktrees[entry[0]] = entry[1]
    return worktrees


def scan_worktrees(repo_path: Path) -> dict[str, str]:
    """Ekstrahuje mapowanie ticket -> ścieżka odizolowanego drzewa roboczego (git worktree).

    Pomiary i odczyt przez 'git worktree list --porcelain'.
    Pomija główne drzewo robocze repozytorium.
    """
    main_repo_resolved = Path(repo_path).resolve()
    try:
        res = run_git_read(repo_path, ["worktree", "list", "--porcelain"])
        if res.returncode != 0 or not res.stdout:
            return {}
        return _collect_worktrees(res.stdout, main_repo_resolved)
    except Exception:
        return {}


def _parse_branch_tickets(stdout: str) -> set[str]:
    """Wyciąga identyfikatory ticketów z wyjścia `git branch --list`."""
    tickets: set[str] = set()
    for line in stdout.splitlines():
        branch_name = re.sub(r"^[*+\s]+", "", line).strip()
        m = _TICKET_RE.search(branch_name)
        if m:
            tickets.add(m.group(1))
    return tickets


def scan_task_branches(repo_path: Path) -> set[str]:
    """Ekstrahuje identyfikatory ticketów z istniejących gałęzi zadaniowych w repozytorium."""
    try:
        res = run_git_read(repo_path, ["branch", "--list"])
        if res.returncode == 0 and res.stdout:
            return _parse_branch_tickets(res.stdout)
    except Exception:
        pass
    return set()


def _score_commit_trailers(raw_commit: str, counts: dict[str, int]) -> None:
    """Zlicza stopki nawyków seniora dla pojedynczego rekordu z `git log`."""
    cleaned = raw_commit.strip()
    if not cleaned:
        return
    parts = cleaned.split("\x00")
    if len(parts) < 3:
        return
    _sha, subject, body = parts[0], parts[1], parts[2]
    m_type = _COMMIT_TYPE_RE.match(subject)
    is_functional = bool(m_type and m_type.group(1) in _FUNCTIONAL_TYPES)

    if _ORACLE_RE.search(body):
        counts["oracle_count"] += 1
    elif is_functional:
        counts["missing_trailers"] += 1

    if _MUTATION_RE.search(body):
        counts["mutation_count"] += 1
    if _BENCH_RE.search(body):
        counts["bench_count"] += 1


def scan_trailers(repo_path: Path, max_commits: int = 50) -> dict[str, int]:
    """Ekstrahuje i agreguje stopki nawyków seniora z historii Git."""
    counts = {
        "oracle_count": 0,
        "mutation_count": 0,
        "bench_count": 0,
        "missing_trailers": 0,
    }
    try:
        # Format: SHA \0 SUBJECT \0 BODY \x1e
        res = run_git_read(repo_path, ["log", f"-n{max_commits}", "--pretty=format:%H%x00%s%x00%b%x1e"])
        if res.returncode == 0 and res.stdout:
            for raw_commit in res.stdout.split("\x1e"):
                _score_commit_trailers(raw_commit, counts)
    except Exception:
        pass
    return counts


def _parse_commit_log_entries(stdout: str) -> list[tuple[str, list[str]]]:
    """Parsuje rekordy `%x1e%H%x00%B%x00` + `--name-only` do listy `(treść_commita, zmienione_pliki)`."""
    entries: list[tuple[str, list[str]]] = []
    for raw in stdout.split("\x1e"):
        stripped = raw.strip()
        if not stripped:
            continue
        parts = stripped.split("\x00")
        if len(parts) < 2:
            continue
        body = parts[1]
        files_raw = parts[2] if len(parts) > 2 else ""
        files = [f.strip() for f in files_raw.splitlines() if f.strip()]
        entries.append((body, files))
    return entries


def read_commit_log_entries(
    repo_path: Path,
    max_commits: int = DEFAULT_HISTORY_MAX_COMMITS,
) -> list[tuple[str, list[str]]]:
    """Odczytuje w jednym przebiegu `git log --all --name-only` pary `(treść_commita, lista_plików)`."""
    args = ["log", "--all", f"-n{max_commits}", "--name-only", "--pretty=format:%x1e%H%x00%B%x00"]
    try:
        res = run_git_read(repo_path, args)
        if res.returncode == 0 and res.stdout:
            return _parse_commit_log_entries(res.stdout)
    except Exception as exc:
        logger.debug("Błąd skanowania historii commitów w %s: %s", repo_path, exc)
    return []


def read_ticket_commit_log_entries(
    repo_path: Path,
    ticket: str,
    max_commits: int = 200,
) -> list[tuple[str, list[str]]]:
    """Odczytuje commity z `git log --all --grep=Refs:.*<ticket>` wraz z listami zmienionych plików."""
    args = [
        "log",
        "--all",
        f"-n{max_commits}",
        f"--grep=Refs:.*{ticket}",
        "-E",
        "--name-only",
        "--pretty=format:%x1e%H%x00%B%x00",
    ]
    try:
        res = run_git_read(repo_path, args)
        if res.returncode == 0 and res.stdout:
            return _parse_commit_log_entries(res.stdout)
    except Exception:
        pass
    return []


def scan_committed_tickets(repo_path: Path, max_commits: int = 200) -> set[str]:
    """Ekstrahuje unikalne identyfikatory ticketów ze stopek Refs: w historii Git ze wszystkich gałęzi."""
    try:
        res = run_git_read(repo_path, ["log", "--all", f"-n{max_commits}", "-i", "--grep=Refs:", "--pretty=format:%B"])
        if res.returncode == 0 and res.stdout:
            return {m.group(1).strip() for m in _REFS_TICKET_RE.finditer(res.stdout)}
    except Exception:
        pass
    return set()


def has_ticket_commits(repo_path: Path, ticket: str, max_commits: int = 200) -> bool:
    """Sprawdza we wszystkich gałęziach Git, czy istnieje co najmniej jeden commit powiązany z ticketem."""
    try:
        res = run_git_read(repo_path, ["log", "--all", f"-n{max_commits}", f"--grep=Refs: {ticket}", "--oneline"])
        return bool(res.returncode == 0 and res.stdout and res.stdout.strip())
    except Exception:
        return False
