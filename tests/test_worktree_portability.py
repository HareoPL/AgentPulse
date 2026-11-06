"""Testy AGP-036: worktree zadania przenośny między Windows a Docker Appliance.

Wyrocznia: zachowanie prawdziwego gita (2.39 w kontenerze, 2.45 na Windows) dla metadanych worktree zapisanych
w „obcym” środowisku — oba pliki (`<repo>/.git/worktrees/<n>/gitdir` i `<worktree>/.git`) wskazują ścieżki,
których tu nie ma, a katalog konwencji `.worktrees/<repo>-<TICKET>` istnieje. Kontrakt odpowiedzi odbioru:
`$defs/signoff_error_response` i `$defs/signoff_conflict_response` w `contracts/pulse-api.schema.json`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from src.git_ops import (
    WorktreePathMismatchError,
    list_worktrees,
    prepare_worktree,
    resolve_task_worktree,
    safe_prune_worktrees,
)
from src.scanner import scan_tasks, scan_worktrees
from src.task_manager import signoff_task
from tests.test_server import test_server  # noqa: F401  fixture serwera HTTP z repozytorium AGP-001

TICKET = "AGP-901"
BRANCH = f"feat/{TICKET}-praca"
FOREIGN = "/obce-srodowisko"
SCHEMA = json.loads((Path(__file__).resolve().parent.parent / "contracts" / "pulse-api.schema.json").read_text(encoding="utf-8"))


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _overwrite(path: Path, text: str) -> None:
    """Nadpisuje plik w miejscu (`r+`): Git for Windows oznacza `.git` worktree jako ukryty, a tryb `w` go odrzuca."""
    with open(path, "r+", encoding="utf-8", newline="\n") as f:
        f.seek(0)
        f.write(text)
        f.truncate()


def _make_repo(parent: Path) -> Path:
    repo = parent / "AgentPulse"
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "docs" / "tasks" / f"{TICKET}.md").write_text(
        f"# {TICKET} — Przenośny worktree\n\n> **Rola:** python-backend-developer\n\n## Cel\nTest\n\n"
        "## Dozwolone ścieżki\n- `src/x\\.py`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n- zmierzono:\n"
        "- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )
    (repo / "docs" / "plans" / "backlog.md").write_text(
        f"# Backlog\n\n| Ticket | Tytuł | Zakres | Kryterium |\n|---|---|---|---|\n| `{TICKET}` | Przenośny worktree | x | **DO REALIZACJI** |\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): {TICKET}\n\nRefs: AGP-001")
    return repo


def _worktree_from_other_environment(repo: Path, commit: bool = True) -> Path:
    """Worktree z pracą agenta, którego metadane zapisało inne środowisko (ścieżki `/obce-srodowisko/...`)."""
    wt = repo.parent / ".worktrees" / f"{repo.name}-{TICKET}"
    _git(repo, "worktree", "add", "-b", BRANCH, str(wt), "main")
    (wt / "src").mkdir()
    (wt / "src" / "x.py").write_text("print('praca agenta')\n", encoding="utf-8")
    if commit:
        _git(wt, "add", ".")
        _git(wt, "commit", "-m", f"feat({TICKET}): praca\n\nRefs: {TICKET}")
    wt_id = Path((wt / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()).name
    _overwrite(wt / ".git", f"gitdir: {FOREIGN}/{repo.name}/.git/worktrees/{wt_id}\n")
    _overwrite(repo / ".git" / "worktrees" / wt_id / "gitdir", f"{FOREIGN}/.worktrees/{wt.name}/.git\n")
    assert any(e["prunable"] for e in list_worktrees(repo)), "symulacja obcego środowiska musi dać wpis prunable"
    return wt


def _signoff(repo: Path, tmp_path: Path) -> dict[str, Any]:
    return signoff_task(
        repo, TICKET, zmieniono="z", zmierzono="m", nie_uruchomiono="n", co_by_to_obaliło="o",
        second_brain_dir=tmp_path / "second-brain",  # nigdy prawdziwy Second Brain
    )


# (a) odbiór worktree z obcego środowiska: status ok, ff do main, worktree usunięty, bez checkout w głównym drzewie
def test_a_signoff_repairs_foreign_worktree_and_merges(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree_from_other_environment(repo)

    result = _signoff(repo, tmp_path)

    assert result["status"] == "ok" and result["branch"] == "main" and result["merged_branch"] == BRANCH
    assert (repo / "src" / "x.py").is_file()
    assert not wt.exists()
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert "ZAMKNIĘTY" in (repo / "docs" / "plans" / "backlog.md").read_text(encoding="utf-8")


# (b) bezpieczne sprzątanie nie wyrejestrowuje obcego worktree
def test_b_safe_prune_keeps_live_foreign_worktree(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree_from_other_environment(repo)

    safe_prune_worktrees(repo)

    entries = [e for e in list_worktrees(repo) if Path(e["path"]).name == wt.name]
    assert entries and not entries[0]["prunable"] and entries[0]["branch"] == BRANCH
    assert _git(wt, "rev-parse", "--abbrev-ref", "HEAD") == BRANCH


# (c) prepare_worktree / „Realizuj zadanie” nie usuwa niezacommitowanej pracy agenta
def test_c_prepare_worktree_never_deletes_live_foreign_worktree(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree_from_other_environment(repo, commit=False)

    target_dir, branch = prepare_worktree(repo, TICKET, "Przenośny worktree", "main")

    assert target_dir == wt and branch == BRANCH
    assert (wt / "src" / "x.py").read_text(encoding="utf-8") == "print('praca agenta')\n"
    assert "src/" in _git(wt, "status", "--porcelain")


# (d) skaner widzi zadanie w realizacji, a nie „Ogrodzone”
def test_d_scanner_sees_foreign_worktree_task_in_progress(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree_from_other_environment(repo)

    assert Path(scan_worktrees(repo)[TICKET]) == wt.resolve()
    task = next(t for t in scan_tasks(repo) if t["ticket"] == TICKET)
    assert task["status"] in ("IN_PROGRESS", "READY_FOR_REVIEW")
    assert Path(task["worktree_path"]) == wt.resolve()


# (e) nienaprawialny worktree ⇒ worktree_path_mismatch, brak zmian w repozytorium
def test_e_unrepairable_worktree_raises_mismatch_without_changes(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    wt = _worktree_from_other_environment(repo)
    wt_id = Path((wt / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()).name
    shutil.rmtree(repo / ".git" / "worktrees" / wt_id)  # metadane worktree utracone po stronie repozytorium
    head_before = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(WorktreePathMismatchError) as exc:
        resolve_task_worktree(repo, TICKET)
    assert exc.value.reason == "worktree_path_mismatch"

    with pytest.raises(WorktreePathMismatchError):
        _signoff(repo, tmp_path)
    assert _git(repo, "rev-parse", "HEAD") == head_before
    assert (wt / "src" / "x.py").is_file()
    assert "zmieniono:\n" in (repo / "docs" / "tasks" / f"{TICKET}.md").read_text(encoding="utf-8")


def test_e_branch_checked_out_in_unknown_worktree_is_not_checked_out_in_main(tmp_path: Path) -> None:
    repo = _make_repo(tmp_path)
    other = tmp_path / "gdzie-indziej" / "wt"
    _git(repo, "worktree", "add", "-b", BRANCH, str(other), "main")
    wt_id = Path((other / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()).name
    _overwrite(repo / ".git" / "worktrees" / wt_id / "gitdir", f"{FOREIGN}/inny/wt/.git\n")

    with pytest.raises(WorktreePathMismatchError) as exc:
        _signoff(repo, tmp_path)

    assert "already checked out" not in str(exc.value) and f"{FOREIGN}/inny/wt" in str(exc.value)
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


# (f) HTTP: błąd inny niż konflikt ⇒ signoff_error_response; prawdziwy konflikt ⇒ signoff_conflict_response
def _post_signoff(url: str) -> tuple[int, dict[str, Any]]:
    body = json.dumps({"zmieniono": "z", "zmierzono": "m", "nie_uruchomiono": "n", "co_by_to_obaliło": "o"}).encode("utf-8")
    req = urllib.request.Request(f"{url}/api/tasks/AgentPulse/AGP-001/signoff", data=body, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_f_http_signoff_errors_are_not_reported_as_conflicts(test_server: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import src.server as srv
    from src.git_ops import RebaseConflictError, SignoffError

    def dirty(**_: Any) -> dict[str, Any]:
        raise SignoffError("Główne drzewo robocze ma niezatwierdzone zmiany.", reason="dirty_main_tree")

    monkeypatch.setattr(srv, "signoff_task", dirty)
    code, body = _post_signoff(test_server["url"])
    assert code == 409 and body["is_conflict"] is False and body["reason"] == "dirty_main_tree"
    jsonschema.validate(body, {"$ref": "#/$defs/signoff_error_response", "$defs": SCHEMA["$defs"]})

    def generic(**_: Any) -> dict[str, Any]:
        raise RuntimeError("Bramka Gita odrzuciła commit odbioru.")

    monkeypatch.setattr(srv, "signoff_task", generic)
    code, body = _post_signoff(test_server["url"])
    assert body["reason"] == "signoff_failed" and body["is_conflict"] is False
    jsonschema.validate(body, {"$ref": "#/$defs/signoff_error_response", "$defs": SCHEMA["$defs"]})

    def conflict(**_: Any) -> dict[str, Any]:
        raise RebaseConflictError("Konflikt w src/x.py", conflicted_files=["src/x.py"], ticket="AGP-001")

    monkeypatch.setattr(srv, "signoff_task", conflict)
    code, body = _post_signoff(test_server["url"])
    assert code == 409 and body["is_conflict"] is True and body["conflicted_files"] == ["src/x.py"]
    jsonschema.validate(body, {"$ref": "#/$defs/signoff_conflict_response", "$defs": SCHEMA["$defs"]})
