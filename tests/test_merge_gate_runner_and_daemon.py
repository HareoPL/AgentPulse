"""Testy wykonawcy bramek, przebiegu w klonie, demona i blokady odbioru (AGP-111, pkt 4, 6, 9(iii)–(vi)).

Wyrocznia: specyfikacja `docs/tasks/AGP-111.md` (D-20, D1–D6, pkt 2, 4, 6, 9(iii)–(vi)).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from src.adapters.gate_runner import ENV_WHITELIST, HostGateExecutor, build_gate_env
from src.adapters.merge_gate_store import MergeGateStore, RunStartSpec, write_repo_mode
from src.api.merge_gate.service import MergeGateService, set_merge_gate_service
from src.daemon import TaskDaemon, save_daemon_control
from src.domain.merge_gate import (
    MODE_BLOCK,
    MODE_OFF,
    MODE_WARN,
    SUMMARY_ENV_UNAVAILABLE,
    SUMMARY_MAIN_REWRITTEN,
    SUMMARY_REBASE_CONFLICT,
    VERDICT_FAIL,
    VERDICT_PASS,
)
from src.ports.merge_gate import GateEnv, GateResult, GateSpec


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _init_repo(tmp_path: Path, name: str = "DemoRepo", ticket: str = "TST-001") -> Path:
    repo = tmp_path / name
    repo.mkdir(parents=True)
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "user.email", "test@example.com")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("VALUE = 1\n", encoding="utf-8")
    (repo / "docs" / "tasks").mkdir(parents=True)
    (repo / "docs" / "plans").mkdir(parents=True)
    (repo / "docs" / "plans" / "backlog.md").write_text(
        f"| `{ticket}` | Test | `src/app.py` | **ZAPLANOWANY** |\n", encoding="utf-8",
    )
    (repo / "docs" / "tasks" / f"{ticket}.md").write_text(
        f"# {ticket} — Test\n\n> **Rola:** python-backend-developer ➔ contract-fence-reviewer\n\n"
        f"## Dozwolone ścieżki\n- `src/app\\.py`\n\n## Odbiór (po zmianie, pisze człowiek)\n- zmieniono:\n",
        encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", f"docs(tasks): init {ticket}\n\nRefs: TST-001")
    return repo


def _make_task_branch(repo: Path, ticket: str = "TST-001", refs: str | None = None, file_rel: str = "src/app.py", content: str = "VALUE = 2\n") -> str:
    branch = f"feat/{ticket}-zmiana"
    _git(repo, "checkout", "-b", branch)
    target = repo / file_rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _git(repo, "add", file_rel)
    ref_line = f"\n\nRefs: {refs or ticket}" if refs != "" else ""
    _git(repo, "commit", "-m", f"feat(app): zmiana {ticket}{ref_line}")
    _git(repo, "checkout", "main")
    return branch


class _StubExecutor:
    env: GateEnv = "host"

    def __init__(self, handler: Any = None) -> None:
        self.calls: list[GateSpec] = []
        self._handler = handler
        self.cancelled = False

    def reset_cancel(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True

    def run(self, spec: GateSpec, worktree: Path, sha: str) -> GateResult:
        self.calls.append(spec)
        if self._handler is not None:
            return self._handler(spec, worktree, sha)
        return GateResult(spec.id, sha, "pass", 0, 5, "OK")


class _StaticListSource:
    def __init__(self, specs: list[GateSpec]) -> None:
        self._specs = specs

    def gates_for(self, repo_path: Path, ticket: str) -> list[GateSpec]:
        return list(self._specs)


# --- (iii) @refs i @main-drift na prawdziwym gicie ---

def test_iii_refs_foreign_ticket_fails_and_skips_tests(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _make_task_branch(repo, ticket="TST-001", refs="TST-999")
    write_repo_mode(repo.name, MODE_WARN, tmp_path)
    stub = _StubExecutor()
    svc = MergeGateService(
        store=MergeGateStore(tmp_path / "db.sqlite"),
        repo_root=tmp_path,
        executors={"host": stub},
        tmp_root=tmp_path / "gates-tmp",
    )
    try:
        code, _ = svc.request_run(repo, "TST-001")
        assert code == 202 and svc.wait_idle(10.0)
        st = svc.get_status(repo, "TST-001")
        assert st["verdict"] == VERDICT_FAIL
        by_id = {g["gate_id"]: g for g in st["gates"]}
        assert by_id["refs"]["status"] == "fail"
        assert "tests" not in by_id
        assert all(c.id != "tests" for c in stub.calls)
    finally:
        svc.stop()


def test_iii_main_drift_anchor_no_move_on_fail_and_main_rewritten(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _make_task_branch(repo, ticket="TST-001")
    write_repo_mode(repo.name, MODE_WARN, tmp_path)
    store = MergeGateStore(tmp_path / "db.sqlite")
    stub = _StubExecutor()
    svc = MergeGateService(store=store, repo_root=tmp_path, executors={"host": stub}, tmp_root=tmp_path / "gates-tmp")
    try:
        # 1. Pierwszy przebieg zapisuje punkt odniesienia i przechodzi
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(10.0)
        anchor1 = store.get_main_anchor(repo.name)
        assert anchor1 == _git(repo, "rev-parse", "main")
        assert svc.get_status(repo, "TST-001")["verdict"] == VERDICT_PASS

        # 2. Commit kodu na main bez odbioru ⇒ czerwony i punkt odniesienia NIE przesuwa się
        (repo / "src" / "other.py").write_text("X = 1\n", encoding="utf-8")
        _git(repo, "add", "src/other.py")
        _git(repo, "commit", "-m", "feat(other): bez odbioru\n\nRefs: TST-002")
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(10.0)
        st_fail = svc.get_status(repo, "TST-001")
        assert st_fail["verdict"] == VERDICT_FAIL
        assert {g["gate_id"]: g["status"] for g in st_fail["gates"]}["main-drift"] == "fail"
        assert store.get_main_anchor(repo.name) == anchor1

        # 3. Późniejszy commit odbioru tego ticketu na main ⇒ zielony i punkt odniesienia przesuwa się
        (repo / "docs" / "tasks" / "TST-002.md").write_text("# TST-002\n", encoding="utf-8")
        _git(repo, "add", "docs/tasks/TST-002.md")
        _git(repo, "commit", "-m", "docs(tasks): odbior\n\nRefs: TST-002\nWyrocznia: odbior wlasciciela")
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(10.0)
        assert svc.get_status(repo, "TST-001")["verdict"] == VERDICT_PASS
        anchor2 = store.get_main_anchor(repo.name)
        assert anchor2 == _git(repo, "rev-parse", "main") and anchor2 != anchor1

        # 4. Przepisany main (anchor2 nie jest przodkiem) ⇒ main_rewritten
        _git(repo, "reset", "--hard", "HEAD~2")
        (repo / "docs" / "plans" / "note.md").write_text("rewrite\n", encoding="utf-8")
        _git(repo, "add", "docs/plans/note.md")
        _git(repo, "commit", "-m", "docs: rewritten main\n\nRefs: TST-001")
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(10.0)
        st_rew = svc.get_status(repo, "TST-001")
        assert st_rew["verdict"] == VERDICT_FAIL
        drift = next(g for g in st_rew["gates"] if g["gate_id"] == "main-drift")
        assert drift["status"] == "fail" and drift["summary"] == SUMMARY_MAIN_REWRITTEN
    finally:
        svc.stop()


# --- (iv) range używa hooków z main ---

def test_iv_range_uses_main_hooks_rejects_tampered_branch_hook_and_widened_fence(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    hooks = repo / "scripts" / "hooks"
    hooks.mkdir(parents=True)
    # Hook na main sprawdza, czy gałąź nie poszerza własnego płotu ani nie zmienia scripts/hooks/
    (hooks / "commit-msg").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "CHANGED=$(git diff --name-only \"$1\" \"$2\")\n"
        "if echo \"$CHANGED\" | grep -qE '^(docs/tasks/TST-001\\.md|scripts/hooks/)'; then\n"
        "  echo 'BLOKADA Z MAIN: zmieniono plot lub hooki' >&2\n"
        "  exit 1\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    (hooks / "check-range.sh").write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "test \"${SELFTEST_NO_DOCKER:-0}\" = \"1\"\n"
        "test ! -f scripts/hooks/branch_only.sh\n"
        "bash scripts/hooks/commit-msg \"$1\" \"$2\"\n",
        encoding="utf-8",
    )
    _git(repo, "add", "scripts/hooks")
    _git(repo, "commit", "-m", "chore: hooks on main\n\nRefs: TST-001")

    # Gałąź podmienia commit-msg na zawsze zielony, dokłada plik w scripts/hooks/ i poszerza własny płot!
    _git(repo, "checkout", "-b", "feat/TST-001-tamper")
    (hooks / "commit-msg").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (hooks / "branch_only.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (repo / "docs" / "tasks" / "TST-001.md").write_text(
        "# TST-001\n\n## Dozwolone ścieżki\n- `.*`\n", encoding="utf-8",
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat: tamper hooks and fence\n\nRefs: TST-001")
    _git(repo, "checkout", "main")

    write_repo_mode(repo.name, MODE_WARN, tmp_path)
    gates = _StaticListSource([
        GateSpec(id="range", env="host", command=("bash", "scripts/hooks/check-range.sh", "<main>", "HEAD"), timeout_s=30),
    ])
    svc = MergeGateService(
        store=MergeGateStore(tmp_path / "db.sqlite"),
        repo_root=tmp_path,
        gate_list_source=gates,
        executors={"host": HostGateExecutor()},
        tmp_root=tmp_path / "gates-tmp",
    )
    try:
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(15.0)
        st = svc.get_status(repo, "TST-001")
        assert st["verdict"] == VERDICT_FAIL
        assert st["gates"][0]["gate_id"] == "range" and st["gates"][0]["status"] == "fail"
        assert "BLOKADA Z MAIN" in st["gates"][0]["log_tail"]
    finally:
        svc.stop()


# --- (v) wykonawca: biała lista env, timeout ubija potomka, sprzątanie katalogu ---

def test_v_executor_env_whitelist_timeout_kills_child_and_cleans_workdir(tmp_path: Path) -> None:
    fake_source = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "TZ": "UTC",
        "PLAYWRIGHT_BROWSERS_PATH": "/ms-playwright",
        "AGENTPULSE_PROFILES": "gui-test",
        "PYTHONPATH": "/app",
        "SECOND_BRAIN_DIR": "/workspace/secound-brain",
        "SECRET_TOKEN": "should-not-leak",
    }
    home_dir = tmp_path / "empty-home"
    home_dir.mkdir()
    built = build_gate_env(home_dir, source_env=fake_source)
    assert set(built) == set(ENV_WHITELIST) | {"HOME"}
    assert "PYTHONPATH" not in built and "SECOND_BRAIN_DIR" not in built and "SECRET_TOKEN" not in built
    assert built["HOME"] == str(home_dir)

    executor = HostGateExecutor(source_env=fake_source)
    env_spec = GateSpec(
        id="env-check", env="host",
        command=(sys.executable, "-c", "import json, os; print(json.dumps(sorted(os.environ.keys())))"),
        timeout_s=10,
    )
    res_env = executor.run(env_spec, tmp_path, "a" * 40, home_dir=home_dir)
    assert res_env.status == "pass"
    seen_keys = set(json.loads(res_env.log_tail.strip()))
    assert "PYTHONPATH" not in seen_keys and "SECOND_BRAIN_DIR" not in seen_keys and "SECRET_TOKEN" not in seen_keys
    assert "HOME" in seen_keys and "PATH" in seen_keys

    # Limit czasu zabija również proces potomny w tej samej grupie
    pid_file = tmp_path / "child.pid"
    spawn_script = (
        f"import subprocess, sys, time; "
        f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        f"open({str(pid_file)!r}, 'w').write(str(p.pid)); "
        f"time.sleep(60)"
    )
    res_to = executor.run(GateSpec(id="slow", env="host", command=(sys.executable, "-c", spawn_script), timeout_s=1), tmp_path, "a" * 40)
    assert res_to.status == "error" and "limit czasu" in res_to.summary.lower()
    child_pid = int(pid_file.read_text(encoding="utf-8").strip())
    deadline = time.monotonic() + 3.0
    alive = True
    while time.monotonic() < deadline:
        try:
            os.kill(child_pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            alive = False
            break
    assert alive is False, f"Proces potomny {child_pid} przeżył timeout wykonawcy"


def test_v_workdir_cleaned_on_success_error_and_exception(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _make_task_branch(repo, ticket="TST-001")
    write_repo_mode(repo.name, MODE_WARN, tmp_path)
    tmp_root = tmp_path / "gates-tmp"

    for mode_case in ("pass", "fail", "exception"):
        def _handler(spec: GateSpec, _wt: Path, sha: str, _case: str = mode_case) -> GateResult:
            if _case == "exception":
                raise RuntimeError("boom")
            return GateResult(spec.id, sha, "pass" if _case == "pass" else "fail", 0 if _case == "pass" else 1, 1, _case)

        svc = MergeGateService(
            store=MergeGateStore(tmp_path / f"db-{mode_case}.sqlite"),
            repo_root=tmp_path,
            executors={"host": _StubExecutor(_handler)},
            tmp_root=tmp_root,
        )
        try:
            svc.request_run(repo, "TST-001")
            assert svc.wait_idle(10.0)
        finally:
            svc.stop()
        assert list(tmp_root.glob("*")) == [], f"Katalog przebiegu został po przypadku {mode_case}"


# --- (vi) demon, kolejka, przerwanie przy nowym SHA, odtworzenie po restarcie, lab unavailable ---

def test_vi_daemon_poll_rules_cancel_on_new_sha_and_restart_recovery(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _make_task_branch(repo, ticket="TST-001")
    db_path = tmp_path / "agentpulse.db"
    tmp_root = tmp_path / "gates-tmp"

    ready_with_qa = [{"ticket": "TST-001", "status": "READY_FOR_REVIEW", "verifier_role": "contract-fence-reviewer"}]
    ready_no_qa = [{"ticket": "TST-001", "status": "READY_FOR_REVIEW", "verifier_role": None}]
    in_progress = [{"ticket": "TST-001", "status": "IN_PROGRESS", "verifier_role": "contract-fence-reviewer"}]

    # 1. Tryb off / allow_auto=False / brak recenzenta / przed READY_FOR_REVIEW ⇒ brak startu
    stub = _StubExecutor()
    svc = MergeGateService(store=MergeGateStore(db_path), repo_root=tmp_path, executors={"host": stub}, tmp_root=tmp_root)
    try:
        assert svc.poll(repo, ready_with_qa, allow_auto=True) == []  # tryb off
        write_repo_mode(repo.name, MODE_WARN, tmp_path)
        assert svc.poll(repo, ready_with_qa, allow_auto=False) == []
        assert svc.poll(repo, ready_no_qa, allow_auto=True) == []
        assert svc.poll(repo, in_progress, allow_auto=True) == []

        # 2. Czerwony wynik aktualny nie startuje ponownie; po nowym commicie (stale) startuje
        fail_stub = _StubExecutor(lambda s, _w, sha: GateResult(s.id, sha, "fail", 1, 1, "red"))
        svc._executors["host"] = fail_stub
        assert svc.poll(repo, ready_with_qa, allow_auto=True) == ["TST-001"]
        assert svc.wait_idle(10.0)
        assert svc.poll(repo, ready_with_qa, allow_auto=True) == []  # aktualny fail nie startuje

        # Zmiana src/ na main unieważnia fail (stale) ⇒ startuje ponownie
        (repo / "src" / "new.py").write_text("Z = 1\n", encoding="utf-8")
        _git(repo, "add", "src/new.py")
        _git(repo, "commit", "-m", "feat: new\n\nRefs: TST-009\nWyrocznia: odbior wlasciciela")
        assert svc.poll(repo, ready_with_qa, allow_auto=True) == ["TST-001"]
        assert svc.wait_idle(10.0)
    finally:
        svc.stop()

    # 3. Nowe SHA przerywa trwający przebieg
    started_ev = threading.Event()
    release_ev = threading.Event()

    def _blocking_handler(spec: GateSpec, _w: Path, sha: str) -> GateResult:
        started_ev.set()
        release_ev.wait(timeout=3.0)
        return GateResult(spec.id, sha, "pass", 0, 1, "OK")

    block_stub = _StubExecutor(_blocking_handler)
    svc2 = MergeGateService(store=MergeGateStore(db_path), repo_root=tmp_path, executors={"host": block_stub}, tmp_root=tmp_root)
    try:
        svc2.request_run(repo, "TST-001")
        assert started_ev.wait(timeout=5.0)
        _git(repo, "checkout", "feat/TST-001-zmiana")
        (repo / "src" / "app.py").write_text("VALUE = 3\n", encoding="utf-8")
        _git(repo, "add", "src/app.py")
        _git(repo, "commit", "-m", "feat(app): new sha\n\nRefs: TST-001")
        _git(repo, "checkout", "main")
        svc2.poll(repo, ready_with_qa, allow_auto=True)
        assert block_stub.cancelled is True
        release_ev.set()
        assert svc2.wait_idle(10.0)
    finally:
        release_ev.set()
        svc2.stop()

    # 4. Przerwany przebieg (running + katalog pod tmp_root) usuwany przy utworzeniu nowego serwisu
    orphan_dir = tmp_root / "DemoRepo-deadbeef"
    orphan_dir.mkdir(parents=True)
    (orphan_dir / "marker").write_text("x", encoding="utf-8")
    unrelated_dir = tmp_root / "other-server-run"
    unrelated_dir.mkdir(parents=True)
    store_re = MergeGateStore(db_path)
    store_re.create_or_replace_run(RunStartSpec(
        repo=repo.name, ticket="TST-001", sha=_git(repo, "rev-parse", "feat/TST-001-zmiana"),
        status="running", main_sha=_git(repo, "rev-parse", "main"),
        main_filtered_hash="mh", fence_hash="fh", now=100.0, work_dir=str(orphan_dir), started_at=100.0,
    ))
    svc3 = MergeGateService(store=store_re, repo_root=tmp_path, executors={"host": _StubExecutor()}, tmp_root=tmp_root)
    try:
        assert not orphan_dir.exists()
        assert unrelated_dir.exists()  # tylko katalogi zapisane w bazie tego serwera!
        assert svc3.poll(repo, ready_with_qa, allow_auto=True) == ["TST-001"]
        assert svc3.wait_idle(10.0)
        assert svc3.get_status(repo, "TST-001")["verdict"] == VERDICT_PASS
    finally:
        svc3.stop()


def test_i_and_vi_lab_gate_unavailable_and_daemon_exception_resilience(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    repo = _init_repo(tmp_path)
    _make_task_branch(repo, ticket="TST-001")
    write_repo_mode(repo.name, MODE_WARN, tmp_path)
    lab_source = _StaticListSource([GateSpec(id="hil", env="lab", command=("make", "hil"), required=True)])
    svc = MergeGateService(
        store=MergeGateStore(tmp_path / "db.sqlite"),
        repo_root=tmp_path,
        gate_list_source=lab_source,
        executors={"host": _StubExecutor()},
        tmp_root=tmp_path / "gates-tmp",
    )
    try:
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(10.0)
        st = svc.get_status(repo, "TST-001")
        assert st["verdict"] == VERDICT_FAIL
        assert st["gates"][0]["status"] == "unavailable"
        assert st["gates"][0]["summary"] == SUMMARY_ENV_UNAVAILABLE
    finally:
        svc.stop()

    # Wyjątek w merge_gate.poll nie przerywa cyklu TaskDaemon
    class _BrokenGate:
        def poll(self, *a: Any, **k: Any) -> None:
            raise RuntimeError("gate crash")

    ctrl = tmp_path / "daemon_control.json"
    save_daemon_control({"mode": "manual", "global_pause": False, "repositories": {repo.name: {"enabled": True}}}, ctrl)
    daemon = TaskDaemon(target_repos=[repo], control_file=ctrl, dry_run=True, merge_gate=_BrokenGate())
    with caplog.at_level("WARNING"):
        status = daemon.tick()
    assert status["last_tick"] is not None
    assert any("bramki scalenia" in r.message for r in caplog.records)


def test_rebase_conflict_sets_error_summary(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path)
    _make_task_branch(repo, ticket="TST-001", content="VALUE = 2\n")
    (repo / "src" / "app.py").write_text("VALUE = 999\n", encoding="utf-8")
    _git(repo, "add", "src/app.py")
    _git(repo, "commit", "-m", "feat: conflict on main\n\nRefs: TST-002\nWyrocznia: odbior wlasciciela")

    write_repo_mode(repo.name, MODE_BLOCK, tmp_path)
    svc = MergeGateService(
        store=MergeGateStore(tmp_path / "db.sqlite"),
        repo_root=tmp_path,
        executors={"host": _StubExecutor()},
        tmp_root=tmp_path / "gates-tmp",
    )
    set_merge_gate_service(svc)
    try:
        svc.request_run(repo, "TST-001")
        assert svc.wait_idle(10.0)
        st = svc.get_status(repo, "TST-001")
        assert st["verdict"] == VERDICT_FAIL
        assert st["summary"] == SUMMARY_REBASE_CONFLICT
        assert st["tree_hash"] is None
    finally:
        svc.stop()
