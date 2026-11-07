"""Testy parsera płotów `src/fence_parser.py` — potok ról i jedno źródło statusu (AGP-028).

Wyrocznia: specyfikacja `docs/tasks/AGP-028.md` (Oczekiwane zachowanie 1–3, Wyrocznia a–f) i decyzja D-09.
Testy statusu działają na prawdziwym repozytorium git w `tmp_path` (źródło prawdy = git, D-05):
- (a) trzy formaty roli i strzałki `➔`, `->`, `→`,
- (b) płot jednorolowy ⇒ `verifier_role is None`, `role` bez zmian,
- (c) `verifier_kind` z `tools:` profilu w atrapie katalogu `.claude/agents`,
- (d) jeden płot, trzy wywołania (`parse_task_file`, `scan_tasks`, odpowiedź serwera) ⇒ ten sam status,
- (e) z recenzentem: `IN_PROGRESS` → `IN_VERIFICATION` → `READY_FOR_REVIEW` / `QA_FAILED` → runda 2,
- (f) jednorolowy z jednym commitem implementacji ⇒ `READY_FOR_REVIEW` (jak przed AGP-028).
"""
from __future__ import annotations

import json
import subprocess
import threading
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from src.db import init_schema, open_db
from src.scanner import scan_and_save
from src.fence_parser import (
    EVENT_FAIL,
    EVENT_PASS,
    EVENT_READY,
    extract_verification_events,
    parse_task_file,
    parse_task_roles,
    resolve_verifier_kind,
    summarize_verification,
)
from src.scan_cache import invalidate
from src.scanner import extract_task_role as scanner_extract_task_role
from src.scanner import scan_tasks
from src.server import create_server
from tests.contract.test_pulse_contract import validate_pulse_response

DEV = "python-backend-developer"
QA = "contract-fence-reviewer"


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=str(cwd), check=True, capture_output=True, text=True, encoding="utf-8")


def _init_repo(repo: Path) -> Path:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test Agent")
    _git(repo, "config", "user.email", "agent@example.com")
    for sub in ("docs/tasks", "docs/plans", "src", ".claude/agents"):
        (repo / sub).mkdir(parents=True, exist_ok=True)
    return repo


def _fence(repo: Path, ticket: str, role_line: str, path: str = "src/mod\\.py") -> Path:
    task_file = repo / "docs" / "tasks" / f"{ticket}.md"
    task_file.write_text(
        f"# {ticket} — Zadanie testowe\n\n{role_line}\n> **Wymaga:** brak\n\n## Cel\nCel\n\n"
        f"## Dozwolone ścieżki\n- `{path}`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n- zmierzono:\n",
        encoding="utf-8",
    )
    return task_file


def _commit_code(repo: Path, ticket: str, n: int, trailers: str = "") -> None:
    (repo / "src" / "mod.py").write_text(f"VALUE = {n}\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"feat: krok {n}\n\nRefs: {ticket}\n{trailers}")


def _commit_empty(repo: Path, ticket: str, trailers: str) -> None:
    _git(repo, "commit", "--allow-empty", "-m", f"test: werdykt\n\n{trailers}\nRefs: {ticket}")


def _status(repo: Path, ticket: str) -> dict[str, Any]:
    invalidate(repo)
    return next(t for t in scan_tasks(repo) if t["ticket"] == ticket)


# (a) Trzy formaty roli i trzy strzałki
@pytest.mark.parametrize(
    "role_line",
    [
        f"> **Rola:** {DEV} ➔ {QA}",
        f"> **Rola:** {DEV} -> {QA}",
        f"> **Rola:** {DEV} → {QA}",
        f"> **Rola:** `{DEV}` ➔ `{QA}`",
        f"> **Rola:** {DEV}➔{QA}",
        f"> **Rola implementacji:** {DEV}\n> **Rola weryfikacji:** {QA}",
        f"> **Rola implementacji:** `{DEV}`\n> **Rola weryfikacji:** `{QA}`",
    ],
)
def test_a_multirole_formats_are_parsed(tmp_path: Path, role_line: str) -> None:
    roles = parse_task_roles(f"# AGP-901 — Zadanie\n\n{role_line}\n")
    assert (roles.primary, roles.verifier) == (DEV, QA)

    repo = _init_repo(tmp_path / "repo")
    data = parse_task_file(_fence(repo, "AGP-901", role_line), repo_path=repo)
    assert data["role"] == DEV
    assert data["primary_role"] == DEV
    assert data["verifier_role"] == QA
    # Re-eksport w skanerze zwraca rolę wykonawcy, nie zgadywaną ze ścieżek
    assert scanner_extract_task_role(role_line, ["web/app.js"]) == DEV


# (b) Płot jednorolowy: bez recenzenta i bez zmiany pola role
def test_b_single_role_fence_has_no_verifier(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    data = parse_task_file(_fence(repo, "AGP-902", "> **Rola:** ui-developer"), repo_path=repo)
    assert data["role"] == "ui-developer"
    assert data["primary_role"] == "ui-developer"
    assert data["verifier_role"] is None
    assert data["verifier_kind"] is None
    assert data["verification_round"] == 0

    placeholder = parse_task_file(_fence(repo, "AGP-903", "> **Rola:** <!-- WYPEŁNIJ ➔ recenzent -->"), repo_path=repo)
    assert placeholder["role"] == "fw-core-developer"  # dedukcja ze ścieżki `src/` jak przed AGP-028
    assert placeholder["verifier_role"] is None


# (c) Rodzaj recenzenta z frontmattera `tools:` profilu agenta
def test_c_verifier_kind_from_agent_profile_tools(tmp_path: Path) -> None:
    agents = tmp_path / ".claude" / "agents"
    agents.mkdir(parents=True)
    (agents / "qa-writer.md").write_text("---\nname: qa-writer\ntools: Read, Grep, Write, Bash\n---\nTreść\n", encoding="utf-8")
    (agents / "qa-list.md").write_text("---\nname: qa-list\ntools:\n  - Read\n  - Edit\n---\n", encoding="utf-8")
    (agents / "qa-reader.md").write_text("---\nname: qa-reader\ntools: Read, Grep, Glob\n---\nWrite w treści\n", encoding="utf-8")
    (agents / "qa-notools.md").write_text("---\nname: qa-notools\n---\n", encoding="utf-8")

    assert resolve_verifier_kind(agents, "qa-writer") == "writer"
    assert resolve_verifier_kind(agents, "qa-list") == "writer"
    assert resolve_verifier_kind(agents, "qa-reader") == "readonly"
    assert resolve_verifier_kind(agents, "qa-notools") == "readonly"
    assert resolve_verifier_kind(agents, "brak-profilu") == "readonly"
    assert resolve_verifier_kind(agents, None) is None

    repo = _init_repo(tmp_path / "repo")
    (repo / ".claude" / "agents" / "qa-writer.md").write_text("---\ntools: Read, Edit\n---\n", encoding="utf-8")
    data = parse_task_file(_fence(repo, "AGP-904", f"> **Rola:** {DEV} ➔ qa-writer"), repo_path=repo)
    assert data["verifier_kind"] == "writer"
    assert _status(repo, "AGP-904")["verifier_kind"] == "writer"
    data_ro = parse_task_file(_fence(repo, "AGP-905", f"> **Rola:** {DEV} ➔ {QA}"), repo_path=repo)
    assert data_ro["verifier_kind"] == "readonly"


@pytest.fixture
def server_url(tmp_path: Path) -> Iterator[tuple[str, Path, Path]]:
    repo = _init_repo(tmp_path / "srv_repo")
    db_file = tmp_path / "srv.db"
    conn = open_db(db_file)
    init_schema(conn)
    conn.close()
    server = create_server(host="127.0.0.1", port=0, db_path=db_file, web_dir=tmp_path, repo_root=repo)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", repo, db_file
    server.shutdown()
    server.server_close()


def _server_task(url: str, ticket: str) -> dict[str, Any]:
    with urllib.request.urlopen(f"{url}/api/tasks/default/{ticket}") as resp:
        return json.loads(resp.read().decode("utf-8"))


# (d) Ten sam status z trzech wywołań: parse_task_file, scan_tasks i odpowiedź serwera
def test_d_same_status_from_parser_scanner_and_server(server_url: tuple[str, Path, Path]) -> None:
    url, repo, db_file = server_url
    dual = _fence(repo, "AGP-910", f"> **Rola:** {DEV} ➔ {QA}", "src/mod\\.py")
    single = _fence(repo, "AGP-911", "> **Rola:** ui-developer", "src/other\\.py")
    (repo / "docs" / "plans" / "backlog.md").write_text(
        "| Ticket | Temat | Zakres | Kryterium |\n|---|---|---|---|\n"
        "| `AGP-910` | Dwurolowe | src/ | K |\n| `AGP-911` | Jednorolowe | src/ | K |\n"
        "| `AGP-912` | Tylko backlog | src/ | K |\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs: ploty\n\nRefs: AGP-001")
    _commit_code(repo, "AGP-910", 1, "Etap: implementacja-gotowa")
    (repo / "src" / "other.py").write_text("X = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: x\n\nRefs: AGP-911, AGP-912")

    invalidate(repo)
    expected = {"AGP-910": "IN_VERIFICATION", "AGP-911": "READY_FOR_REVIEW", "AGP-912": "READY_FOR_REVIEW"}
    scanned = {t["ticket"]: t for t in scan_tasks(repo)}
    for ticket, status in expected.items():
        assert scanned[ticket]["status"] == status
        assert _server_task(url, ticket)["status"] == status, f"Serwer liczy status {ticket} inaczej niż skaner"
    for task_file in (dual, single):
        parsed = parse_task_file(task_file, repo_path=repo)
        assert parsed["status"] == scanned[parsed["ticket"]]["status"]
        assert parsed["verification_round"] == scanned[parsed["ticket"]]["verification_round"]
    assert _server_task(url, "AGP-910")["verification_round"] == 1

    # GET /api/pulse: status z bazy (zapis skanu) i pola potoku ról z pamięci skanu
    conn = open_db(db_file)
    try:
        scan_and_save(repo, conn)
    finally:
        conn.close()
    with urllib.request.urlopen(f"{url}/api/pulse") as resp:
        pulse = json.loads(resp.read().decode("utf-8"))
    validate_pulse_response(pulse)
    pulse_tasks = {t["ticket"]: t for r in pulse["repositories"] for t in r["tasks"]}
    for ticket, status in expected.items():
        assert pulse_tasks[ticket]["status"] == status
    assert pulse_tasks["AGP-910"]["verifier_role"] == QA
    assert pulse_tasks["AGP-910"]["verifier_kind"] == "readonly"
    assert pulse_tasks["AGP-910"]["verification_round"] == 1
    assert pulse_tasks["AGP-911"]["verifier_role"] is None


# (e) Płot z recenzentem: stany wyłącznie ze stopek commitów gałęzi zadania
def test_e_verifier_fence_states_follow_commit_trailers(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    task_file = _fence(repo, "AGP-920", f"> **Rola:** {DEV} ➔ {QA}")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs: plot\n\nRefs: AGP-920")
    assert _status(repo, "AGP-920")["status"] == "FENCED", "Commit zmieniający tylko płot nie rozpoczyna pracy"

    _commit_code(repo, "AGP-920", 1)
    _commit_code(repo, "AGP-920", 2)
    assert _status(repo, "AGP-920")["status"] == "IN_PROGRESS", "Bez 'Etap:' zadanie z recenzentem nie trafia do odbioru"

    _commit_code(repo, "AGP-920", 3, "Etap: implementacja-gotowa")
    task = _status(repo, "AGP-920")
    assert (task["status"], task["verification_round"]) == ("IN_VERIFICATION", 1)

    _commit_empty(repo, "AGP-920", f"Weryfikacja: FAIL\nRecenzent: {QA}")
    assert _status(repo, "AGP-920")["status"] == "QA_FAILED"

    _commit_code(repo, "AGP-920", 4)
    assert _status(repo, "AGP-920")["status"] == "QA_FAILED", "Poprawka bez 'Etap:' nie otwiera nowej rundy"

    _commit_code(repo, "AGP-920", 5, "Etap: implementacja-gotowa")
    task = _status(repo, "AGP-920")
    assert (task["status"], task["verification_round"]) == ("IN_VERIFICATION", 2)

    _commit_empty(repo, "AGP-920", "Weryfikacja: PASS")
    assert _status(repo, "AGP-920")["status"] == "IN_VERIFICATION", "PASS bez 'Recenzent:' nie jest werdyktem"

    _commit_empty(repo, "AGP-920", f"Weryfikacja: PASS\nRecenzent: {QA}")
    task = _status(repo, "AGP-920")
    assert (task["status"], task["verification_round"]) == ("READY_FOR_REVIEW", 2)
    parsed = parse_task_file(task_file, repo_path=repo)
    assert (parsed["status"], parsed["verification_round"]) == ("READY_FOR_REVIEW", 2)


# (f) Płot jednorolowy z jednym commitem implementacji — zachowanie sprzed AGP-028
def test_f_single_role_fence_with_one_commit_is_ready_for_review(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "repo")
    task_file = _fence(repo, "AGP-930", f"> **Rola:** {DEV}")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs: plot\n\nRefs: AGP-001")
    assert _status(repo, "AGP-930")["status"] == "FENCED"
    _commit_code(repo, "AGP-930", 1)
    assert _status(repo, "AGP-930")["status"] == "READY_FOR_REVIEW"
    assert parse_task_file(task_file, repo_path=repo)["status"] == "READY_FOR_REVIEW"


def test_verification_events_and_rounds_from_trailers() -> None:
    assert extract_verification_events("feat: x\n\nEtap: implementacja-gotowa\nRefs: AGP-1") == [EVENT_READY]
    assert extract_verification_events("t\n\nWeryfikacja: PASS\nRecenzent: qa\n") == [EVENT_PASS]
    assert extract_verification_events("t\n\nWeryfikacja: PASS\n") == []
    assert extract_verification_events("t\n\nWeryfikacja: FAIL\n") == [EVENT_FAIL]
    assert extract_verification_events("Opis: Etap: implementacja-gotowa w treści\n") == []
    assert summarize_verification([]) == (None, 0)
    assert summarize_verification([EVENT_PASS]) == (None, 0), "Werdykt bez rundy weryfikacji jest pomijany"
    assert summarize_verification([EVENT_READY, EVENT_READY]) == ("IN_VERIFICATION", 1)
    assert summarize_verification([EVENT_READY, EVENT_FAIL, EVENT_READY, EVENT_PASS]) == ("READY_FOR_REVIEW", 2)
