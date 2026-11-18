"""Moduł czystej logiki domenowej parsowania i walidacji plików płotów (docs/tasks/*.md).

Jedno źródło prawdy dla ról płotu (AGP-028: formaty wielorolowe) i statusu zadania
(`compute_task_status`, `ACTIVE_STATUSES`) — używane przez skaner, serwer i demon.

Zgodny ze Standardem Architektury Second Brain (Python_Architecture_Standards.md):
- Czysta domena i niezmienne struktury danych (@dataclass(frozen=True))
- Bezpieczny zapis atomowy (atomic_write_text)
- Logowanie przez logging zamiast print
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from src.adapters.fence_commits import uncommitted_fences
# Odstępstwo od pkt 3 kb_layer_packages.md przyjęte decyzją Właściciela w płocie docs/tasks/AGP-129.md (AGP-127).
from src.domain.backlog_row import is_ticket_closed
from src.io_utils import atomic_write_text
from src.task_dependencies import parse_dependencies

logger = logging.getLogger("agentpulse.fence_parser")

ACTIVE_STATUSES: frozenset[str] = frozenset({"IN_PROGRESS", "IN_VERIFICATION", "QA_FAILED", "READY_FOR_REVIEW"})
"""Stany z żywą gałęzią pracy agenta (limit współbieżności demona, kolizje ścieżek, liczniki `/api/pulse`)."""

EVENT_READY = "ready"
EVENT_PASS = "pass"
EVENT_FAIL = "fail"

_ARROW_RE = re.compile(r"\s*(?:➔|->|→)\s*")
_ROLE_TOKEN_RE = re.compile(r"([A-Za-z0-9_-]+)")
_ROLE_LINE_RE = re.compile(r"^[ \t]*>\s*\*\*Rola:\*\*[ \t]*(.*)$", re.MULTILINE)
_ROLE_IMPL_RE = re.compile(r"^[ \t]*>\s*\*\*Rola implementacji:\*\*[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
_ROLE_VERIFY_RE = re.compile(r"^[ \t]*>\s*\*\*Rola weryfikacji:\*\*[ \t]*(.*)$", re.MULTILINE | re.IGNORECASE)
_STAGE_READY_RE = re.compile(r"^Etap:[ \t]*implementacja-gotowa[ \t]*$", re.MULTILINE | re.IGNORECASE)
_VERDICT_RE = re.compile(r"^Weryfikacja:[ \t]*(PASS|FAIL)\b", re.MULTILINE | re.IGNORECASE)
_REVIEWER_RE = re.compile(r"^Recenzent:[ \t]*\S+", re.MULTILINE | re.IGNORECASE)
_WRITER_TOOLS = frozenset({"Write", "Edit"})


@dataclass(frozen=True)
class TaskReceipt:
    """Niemutowalna sekcja Odbiór w płocie zadania."""

    zmieniono: str
    zmierzono: str
    nie_uruchomiono: str
    co_by_to_obaliło: str


@dataclass(frozen=True)
class TaskRoles:
    """Role zadeklarowane w nagłówku płotu: wykonawca i (opcjonalnie) recenzent."""

    primary: str | None
    verifier: str | None


def format_odbiór_section(
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> str:
    """Formatuje standardową sekcję Odbiór zgodnie z wytycznymi Standardu Prowadzenia Projektu."""
    return (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        f"- zmieniono: {zmieniono.strip()}\n"
        f"- zmierzono: {zmierzono.strip()}\n"
        f"- nie uruchomiono: {nie_uruchomiono.strip()}\n"
        f"- co by to obaliło: {co_by_to_obaliło.strip()}\n"
    )


def _role_token(raw: str) -> str | None:
    """Zwraca nazwę roli z fragmentu linii (bez backticków i komentarzy HTML) albo None dla placeholdera."""
    cleaned = re.sub(r"<!--.*?-->", "", raw).strip().strip("`* ")
    m = _ROLE_TOKEN_RE.match(cleaned)
    return m.group(1) if m else None


def parse_task_roles(text: str) -> TaskRoles:
    """Rozpoznaje `> **Rola:** a`, `> **Rola:** a ➔ b` (`->`, `→`) oraz parę `Rola implementacji`/`Rola weryfikacji`."""
    m_impl = _ROLE_IMPL_RE.search(text)
    if m_impl:
        m_verify = _ROLE_VERIFY_RE.search(text)
        return TaskRoles(_role_token(m_impl.group(1)), _role_token(m_verify.group(1)) if m_verify else None)
    m_line = _ROLE_LINE_RE.search(text)
    if not m_line:
        return TaskRoles(None, None)
    parts = _ARROW_RE.split(re.sub(r"<!--.*?-->", "", m_line.group(1)), maxsplit=1)
    return TaskRoles(_role_token(parts[0]), _role_token(parts[1]) if len(parts) > 1 else None)


_PATH_ROLE_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("web/", "index.html", "app.js", "styles.css", "frontend", "ui/"), "ui-developer"),
    (("bsp/", "driver", "drivers/"), "fw-bsp-developer"),
    (("hw/", "kicad", "pcb", "hardware"), "hw-kicad-engineer"),
    (("hil", "test_hil", "external/"), "qa-hil-engineer"),
    (("contracts/", "contracts", "docs/plans"), "architect-planner"),
)


def _role_from_paths(paths: Sequence[str]) -> str:
    """Dedukuje rolę wykonawcy ze ścieżek płotu, gdy nagłówek jej nie deklaruje."""
    for p in paths:
        for keys, role in _PATH_ROLE_RULES:
            if any(k in p.lower() for k in keys):
                return role
    if any(k in p.lower() for p in paths for k in ("src/", "core/", "lib/", "app/")):
        return "fw-core-developer"
    return "ui-developer"


def extract_task_role(text: str, allowed_paths: list[str] | None = None) -> str:
    """Zwraca rolę wykonawcy (`primary_role`) z nagłówka płotu albo dedukcję ze ścieżek."""
    return parse_task_roles(text).primary or _role_from_paths(allowed_paths or [])


def _frontmatter_tools(profile_text: str) -> set[str]:
    """Czyta `tools:` z frontmattera YAML profilu agenta (zapis w linii `tools: A, B` lub lista `- A`)."""
    m = re.match(r"\A---\s*\n(.*?)\n---", profile_text, re.DOTALL)
    m_tools = re.search(r"^tools:[ \t]*(.*)\n?((?:[ \t]+-[^\n]*\n?)*)", m.group(1) + "\n", re.MULTILINE) if m else None
    if not m_tools:
        return set()
    inline = [t.strip() for t in m_tools.group(1).strip("[] ").split(",")]
    listed = [ln.strip()[1:].strip() for ln in m_tools.group(2).splitlines()]
    return {t for t in inline + listed if t}


def resolve_verifier_kind(agents_dir: Path | None, verifier_role: str | None) -> str | None:
    """`writer`, gdy profil `.claude/agents/<rola>.md` ma `Write`/`Edit`; brak profilu lub narzędzi ⇒ `readonly`."""
    if not verifier_role:
        return None
    profile = agents_dir / f"{verifier_role}.md" if agents_dir is not None else None
    if profile is None or not profile.is_file():
        return "readonly"
    tools = _frontmatter_tools(profile.read_text(encoding="utf-8"))
    return "writer" if tools & _WRITER_TOOLS else "readonly"


def extract_verification_events(commit_body: str) -> list[str]:
    """Zdarzenia weryfikacji ze stopek jednego commita w kolejności: gotowość, potem werdykt."""
    events: list[str] = []
    if _STAGE_READY_RE.search(commit_body):
        events.append(EVENT_READY)
    m_verdict = _VERDICT_RE.search(commit_body)
    if m_verdict:
        if m_verdict.group(1).upper() == "FAIL":
            events.append(EVENT_FAIL)
        elif _REVIEWER_RE.search(commit_body):
            events.append(EVENT_PASS)
        else:
            logger.debug("Pominięto 'Weryfikacja: PASS' bez stopki 'Recenzent:'")
    return events


def summarize_verification(events: Sequence[str]) -> tuple[str | None, int]:
    """Zwija chronologiczne zdarzenia w (stan weryfikacji, numer rundy); werdykt liczy się tylko w trwającej rundzie."""
    state: str | None = None
    rounds = 0
    for event in events:
        if event == EVENT_READY and state != "IN_VERIFICATION":
            rounds += 1
            state = "IN_VERIFICATION"
        elif state == "IN_VERIFICATION" and event == EVENT_PASS:
            state = "READY_FOR_REVIEW"
        elif state == "IN_VERIFICATION" and event == EVENT_FAIL:
            state = "QA_FAILED"
    return state, rounds


def compute_task_status(
    *,
    is_closed: bool,
    has_fence: bool,
    has_verifier: bool,
    commit_flags: Mapping[str, Any] | None,
    is_in_branch_or_worktree: bool,
    fence_committed: bool = True,
) -> str:
    """Jedyna funkcja wyliczająca status zadania (D-09: z recenzentem stan wyznaczają stopki commitów)."""
    if is_closed:
        return "CLOSED"
    flags = commit_flags or {}
    ready_status = "FENCED" if fence_committed else "DRAFT"
    if has_fence and has_verifier:
        state, _rounds = summarize_verification(flags.get("verification_events", ()))
        if state:
            return state
        return "IN_PROGRESS" if flags.get("has_impl") or is_in_branch_or_worktree else ready_status
    if flags.get("has_impl"):
        return "READY_FOR_REVIEW"
    if is_in_branch_or_worktree:
        return "IN_PROGRESS"
    return ready_status if has_fence else "NEED_FENCE"


def extract_allowed_paths(lines: Sequence[str]) -> list[str]:
    """Ekstrahuje pozycje sekcji `## Dozwolone ścieżki`."""
    allowed_paths: list[str] = []
    in_fence = False
    for line in lines:
        if line.startswith("## Dozwolone ścieżki"):
            in_fence = True
        elif in_fence and line.startswith("## "):
            in_fence = False
        elif in_fence and line.strip().startswith("- "):
            if p := line.strip()[2:].strip().strip("`"):
                allowed_paths.append(p)
    return allowed_paths


_RECEIPT_HEADER_RE = re.compile(r"^## Odbiór\b[^\r\n]*", re.MULTILINE)
_SECTION_HEADER_RE = re.compile(r"^##\s+", re.MULTILINE)

_FIELD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("zmieniono", re.compile(r"^-\s*zmieniono:\s*(.*)$", re.IGNORECASE)),
    ("zmierzono", re.compile(r"^-\s*zmierzono:\s*(.*)$", re.IGNORECASE)),
    ("nie_uruchomiono", re.compile(r"^-\s*nie[\s_]*uruchomiono:\s*(.*)$", re.IGNORECASE)),
    ("co_by_to_obaliło", re.compile(r"^-\s*co[\s_]*by[\s_]*to[\s_]*obali[łl]o:\s*(.*)$", re.IGNORECASE)),
)


def find_receipt_bounds(text: str) -> tuple[int, int] | None:
    """Zwraca (start, end) granic sekcji ## Odbiór w tekście płotu albo None (AGP-082)."""
    m_header = _RECEIPT_HEADER_RE.search(text)
    if not m_header:
        return None
    start = m_header.start()
    after_header = m_header.end()
    m_next = _SECTION_HEADER_RE.search(text, pos=after_header)
    end = m_next.start() if m_next else len(text)
    return start, end


def extract_receipt(text: str) -> dict[str, str]:
    """Ekstrahuje pola sekcji `## Odbiór` z płotu zadania (pełna obsługa pól wielowierszowych wg AGP-082)."""
    receipt: dict[str, str] = {
        "zmieniono": "",
        "zmierzono": "",
        "nie_uruchomiono": "",
        "co_by_to_obaliło": "",
    }
    bounds = find_receipt_bounds(text)
    if not bounds:
        return receipt

    m_header = _RECEIPT_HEADER_RE.search(text)
    assert m_header is not None
    body_text = text[m_header.end():bounds[1]]
    cleaned_body = re.sub(r"<!--.*?-->", "", body_text, flags=re.DOTALL)

    field_lines: dict[str, list[str]] = {k: [] for k in receipt}
    current_field: str | None = None

    for raw_line in cleaned_body.splitlines():
        stripped = raw_line.strip()
        matched_field: str | None = None
        first_val = ""
        if stripped.startswith("-"):
            for field_key, pat in _FIELD_PATTERNS:
                m = pat.match(stripped)
                if m:
                    matched_field = field_key
                    first_val = m.group(1).strip()
                    break

        if matched_field:
            current_field = matched_field
            if first_val:
                field_lines[current_field].append(first_val)
        elif current_field is not None:
            field_lines[current_field].append(raw_line.lstrip())

    for k, lines in field_lines.items():
        receipt[k] = "\n".join(lines).strip()

    return receipt


_extract_receipt = extract_receipt


def _is_closed_in_backlog(root: Path, ticket: str) -> bool:
    """Sprawdza zamknięcie w kolumnie statusu wiersza ticketu w `docs/plans/backlog.md` katalogu `root`."""
    backlog_path = root / "docs" / "plans" / "backlog.md"
    if not backlog_path.is_file():
        return False
    return is_ticket_closed(backlog_path.read_text(encoding="utf-8"), ticket)


def _resolve_fence_committed(target_repo: Path | None, task_path: Path) -> bool:
    """Sprawdza zacommitowanie pojedynczego płotu w gałęzi bazowej; brak `.git` daje `True` bez wywołania adaptera."""
    if target_repo is None or not target_repo.is_dir() or not (target_repo / ".git").exists():
        return True
    uncommitted = uncommitted_fences(target_repo, [task_path])
    return uncommitted is not None and task_path.name not in uncommitted


def _fallback_status(
    target_repo: Path,
    ticket: str,
    has_verifier: bool,
    worktree_path: str | None,
    *,
    fence_committed: bool | None = None,
) -> tuple[str, int]:
    """Status dla płotu bez wpisu w pamięci skanu — te same flagi git co skaner, ta sama funkcja statusu."""
    from src import scanner  # import leniwy: skaner importuje ten moduł (parser ról i statusu)

    if fence_committed is None:
        fence_committed = _resolve_fence_committed(target_repo, target_repo / "docs" / "tasks" / f"{ticket}.md")
    flags = scanner.scan_commit_ticket_map(target_repo).get(ticket.upper())
    in_branch = bool(worktree_path)
    if not in_branch:
        try:
            in_branch = ticket in scanner.scan_task_branches(target_repo)
        except Exception as exc:
            logger.debug("Brak listy gałęzi zadań w %s: %s", target_repo, exc)
    status = compute_task_status(
        is_closed=False, has_fence=True, has_verifier=has_verifier,
        commit_flags=flags, is_in_branch_or_worktree=in_branch,
        fence_committed=fence_committed,
    )
    _state, rounds = summarize_verification((flags or {}).get("verification_events", ()))
    return status, rounds


def parse_task_file(task_path: Path, repo_path: Path | None = None) -> dict[str, Any]:
    """Ekstrahuje metadane, role, płot, status, zawartość oraz sekcję Odbiór z pliku zadania markdown."""
    from src import scanner  # import leniwy: skaner importuje ten moduł (parser ról i statusu)

    if not task_path.is_file():
        raise FileNotFoundError(f"Nie znaleziono pliku zadania: {task_path}")

    text = task_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    header = lines[0] if lines else ""
    m_ticket = re.search(r"(AGP-\d+|[A-Z][A-Z0-9]+-\d+)", header)
    ticket = m_ticket.group(1) if m_ticket else task_path.stem
    title = header
    if "—" in header:
        title = header.split("—", 1)[1].strip()
    elif "-" in header:
        title = header.split("-", 1)[1].strip()

    allowed_paths = extract_allowed_paths(lines)
    receipt = _extract_receipt(text)
    is_closed_by_receipt = len(receipt["zmieniono"]) >= 5 and len(receipt["zmierzono"]) >= 5

    target_repo = repo_path
    task_tree_root = task_path.parents[2] if len(task_path.parents) >= 3 else None
    if not target_repo and task_tree_root is not None:
        if (task_tree_root / ".git").exists() or (task_tree_root / "docs" / "plans" / "backlog.md").is_file():
            target_repo = task_tree_root

    roles = parse_task_roles(text)
    agents_root = target_repo or task_tree_root
    verifier_kind = resolve_verifier_kind(agents_root / ".claude" / "agents" if agents_root else None, roles.verifier)
    found: dict[str, Any] | None = None
    if target_repo and target_repo.is_dir():
        try:
            found = next((t for t in scanner.scan_tasks(target_repo) if t["ticket"] == ticket), None)
        except Exception as exc:
            logger.warning("Skan zadań %s nie powiódł się przy parsowaniu %s: %s", target_repo, ticket, exc)
    found = found or {}
    worktree_path: str | None = found.get("worktree_path")
    path_conflicts = list(found.get("path_conflicts_with", []))

    backlog_roots: list[Path] = []
    if task_tree_root is not None and (not target_repo or task_tree_root.resolve() != target_repo.resolve()):
        backlog_roots.append(task_tree_root)
    if not found and target_repo is not None:
        backlog_roots.append(target_repo)
    is_closed = (
        found.get("status") == "CLOSED"
        or is_closed_by_receipt
        or any(_is_closed_in_backlog(root, ticket) for root in backlog_roots)
    )

    has_verifier = roles.verifier is not None
    verification_round = int(found.get("verification_round", 0))
    fence_committed = bool(found["fence_committed"]) if "fence_committed" in found else _resolve_fence_committed(target_repo, task_path)
    if is_closed:
        path_conflicts = []
    if not is_closed and "status" in found:
        status = found["status"]
    elif not is_closed and target_repo and target_repo.is_dir():
        status, verification_round = _fallback_status(
            target_repo, ticket, has_verifier, worktree_path, fence_committed=fence_committed,
        )
    else:
        status = compute_task_status(
            is_closed=is_closed, has_fence=True, has_verifier=has_verifier,
            commit_flags=None, is_in_branch_or_worktree=bool(worktree_path),
            fence_committed=fence_committed,
        )
    primary_role = roles.primary or _role_from_paths(allowed_paths)
    dependencies = parse_dependencies(text, own_ticket=ticket)
    dependency_warnings = list(dict.fromkeys([*dependencies.warnings, *found.get("dependency_warnings", [])]))

    return {
        "ticket": ticket,
        "title": title,
        "status": status,
        "fence_committed": fence_committed,
        "role": primary_role,
        "primary_role": primary_role,
        "verifier_role": roles.verifier,
        "verifier_kind": verifier_kind,
        "verification_round": verification_round,
        "allowed_paths": allowed_paths,
        "depends_on": dependencies.tickets,
        "dependency_warnings": dependency_warnings,
        "is_blocked": bool(found.get("is_blocked", False)),
        "blocked_by": list(found.get("blocked_by", [])),
        "blocked_by_repo": dict(found.get("blocked_by_repo", {})),
        "has_dependency_cycle": bool(found.get("has_dependency_cycle", False)),
        "path_conflicts_with": path_conflicts,
        "worktree_path": worktree_path,
        "receipt": receipt,
        "content": text,
    }


def ensure_backlog_in_task_fence(task_path: Path) -> bool:
    """Upewnia się, że docs/plans/backlog\\.md znajduje się w sekcji ## Dozwolone ścieżki płotu zadania."""
    if not task_path.is_file():
        return False
    text = task_path.read_text(encoding="utf-8")
    if re.search(r"-\s*`[^`]*backlog[^`]*`", text):
        return False
    m = re.search(r"^## Dozwolone ścieżki\s*$", text, re.MULTILINE)
    if not m:
        return False
    insert_pos = m.end()
    updated_text = text[:insert_pos] + "\n- `docs/plans/backlog\\.md`" + text[insert_pos:]
    atomic_write_text(task_path, updated_text)
    return True


def write_task_signoff(
    task_path: Path,
    zmieniono: str,
    zmierzono: str,
    nie_uruchomiono: str,
    co_by_to_obaliło: str,
) -> None:
    """Zapisuje sekcję Odbiór do pliku zadania docs/tasks/<KLUCZ>-NNN.md przy użyciu zapisu atomowego."""
    if not (zmieniono.strip() and zmierzono.strip() and nie_uruchomiono.strip() and co_by_to_obaliło.strip()):
        raise ValueError("Wszystkie 4 pola odbioru są wymagane i nie mogą być puste.")

    if not task_path.is_file():
        raise FileNotFoundError(f"Plik zadania nie istnieje: {task_path}")

    text = task_path.read_text(encoding="utf-8")
    new_section = format_odbiór_section(zmieniono, zmierzono, nie_uruchomiono, co_by_to_obaliło)

    bounds = find_receipt_bounds(text)
    if bounds:
        start, end = bounds
        rest = text[end:].lstrip("\r\n")
        if rest:
            updated_text = text[:start].rstrip() + "\n\n" + new_section.rstrip() + "\n\n" + rest
        else:
            updated_text = text[:start].rstrip() + "\n\n" + new_section.rstrip() + "\n"
    else:
        updated_text = text.rstrip() + "\n\n" + new_section.rstrip() + "\n"

    atomic_write_text(task_path, updated_text)
    ensure_backlog_in_task_fence(task_path)


def update_backlog(
    backlog_path: Path,
    ticket: str,
    commit_sha: str | None = None,
    date_str: str | None = None,
) -> bool:
    """Aktualizuje wiersz danego zadania w docs/plans/backlog.md dopisując **ZAMKNIĘTY YYYY-MM-DD**."""
    if not backlog_path.is_file():
        return False

    actual_date = date_str or datetime.now().strftime("%Y-%m-%d")
    text = backlog_path.read_text(encoding="utf-8")
    lines = text.splitlines()
    updated = False
    new_lines: list[str] = []

    badge = f"**ZAMKNIĘTY {actual_date}** (commit {commit_sha})" if commit_sha else f"**ZAMKNIĘTY {actual_date}**"

    for line in lines:
        if "|" in line and re.search(rf"\|\s*`?{re.escape(ticket)}`?\s*\|", line):
            parts = line.split("|")
            if len(parts) >= 5:
                crit = parts[4].strip()
                if "**ZAMKNIĘT" in crit.upper():
                    new_crit = re.sub(
                        r"\*\*ZAMKNIĘT[^*]*\*\*(?:\s*\(commit\s+[0-9a-fA-F]+\))?",
                        badge,
                        crit,
                        flags=re.IGNORECASE,
                    )
                else:
                    new_crit = f"{badge} — {crit}"
                parts[4] = f" {new_crit} "
                line = "|".join(parts)
                updated = True
        new_lines.append(line)

    if updated:
        atomic_write_text(backlog_path, "\n".join(new_lines) + "\n")

    return updated
