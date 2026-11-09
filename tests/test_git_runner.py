"""Testy `src/git_runner.py` (AGP-056) na prawdziwym gicie w `tmp_path`.

Wyrocznia: płot AGP-056, punkty (a)–(d):
- (a) `run_git_read` przekazuje `GIT_OPTIONAL_LOCKS=0` — `git status` nie przepisuje indeksu;
- (b) `run_git_write` przy chwilowym `index.lock` kończy się sukcesem po ponowieniu;
- (c) przy stałym `index.lock` rzuca `GitLockedError` (`git_locked`) z treścią gita, a blokada nadal istnieje;
- (d) dwa wątki zapisujące w jedno repozytorium nie wchodzą na siebie.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import pytest

import src.git_runner as git_runner
from src.git_runner import (
    GIT_LOCKED_REASON,
    GitLockedError,
    SignoffError,
    read_global_git_identity,
    run_git_read,
    run_git_write,
    validate_git_identity,
)

MAX_TOTAL_WAIT_S = 5.0  # płot AGP-056: ponawianie ≤ 5 s łącznie


def _virtual_sleep(monkeypatch: pytest.MonkeyPatch, on_sleep: Callable[[int], None] | None = None) -> list[float]:
    """Wirtualny zegar ponowień: zapisuje odstępy, nie czeka; `on_sleep(n)` symuluje zdarzenie w trakcie czekania."""
    waited: list[float] = []

    def fake_sleep(delay: float) -> None:
        waited.append(delay)
        if on_sleep is not None:
            on_sleep(len(waited))

    monkeypatch.setattr(git_runner, "_sleep", fake_sleep)
    return waited


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    for key, value in (("user.name", "Tester"), ("user.email", "tester@example.com"), ("commit.gpgsign", "false"), ("core.hooksPath", "no-hooks")):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    (path / "a.txt").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(path), "add", "a.txt"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)
    return path


def _index_digest(repo: Path) -> str:
    return hashlib.sha256((repo / ".git" / "index").read_bytes()).hexdigest()


def _touch_future(path: Path, offset_s: int) -> None:
    stamp = time.time() + offset_s
    os.utime(path, (stamp, stamp))


# (a) GIT_OPTIONAL_LOCKS=0: `git status` po zmianie mtime nie odświeża indeksu (zwykły status — odświeża)
def test_a_run_git_read_sets_optional_locks_and_skips_index_refresh(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "r")
    _touch_future(repo / "a.txt", 3600)
    before = _index_digest(repo)
    res = run_git_read(repo, ["status", "--porcelain"])
    assert res.returncode == 0 and res.stdout.strip() == ""
    assert _index_digest(repo) == before, "run_git_read nie może zapisywać indeksu (GIT_OPTIONAL_LOCKS=0)"

    # Kontrola wyroczni: bez GIT_OPTIONAL_LOCKS ten sam status przepisuje indeks
    _touch_future(repo / "a.txt", 7200)
    subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], check=True, capture_output=True)
    assert _index_digest(repo) != before


def test_a_run_git_read_passes_env_variable(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "r")
    captured: dict[str, str] = {}
    real_run = subprocess.run

    def spy(cmd, **kwargs):  # type: ignore[no-untyped-def]
        captured.update(kwargs.get("env") or {})
        return real_run(cmd, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(git_runner.subprocess, "run", spy)
        run_git_read(repo, ["status"], extra_env={"GIT_OPTIONAL_LOCKS": "1"})
    assert captured.get("GIT_OPTIONAL_LOCKS") == "0", "extra_env nie może nadpisać GIT_OPTIONAL_LOCKS=0"


# (b) chwilowy index.lock (test usuwa go w trakcie drugiego odstępu) ⇒ commit przechodzi po ponowieniu
def test_b_run_git_write_retries_until_lock_released(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init_repo(tmp_path / "r")
    lock = repo / ".git" / "index.lock"
    lock.write_text("", encoding="utf-8")

    def release_on_second_wait(n: int) -> None:
        if n == 2:
            lock.unlink()

    waited = _virtual_sleep(monkeypatch, release_on_second_wait)
    res = run_git_write(repo, ["commit", "--allow-empty", "-q", "-m", "po blokadzie"])
    assert res.returncode == 0, res.stderr
    assert waited == list(git_runner.LOCK_RETRY_DELAYS_S[:2])
    log = run_git_read(repo, ["log", "-1", "--pretty=%s"]).stdout.strip()
    assert log == "po blokadzie"


# (c) stały index.lock ⇒ GitLockedError(git_locked) z treścią gita, blokada nietknięta
def test_c_run_git_write_raises_git_locked_and_keeps_lock(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init_repo(tmp_path / "r")
    waited = _virtual_sleep(monkeypatch)
    lock = repo / ".git" / "index.lock"
    lock.write_text("cudzy proces", encoding="utf-8")
    calls: list[list[str]] = []
    real_run = git_runner.subprocess.run

    def counting(cmd, **kwargs):  # type: ignore[no-untyped-def]
        calls.append(list(cmd))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(git_runner.subprocess, "run", counting)
    with pytest.raises(GitLockedError) as exc_info:
        run_git_write(repo, ["commit", "--allow-empty", "-q", "-m", "nie przejdzie"])
    err = exc_info.value
    assert isinstance(err, SignoffError) and err.reason == GIT_LOCKED_REASON == "git_locked"
    assert "index.lock" in err.git_text and "index.lock" in str(err)
    assert lock.read_text(encoding="utf-8") == "cudzy proces", "git_runner nigdy nie usuwa index.lock"
    assert len(calls) == 5, "5 prób zapisu wg płotu AGP-056"
    assert waited == sorted(waited) and len(set(waited)) == len(waited), "odstęp rośnie z każdą próbą"
    assert sum(waited) <= MAX_TOTAL_WAIT_S


def test_c_non_lock_failure_is_returned_without_retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init_repo(tmp_path / "r")
    waited = _virtual_sleep(monkeypatch)
    res = run_git_write(repo, ["checkout", "nie-ma-takiej-galezi"])
    assert res.returncode != 0 and "nie-ma-takiej-galezi" in res.stderr
    assert waited == [], "błąd inny niż blokada nie jest ponawiany"


# (d) dwa wątki zapisujące: jedna kolejka, brak nakładania się wywołań i brak index.lock z własnego procesu
def test_d_two_writer_threads_are_serialized(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _init_repo(tmp_path / "r")
    monkeypatch.setattr(git_runner, "LOCK_RETRY_DELAYS_S", ())
    in_flight = 0
    max_in_flight = 0
    order: list[str] = []
    guard = threading.Lock()
    real_run = git_runner.subprocess.run

    def tracking(cmd, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal in_flight, max_in_flight
        with guard:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        try:
            return real_run(cmd, **kwargs)
        finally:
            with guard:
                in_flight -= 1
                order.append(cmd[-1])

    monkeypatch.setattr(git_runner.subprocess, "run", tracking)
    errors: list[BaseException] = []

    def writer(name: str) -> None:
        try:
            for i in range(8):
                (repo / f"{name}.txt").write_text(f"{i}\n", encoding="utf-8")
                res_add = run_git_write(repo, ["add", f"{name}.txt"])
                res_commit = run_git_write(repo, ["commit", "-q", "--allow-empty", "-m", f"{name}-{i}"])
                assert res_add.returncode == 0 and res_commit.returncode == 0, res_add.stderr + res_commit.stderr
        except BaseException as exc:  # noqa: BLE001  błąd wątku przekazany do asercji testu
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in ("w1", "w2")]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors, errors
    assert len(order) == 32, "2 wątki × 8 × (add + commit)"
    assert max_in_flight == 1, "zapisy w jedno repozytorium muszą iść jedną kolejką"
    assert not (repo / ".git" / "index.lock").exists()
    subjects = run_git_read(repo, ["log", "--pretty=%s"]).stdout.split()
    assert sorted(s for s in subjects if s != "init") == sorted(f"{n}-{i}" for n in ("w1", "w2") for i in range(8))


def test_d_worktree_shares_queue_with_main_repo(tmp_path: Path) -> None:
    repo = _init_repo(tmp_path / "r")
    wt = tmp_path / "wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "-b", "feat/X-1", str(wt)], check=True)
    assert git_runner._queue_key(wt) == git_runner._queue_key(repo)


def test_identity_read_and_validation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_CONFIG_GLOBAL", raising=False)
    assert read_global_git_identity(tmp_path) == {"git_user_name": None, "git_user_email": None}
    subprocess.run(["git", "config", "--global", "user.name", "Jan Testowy"], check=True)
    assert read_global_git_identity(tmp_path) == {"git_user_name": "Jan Testowy", "git_user_email": None}

    assert validate_git_identity({"git_user_name": "Jan", "git_user_email": "jan@example.com"}) is None
    assert validate_git_identity({"git_user_email": ""}) is None
    assert validate_git_identity({"git_user_email": "bez-malpy"}) is not None
    assert validate_git_identity({"git_user_name": "a\nb"}) is not None
    assert validate_git_identity({"git_user_name": 5}) is not None
    assert validate_git_identity({"git_user_name": "x" * 201}) is not None



def _no_identity_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "home-noid"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL", "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "EMAIL", "GIT_CONFIG_GLOBAL"):
        monkeypatch.delenv(var, raising=False)


# (D3) ensure_repo_git_identity: wyrocznią jest `git var` (ta sama reguła co commit/rebase)
def test_ensure_repo_git_identity_matches_git_var(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.git_runner import GIT_IDENTITY_MISSING_REASON, ensure_repo_git_identity

    repo = _init_repo(tmp_path / "r")
    _no_identity_env(tmp_path, monkeypatch)
    ensure_repo_git_identity(repo)  # tożsamość w konfiguracji repozytorium wystarcza

    subprocess.run(["git", "-C", str(repo), "config", "--unset", "user.email"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.useConfigOnly", "true"], check=True)
    with pytest.raises(SignoffError) as exc_info:
        ensure_repo_git_identity(repo)
    assert exc_info.value.reason == GIT_IDENTITY_MISSING_REASON == "git_identity_missing"
    assert "(user.email)" in str(exc_info.value)
    commit = subprocess.run(["git", "-C", str(repo), "commit", "--allow-empty", "-m", "x"], capture_output=True, text=True)
    assert commit.returncode != 0, "kontrola wyroczni: git commit też odmawia"


# (C) apply_global_git_identity: tylko niepusta wartość i tylko przy różnicy
def test_apply_global_git_identity_only_non_empty_and_different(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.git_runner import apply_global_git_identity

    _no_identity_env(tmp_path, monkeypatch)
    first = apply_global_git_identity(tmp_path, {"git_user_name": "Jan Kowalski", "git_user_email": ""})
    assert first["applied"] is True and first["changed"] == ["user.name"]
    assert first["git_identity"] == {"git_user_name": "Jan Kowalski", "git_user_email": None}

    again = apply_global_git_identity(tmp_path, {"git_user_name": " Jan Kowalski ", "git_user_email": None})
    assert again["changed"] == [], "ta sama wartość ⇒ bez zapisu .gitconfig"
