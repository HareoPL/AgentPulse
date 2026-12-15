"""Czyste reguły domenowe bramki scalenia (AGP-111, D-20, D1–D6).

Moduł bez I/O: domyślna lista bramek, kontrola `@refs` i `@main-drift`, filtrowanie
ścieżek D3, ważność i werdykt przebiegu, diff płotu, walidacja potwierdzenia i parser `pytest`.
"""
from __future__ import annotations

import difflib
import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.ports.merge_gate import GATE_ENVS, GATE_STATUSES, MAX_LOG_TAIL_BYTES, GateResult, GateSpec

MODE_OFF, MODE_WARN, MODE_BLOCK = "off", "warn", "block"
VALID_MODES: tuple[str, ...] = (MODE_OFF, MODE_WARN, MODE_BLOCK)
DEFAULT_MODE = MODE_OFF

VERDICT_OFF, VERDICT_NOT_APPLICABLE, VERDICT_MISSING = "off", "not_applicable", "missing"
VERDICT_QUEUED, VERDICT_RUNNING, VERDICT_STALE = "queued", "running", "stale"
VERDICT_FAIL, VERDICT_NEEDS_CONFIRMATION = "fail", "needs_confirmation"
VERDICT_PASS, VERDICT_CONFIRMED = "pass", "confirmed"
ALL_VERDICTS: tuple[str, ...] = (
    VERDICT_OFF, VERDICT_NOT_APPLICABLE, VERDICT_MISSING, VERDICT_QUEUED, VERDICT_RUNNING,
    VERDICT_STALE, VERDICT_FAIL, VERDICT_NEEDS_CONFIRMATION, VERDICT_PASS, VERDICT_CONFIRMED,
)

REASON_MISSING, REASON_RUNNING, REASON_FAILED = "merge_gate_missing", "merge_gate_running", "merge_gate_failed"
REASON_FENCE_CHANGED, REASON_UNAVAILABLE = "merge_gate_fence_changed", "merge_gate_unavailable"
SIGNOFF_GATE_REASONS: tuple[str, ...] = (
    REASON_MISSING, REASON_RUNNING, REASON_FAILED, REASON_FENCE_CHANGED, REASON_UNAVAILABLE,
)

REASON_OFF, REASON_STALE = "merge_gate_off", "merge_gate_stale"
REASON_NOT_CONFIRMABLE, REASON_REASON_REQUIRED = "merge_gate_not_confirmable", "reason_required"
REASON_HUMAN_SESSION_REQUIRED, REASON_INVALID_MODE = "human_session_required", "invalid_mode"

SUMMARY_ENV_UNAVAILABLE, SUMMARY_MAIN_REWRITTEN, SUMMARY_REBASE_CONFLICT = (
    "gate_env_unavailable", "main_rewritten", "rebase_conflict",
)
WARNING_SKIPPED_PREFIX = "UWAGA: pominięte testy"
MIN_OVERRIDE_REASON_LEN = 10

_PLAN_EXACT_PATHS: frozenset[str] = frozenset({"docs/CHANGELOG.md", "docs/decisions.md"})
_PLAN_PREFIXES: tuple[str, ...] = ("docs/tasks/", "docs/plans/")
_DRIFT_EXEMPT_PREFIXES: tuple[str, ...] = ("docs/", ".claude/", ".agents/", "tests/fixtures/")

_REFS_LINE_RE = re.compile(r"^\s*Refs:\s*(.+?)\s*$", re.IGNORECASE | re.MULTILINE)
_TICKET_TOKEN_RE = re.compile(r"[A-Z][A-Z0-9]*-\d+", re.IGNORECASE)
_SIGNOFF_ORACLE_RE = re.compile(r"^\s*Wyrocznia:\s*odbi[oó]r\s+w[lł]a[sś]ciciela\b", re.IGNORECASE | re.MULTILINE)
_RECEIPT_HEADING_RE = re.compile(r"^##\s+Odbi[oó]r\b", re.IGNORECASE)
_FAILED_TEST_RE = re.compile(r"^FAILED\s+(\S+)", re.MULTILINE)
_COUNT_RE = re.compile(r"\b(\d+)\s+(passed|failed|skipped|errors?)\b")


@dataclass(frozen=True)
class CommitInfo:
    """Niemutowalny opis commita dla kontroli `@refs` i `@main-drift`."""

    sha: str
    subject: str
    body: str
    files: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunSnapshot:
    """Migawka zapisanego przebiegu bramki do oceny ważności, werdyktu i potwierdzenia."""

    status: str
    branch_sha: str
    main_sha: str = ""
    main_filtered_hash: str = ""
    fence_hash: str = ""
    tree_hash: str = ""
    fence_diff: str = ""
    summary: str = ""
    confirmed_at: float | None = None
    confirmed_reason: str | None = None
    confirmed_session_hash: str | None = None
    confirmed_tree_hash: str | None = None


class DefaultGateListSource:
    """Domyślna lista 4 bramek scalenia (D-20): `refs`, `main-drift`, `range`, `tests`."""

    def __init__(self, *, has_xdist: bool = False) -> None:
        self._has_xdist = has_xdist

    def gates_for(self, repo_path: Path, ticket: str) -> list[GateSpec]:
        _ = (repo_path, ticket)
        pytest_cmd = ["python3", "-m", "pytest", "-q", "-rf", "-p", "no:cacheprovider"]
        if self._has_xdist:
            pytest_cmd.extend(["-n", "2"])
        return [
            GateSpec(id="refs", env="host", command=("@refs",), timeout_s=60),
            GateSpec(id="main-drift", env="host", command=("@main-drift",), timeout_s=60),
            GateSpec(
                id="range", env="host",
                command=("bash", "scripts/hooks/check-range.sh", "<main>", "HEAD"), timeout_s=300,
            ),
            GateSpec(id="tests", env="host", command=tuple(pytest_cmd), timeout_s=2400),
        ]


def is_builtin_gate(spec: GateSpec) -> bool:
    """True dla kontroli wbudowanej (`command[0]` zaczyna się od `@`)."""
    return bool(spec.command) and spec.command[0].startswith("@")


def normalize_rel_path(path: str) -> str:
    """Normalizuje ścieżkę względną repozytorium do formatu POSIX bez wiodącego `./`."""
    clean = path.replace("\\", "/").strip()
    while clean.startswith("./"):
        clean = clean[2:]
    return clean


def is_plan_only_path(path: str) -> bool:
    """D3: ścieżki Planisty, które same nie unieważniają wyniku bramki."""
    norm = normalize_rel_path(path)
    return norm in _PLAN_EXACT_PATHS or norm.startswith(_PLAN_PREFIXES)


def is_drift_exempt_path(path: str) -> bool:
    """Stan obecny 7: ścieżki zwolnione z wymogu późniejszego commita odbioru na `main`."""
    norm = normalize_rel_path(path)
    return norm.startswith(_DRIFT_EXEMPT_PREFIXES) or ("/" not in norm and norm.lower().endswith(".md"))


def compute_filtered_tree_hash(entries: Sequence[tuple[str, str, str]]) -> str:
    """SHA-256 drzewa `(mode, blob_sha, rel_path)` po wykluczeniu ścieżek D3."""
    kept = sorted(
        (normalize_rel_path(p), mode, blob)
        for mode, blob, p in entries
        if not is_plan_only_path(p)
    )
    digest = hashlib.sha256()
    for norm, mode, blob in kept:
        digest.update(f"{mode} {blob} {norm}\n".encode("utf-8"))
    return digest.hexdigest()


def hash_text(text: str | None) -> str:
    """Stabilny SHA-256 treści tekstu (brak pliku ⇒ skrót pustego ciągu)."""
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def hash_session_id(session_id: str) -> str:
    """Krótki skrót identyfikatora sesji zapisywany w potwierdzeniu (bez surowego cookie)."""
    return hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:16]


def truncate_log_tail(text: str, max_bytes: int = MAX_LOG_TAIL_BYTES) -> str:
    """Zwraca końcówkę logu o rozmiarze co najwyżej `max_bytes` bajtów UTF-8."""
    raw = text.encode("utf-8", errors="replace")
    return text if len(raw) <= max_bytes else raw[-max_bytes:].decode("utf-8", errors="ignore")


def extract_refs_tickets(body: str) -> list[str]:
    """Wyciąga identyfikatory ticketów ze stopek `Refs:` treści commita."""
    return [tok.upper() for m in _REFS_LINE_RE.finditer(body or "") for tok in _TICKET_TOKEN_RE.findall(m.group(1))]


def is_signoff_commit_body(body: str) -> bool:
    """True, gdy treść commita ma stopkę `Wyrocznia: odbior wlasciciela`."""
    return bool(_SIGNOFF_ORACLE_RE.search(body or ""))


def evaluate_refs(commits: Sequence[CommitInfo], ticket: str) -> tuple[bool, str]:
    """`@refs`: każdy commit `main..gałąź` musi mieć `Refs:` równe wyłącznie `ticket`."""
    expected = ticket.strip().upper()
    offenders: list[str] = []
    for commit in commits:
        refs = extract_refs_tickets(commit.body)
        if not refs:
            offenders.append(f"{commit.sha[:7]} (brak Refs)")
        elif any(ref != expected for ref in refs):
            foreign = ", ".join(sorted({r for r in refs if r != expected}))
            offenders.append(f"{commit.sha[:7]} (Refs: {foreign})")
    if offenders:
        return False, f"Niezgodne Refs w commitach ({len(offenders)}): {', '.join(offenders[:5])}"
    return True, f"Sprawdzono {len(commits)} commitów — wszystkie z Refs: {expected}"


def evaluate_main_drift(commits: Sequence[CommitInfo]) -> tuple[bool, str]:
    """`@main-drift`: zmiana poza ścieżkami zwolnionymi musi należeć do ticketu z późniejszym odbiorem."""
    last_signoff_idx: dict[str, int] = {}
    for idx, commit in enumerate(commits):
        if is_signoff_commit_body(commit.body):
            for ref in extract_refs_tickets(commit.body):
                last_signoff_idx[ref] = idx
    offenders: list[str] = []
    for idx, commit in enumerate(commits):
        code_files = [f for f in commit.files if not is_drift_exempt_path(f)]
        if not code_files:
            continue
        refs = extract_refs_tickets(commit.body)
        if not refs or not any(last_signoff_idx.get(ref, -1) >= idx for ref in refs):
            offenders.append(f"{commit.sha[:7]} ({refs[0] if refs else 'brak Refs'}: {code_files[0]})")
    if offenders:
        return False, f"Przesunięcie main bez odbioru ({len(offenders)}): {', '.join(offenders[:5])}"
    return True, f"Sprawdzono {len(commits)} commitów na main — brak nieodebranych zmian"


def strip_receipt_section(fence_text: str) -> str:
    """Usuwa sekcję `## Odbiór ...` z treści płotu przed porównaniem zmian płotu."""
    kept: list[str] = []
    in_receipt = False
    for line in (fence_text or "").splitlines():
        if _RECEIPT_HEADING_RE.match(line):
            in_receipt = True
            continue
        if in_receipt and line.startswith("## "):
            in_receipt = False
        if not in_receipt:
            kept.append(line)
    return "\n".join(kept).rstrip() + ("\n" if kept else "")


def compute_fence_diff(initial_text: str | None, main_text: str | None, ticket: str) -> str:
    """Unified diff płotu zadania (bez `## Odbiór`) między startem gałęzi a bieżącym `main`."""
    before, after = strip_receipt_section(initial_text or ""), strip_receipt_section(main_text or "")
    if before == after:
        return ""
    return "".join(difflib.unified_diff(
        before.splitlines(keepends=True), after.splitlines(keepends=True),
        fromfile=f"a/docs/tasks/{ticket}.md", tofile=f"b/docs/tasks/{ticket}.md",
    ))


def evaluate_gates_status(specs: Sequence[GateSpec], results: Sequence[GateResult]) -> str:
    """Wyznacza status przebiegu z wyników bramek; pusta lista lub brak wymaganej ⇒ `fail`."""
    required_specs = [spec for spec in specs if spec.required]
    if not required_specs:
        return "fail"
    by_id = {res.gate_id: res for res in results}
    return "pass" if all((r := by_id.get(s.id)) is not None and r.status == "pass" for s in required_specs) else "fail"


def is_run_stale(
    run: RunSnapshot,
    *,
    current_branch_sha: str,
    current_main_filtered_hash: str,
    current_fence_hash: str,
) -> bool:
    """True, gdy zmieniło się SHA gałęzi, skrót płotu zadania na `main` albo `main` poza D3."""
    return (
        run.branch_sha != current_branch_sha
        or run.main_filtered_hash != current_main_filtered_hash
        or run.fence_hash != current_fence_hash
    )


def is_run_confirmed(run: RunSnapshot) -> bool:
    """True, gdy potwierdzenie jest zapisane i dotyczy dokładnie zapisanego `tree_hash`."""
    return run.confirmed_at is not None and bool(run.tree_hash) and run.confirmed_tree_hash == run.tree_hash


def resolve_verdict(
    *,
    mode: str,
    applicable: bool,
    run: RunSnapshot | None,
    current_branch_sha: str = "",
    current_main_filtered_hash: str = "",
    current_fence_hash: str = "",
) -> str:
    """Wyznacza końcowy werdykt API bramki scalenia."""
    if mode == MODE_OFF:
        return VERDICT_OFF
    if not applicable:
        return VERDICT_NOT_APPLICABLE
    if run is None:
        return VERDICT_MISSING
    if run.status in (VERDICT_QUEUED, VERDICT_RUNNING):
        return run.status
    if is_run_stale(
        run,
        current_branch_sha=current_branch_sha,
        current_main_filtered_hash=current_main_filtered_hash,
        current_fence_hash=current_fence_hash,
    ):
        return VERDICT_STALE
    if is_run_confirmed(run):
        return VERDICT_CONFIRMED
    if run.status != VERDICT_PASS:
        return VERDICT_FAIL
    return VERDICT_NEEDS_CONFIRMATION if run.fence_diff else VERDICT_PASS


def validate_confirmation(
    *, verdict: str, run: RunSnapshot | None, requested_head: str, current_head: str, reason: str,
) -> tuple[int, str, str] | None:
    """Waliduje żądanie `POST .../confirm`; zwraca `(http_code, reason_code, message)` albo `None`."""
    if not requested_head or requested_head != current_head or verdict == VERDICT_STALE or run is None:
        return (409, REASON_STALE, "Wynik bramki jest nieaktualny albo dotyczy innego HEAD gałęzi — uruchom bramkę ponownie.")
    if verdict not in (VERDICT_FAIL, VERDICT_NEEDS_CONFIRMATION) or not run.tree_hash:
        return (409, REASON_NOT_CONFIRMABLE, f"Werdykt '{verdict}' nie podlega potwierdzeniu.")
    if verdict == VERDICT_FAIL and len(reason.strip()) < MIN_OVERRIDE_REASON_LEN:
        return (400, REASON_REASON_REQUIRED, f"Obejście czerwonego wyniku wymaga powodu min. {MIN_OVERRIDE_REASON_LEN} znaków.")
    return None


def parse_pytest_summary(output: str, exit_code: int | None, *, profiles_missing: bool = False) -> str:
    """Buduje podsumowanie bramki `tests` z liczbami passed/failed/skipped i do 10 czerwonych testów."""
    counts = {"passed": 0, "failed": 0, "skipped": 0, "error": 0}
    for line in reversed(output.splitlines()):
        matches = _COUNT_RE.findall(line)
        if matches:
            for num, label in matches:
                counts["error" if label.startswith("error") else label] = int(num)
            break
    failed_names = list(dict.fromkeys(m.group(1) for m in _FAILED_TEST_RE.finditer(output)))[:10]
    parts = [f"passed={counts['passed']}", f"failed={counts['failed']}", f"skipped={counts['skipped']}"]
    if counts["error"]:
        parts.append(f"errors={counts['error']}")
    summary = ", ".join(parts)
    if failed_names:
        summary = f"{summary}; czerwone: {', '.join(failed_names)}"
    elif exit_code not in (0, None) and counts["failed"] == 0 and counts["error"] == 0:
        summary = f"{summary} (kod wyjścia {exit_code})"
    return f"{WARNING_SKIPPED_PREFIX} ({summary})" if (profiles_missing or counts["skipped"] > 0) else summary


def run_snapshot_from_row(row: Mapping[str, Any]) -> RunSnapshot:
    """Konwertuje wiersz magazynu `merge_gate_runs` na `RunSnapshot`."""
    return RunSnapshot(
        status=str(row.get("status") or ""),
        branch_sha=str(row.get("sha") or ""),
        main_sha=str(row.get("main_sha") or ""),
        main_filtered_hash=str(row.get("main_filtered_hash") or ""),
        fence_hash=str(row.get("fence_hash") or ""),
        tree_hash=str(row.get("tree_hash") or ""),
        fence_diff=str(row.get("fence_diff") or ""),
        summary=str(row.get("summary") or ""),
        confirmed_at=row.get("confirmed_at"),
        confirmed_reason=row.get("confirmed_reason"),
        confirmed_session_hash=row.get("confirmed_session_hash"),
        confirmed_tree_hash=row.get("confirmed_tree_hash"),
    )


_REEXPORTS = (GATE_ENVS, GATE_STATUSES, MAX_LOG_TAIL_BYTES, GateResult, GateSpec)
