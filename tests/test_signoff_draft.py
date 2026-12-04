"""Szkic pól odbioru z faktów gałęzi zadania i pola odbioru z wcięciem kontynuacji (AGP-195).

Wyrocznia: płot `docs/tasks/AGP-195.md` („Zachowanie po zmianie” pkt 1–5) — oczekiwane linie szkicu i tekst sekcji
Odbiór spisane ze specyfikacji; fakty gita z prawdziwego tymczasowego repozytorium; odpowiedzi trasy i przykład
z kontraktu `contracts/pulse-api.json` 1.42.0 walidowane `jsonschema` wobec `$defs.signoff_draft_response`.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.api.server.task_routes import _handle_tasks_get
from src.api.signoff.draft import read_draft_facts
from src.domain.fences.receipt import extract_receipt, format_odbiór_section, is_receipt_filled
from src.domain.signoff.draft import (
    REASON_INVALID_TICKET,
    REASON_NO_BRANCH,
    REASON_NO_IMPL_COMMITS,
    CommitFact,
    DraftFacts,
    compose_signoff_draft,
)

ROOT = Path(__file__).resolve().parents[1]
CONTRACT_PATH = ROOT / "contracts" / "pulse-api.json"
SCHEMA_PATH = ROOT / "contracts" / "pulse-api.schema.json"
DRAFT_PATH = "/api/tasks/{repo_id}/{ticket}/signoff-draft"

IMPL_SHA = "1111111" + "a" * 33
LATER_IMPL_SHA = "3333333" + "c" * 33
VERDICT_SHA = "2222222" + "b" * 33
IMPL = CommitFact(
    sha=IMPL_SHA,
    subject="feat(x): zmiana",
    body="feat(x): zmiana\n\nWyrocznia: test-krzyżowy tests/test_x.py\n"
         "mutacja: odwrócenie warunku => czerwony test_a\nRefs: TST-001",
)
NUMSTAT = (("10", "2", "src/a.py"), ("-", "-", "img.png"), ("3", "0", "tests/test_a.py"))
FENCE = (
    "# TST-001\n\n## Wyrocznia\nŹródło: dokument.\n"
    "- (a) **Nowe testy:**\n  - When: pytest;\n  - Then: wszystkie passed,\n    0 skipped.\n"
    "- (b) Plik `x` istnieje\n  po zapisie.\n"
    "- (c) **Kontrola mutacyjna** (wynik w stopce):\n  - (1) coś ⇒ czerwony (a);\n"
    "- (d) **Na żywo po odbiorze:** przeładowanie\n  serwera i GET.\n\n"
    "## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n"
)


def _verdict(review_head: str | None, result: str = "PASS", sha: str = VERDICT_SHA) -> CommitFact:
    head = f"\nRecenzja-HEAD: {review_head}" if review_head else ""
    return CommitFact(sha, "docs(qa): werdykt", f"docs(qa): werdykt\n\nWeryfikacja: {result}\nRecenzent: qa-hil-engineer{head}")


def _facts(*commits: CommitFact, fence: str | None = FENCE, ticket: str = "TST-001",
           branch: str | None = "feat/TST-001-x") -> DraftFacts:
    return DraftFacts(ticket=ticket, branch=branch, commits=commits, numstat=NUMSTAT, fence_text=fence)


def test_a_draft_exact_lines_from_facts() -> None:
    draft = compose_signoff_draft(_facts(IMPL, _verdict("1111111")))
    assert draft.available is True and draft.reason is None and draft.verdict_stale is False
    assert draft.fields == {
        "zmieniono": "- feat(x): zmiana (`1111111`)\n"
                     "- Pliki (3, +13/−2): `src/a.py`, `img.png`, `tests/test_a.py`",
        "zmierzono": "- Wyrocznia (`1111111`): test-krzyżowy tests/test_x.py\n"
                     "- Mutacja (`1111111`): odwrócenie warunku => czerwony test_a\n"
                     "- Werdykt QA: PASS (`qa-hil-engineer`, `Recenzja-HEAD` `1111111`, aktualny)",
        "nie_uruchomiono": "- (d) **Na żywo po odbiorze:** przeładowanie serwera i GET.",
        "co_by_to_obaliło": "- (a) nie zachodzi: wszystkie passed, 0 skipped.\n"
                            "- (b) nie zachodzi: Plik `x` istnieje po zapisie.\n"
                            "- Mutacja (`1111111`) przestaje dawać czerwone testy: odwrócenie warunku => czerwony test_a",
    }


def test_a_paths_over_limit_are_counted() -> None:
    numstat = tuple(("1", "0", f"f{i}.py") for i in range(32))
    facts = DraftFacts("TST-001", "feat/TST-001-x", (IMPL,), numstat, FENCE)
    zmieniono = compose_signoff_draft(facts).fields["zmieniono"]  # type: ignore[index]
    files_line = zmieniono.splitlines()[-1]
    assert files_line.startswith("- Pliki (32, +32/−0): `f0.py`, ")
    assert files_line.endswith("`f29.py` i 2 innych")


def test_b_stale_verdict_after_later_implementation() -> None:
    later = CommitFact(LATER_IMPL_SHA, "fix(x): poprawka", "fix(x): poprawka\n\nRefs: TST-001")
    draft = compose_signoff_draft(_facts(IMPL, _verdict("1111111", "FAIL"), later))
    assert draft.verdict_stale is True
    assert draft.fields is not None
    assert draft.fields["zmierzono"].splitlines()[-1] == (
        "- Werdykt QA: FAIL (`qa-hil-engineer`, `Recenzja-HEAD` `1111111`, "
        "nieaktualny — ostatni commit implementacji `3333333`)"
    )
    assert "- fix(x): poprawka (`3333333`)" in draft.fields["zmieniono"]


def test_b_without_verdict_and_without_review_head() -> None:
    no_verdict = compose_signoff_draft(_facts(IMPL))
    assert no_verdict.verdict_stale is None
    assert no_verdict.fields is not None
    assert no_verdict.fields["zmierzono"].splitlines()[-1] == "- Werdykt QA: brak"
    for review_head in (None, "``"):
        no_head = compose_signoff_draft(_facts(IMPL, _verdict(review_head)))
        assert no_head.verdict_stale is None
        assert no_head.fields is not None
        assert no_head.fields["zmierzono"].splitlines()[-1] == (
            "- Werdykt QA: PASS (`qa-hil-engineer`, bez `Recenzja-HEAD`)"
        )


def test_b_unavailable_without_branch_or_implementation() -> None:
    no_branch = compose_signoff_draft(_facts(IMPL, branch=None))
    assert (no_branch.available, no_branch.reason, no_branch.fields) == (False, REASON_NO_BRANCH, None)
    only_verdicts = compose_signoff_draft(_facts(_verdict("1111111")))
    assert (only_verdicts.available, only_verdicts.reason) == (False, REASON_NO_IMPL_COMMITS)
    assert only_verdicts.verdict_stale is None


def test_b_without_fence_text() -> None:
    draft = compose_signoff_draft(_facts(IMPL, fence=None))
    missing = "- Nie odczytano płotu `docs/tasks/TST-001.md` z gałęzi zadania."
    assert draft.fields is not None
    assert draft.fields["nie_uruchomiono"] == missing
    assert draft.fields["co_by_to_obaliło"] == missing


def test_b_fence_without_oracle_points() -> None:
    plain = CommitFact(IMPL_SHA, "feat(x): zmiana", "feat(x): zmiana\n\nRefs: TST-001")
    draft = compose_signoff_draft(_facts(plain, fence="# TST-001\n\n## Cel\nCoś.\n"))
    assert draft.fields is not None
    assert draft.fields["nie_uruchomiono"] == "- Płot nie ma punktów wyroczni na żywo."
    assert draft.fields["co_by_to_obaliło"] == "- Płot nie podaje oczekiwanych wyników w `## Wyrocznia`."


@pytest.mark.parametrize("ticket", ["AGP", "../x", "-x", "agp-195"])
def test_b_invalid_ticket(ticket: str) -> None:
    draft = compose_signoff_draft(_facts(IMPL, ticket=ticket))
    assert (draft.available, draft.reason, draft.fields) == (False, REASON_INVALID_TICKET, None)


def _git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false",
           "-c", "core.hooksPath=/dev/null", *args]
    res = subprocess.run(cmd, cwd=str(repo), check=True, capture_output=True, text=True, encoding="utf-8")
    return res.stdout.strip()


def _init_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "tasks" / "TST-001.md").write_text(FENCE, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "docs(tasks): plot TST-001")


def _repo_with_task_branch(repo: Path) -> str:
    _init_repo(repo)
    _git(repo, "checkout", "-b", "feat/TST-001-x")
    (repo / "zażółć plik.txt").write_text("treść\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat(x): zmiana\n\nWyrocznia: test-krzyżowy\nRefs: TST-001")
    impl_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "commit", "--allow-empty", "-m",
         f"docs(qa): werdykt\n\nWeryfikacja: PASS\nRecenzent: qa-hil-engineer\nRecenzja-HEAD: {impl_sha[:7]}")
    _git(repo, "checkout", "main")
    return impl_sha


def test_c_read_draft_facts_from_real_repository(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    impl_sha = _repo_with_task_branch(repo)
    facts = read_draft_facts(repo, "TST-001")
    assert facts.branch == "feat/TST-001-x"
    assert [(c.sha, c.subject) for c in facts.commits][0] == (impl_sha, "feat(x): zmiana")
    assert [c.subject for c in facts.commits] == ["feat(x): zmiana", "docs(qa): werdykt"]
    assert facts.numstat == (("1", "0", "zażółć plik.txt"),)
    assert facts.fence_text == FENCE
    draft = compose_signoff_draft(facts)
    assert draft.available is True and draft.verdict_stale is False
    assert draft.fields is not None
    assert draft.fields["zmierzono"].endswith(f"`Recenzja-HEAD` `{impl_sha[:7]}`, aktualny)")
    assert "- Pliki (1, +1/−0): `zażółć plik.txt`" in draft.fields["zmieniono"]


def test_c_invalid_ticket_has_no_branch(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _repo_with_task_branch(repo)
    facts = read_draft_facts(repo, "AGP")
    assert (facts.branch, facts.commits, facts.fence_text) == (None, (), None)


class _Handler:
    def __init__(self, repo: Path | None) -> None:
        self.repo = repo
        self.sent: list[tuple[int, dict[str, Any]]] = []

    def _resolve_repo_path(self, repo_id: str) -> Path | None:
        return self.repo

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        self.sent.append((code, payload))


@pytest.fixture(scope="module")
def draft_schema() -> dict[str, Any]:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    return {"$ref": "#/$defs/signoff_draft_response", "$defs": schema["$defs"]}


def test_d_route_unknown_repository_is_404() -> None:
    handler = _Handler(None)
    assert _handle_tasks_get(handler, "/api/tasks/Nieznane/TST-001/signoff-draft") is True
    assert handler.sent[0][0] == 404 and handler.sent[0][1]["status"] == "error"


def test_d_route_responses_match_contract(tmp_path: Path, draft_schema: dict[str, Any]) -> None:
    bare = tmp_path / "bare"
    _init_repo(bare)
    handler = _Handler(bare)
    assert _handle_tasks_get(handler, "/api/tasks/bare/TST-001/signoff-draft") is True
    code, payload = handler.sent[0]
    assert code == 200 and payload["available"] is False and payload["reason"] == REASON_NO_BRANCH
    assert payload["draft"] is None and payload["source"] == "agentpulse" and payload["ticket"] == "TST-001"
    jsonschema.validate(payload, draft_schema)

    repo = tmp_path / "repo"
    _repo_with_task_branch(repo)
    handler = _Handler(repo)
    assert _handle_tasks_get(handler, "/api/tasks/repo/TST-001/signoff-draft/") is True
    code, payload = handler.sent[0]
    assert code == 200 and payload["available"] is True and payload["verdict_stale"] is False
    assert set(payload["draft"]) == {"zmieniono", "zmierzono", "nie_uruchomiono", "co_by_to_obaliło"}
    jsonschema.validate(payload, draft_schema)


def test_d_contract_endpoint_example_and_version(draft_schema: dict[str, Any]) -> None:
    contract = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert contract["version"] == "1.42.0"
    endpoint = next(e for e in contract["additional_endpoints"] if (e["path"], e["method"]) == (DRAFT_PATH, "GET"))
    assert endpoint["response"]["schema_ref"] == "#/$defs/signoff_draft_response"
    jsonschema.validate(endpoint["response"]["example"], draft_schema)
    assert "404" in endpoint["response"]["error_responses"]


NESTED = "- punkt 1\n  - podpunkt 1.1\n    - podpunkt 1.1.1\n\n- punkt 2"


def test_e_write_nested_list_and_read_back_unchanged() -> None:
    section = format_odbiór_section(
        zmieniono="", zmierzono=NESTED, nie_uruchomiono="linia 1\r\nlinia 2  ", co_by_to_obaliło="  obalenie  ",
    )
    assert section == (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono:\n"
        "- zmierzono:\n"
        "  - punkt 1\n"
        "    - podpunkt 1.1\n"
        "      - podpunkt 1.1.1\n"
        "\n"
        "  - punkt 2\n"
        "- nie uruchomiono: linia 1\n"
        "  linia 2\n"
        "- co by to obaliło: obalenie\n"
    )
    assert all(line == line.rstrip() for line in section.splitlines())
    assert extract_receipt("# T\n\n" + section) == {
        "zmieniono": "", "zmierzono": NESTED, "nie_uruchomiono": "linia 1\nlinia 2", "co_by_to_obaliło": "obalenie",
    }


@pytest.mark.parametrize("value", ["1. pierwszy\n2. drugi", "1) pierwszy", "* gwiazdka", "+ plus"])
def test_e_value_starting_with_list_marker_goes_to_next_line(value: str) -> None:
    section = format_odbiór_section(zmieniono=value, zmierzono="x", nie_uruchomiono="", co_by_to_obaliło="")
    first = value.splitlines()[0]
    assert f"- zmieniono:\n  {first}\n" in section
    assert extract_receipt(section)["zmieniono"] == value


def test_f_legacy_continuations_are_read_compatibly() -> None:
    text = (
        "## Odbiór (po zmianie, pisze człowiek)\n"
        "- zmieniono: pierwsza\n"
        "druga bez wcięcia\n"
        "- zmierzono: pomiar\n"
        "    cztery spacje\n"
        "        osiem spacji\n"
        "- nie uruchomiono: brak\n"
        "- co by to obaliło: nic\n"
    )
    assert extract_receipt(text) == {
        "zmieniono": "pierwsza\ndruga bez wcięcia",
        "zmierzono": "pomiar\n  cztery spacje\n      osiem spacji",
        "nie_uruchomiono": "brak",
        "co_by_to_obaliło": "nic",
    }


def test_f_indented_field_line_is_still_a_field() -> None:
    text = "## Odbiór (po zmianie, pisze człowiek)\n- zmieniono: zmiana pliku\n  - zmierzono: wcięte pole\n"
    receipt = extract_receipt(text)
    assert receipt["zmieniono"] == "zmiana pliku"
    assert receipt["zmierzono"] == "wcięte pole"
    assert is_receipt_filled(receipt) is True
