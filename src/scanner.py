"""Skaner repozytoriów Git, płotów zadań, stopek commitów i kontraktów maszynowych.

Ekstrahuje stan projektów workspace'u dla modułu bazy danych AgentPulse
oraz endpointu GET /api/pulse.
"""
from __future__ import annotations

import json
import logging
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Zapewnienie dostępności głównego katalogu repozytorium w sys.path przy bezpośrednim wywołaniu
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from src.adapters.fence_commits import uncommitted_fences
from src.db import save_repository_scan
# Odstępstwo od pkt 3 kb_layer_packages.md przyjęte decyzją Właściciela w płocie docs/tasks/AGP-129.md (AGP-127).
from src.domain.backlog_row import is_closed_row, is_ticket_closed
from src.fence_parser import (  # noqa: F401  extract_task_role re-eksportowany dla zgodności importów (AGP-028)
    ACTIVE_STATUSES,
    compute_task_status,
    extract_allowed_paths,
    extract_receipt,
    extract_task_role,
    extract_verification_events,
    parse_task_roles,
    resolve_verifier_kind,
    summarize_verification,
)
from src.git_runner import run_git_read
from src.scan_cache import get_cached_tasks
from src.task_dependencies import parse_dependencies, unknown_dependency_warnings

logger = logging.getLogger("agentpulse.scanner")
DEFAULT_HISTORY_MAX_COMMITS = 2000

# AGP-082: stan ostrzeżeń repozytoriów z ostatniego skanu
_scan_warnings: dict[Path, list[str]] = {}
_known_backlog_tickets: dict[Path, set[str]] = {}
_disappeared_backlog_tickets: dict[Path, set[str]] = {}
_last_logged_warnings: dict[Path, list[str]] = {}


def scan_git_status(repo_path: Path) -> tuple[str, bool]:
    """Pobiera aktualną gałąź oraz informację o czystości drzewa roboczego Git."""
    branch = "unknown"
    clean = True

    try:
        res_branch = run_git_read(repo_path, ["rev-parse", "--abbrev-ref", "HEAD"])
        if res_branch.returncode == 0 and res_branch.stdout and res_branch.stdout.strip():
            branch = res_branch.stdout.strip()
    except Exception:
        # Fallback bezpośrednio do odczytu .git/HEAD
        head_file = repo_path / ".git" / "HEAD"
        if head_file.is_file():
            content = head_file.read_text(encoding="utf-8").strip()
            if content.startswith("ref: refs/heads/"):
                branch = content.replace("ref: refs/heads/", "")

    try:
        res_status = run_git_read(repo_path, ["status", "--porcelain"])
        if res_status.returncode == 0 and res_status.stdout is not None:
            clean = len(res_status.stdout.strip()) == 0
    except Exception:
        clean = True

    return branch, clean


def scan_worktrees(repo_path: Path) -> dict[str, str]:
    """Ekstrahuje mapowanie ticket -> ścieżka odizolowanego drzewa roboczego (git worktree).

    Pomiary i odczyt przez 'git worktree list --porcelain'.
    Pomija główne drzewo robocze repozytorium.
    """
    worktrees: dict[str, str] = {}
    main_repo_resolved = Path(repo_path).resolve()
    try:
        res = run_git_read(repo_path, ["worktree", "list", "--porcelain"])
        if res.returncode != 0 or not res.stdout:
            return worktrees

        blocks = res.stdout.strip().split("\n\n")
        for block in blocks:
            lines = [line.strip() for line in block.splitlines() if line.strip()]
            wt_path_str = ""
            branch_ref = ""
            for line in lines:
                if line.startswith("worktree "):
                    wt_path_str = line[len("worktree "):].strip()
                elif line.startswith("branch "):
                    branch_ref = line[len("branch "):].strip()

            if not wt_path_str:
                continue

            wt_path = Path(wt_path_str).resolve()
            if wt_path == main_repo_resolved:
                # Główne drzewo robocze repozytorium — pomijamy
                continue
            if not wt_path.is_dir():
                # AGP-036: ścieżka zapisana w innym środowisku (Windows `C:/...` vs Docker `/workspace/...`) —
                # skaner (tylko odczyt, bez `git worktree repair`) mapuje ją na katalog konwencji `.worktrees/<nazwa>`.
                local = main_repo_resolved.parent / ".worktrees" / Path(wt_path_str).name
                if (local / ".git").is_file():
                    wt_path = local.resolve()

            # Skojarzenie z ticketem:
            ticket_match = re.search(r"([A-Z][A-Z0-9]+-\d+)", branch_ref)
            if not ticket_match:
                ticket_match = re.search(r"([A-Z][A-Z0-9]+-\d+)", wt_path.name)

            if ticket_match:
                ticket = ticket_match.group(1)
                worktrees[ticket] = wt_path.as_posix()
    except Exception:
        pass

    return worktrees


def scan_task_branches(repo_path: Path) -> set[str]:
    """Ekstrahuje identyfikatory ticketów z istniejących gałęzi zadaniowych w repozytorium."""
    tickets: set[str] = set()
    try:
        res = run_git_read(repo_path, ["branch", "--list"])
        if res.returncode == 0 and res.stdout:
            for line in res.stdout.splitlines():
                b = re.sub(r"^[*+\s]+", "", line).strip()
                m = re.search(r"([A-Z][A-Z0-9]+-\d+)", b)
                if m:
                    tickets.add(m.group(1))
    except Exception:
        pass
    return tickets


def scan_trailers(repo_path: Path, max_commits: int = 50) -> dict[str, int]:
    """Ekstrahuje i agreguje stopki nawyków seniora z historii Git."""
    oracle_count = 0
    mutation_count = 0
    bench_count = 0
    missing_trailers = 0

    try:
        # Format: SHA \0 SUBJECT \0 BODY \x1e
        res = run_git_read(repo_path, ["log", f"-n{max_commits}", "--pretty=format:%H%x00%s%x00%b%x1e"])
        if res.returncode == 0 and res.stdout:
            commits = res.stdout.split("\x1e")
            for c in commits:
                c = c.strip()
                if not c:
                    continue
                parts = c.split("\x00")
                if len(parts) < 3:
                    continue
                _sha, subject, body = parts[0], parts[1], parts[2]

                commit_type = ""
                m = re.match(r"^([a-z]+)", subject)
                if m:
                    commit_type = m.group(1)

                is_functional = commit_type in ("feat", "fix", "perf")

                # 1. Wyrocznia
                has_oracle = bool(re.search(r"^Wyrocznia:\s*.{6,}", body, re.MULTILINE))
                if has_oracle:
                    oracle_count += 1
                elif is_functional:
                    missing_trailers += 1

                # 2. Mutacja
                if re.search(r"^Mutacja:\s*.{10,}", body, re.MULTILINE):
                    mutation_count += 1

                # 3. Na-stanowisku / Nie-na-urządzeniu
                if re.search(r"^(Na-stanowisku|Nie-na-urządzeniu):\s*.{10,}", body, re.MULTILINE):
                    bench_count += 1

    except Exception:
        pass

    return {
        "oracle_count": oracle_count,
        "mutation_count": mutation_count,
        "bench_count": bench_count,
        "missing_trailers": missing_trailers,
    }


def is_fence_or_backlog_path(file_path: str) -> bool:
    """Sprawdza, czy ścieżka dotyczy wyłącznie pliku płotu zadania, backlogu, changeloga lub decyzji architektonicznych."""
    norm = file_path.replace("\\", "/").strip().lstrip("./")
    norm_lower = norm.lower()
    return (
        norm.startswith("docs/tasks/")
        or norm.startswith("docs/plans/")
        or norm_lower in ("docs/changelog.md", "docs/decisions.md")
    )


def extract_task_dependencies(text: str) -> list[str]:
    """Zwraca zależności z nagłówka '> **Wymaga:** <TICKET-1, TICKET-2>' (nakładka na `parse_dependencies`, AGP-063).

    Pusta lista dla braku pola lub wartości 'brak', 'none', '-', 'n/a'; objaśnienia i samoodwołanie pomijane.
    """
    return parse_dependencies(text).tickets


def normalize_fence_path(path_str: str) -> str:
    """Normalizuje ścieżkę z sekcji dozwolonych ścieżek płotu do jednolitej postaci POSIX."""
    p = path_str.strip().strip("`").replace(r"\.", ".").replace("\\", "/")
    return p.strip("/")


def is_metadata_path(norm_path: str) -> bool:
    """Sprawdza, czy ścieżka jest wspólnym plikiem metadanych pomijanym w analizie kolizji."""
    p_lower = norm_path.lower()
    if p_lower in ("docs/plans/backlog.md", "docs/changelog.md"):
        return True
    if p_lower.startswith("docs/tasks/") and p_lower.endswith(".md"):
        return True
    return False


def paths_overlap(paths1: list[str], paths2: list[str]) -> bool:
    """Sprawdza, czy dwa zbiory ścieżek nakładają się na siebie (z pominięciem plików metadanych)."""
    norm_paths1 = [normalize_fence_path(p) for p in paths1]
    norm_paths2 = [normalize_fence_path(p) for p in paths2]

    filtered1 = [p for p in norm_paths1 if p and not is_metadata_path(p)]
    filtered2 = [p for p in norm_paths2 if p and not is_metadata_path(p)]

    for p1 in filtered1:
        p1_lower = p1.lower()
        p1_prefix = p1_lower + "/"
        for p2 in filtered2:
            p2_lower = p2.lower()
            p2_prefix = p2_lower + "/"
            if p1_lower == p2_lower or p2_lower.startswith(p1_prefix) or p1_lower.startswith(p2_prefix):
                return True
    return False


def detect_task_cycles(adj: dict[str, list[str]]) -> set[str]:
    """Wykrywa cykle w grafie zależności za pomocą algorytmu DFS (3-kolorowanie).

    Zwraca zbiór ticketów, które biorą udział w cyklu lub od niego zależą.
    """
    state: dict[str, int] = {}  # 0: UNVISITED, 1: VISITING, 2: VISITED
    nodes_with_cycles: set[str] = set()

    def dfs(node: str) -> bool:
        state[node] = 1
        has_cycle = False
        for dep in adj.get(node, []):
            dep_state = state.get(dep, 0)
            if dep_state == 1:
                # Krawędź wsteczna — natrafiono na węzeł będący na bieżącym stosie rekurencji
                has_cycle = True
            elif dep_state == 0:
                if dfs(dep):
                    has_cycle = True
            elif dep in nodes_with_cycles:
                has_cycle = True
        state[node] = 2
        if has_cycle:
            nodes_with_cycles.add(node)
        return has_cycle

    for ticket in list(adj.keys()):
        if state.get(ticket, 0) == 0:
            dfs(ticket)

    return nodes_with_cycles


def scan_commit_ticket_map(
    repo_path: Path, max_commits: int = DEFAULT_HISTORY_MAX_COMMITS
) -> dict[str, dict[str, Any]]:
    """Buduje w jednym przejściu `git log --all --name-only` mapę ticket -> flagi i zdarzenia weryfikacji.

    Wpis: `has_refs`, `has_impl` oraz `verification_events` — chronologiczna lista zdarzeń ze stopek
    `Etap:` / `Weryfikacja:` / `Recenzent:` (AGP-028); commit werdyktu może być pusty (`--allow-empty`).
    """
    ticket_map: dict[str, dict[str, Any]] = {}
    args = ["log", "--all", f"-n{max_commits}", "--name-only", "--pretty=format:%x1e%H%x00%B%x00"]
    try:
        res = run_git_read(repo_path, args)
        if res.returncode == 0 and res.stdout:
            for entry in res.stdout.split("\x1e"):
                parts = entry.strip().split("\x00") if entry.strip() else []
                if len(parts) < 2:
                    continue
                body = parts[1]
                files_raw = parts[2] if len(parts) > 2 else ""
                commit_tickets: list[str] = []
                for ref_match in re.finditer(r"Refs:\s*([^\r\n]+)", body, re.IGNORECASE):
                    tail = ref_match.group(1)
                    if first := re.match(r"([A-Za-z0-9_-]+)", tail):
                        commit_tickets.append(first.group(1).strip().upper())
                    commit_tickets.extend(
                        m.group(1).strip().upper() for m in re.finditer(r",\s*([A-Za-z][A-Za-z0-9]*-\d+)", tail)
                    )
                if not commit_tickets:
                    continue
                is_impl = any(not is_fence_or_backlog_path(f.strip()) for f in files_raw.splitlines() if f.strip())
                events = extract_verification_events(body)
                for t_id in commit_tickets:
                    slot = ticket_map.setdefault(
                        t_id, {"has_refs": False, "has_impl": False, "verification_events": []}
                    )
                    slot["has_refs"] = True
                    slot["has_impl"] = slot["has_impl"] or is_impl
                    # `git log` idzie od najnowszego commita — starsze zdarzenia trafiają na początek listy
                    slot["verification_events"][0:0] = events
    except Exception as exc:
        logger.debug("Błąd skanowania historii commitów w %s: %s", repo_path, exc)
    return ticket_map


def scan_implementation_tickets(repo_path: Path, max_commits: int = 200) -> set[str]:
    """Ekstrahuje identyfikatory ticketów ze stopek Refs:, które posiadają commity ze zmianami poza płotami/backlogiem."""
    return {t for t, flags in scan_commit_ticket_map(repo_path, max_commits=max_commits).items() if flags["has_impl"]}


def has_implementation_commits(repo_path: Path, ticket: str, max_commits: int = 200) -> bool:
    """Sprawdza, czy w historii Git istnieją commity dla ticketu modyfikujące pliki poza płotem i backlogiem."""
    try:
        res = run_git_read(
            repo_path,
            ["log", "--all", f"-n{max_commits}", f"--grep=Refs:.*{ticket}", "-E", "--name-only", "--pretty=format:%x1e%H%x00%B%x00"],
        )
        if res.returncode == 0 and res.stdout:
            entries = res.stdout.split("\x1e")
            for entry in entries:
                entry = entry.strip()
                if not entry:
                    continue
                parts = entry.split("\x00")
                if len(parts) < 3:
                    continue
                _sha, body, files_raw = parts[0], parts[1], parts[2]
                if re.search(rf"Refs:\s*{re.escape(ticket)}\b", body, re.IGNORECASE):
                    changed_files = [f.strip() for f in files_raw.splitlines() if f.strip()]
                    if any(not is_fence_or_backlog_path(f) for f in changed_files):
                        return True
        return False
    except Exception:
        return False


def scan_committed_tickets(repo_path: Path, max_commits: int = 200) -> set[str]:
    """Ekstrahuje unikalne identyfikatory ticketów ze stopek Refs: w historii Git ze wszystkich gałęzi."""
    tickets: set[str] = set()
    try:
        res = run_git_read(repo_path, ["log", "--all", f"-n{max_commits}", "-i", "--grep=Refs:", "--pretty=format:%B"])
        if res.returncode == 0 and res.stdout:
            for m in re.finditer(r"Refs:\s*([A-Za-z0-9_-]+)", res.stdout, re.IGNORECASE):
                tickets.add(m.group(1).strip())
    except Exception:
        pass
    return tickets


def has_ticket_commits(repo_path: Path, ticket: str, max_commits: int = 200) -> bool:
    """Sprawdza we wszystkich gałęziach Git, czy istnieje co najmniej jeden commit powiązany z ticketem."""
    try:
        res = run_git_read(repo_path, ["log", "--all", f"-n{max_commits}", f"--grep=Refs: {ticket}", "--oneline"])
        return bool(res.returncode == 0 and res.stdout and res.stdout.strip())
    except Exception:
        return False


def parse_backlog_tasks(backlog_text: str) -> dict[str, dict[str, Any]]:
    """Ekstrahuje wiersze zadań z tabeli markdown w docs/plans/backlog.md."""
    backlog_tasks: dict[str, dict[str, Any]] = {}
    for line in backlog_text.splitlines():
        line_str = line.strip()
        if not line_str.startswith("|"):
            continue
        parts = [p.strip() for p in line_str.split("|")]
        cols = [c for c in parts if c != ""]
        if len(cols) < 2:
            continue
        raw_ticket = cols[0].strip("`* ")
        if raw_ticket.lower() in ("ticket", "ticket id", "zadanie", "klucz") or set(raw_ticket) <= set("-: |"):
            continue
        m_ticket = re.search(r"([A-Z][A-Z0-9]+-\d+)", raw_ticket)
        if not m_ticket:
            continue
        ticket = m_ticket.group(1)
        title = cols[1].strip("`* ") if len(cols) > 1 else ticket
        is_closed = is_closed_row(line_str)
        backlog_tasks[ticket] = {
            "ticket": ticket,
            "title": title or ticket,
            "is_closed": is_closed,
        }
    return backlog_tasks


def _scan_tasks_uncached(repo_path: Path) -> list[dict[str, Any]]:
    """Wykonuje pełny skan płotów zadań, backlogu, historii Git (jedno przejście) i grafu DAG."""
    t_start = time.perf_counter()
    tasks: list[dict[str, Any]] = []
    seen_tickets: set[str] = set()
    has_git = (repo_path / ".git").exists()

    t_wt0 = time.perf_counter()
    worktrees = scan_worktrees(repo_path) if has_git else {}
    wt_ms = (time.perf_counter() - t_wt0) * 1000.0
    logger.debug("Skan krok [worktree] %s: %.1f ms (worktrees=%d)", repo_path.name, wt_ms, len(worktrees))

    t_git0 = time.perf_counter()
    commit_tickets = scan_commit_ticket_map(repo_path) if has_git else {}
    task_branches = scan_task_branches(repo_path) if has_git else set()
    git_ms = (time.perf_counter() - t_git0) * 1000.0
    logger.debug("Skan krok [git log] %s: %.1f ms (ticketów=%d)", repo_path.name, git_ms, len(commit_tickets))

    t_fences0 = time.perf_counter()
    backlog_path = repo_path / "docs" / "plans" / "backlog.md"
    backlog_text = backlog_path.read_text(encoding="utf-8") if backlog_path.is_file() else ""
    backlog_tasks = parse_backlog_tasks(backlog_text) if backlog_text else {}

    agents_dir = repo_path / ".claude" / "agents"
    tasks_dir = repo_path / "docs" / "tasks"
    tasks_files = sorted(tasks_dir.glob("*.md")) if tasks_dir.is_dir() else []
    fence_files = [f for f in tasks_files if f.name != "TEMPLATE.md"]
    uncommitted: frozenset[str] | None = uncommitted_fences(repo_path, fence_files) if has_git else frozenset()
    if has_git and uncommitted is None:
        logger.warning("[%s] nie udało się ustalić zacommitowania płotów w gałęzi bazowej", repo_path.name)

    fence_tickets: set[str] = set()
    for task_file in fence_files:
        text = task_file.read_text(encoding="utf-8")
        lines = text.splitlines()
        if not lines:
            continue

        header = lines[0]
        m_ticket = re.search(r"(AGP-\d+|[A-Z][A-Z0-9]+-\d+)", header)
        ticket = m_ticket.group(1) if m_ticket else task_file.stem
        fence_tickets.add(ticket)

        title = header
        if "—" in header:
            title = header.split("—", 1)[1].strip()
        elif "-" in header:
            title = header.split("-", 1)[1].strip()

        allowed_paths = extract_allowed_paths(lines)

        is_closed = False
        if ticket in backlog_tasks and backlog_tasks[ticket]["is_closed"]:
            is_closed = True
        elif backlog_text and is_ticket_closed(backlog_text, ticket):
            is_closed = True
        else:
            receipt = extract_receipt(text)
            if len(receipt["zmieniono"]) >= 5 and len(receipt["zmierzono"]) >= 5:
                is_closed = True

        roles = parse_task_roles(text)
        primary_role = extract_task_role(text, allowed_paths)
        flags = commit_tickets.get(ticket.upper())
        fence_committed = uncommitted is not None and task_file.name not in uncommitted
        status = compute_task_status(
            is_closed=is_closed,
            has_fence=True,
            has_verifier=roles.verifier is not None,
            commit_flags=flags,
            is_in_branch_or_worktree=ticket in worktrees or ticket in task_branches,
            fence_committed=fence_committed,
        )
        _state, verification_round = summarize_verification((flags or {}).get("verification_events", ()))

        dependencies = parse_dependencies(text, own_ticket=ticket)
        seen_tickets.add(ticket)
        tasks.append(
            {
                "ticket": ticket,
                "title": title,
                "status": status,
                "fence_committed": fence_committed,
                "role": primary_role,
                "primary_role": primary_role,
                "verifier_role": roles.verifier,
                "verifier_kind": resolve_verifier_kind(agents_dir, roles.verifier),
                "verification_round": verification_round,
                "allowed_paths": allowed_paths,
                "depends_on": dependencies.tickets,
                "dependency_warnings": dependencies.warnings,
                "worktree_path": worktrees.get(ticket, None),
            }
        )

    for b_ticket, b_info in backlog_tasks.items():
        if b_ticket in seen_tickets:
            continue
        seen_tickets.add(b_ticket)
        status = compute_task_status(
            is_closed=bool(b_info["is_closed"]),
            has_fence=False,
            has_verifier=False,
            commit_flags=commit_tickets.get(b_ticket.upper()),
            is_in_branch_or_worktree=b_ticket in worktrees or b_ticket in task_branches,
        )

        tasks.append(
            {
                "ticket": b_ticket,
                "title": b_info["title"],
                "status": status,
                "role": "architect-planner",
                "primary_role": "architect-planner",
                "verifier_role": None,
                "verifier_kind": None,
                "verification_round": 0,
                "allowed_paths": [],
                "depends_on": [],
                "dependency_warnings": [],
                "worktree_path": worktrees.get(b_ticket, None),
            }
        )

    # AGP-082: Ostrzeżenia repozytorium liczone przy skanie
    repo_key = repo_path.resolve()
    current_backlog_tickets = set(backlog_tasks.keys())
    warnings: list[str] = []

    if not backlog_path.is_file():
        if fence_tickets:
            warnings.append("brak docs/plans/backlog.md")
    else:
        fences_without_backlog = sorted(fence_tickets - current_backlog_tickets)
        if fences_without_backlog:
            warnings.append(f"płot bez wiersza w backlogu: {', '.join(fences_without_backlog)}")

        has_prev = repo_key in _known_backlog_tickets
        if has_prev:
            prev = _known_backlog_tickets[repo_key]
            newly_disappeared = prev - current_backlog_tickets
            disappeared = (_disappeared_backlog_tickets.get(repo_key, set()) | newly_disappeared) - current_backlog_tickets
            _disappeared_backlog_tickets[repo_key] = disappeared
        else:
            _disappeared_backlog_tickets[repo_key] = set()
            disappeared = set()

        _known_backlog_tickets[repo_key] = set(current_backlog_tickets)
        if disappeared:
            warnings.append(f"z backlogu zniknęły wiersze: {', '.join(sorted(disappeared))}")

    _scan_warnings[repo_key] = warnings
    if warnings != _last_logged_warnings.get(repo_key):
        for w in warnings:
            logger.warning("[%s] %s", repo_path.name, w)
        _last_logged_warnings[repo_key] = list(warnings)
    fences_ms = (time.perf_counter() - t_fences0) * 1000.0
    logger.debug("Skan krok [parsowanie płotów] %s: %.1f ms (zadań=%d)", repo_path.name, fences_ms, len(tasks))

    t_dag0 = time.perf_counter()
    status_by_ticket = {t["ticket"]: t["status"] for t in tasks}
    adj = {t["ticket"]: t.get("depends_on", []) for t in tasks}
    cycle_tickets = detect_task_cycles(adj)
    in_progress_tasks = [t for t in tasks if t.get("status") in ACTIVE_STATUSES]

    for t in tasks:
        blocked_by = [dep for dep in t.get("depends_on", []) if status_by_ticket.get(dep) != "CLOSED"]
        has_cycle = t["ticket"] in cycle_tickets
        t["blocked_by"] = blocked_by
        # Nieznana zależność nadal blokuje (zachowanie bezpieczne); ostrzeżenie pokazuje powód na karcie (AGP-063)
        t["dependency_warnings"] = [
            *t.get("dependency_warnings", []),
            *unknown_dependency_warnings(t.get("depends_on", []), status_by_ticket),
        ]
        t["has_dependency_cycle"] = has_cycle
        t["is_blocked"] = bool(blocked_by) or has_cycle
        t["blocked_by_repo"] = {}

        # Zadania o statusie CLOSED są bezwzględnie wykluczone z badania kolizji (AGP-025)
        if t.get("status") == "CLOSED":
            t["path_conflicts_with"] = []
        else:
            conflicts = [
                other["ticket"]
                for other in in_progress_tasks
                if other["ticket"] != t["ticket"]
                and paths_overlap(t.get("allowed_paths", []), other.get("allowed_paths", []))
            ]
            t["path_conflicts_with"] = sorted(conflicts)

    if backlog_tasks:
        backlog_order = {ticket: idx for idx, ticket in enumerate(backlog_tasks.keys())}
        tasks.sort(key=lambda t: backlog_order.get(t["ticket"], 9999))

    dag_ms = (time.perf_counter() - t_dag0) * 1000.0
    total_s = time.perf_counter() - t_start
    logger.debug("Skan krok [DAG] %s: %.1f ms", repo_path.name, dag_ms)
    if total_s > 1.0:
        logger.info(
            "Skan zadań [%s] trwał %.2f s (worktree=%.0f ms, git_log=%.0f ms, ploty=%.0f ms, dag=%.0f ms, zadan=%d)",
            repo_path.name, total_s, wt_ms, git_ms, fences_ms, dag_ms, len(tasks),
        )
    return tasks


def scan_tasks(repo_path: Path) -> list[dict[str, Any]]:
    """Ekstrahuje płoty zadań z docs/tasks/*.md oraz wiersze z docs/plans/backlog.md z wykorzystaniem pamięci skanu."""
    return get_cached_tasks(Path(repo_path), _scan_tasks_uncached)


def peek_scan_warnings(repo_path: Path | str) -> list[str]:
    """Zwraca ostrzeżenia repozytorium z ostatniego skanu (AGP-082)."""
    try:
        p = Path(repo_path).resolve()
        return list(_scan_warnings.get(p, []))
    except Exception:
        return []


def _clear_scan_warnings() -> None:
    """Czyści stan ostrzeżeń skanera (wyłącznie dla izolacji testów jednostkowych)."""
    _scan_warnings.clear()
    _known_backlog_tickets.clear()
    _disappeared_backlog_tickets.clear()
    _last_logged_warnings.clear()


def scan_contracts(repo_path: Path) -> list[dict[str, Any]]:
    """Ekstrahuje maszynowe kontrakty z contracts/*.json."""
    contracts: list[dict[str, Any]] = []
    contracts_dir = repo_path / "contracts"
    if not contracts_dir.is_dir():
        return contracts

    for contract_file in sorted(contracts_dir.glob("*.json")):
        if contract_file.name.endswith(".schema.json"):
            continue

        try:
            data = json.loads(contract_file.read_text(encoding="utf-8"))
            name = data.get("name", contract_file.stem)
            version = data.get("version", "1.0.0")
            deviations = data.get("deviations", [])
            dev_count = len(deviations)
            status = "CLEAN" if dev_count == 0 else "HAS_DEVIATIONS"

            # Ścieżka relatywna z ukośnikami forward slash
            rel_path = contract_file.relative_to(repo_path).as_posix()

            contracts.append(
                {
                    "name": name,
                    "path": rel_path,
                    "version": version,
                    "status": status,
                    "deviations_count": dev_count,
                }
            )
        except Exception:
            continue

    return contracts


def scan_repository(repo_path: str | Path) -> dict[str, Any]:
    """Wykonuje kompletny skan repozytorium do formatu kontraktu pulse-api."""
    path_obj = Path(repo_path).resolve()
    name = path_obj.name

    # Opcjonalne sprawdzenie nazwy projektu z profilu projektu
    profile_path = path_obj / "docs" / "PROJECT_PROFILE.md"
    if profile_path.is_file():
        profile_text = profile_path.read_text(encoding="utf-8")
        m_name = re.search(r"\|\s*⛔ Nazwa projektu.*?\|\s*([^|\s]+)\s*\|", profile_text)
        if m_name and m_name.group(1):
            name = m_name.group(1)

    branch, clean = scan_git_status(path_obj)
    trailers_summary = scan_trailers(path_obj)
    tasks = scan_tasks(path_obj)
    contracts = scan_contracts(path_obj)

    last_sync = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "name": name,
        "path": path_obj.as_posix(),
        "branch": branch,
        "clean": clean,
        "last_sync": last_sync,
        "trailers_summary": trailers_summary,
        "tasks": tasks,
        "contracts": contracts,
    }


def scan_and_save(
    repo_path: str | Path, conn: Any
) -> dict[str, Any]:
    """Wykonuje skan repozytorium i natychmiast utrwala wyniki w bazie SQLite."""
    repo_data = scan_repository(repo_path)
    save_repository_scan(conn, repo_data)
    return repo_data


def discover_repositories(search_dir: str | Path, max_depth: int = 2) -> list[Path]:
    """Wyszukuje katalogi będące repozytoriami Git (zawierające .git) w zadanym folderze nadrzędnym.

    Args:
        search_dir: Katalog startowy do przeszukania.
        max_depth: Maksymalna głębokość przeszukiwania podfolderów (domyślnie 2).

    Returns:
        Posortowana lista unikalnych ścieżek do wykrytych repozytoriów.
    """
    root = Path(search_dir).resolve()
    if not root.is_dir():
        return []

    # Jeśli sam katalog startowy jest repozytorium
    if (root / ".git").exists():
        return [root]

    discovered: set[Path] = set()

    def _walk(current: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            for item in current.iterdir():
                if item.is_dir() and not item.name.startswith("."):
                    if (item / ".git").exists():
                        discovered.add(item.resolve())
                    elif depth < max_depth:
                        _walk(item, depth + 1)
        except (PermissionError, OSError):
            pass

    _walk(root, 1)
    return sorted(discovered)


def scan_multiple_repositories(
    repo_paths: list[str | Path], conn: Any
) -> list[dict[str, Any]]:
    """Skanuje listę repozytoriów i zapisuje ich stan do bazy SQLite."""
    results: list[dict[str, Any]] = []
    for path in repo_paths:
        p = Path(path).resolve()
        if not p.is_dir():
            continue
        try:
            repo_data = scan_and_save(p, conn)
            results.append(repo_data)
        except Exception:
            continue
    return results
