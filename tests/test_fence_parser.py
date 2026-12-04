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
    _is_closed_in_backlog,
    extract_receipt,
    extract_verification_events,
    parse_task_file,
    parse_task_roles,
    resolve_verifier_kind,
    summarize_verification,
    write_task_signoff,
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


FIXTURES_RECEIPTS = Path(__file__).resolve().parent / "fixtures" / "receipts"


def test_agp082_a_receipt_sb001_multiline_unindented_and_empty_backlog(tmp_path: Path) -> None:
    """AGP-082 (a): płot SB-001 (kontynuacja bez wcięcia) i pusty backlog => CLOSED; receipt['zmieniono'] zawiera wszystkie linie."""
    sb001_fixture = FIXTURES_RECEIPTS / "SB-001.md"
    assert sb001_fixture.is_file(), f"Brak pliku fixture: {sb001_fixture}"
    text = sb001_fixture.read_text(encoding="utf-8")

    receipt = extract_receipt(text)
    assert len(receipt["zmieniono"]) >= 5
    assert len(receipt["zmierzono"]) >= 5
    assert "Skopiowano i wdrożono bramki" in receipt["zmieniono"]
    assert "Zaktualizowano CLAUDE.md i GEMINI.md" in receipt["zmieniono"]
    assert "Przeprowadzono pomiar na klonie testowym" in receipt["zmierzono"]

    repo = _init_repo(tmp_path / "repo_sb001")
    plans_dir = repo / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "backlog.md").write_text("# Backlog\n| Ticket | Temat |\n|---|---|\n", encoding="utf-8")

    tasks_dir = repo / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "SB-001.md"
    task_file.write_text(text, encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs: dodanie plotu SB-001")

    parsed = parse_task_file(task_file, repo_path=repo)
    assert parsed["status"] == "CLOSED"
    assert "Skopiowano i wdrożono bramki" in parsed["receipt"]["zmieniono"]

    scanned = scan_tasks(repo)
    task_sb = next(t for t in scanned if t["ticket"] == "SB-001")
    assert task_sb["status"] == "CLOSED"


def test_agp082_b_receipt_sb016_multiline_indented(tmp_path: Path) -> None:
    """AGP-082 (b): płot SB-016 (kontynuacja z wcięciem 2 spacji) => CLOSED, pełne pola."""
    sb016_fixture = FIXTURES_RECEIPTS / "SB-016.md"
    assert sb016_fixture.is_file(), f"Brak pliku fixture: {sb016_fixture}"
    text = sb016_fixture.read_text(encoding="utf-8")

    receipt = extract_receipt(text)
    assert len(receipt["zmieniono"]) >= 5
    assert len(receipt["zmierzono"]) >= 5
    assert "i w 4 notatkach `01_Projects/`" in receipt["zmieniono"]
    assert "generatory bez zmian (uzasadnienie w CHANGELOG)." in receipt["zmieniono"]
    assert "`grep -cE` wzorca statusu = 1" in receipt["zmierzono"]

    repo = _init_repo(tmp_path / "repo_sb016")
    plans_dir = repo / "docs" / "plans"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / "backlog.md").write_text("# Backlog\n| Ticket | Temat |\n|---|---|\n", encoding="utf-8")

    tasks_dir = repo / "docs" / "tasks"
    tasks_dir.mkdir(parents=True, exist_ok=True)
    task_file = tasks_dir / "SB-016.md"
    task_file.write_text(text, encoding="utf-8")

    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs: dodanie plotu SB-016")

    parsed = parse_task_file(task_file, repo_path=repo)
    assert parsed["status"] == "CLOSED"
    assert "i w 4 notatkach `01_Projects/`" in parsed["receipt"]["zmieniono"]

    scanned = scan_tasks(repo)
    task_sb = next(t for t in scanned if t["ticket"] == "SB-016")
    assert task_sb["status"] == "CLOSED"


def test_agp082_c_receipt_edge_cases_and_no_regression() -> None:
    """AGP-082 (c): bez regresji i przypadki brzegowe: pusty szablon, komentarz HTML, jednowierszowe, lista zagnieżdżona, sekcja ## za Odbiorem, inna kolejność, wzmianka w środku zdania."""
    # 1. Pusty Odbiór z szablonu => nie zamknięte
    empty_tmpl = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono:\n"
        "- zmierzono:\n"
        "- nie uruchomiono:\n"
        "- co by to obaliło:\n"
    )
    r_empty = extract_receipt(empty_tmpl)
    assert r_empty["zmieniono"] == ""
    assert r_empty["zmierzono"] == ""
    assert not (len(r_empty["zmieniono"]) >= 5 and len(r_empty["zmierzono"]) >= 5)

    # 2. Komentarz HTML (>= 5 znaków) w pustym szablonie => nie zamknięte
    html_comment_tmpl = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: <!-- bardzo długi komentarz HTML w szablonie -->\n"
        "- zmierzono: <!-- inny długi komentarz -->\n"
        "- nie uruchomiono:\n"
        "- co by to obaliło:\n"
    )
    r_comment = extract_receipt(html_comment_tmpl)
    assert r_comment["zmieniono"] == ""
    assert r_comment["zmierzono"] == ""
    assert not (len(r_comment["zmieniono"]) >= 5 and len(r_comment["zmierzono"]) >= 5)

    # 3. Pole jednowierszowe => jak dziś
    single_line_tmpl = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: zaimplementowano funkcję X\n"
        "- zmierzono: testy jednostkowe 100% pass\n"
        "- nie uruchomiono: testów manualnych\n"
        "- co by to obaliło: błąd w rebase\n"
    )
    r_single = extract_receipt(single_line_tmpl)
    assert r_single["zmieniono"] == "zaimplementowano funkcję X"
    assert r_single["zmierzono"] == "testy jednostkowe 100% pass"
    assert len(r_single["zmieniono"]) >= 5 and len(r_single["zmierzono"]) >= 5

    # 4. Zagnieżdżona lista w polu => kontynuacja bez wiodącego wcięcia
    nested_list_tmpl = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: lista zmian:\n"
        "  - plik: src/foo.py\n"
        "  - plik: src/bar.py\n"
        "- zmierzono: zmierzono pomiarem A\n"
        "- nie uruchomiono: nic\n"
        "- co by to obaliło: nic\n"
    )
    r_nested = extract_receipt(nested_list_tmpl)
    assert r_nested["zmieniono"] == "lista zmian:\n- plik: src/foo.py\n- plik: src/bar.py"
    assert r_nested["zmierzono"] == "zmierzono pomiarem A"

    # 5. Sekcja ## za Odbiorem => poza polami Odbioru
    next_section_tmpl = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: zmiana kodu\n"
        "- zmierzono: testy kodu\n"
        "- nie uruchomiono: brak\n"
        "- co by to obaliło: nic\n\n"
        "## Kolejna sekcja\n"
        "- zmieniono: to nie powinno trafić do odbioru\n"
    )
    r_next = extract_receipt(next_section_tmpl)
    assert r_next["co_by_to_obaliło"] == "nic"
    assert "Kolejna sekcja" not in r_next["co_by_to_obaliło"]
    assert "to nie powinno" not in r_next["zmieniono"]

    # 6. Pola w innej kolejności => poprawnie zmapowane
    reordered_tmpl = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- co by to obaliło: błąd krytyczny\n"
        "- nie uruchomiono: brak\n"
        "- zmierzono: pomiar wyroczni 100%\n"
        "- zmieniono: refaktoryzacja parsera\n"
    )
    r_reordered = extract_receipt(reordered_tmpl)
    assert r_reordered["zmieniono"] == "refaktoryzacja parsera"
    assert r_reordered["zmierzono"] == "pomiar wyroczni 100%"
    assert r_reordered["nie_uruchomiono"] == "brak"
    assert r_reordered["co_by_to_obaliło"] == "błąd krytyczny"

    # 7. Wzmianka „## Odbiór” w środku zdania => ignorowana
    mention_tmpl = (
        "# AGP-001 — Test\n\n"
        "## Cel\n"
        "Szablon zawiera pusty `## Odbiór (po zmianie, pisze człowiek)` w treści.\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: prawdziwa zmiana\n"
        "- zmierzono: prawdziwy pomiar\n"
        "- nie uruchomiono: brak\n"
        "- co by to obaliło: brak\n"
    )
    r_mention = extract_receipt(mention_tmpl)
    assert r_mention["zmieniono"] == "prawdziwa zmiana"
    assert r_mention["zmierzono"] == "prawdziwy pomiar"


def test_agp082_d_write_task_signoff_multiline_and_repeat(tmp_path: Path) -> None:
    """AGP-082 (d): write_task_signoff na płocie z wielowierszowym zmieniono => dokładnie jedna sekcja, treść poza sekcją bez zmian, ponowny zapis stabilny."""
    task_file = tmp_path / "AGP-082-test.md"
    task_file.write_text(
        "# AGP-082 — Test signoff\n\n"
        "## Cel\n"
        "Weryfikacja zapisu Odbioru.\n\n"
        "## Dozwolone ścieżki\n"
        "- `src/fence_parser.py`\n\n"
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: pierwsza linia zmiany\n"
        "  druga linia zmiany bez wcięcia w parserze\n"
        "  trzecia linia zmiany\n"
        "- zmierzono: stary pomiar\n"
        "- nie uruchomiono: stary brak\n"
        "- co by to obaliło: stary błąd\n\n"
        "## Sekcja końcowa\n"
        "Treść końcowa nienaruszona.\n",
        encoding="utf-8",
    )

    write_task_signoff(
        task_path=task_file,
        zmieniono="nowa zmiana 1\nnowa zmiana 2",
        zmierzono="nowy pomiar",
        nie_uruchomiono="brak",
        co_by_to_obaliło="obalenie",
    )
    content1 = task_file.read_text(encoding="utf-8")
    assert content1.count("## Odbiór") == 1
    assert "nowa zmiana 1\n  nowa zmiana 2" in content1
    assert "## Sekcja końcowa\nTreść końcowa nienaruszona." in content1
    assert "druga linia zmiany" not in content1
    assert "stary pomiar" not in content1

    write_task_signoff(
        task_path=task_file,
        zmieniono="kolejna zmiana linia A\nkolejna zmiana linia B",
        zmierzono="kolejny pomiar",
        nie_uruchomiono="brak 2",
        co_by_to_obaliło="obalenie 2",
    )
    content2 = task_file.read_text(encoding="utf-8")
    assert content2.count("## Odbiór") == 1
    assert "kolejna zmiana linia A\n  kolejna zmiana linia B" in content2
    assert "nowa zmiana 1" not in content2
    assert "## Sekcja końcowa\nTreść końcowa nienaruszona." in content2


def test_agp129_is_closed_in_backlog_checks_status_column_only(tmp_path: Path) -> None:
    """AGP-129: `_is_closed_in_backlog` rozpoznaje zamknięcie wyłącznie z początku kolumny statusu."""
    plans_dir = tmp_path / "docs" / "plans"
    plans_dir.mkdir(parents=True)
    backlog_file = plans_dir / "backlog.md"

    backlog_file.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-125` | Opis zawierający `**ZAMKNIĘTY` w treści | `src/git_ops.py` | **ZAPLANOWANY (z płotem)** |\n",
        encoding="utf-8",
    )
    assert _is_closed_in_backlog(tmp_path, "AGP-125") is False

    backlog_file.write_text(
        "# Backlog\n"
        "| Ticket | Temat | Zakres | Kryterium |\n"
        "|---|---|---|---|\n"
        "| `AGP-125` | Opis zawierający `**ZAMKNIĘTY` w treści | `src/git_ops.py` | **ZAMKNIĘTY 2026-11-18** (commit abc1234) — kryterium |\n",
        encoding="utf-8",
    )
    assert _is_closed_in_backlog(tmp_path, "AGP-125") is True


def test_agp139_compute_task_status_fence_committed_flag() -> None:
    """AGP-139: `fence_committed=False` daje `DRAFT` wyłącznie w miejscu `FENCED`; pozostałe stany bez zmian."""
    from src.fence_parser import compute_task_status

    for has_verifier in (False, True):
        cases = [
            (False, True, None, False, False, "DRAFT"),
            (False, True, None, False, True, "FENCED"),
            (False, False, None, False, False, "NEED_FENCE"),
            (True, True, None, False, False, "CLOSED"),
            (False, True, None, True, False, "IN_PROGRESS"),
        ]
        for is_closed, has_fence, flags, in_branch, committed, expected in cases:
            assert (
                compute_task_status(
                    is_closed=is_closed,
                    has_fence=has_fence,
                    has_verifier=has_verifier,
                    commit_flags=flags,
                    is_in_branch_or_worktree=in_branch,
                    fence_committed=committed,
                )
                == expected
            )

    pipeline_cases = [
        (False, {"has_impl": True}, "READY_FOR_REVIEW"),
        (True, {"has_impl": True, "verification_events": []}, "IN_PROGRESS"),
        (True, {"has_impl": True, "verification_events": [EVENT_READY]}, "IN_VERIFICATION"),
        (True, {"has_impl": True, "verification_events": [EVENT_READY, EVENT_FAIL]}, "QA_FAILED"),
        (True, {"has_impl": True, "verification_events": [EVENT_READY, EVENT_PASS]}, "READY_FOR_REVIEW"),
    ]
    for has_verifier, flags, expected in pipeline_cases:
        assert (
            compute_task_status(
                is_closed=False,
                has_fence=True,
                has_verifier=has_verifier,
                commit_flags=flags,
                is_in_branch_or_worktree=False,
                fence_committed=False,
            )
            == expected
        )
