"""Wykonawca bramek w środowisku `host` i klonowanie repozytorium do katalogu przebiegu (AGP-111, D-20).

Warstwa `adapters`: nie importuje `src.domain.*` ani `src.api.*`. Uruchamia polecenia
z białą listą zmiennych środowiskowych, `nice -n 10` i własną grupą procesów; po limicie
czasu lub anulowaniu kończy całą grupę (`SIGTERM` → `SIGKILL`).
"""
from __future__ import annotations

import importlib.util
import logging
import os
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from pathlib import Path

from src.adapters.git.integration import rebase_onto_base
from src.git_runner import git_output, run_git_read, run_git_write
from src.ports.merge_gate import MAX_LOG_TAIL_BYTES, GateEnv, GateResult, GateSpec

logger = logging.getLogger("agentpulse.gate_runner")

GATES_TMP_ROOT = Path("/tmp/agentpulse-gates")
ENV_WHITELIST: tuple[str, ...] = (
    "PATH", "LANG", "LC_ALL", "TZ", "PLAYWRIGHT_BROWSERS_PATH", "AGENTPULSE_PROFILES",
)
_KILL_GRACE_S = 2.0


def has_pytest_xdist() -> bool:
    """True, gdy w środowisku bieżącego interpretera zainstalowany jest `pytest-xdist`."""
    return importlib.util.find_spec("xdist") is not None


def _truncate_tail(text: str, max_bytes: int = MAX_LOG_TAIL_BYTES) -> str:
    raw = text.encode("utf-8", errors="replace")
    return text if len(raw) <= max_bytes else raw[-max_bytes:].decode("utf-8", errors="ignore")


def build_gate_env(
    home_dir: Path,
    source_env: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Buduje czyste środowisko procesu wyłącznie z białej listy i pustego `HOME`."""
    src = os.environ if source_env is None else source_env
    env = {key: str(src[key]) for key in ENV_WHITELIST if key in src}
    env["HOME"] = str(home_dir)
    if extra_env:
        for key, value in extra_env.items():
            env[str(key)] = str(value)
    return env


def collect_tool_versions() -> dict[str, str]:
    """Zbiera lekkie wersje narzędzi uruchomieniowych (Python, git, xdist)."""
    versions: dict[str, str] = {"python": sys.version.split()[0], "xdist": "installed" if has_pytest_xdist() else "absent"}
    try:
        res = subprocess.run(["git", "--version"], capture_output=True, text=True, timeout=5, check=False)
        if res.returncode == 0:
            versions["git"] = res.stdout.strip()
    except OSError:
        pass
    return versions


def make_run_work_dir(repo_name: str, tmp_root: Path = GATES_TMP_ROOT) -> Path:
    """Tworzy katalog `/tmp/agentpulse-gates/<repo>-<8 hex>` z pustym katalogiem `home`."""
    safe = "".join(ch if (ch.isalnum() or ch in "-_.") else "_" for ch in repo_name) or "repo"
    work_dir = tmp_root / f"{safe}-{secrets.token_hex(4)}"
    (work_dir / "home").mkdir(parents=True, exist_ok=True)
    return work_dir


def cleanup_work_dir(work_dir: Path | str | None, *, allowed_root: Path = GATES_TMP_ROOT) -> None:
    """Usuwa katalog przebiegu; gdy podano `allowed_root`, usuwa wyłącznie ścieżki pod nim."""
    if not work_dir:
        return
    target = Path(work_dir)
    try:
        resolved = target.resolve()
        root_resolved = allowed_root.resolve()
        if resolved != root_resolved and root_resolved not in resolved.parents:
            logger.warning("Bramka scalenia: pominięto usunięcie ścieżki spoza %s: %s", root_resolved, resolved)
            return
    except OSError:
        return
    shutil.rmtree(target, ignore_errors=True)


def _ensure_clone_identity(source_repo: Path, clone_repo: Path) -> None:
    for key, default in (("user.name", "AgentPulse Gate"), ("user.email", "gate@agentpulse.local")):
        val = (run_git_read(source_repo, ["config", key]).stdout or "").strip() or default
        run_git_write(clone_repo, ["config", key, val])


def clone_and_rebase(
    source_repo: Path,
    work_dir: Path,
    *,
    base_branch: str,
    main_sha: str,
    task_branch: str,
    branch_sha: str,
    ticket: str,
) -> Path:
    """Klonuje repozytorium (`--no-hardlinks`), ustawia `base_branch` na `main_sha` i robi `rebase_onto_base`."""
    clone_repo = work_dir / "repo"
    res = subprocess.run(
        ["git", "clone", "--no-hardlinks", "--quiet", str(source_repo), str(clone_repo)],
        capture_output=True, text=True, timeout=180, check=False,
    )
    if res.returncode != 0:
        raise RuntimeError(f"git clone nie powiódł się: {(res.stderr or res.stdout).strip()}")

    # Pobierz dokładnie wskazane SHA z repozytorium źródłowego (na wypadek gdy nie jest na domyślnej gałęzi klonu).
    for sha in {main_sha, branch_sha}:
        if run_git_read(clone_repo, ["cat-file", "-e", f"{sha}^{{commit}}"]).returncode != 0:
            run_git_write(clone_repo, ["fetch", "--quiet", str(source_repo), sha])

    res_co = run_git_write(clone_repo, ["checkout", "-B", task_branch, branch_sha])
    if res_co.returncode != 0:
        raise RuntimeError(f"Nie przełączono klonu na {task_branch}: {git_output(res_co)}")
    res_base = run_git_write(clone_repo, ["branch", "-f", base_branch, main_sha])
    if res_base.returncode != 0:
        raise RuntimeError(f"Nie ustawiono gałęzi bazowej {base_branch}: {git_output(res_base)}")

    _ensure_clone_identity(source_repo, clone_repo)
    rebase_onto_base(repo_path=clone_repo, base_branch=base_branch, task_branch=task_branch, ticket=ticket)
    return clone_repo


def checkout_main_hooks(clone_repo: Path, main_sha: str) -> None:
    """Podmienia cały `scripts/hooks/` w klonie na wersję z `main_sha` (usuwając pliki spoza `main`)."""
    hooks_dir = clone_repo / "scripts" / "hooks"
    if hooks_dir.exists():
        shutil.rmtree(hooks_dir)
    has_hooks = run_git_read(clone_repo, ["ls-tree", "-d", main_sha, "scripts/hooks"]).stdout.strip()
    if has_hooks:
        res = run_git_write(clone_repo, ["checkout", main_sha, "--", "scripts/hooks"])
        if res.returncode != 0:
            raise RuntimeError(f"Nie udało się wczytać scripts/hooks z main: {git_output(res)}")
        run_git_write(clone_repo, ["reset", "-q", "HEAD", "--", "scripts/hooks"])


def restore_branch_tree(clone_repo: Path) -> None:
    """Przywraca czyste drzewo gałęzi w klonie po bramce `range`."""
    run_git_write(clone_repo, ["reset", "--hard", "-q", "HEAD"])
    run_git_write(clone_repo, ["clean", "-fdq"])


def _terminate_process_group(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        pgid = os.getpgid(proc.pid)
        os.killpg(pgid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.terminate()
        except OSError:
            return
    try:
        proc.wait(timeout=_KILL_GRACE_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                proc.kill()
            except OSError:
                pass
        try:
            proc.wait(timeout=_KILL_GRACE_S)
        except subprocess.TimeoutExpired:
            pass


class HostGateExecutor:
    """Wykonawca bramek w środowisku `host` (`nice -n 10`, własna grupa procesów, biała lista env)."""

    env: GateEnv = "host"

    def __init__(self, *, source_env: Mapping[str, str] | None = None) -> None:
        self._source_env = source_env
        self._lock = threading.Lock()
        self._active_proc: subprocess.Popen[str] | None = None
        self._cancelled = False
        self._tool_versions = collect_tool_versions()

    def reset_cancel(self) -> None:
        with self._lock:
            self._cancelled = False

    def cancel(self) -> None:
        """Przerywa bieżący proces bramki i całą jego grupę procesów."""
        with self._lock:
            self._cancelled = True
            proc = self._active_proc
        if proc is not None:
            _terminate_process_group(proc)

    def run(
        self,
        spec: GateSpec,
        worktree: Path,
        sha: str,
        *,
        home_dir: Path | None = None,
        extra_env: Mapping[str, str] | None = None,
    ) -> GateResult:
        t0 = time.monotonic()
        run_home = home_dir if home_dir is not None else (worktree.parent / "home")
        run_home.mkdir(parents=True, exist_ok=True)
        proc_env = build_gate_env(run_home, source_env=self._source_env, extra_env=extra_env)
        cwd = (worktree / spec.cwd).resolve()
        cmd = list(spec.command)
        if shutil.which("nice"):
            cmd = ["nice", "-n", "10", *cmd]

        with self._lock:
            if self._cancelled:
                return GateResult(spec.id, sha, "error", None, 0, "Przerwano przebieg bramki.", "", dict(self._tool_versions))
            try:
                proc = subprocess.Popen(
                    cmd, cwd=str(cwd), env=proc_env,
                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    start_new_session=True,
                )
            except OSError as exc:
                dur = int((time.monotonic() - t0) * 1000)
                return GateResult(spec.id, sha, "error", None, dur, f"Błąd uruchomienia polecenia: {exc}", "", dict(self._tool_versions))
            self._active_proc = proc

        timed_out = False
        output = ""
        try:
            output, _ = proc.communicate(timeout=max(1, int(spec.timeout_s)))
        except subprocess.TimeoutExpired as exc:
            timed_out = True
            _terminate_process_group(proc)
            partial = exc.output
            if isinstance(partial, bytes):
                output = partial.decode("utf-8", errors="replace")
            else:
                output = str(partial or "")
            try:
                rest, _ = proc.communicate(timeout=1.0)
                output += rest or ""
            except Exception:
                pass
        finally:
            with self._lock:
                if self._active_proc is proc:
                    self._active_proc = None

        dur = int((time.monotonic() - t0) * 1000)
        tail = _truncate_tail(output)
        if timed_out:
            return GateResult(spec.id, sha, "error", None, dur, f"Przekroczony limit czasu ({spec.timeout_s} s)", tail, dict(self._tool_versions))
        with self._lock:
            was_cancelled = self._cancelled
        if was_cancelled:
            return GateResult(spec.id, sha, "error", proc.returncode, dur, "Przerwano przebieg bramki.", tail, dict(self._tool_versions))
        code = proc.returncode
        status = "pass" if code == 0 else "fail"
        summary = "OK" if code == 0 else f"Bramka {spec.id} zakończona kodem {code}"
        return GateResult(spec.id, sha, status, code, dur, summary, tail, dict(self._tool_versions))
