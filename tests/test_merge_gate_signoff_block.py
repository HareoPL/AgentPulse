"""Testy blokady odbioru w trybie `block` przez serwer `create_server` (AGP-111, pkt 6, 9(vii)).

Wyrocznia: specyfikacja `docs/tasks/AGP-111.md` (pkt 6, 9(vii)) i mutacje (1), (2), (3), (10), (11).
"""
from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from src.adapters.merge_gate_store import MergeGateStore, RunStartSpec, write_repo_mode
from src.api.merge_gate.service import reset_merge_gate_service
from src.api.signoff import main_tree_flow, worktree_flow
from src.db import init_schema, open_db, save_repository_scan
from src.domain.merge_gate import (
    MODE_BLOCK,
    MODE_OFF,
    MODE_WARN,
    REASON_FAILED,
    REASON_FENCE_CHANGED,
    REASON_MISSING,
    REASON_RUNNING,
    REASON_UNAVAILABLE,
)
from src.ports.merge_gate import GateEnv, GateResult, GateSpec
from src.scanner import scan_repository
from src.server import create_server

SIGNOFF_BODY = {
    "zmieniono": "zmiana testowa",
    "zmierzono": "test jednostkowy",
    "nie_uruchomiono": "brak",
    "co_by_to_obaliło": "czerwony test",
}


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _http_json(url: str, *, method: str = "GET", body: dict[str, Any] | None = None, headers: dict[str, str] | None = None) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    hdrs = dict(headers or {})
    if data is not None:
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


class _StubHostExecutor:
    env: GateEnv = "host"

    def __init__(self, status: str = "pass") -> None:
        self.status = status
        self.calls: list[str] = []

    def reset_cancel(self) -> None:
        pass

    def cancel(self) -> None:
        pass

    def run(self, spec: GateSpec, worktree: Path, sha: str) -> GateResult:
        self.calls.append(spec.id)
        code = 0 if self.status == "pass" else 1
        return GateResult(spec.id, sha, self.status, code, 2, "OK" if code == 0 else "FAIL")  # type: ignore[arg-type]


def _setup_repo(
    ws: Path,
    *,
    name: str = "GateRepo",
    ticket: str = "TST-001",
    branch_name: str | None = None,
    use_worktree: bool = True,
) -> tuple[Path, Path | None, str]:
    repo = ws / name
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("X = 1\n", encoding="utf-8")
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    (repo / "docs" / "plans" / "backlog.md").write_text(
        f"| `{ticket}` | Zadanie | `src/app.py` | **ZAPLANOWANY** |\n", encoding="utf-8",
    )
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Test\n\n> **Rola:** python-backend-developer ➔ contract-fence-reviewer\n\n"
        f"## Dozwolone ścieżki\n- `src/app\\.py`\n\n## Odbiór (po zmianie, pisze człowiek)\n"
        f"- zmieniono:\n- zmierzono:\n- nie uruchomiono:\n- co by to obaliło:\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): init {ticket}\n\nRefs: {ticket}")

    branch = branch_name or f"feat/{ticket}-impl"
    if use_worktree:
        wt = ws / ".worktrees" / f"{name}-{ticket}"
        wt.parent.mkdir(parents=True, exist_ok=True)
        _git(repo, "worktree", "add", "-b", branch, str(wt), "main")
        (wt / "src" / "app.py").write_text("X = 2\n", encoding="utf-8")
        _git(wt, "add", "src/app.py")
        _git(wt, "commit", "-m", f"feat(app): impl {ticket}\n\nRefs: {ticket}")
        return repo, wt, branch

    _git(repo, "checkout", "-b", branch)
    (repo / "src" / "app.py").write_text("X = 2\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", f"feat(app): impl {ticket}\n\nRefs: {ticket}")
    _git(repo, "checkout", "main")
    return repo, None, branch


def _start_server(ws: Path, repo: Path, executor: _StubHostExecutor | None = None) -> tuple[Any, threading.Thread, str, Path]:
    db_path = ws / "agentpulse.db"
    conn = open_db(db_path)
    init_schema(conn)
    save_repository_scan(conn, scan_repository(repo))
    conn.close()
    server = create_server("127.0.0.1", 0, db_path=db_path, repo_root=ws, web_dir=ws / "web")
    if executor is not None and getattr(server, "merge_gate", None) is not None:
        server.merge_gate._executors["host"] = executor
        server.merge_gate.tmp_root = ws / "gates-tmp"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_address[1]}"
    return server, thread, url, db_path


def _stop_server(server: Any, thread: threading.Thread) -> None:
    mg = getattr(server, "merge_gate", None)
    if mg is not None:
        mg.stop()
    server.shutdown()
    server.server_close()
    thread.join(timeout=3.0)


def _commit_on_main(repo: Path, rel_path: str, content: str, msg: str) -> str:
    target = repo / rel_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", rel_path)
    _git(repo, "commit", "-m", msg)
    return _git(repo, "rev-parse", "main")


# --- (vii) 1. Wszystkie 5 powodów 409 bez zmian w repozytorium (worktree i main_tree) ---

def test_vii_all_five_409_reasons_block_without_touching_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, wt, branch = _setup_repo(tmp_path, use_worktree=True)
    assert wt is not None
    write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
    stub = _StubHostExecutor("fail")
    server, thread, url, db_path = _start_server(tmp_path, repo, stub)
    try:
        main_before = _git(repo, "rev-parse", "main")
        wt_before = _git(wt, "rev-parse", "HEAD")

        # 1) merge_gate_missing (brak wyniku)
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_MISSING and data["is_conflict"] is False

        # 2) merge_gate_running
        server.merge_gate.store.create_or_replace_run(RunStartSpec(
            repo=repo.name, ticket="TST-001", sha=wt_before, status="running",
            main_sha=main_before, main_filtered_hash="x", fence_hash="y", now=100.0,
        ))
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_RUNNING

        # 3) merge_gate_failed (po prawdziwym czerwonym przebiegu)
        server.merge_gate.store.delete_interrupted_runs()
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_FAILED and "range" in data["message"]

        # 4) merge_gate_fence_changed (płot zmieniony na main, zielony przebieg)
        _commit_on_main(
            repo, "docs/tasks/TST-001.md",
            "# TST-001 — Zmieniony\n\n> **Rola:** python-backend-developer ➔ contract-fence-reviewer\n\n"
            "## Dozwolone ścieżki\n- `src/app\\.py`\n- `src/extra\\.py`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n",
            "docs(tasks): aktualizacja plotu\n\nRefs: TST-001",
        )
        stub.status = "pass"
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_FENCE_CHANGED

        # 5a) merge_gate_unavailable (błąd SQLite)
        bad_db = tmp_path / "corrupt.db"
        bad_db.write_bytes(b"corrupted sqlite")
        orig_store = server.merge_gate.store
        server.merge_gate.store = MergeGateStore(bad_db)
        try:
            code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
            assert code == 409 and data["reason"] == REASON_UNAVAILABLE
        finally:
            server.merge_gate.store = orig_store

        # 5b) merge_gate_unavailable (brak zainstalowanego serwisu, cwd == repo_root)
        monkeypatch.chdir(tmp_path)
        reset_merge_gate_service()
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_UNAVAILABLE

        # Żadna odmowa nie dotknęła worktree ani gałęzi
        assert _git(wt, "rev-parse", "HEAD") == wt_before
        assert _git(wt, "status", "--porcelain") == ""
        assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    finally:
        _stop_server(server, thread)


# --- (vii) 2. Zielony, docs/plans/, src/, konflikt, wstrzyknięta zmiana po pre-check, ponowne próby ---

def test_vii_pass_plan_shift_src_shift_and_injected_post_rebase_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, wt, _ = _setup_repo(tmp_path, use_worktree=True)
    assert wt is not None
    write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
    stub = _StubHostExecutor("pass")
    server, thread, url, _ = _start_server(tmp_path, repo, stub)
    try:
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)

        # Wstrzyknięta zmiana src/ na main między kontrolą przed rebase a rebase ⇒ merge_gate_missing, brak zapisu odbioru!
        real_rebase = worktree_flow.run_rebase_step

        def _injecting_rebase(*args: Any, **kwargs: Any) -> float:
            _commit_on_main(repo, "src/injected.py", "INJ = 1\n", "feat: injected\n\nRefs: TST-099\nWyrocznia: odbior wlasciciela")
            return real_rebase(*args, **kwargs)

        monkeypatch.setattr(worktree_flow, "run_rebase_step", _injecting_rebase)
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_MISSING
        assert "zmiana testowa" not in (wt / "docs" / "tasks" / "TST-001.md").read_text(encoding="utf-8")

        # Nowy przebieg na zaktualizowanym main + przesunięcie main o docs/plans/ ⇒ scalone!
        monkeypatch.setattr(worktree_flow, "run_rebase_step", real_rebase)
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)
        _commit_on_main(repo, "docs/plans/note.md", "plan\n", "docs(plans): note\n\nRefs: TST-001")
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 200 and data["status"] == "ok"
        assert (repo / "src" / "app.py").read_text(encoding="utf-8") == "X = 2\n"
    finally:
        _stop_server(server, thread)


def test_vii_src_shift_blocks_and_rebase_conflict_passes_to_conflict_window(tmp_path: Path) -> None:
    repo, wt, _ = _setup_repo(tmp_path, use_worktree=True)
    assert wt is not None
    write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
    stub = _StubHostExecutor("pass")
    server, thread, url, _ = _start_server(tmp_path, repo, stub)
    try:
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)

        # Przesunięcie main o src/ (konfliktujący plik) ⇒ przed nowym przebiegiem daje merge_gate_missing
        _commit_on_main(repo, "src/app.py", "X = 999\n", "feat: conflict\n\nRefs: TST-002\nWyrocznia: odbior wlasciciela")
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_MISSING

        # Po nowym przebiegu mamy wynik rebase_conflict ⇒ odbiór przepuszcza do okna konfliktu!
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["status"] == "conflict" and data["is_conflict"] is True
        assert "src/app.py" in data["conflicted_files"]
    finally:
        _stop_server(server, thread)


def test_vii_repeated_failed_merges_with_plan_shifts_succeed_without_new_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, wt, _ = _setup_repo(tmp_path, use_worktree=True)
    assert wt is not None
    write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
    stub = _StubHostExecutor("pass")
    server, thread, url, _ = _start_server(tmp_path, repo, stub)
    try:
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)
        calls_before = len(stub.calls)

        # Symulujemy 2 nieudane scalenia (merge_failed), z przesunięciem main o docs/plans/ przed każdą próbą
        real_merge = worktree_flow._ff_merge_into_base
        fail_left = [2]

        def _flaky_merge(main_repo: Path, base_branch: str, task_branch: str) -> None:
            if fail_left[0] > 0:
                fail_left[0] -= 1
                from src.git_runner import SignoffError
                raise SignoffError("symulowane nieudane scalenie", reason="merge_failed")
            real_merge(main_repo, base_branch, task_branch)

        monkeypatch.setattr(worktree_flow, "_ff_merge_into_base", _flaky_merge)

        # Próba 1: przesunięcie docs/plans/, rebase + przepisanie na nowe SHA, nieudane scalenie
        _commit_on_main(repo, "docs/plans/p1.md", "1\n", "docs(plans): p1\n\nRefs: TST-001")
        code1, data1 = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code1 == 409 and data1["reason"] == "merge_failed"

        # Próba 2: kolejne przesunięcie docs/plans/, nadal bez nowego przebiegu, nieudane scalenie
        _commit_on_main(repo, "docs/plans/p2.md", "2\n", "docs(plans): p2\n\nRefs: TST-001")
        code2, data2 = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code2 == 409 and data2["reason"] == "merge_failed"

        # Próba 3: kolejne przesunięcie docs/plans/ ⇒ scala bez nowego przebiegu!
        _commit_on_main(repo, "docs/plans/p3.md", "3\n", "docs(plans): p3\n\nRefs: TST-001")
        code3, data3 = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code3 == 200 and data3["status"] == "ok"
        assert len(stub.calls) == calls_before
    finally:
        _stop_server(server, thread)


# --- (vii) 3. Nietypowa nazwa gałęzi, już scalona, tryby off/warn, ścieżka bez worktree ---

def test_vii_custom_branch_already_merged_off_warn_and_main_tree_flow(tmp_path: Path) -> None:
    # A. Nietypowa nazwa gałęzi w worktree: zablokowana bez wyniku, scalona po run
    repo1, wt1, _ = _setup_repo(tmp_path, name="CustomRepo", branch_name="eksperyment-bez-ticketu", use_worktree=True)
    assert wt1 is not None
    write_repo_mode(repo1.name, MODE_BLOCK, tmp_path)
    server1, thread1, url1, _ = _start_server(tmp_path, repo1, _StubHostExecutor("pass"))
    try:
        code, data = _http_json(f"{url1}/api/tasks/{repo1.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_MISSING
        code_r, _ = _http_json(f"{url1}/api/merge-gate/{repo1.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server1.merge_gate.wait_idle(10.0)
        code, data = _http_json(f"{url1}/api/tasks/{repo1.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 200 and data["status"] == "ok"
    finally:
        _stop_server(server1, thread1)

    # B. Gałąź już scalona (CLOSED w worktree) omija blokadę i sprząta worktree
    from src.fence_parser import write_task_signoff

    repo2, wt2, br2 = _setup_repo(tmp_path, name="MergedRepo", use_worktree=True)
    assert wt2 is not None
    write_task_signoff(
        wt2 / "docs" / "tasks" / "TST-001.md",
        zmieniono="zmiana testowa",
        zmierzono="test jednostkowy",
        nie_uruchomiono="brak",
        co_by_to_obaliło="czerwony test",
    )
    _git(wt2, "add", "docs/tasks/TST-001.md")
    _git(wt2, "commit", "-m", "docs(tasks): odbior\n\nRefs: TST-001\nWyrocznia: odbior wlasciciela")
    _git(repo2, "merge", "--ff-only", br2)
    write_repo_mode(repo2.name, MODE_BLOCK, tmp_path)
    server2, thread2, url2, _ = _start_server(tmp_path, repo2, _StubHostExecutor("fail"))
    try:
        code, data = _http_json(f"{url2}/api/tasks/{repo2.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 200 and not wt2.exists()
    finally:
        _stop_server(server2, thread2)

    # C. Ścieżka bez worktree (main_tree_flow): odmowa nie przełącza gałęzi; warn/off i pass scalają
    repo3, _, _ = _setup_repo(tmp_path, name="MainTreeRepo", use_worktree=False)
    write_repo_mode(repo3.name, MODE_BLOCK, tmp_path)
    server3, thread3, url3, _ = _start_server(tmp_path, repo3, _StubHostExecutor("pass"))
    try:
        assert _git(repo3, "rev-parse", "--abbrev-ref", "HEAD") == "main"
        code, data = _http_json(f"{url3}/api/tasks/{repo3.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_MISSING
        assert _git(repo3, "rev-parse", "--abbrev-ref", "HEAD") == "main"  # gałąź NIE przełączona!

        code_r, _ = _http_json(f"{url3}/api/merge-gate/{repo3.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server3.merge_gate.wait_idle(10.0)
        code, data = _http_json(f"{url3}/api/tasks/{repo3.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 200 and data["status"] == "ok"
    finally:
        _stop_server(server3, thread3)

    # D. Tryby off i warn nie blokują odbioru
    for mode in (MODE_OFF, MODE_WARN):
        repo4, _, _ = _setup_repo(tmp_path, name=f"ModeRepo_{mode}", use_worktree=False)
        write_repo_mode(repo4.name, mode, tmp_path)
        server4, thread4, url4, _ = _start_server(tmp_path, repo4, _StubHostExecutor("fail"))
        try:
            code, data = _http_json(f"{url4}/api/tasks/{repo4.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
            assert code == 200 and data["status"] == "ok"
        finally:
            _stop_server(server4, thread4)


def test_vii_main_tree_flow_injected_src_change_blocks_before_write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo, _, _ = _setup_repo(tmp_path, name="MainTreeInj", use_worktree=False)
    write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
    server, thread, url, _ = _start_server(tmp_path, repo, _StubHostExecutor("pass"))
    try:
        code_r, _ = _http_json(f"{url}/api/merge-gate/{repo.name}/TST-001/run", method="POST", body={})
        assert code_r == 202 and server.merge_gate.wait_idle(10.0)

        real_rebase = main_tree_flow.run_rebase_step

        def _inject(tree: Path, base: str, branch: str | None, ticket: str) -> float:
            (tree / "src" / "sneaky.py").write_text("S = 1\n", encoding="utf-8")
            _git(tree, "add", "src/sneaky.py")
            _git(tree, "commit", "-m", "feat: sneaky\n\nRefs: TST-001")
            return real_rebase(tree, base, branch, ticket)

        monkeypatch.setattr(main_tree_flow, "run_rebase_step", _inject)
        code, data = _http_json(f"{url}/api/tasks/{repo.name}/TST-001/signoff", method="POST", body=SIGNOFF_BODY)
        assert code == 409 and data["reason"] == REASON_MISSING
        assert "zmiana testowa" not in (repo / "docs" / "tasks" / "TST-001.md").read_text(encoding="utf-8")
    finally:
        _stop_server(server, thread)
