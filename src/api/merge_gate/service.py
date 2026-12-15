"""Serwis bramki scalenia: kolejka 1-naraz, `poll` demona, odczyt stanu, uruchomienie i potwierdzenie (AGP-111, D-20).

D2: jedna bramka naraz, przeładowanie serwera nie czeka na bramkę (przerywa ją, a demon
uruchamia ją ponownie). Przy starcie usuwa przerwane przebiegi z bazy wraz z katalogami.
"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from src.adapters.gate_runner import GATES_TMP_ROOT, HostGateExecutor, cleanup_work_dir, has_pytest_xdist
from src.adapters.merge_gate_store import ConfirmRecord, MergeGateStore, MergeGateStoreError, RunStartSpec, read_repo_mode
from src.api.merge_gate.executor import RunDeps, execute_gate_run
from src.api.merge_gate.git_state import RepoGateContext, read_repo_context
from src.domain.merge_gate import (
    MODE_OFF, REASON_OFF, REASON_RUNNING, VERDICT_MISSING, VERDICT_NOT_APPLICABLE,
    VERDICT_OFF, VERDICT_QUEUED, VERDICT_STALE, DefaultGateListSource,
    hash_session_id, resolve_verdict, run_snapshot_from_row, validate_confirmation,
)
from src.ports.merge_gate import GateExecutor, GateListSource

logger = logging.getLogger("agentpulse.merge_gate")


def _build_confirmation_payload(run: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if not run or run.get("confirmed_at") is None:
        return None
    return {
        "confirmed_at": float(run["confirmed_at"]),
        "reason": str(run.get("confirmed_reason") or ""),
        "session_hash": str(run.get("confirmed_session_hash") or ""),
        "tree_hash": str(run.get("confirmed_tree_hash") or ""),
    }


def _opt_str(value: Any) -> str | None:
    text = str(value) if value else ""
    return text or None


def _format_gate_response(
    *, repo_name: str, ticket: str, mode: str, verdict: str, ctx: RepoGateContext, run: Mapping[str, Any] | None,
) -> dict[str, Any]:
    r: Mapping[str, Any] = run if run is not None else {}
    return {
        "status": "ok", "repo": repo_name, "ticket": ticket, "mode": mode, "verdict": verdict,
        "branch": ctx.task_branch, "head": _opt_str(ctx.branch_sha), "run_head": _opt_str(r.get("sha")),
        "main_sha": _opt_str(r.get("main_sha") or ctx.main_sha), "tree_hash": _opt_str(r.get("tree_hash")),
        "summary": str(r.get("summary") or ""), "started_at": r.get("started_at"),
        "finished_at": r.get("finished_at"), "updated_at": r.get("updated_at"),
        "gates": list(r.get("gates", [])), "fence_diff": str(r.get("fence_diff") or ""),
        "confirmation": _build_confirmation_payload(run),
    }


class MergeGateService:
    """Orkiestrator bramki scalenia dla serwera i demona (jedna bramka naraz)."""

    def __init__(
        self, *, store: MergeGateStore, repo_root: Path | None = None,
        gate_list_source: GateListSource | None = None, executors: Mapping[str, GateExecutor] | None = None,
        tmp_root: Path = GATES_TMP_ROOT, clock: Callable[[], float] = time.time,
    ) -> None:
        self.store, self.repo_root, self.tmp_root, self.clock = store, repo_root, tmp_root, clock
        self._gate_list_source: GateListSource = (
            gate_list_source if gate_list_source is not None else DefaultGateListSource(has_xdist=has_pytest_xdist())
        )
        self._host_executor = HostGateExecutor()
        self._executors: dict[str, GateExecutor] = (
            dict(executors) if executors is not None else {"host": self._host_executor}
        )
        self._cond = threading.Condition()
        self._queue: deque[tuple[Path, RepoGateContext]] = deque()
        self._active_key: tuple[str, str, str] | None = None
        self._cancel_active = False
        self._stopped = False
        self._worker: threading.Thread | None = None
        self._recover_interrupted_runs()

    def _recover_interrupted_runs(self) -> None:
        try:
            dirs = self.store.delete_interrupted_runs()
        except MergeGateStoreError as exc:
            logger.warning("Bramka scalenia: nie udało się oczyścić przerwanych przebiegów przy starcie: %s", exc)
            return
        for work_dir in dirs:
            cleanup_work_dir(work_dir, allowed_root=self.tmp_root)

    def _ensure_worker_started(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._worker_loop, daemon=True, name="MergeGateWorker")
            self._worker.start()

    def _cancel_executors(self) -> None:
        for executor in self._executors.values():
            cancel_fn = getattr(executor, "cancel", None)
            if callable(cancel_fn):
                cancel_fn()

    def _reset_executors(self) -> None:
        for executor in self._executors.values():
            reset_fn = getattr(executor, "reset_cancel", None)
            if callable(reset_fn):
                reset_fn()

    def _worker_loop(self) -> None:
        while True:
            with self._cond:
                while not self._queue and not self._stopped:
                    self._cond.wait(timeout=0.5)
                if self._stopped:
                    return
                repo_path, ctx = self._queue.popleft()
                self._active_key = (ctx.repo_name, ctx.ticket, ctx.branch_sha)
                self._cancel_active = False
                self._reset_executors()
            deps = RunDeps(
                store=self.store, gate_list_source=self._gate_list_source, executors=self._executors,
                tmp_root=self.tmp_root, clock=self.clock, is_cancelled=self._is_current_cancelled,
            )
            try:
                execute_gate_run(repo_path, ctx, deps)
            except Exception as exc:
                logger.warning("Bramka scalenia %s/%s: nieoczekiwany błąd przebiegu: %s", ctx.repo_name, ctx.ticket, exc)
            finally:
                with self._cond:
                    self._active_key = None
                    self._cancel_active = False
                    self._cond.notify_all()

    def _is_current_cancelled(self) -> bool:
        with self._cond:
            return self._stopped or self._cancel_active

    def stop(self) -> None:
        """Przerywa trwający przebieg i kończy wątek roboczy bez czekania na długie testy."""
        with self._cond:
            self._stopped = True
            self._cancel_active = True
            self._queue.clear()
            self._cond.notify_all()
        self._cancel_executors()
        worker = self._worker
        if worker is not None and worker.is_alive():
            worker.join(timeout=2.0)

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Czeka aż kolejka i bieżący przebieg się zakończą (dla testów i diagnostyki)."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._active_key is not None or self._queue:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(timeout=min(0.1, remaining))
            return True

    def _is_in_flight(self, repo_name: str, ticket: str, sha: str | None = None) -> bool:
        if self._active_key is not None and self._active_key[:2] == (repo_name, ticket):
            return sha is None or self._active_key[2] == sha
        return any(
            c.repo_name == repo_name and c.ticket == ticket and (sha is None or c.branch_sha == sha)
            for _, c in self._queue
        )

    def _cancel_if_sha_changed(self, repo_name: str, ticket: str, current_sha: str) -> None:
        should_cancel = False
        with self._cond:
            self._queue = deque(
                item for item in self._queue
                if not (item[1].repo_name == repo_name and item[1].ticket == ticket and item[1].branch_sha != current_sha)
            )
            if (
                self._active_key is not None
                and self._active_key[:2] == (repo_name, ticket)
                and self._active_key[2] != current_sha
            ):
                self._cancel_active = True
                should_cancel = True
        if should_cancel:
            self._cancel_executors()

    def _enqueue(self, repo_path: Path, ctx: RepoGateContext) -> bool:
        with self._cond:
            if self._stopped or self._is_in_flight(ctx.repo_name, ctx.ticket, ctx.branch_sha):
                return False
            self.store.create_or_replace_run(RunStartSpec(
                repo=ctx.repo_name, ticket=ctx.ticket, sha=ctx.branch_sha, status=VERDICT_QUEUED,
                main_sha=ctx.main_sha, main_filtered_hash=ctx.main_filtered_hash,
                fence_hash=ctx.fence_hash, now=self.clock(),
            ))
            self._queue.append((repo_path, ctx))
            self._ensure_worker_started()
            self._cond.notify_all()
            return True

    def _select_run_for_ctx(self, ctx: RepoGateContext) -> dict[str, Any] | None:
        exact = self.store.get_run(ctx.repo_name, ctx.ticket, ctx.branch_sha) if ctx.branch_sha else None
        return exact if exact is not None else self.store.get_latest_run(ctx.repo_name, ctx.ticket)

    def get_status(self, repo_path: Path, ticket: str) -> dict[str, Any]:
        """Buduje odpowiedź `GET /api/merge-gate/{repo_id}/{ticket}` (może rzucić `MergeGateStoreError`)."""
        mode = read_repo_mode(repo_path.name, self.repo_root)
        ctx = read_repo_context(repo_path, ticket)
        if mode == MODE_OFF:
            return _format_gate_response(
                repo_name=repo_path.name, ticket=ticket, mode=mode, verdict=VERDICT_OFF, ctx=ctx, run=None,
            )
        if not ctx.applicable:
            return _format_gate_response(
                repo_name=repo_path.name, ticket=ticket, mode=mode, verdict=VERDICT_NOT_APPLICABLE, ctx=ctx, run=None,
            )
        run = self._select_run_for_ctx(ctx)
        verdict = resolve_verdict(
            mode=mode, applicable=True, run=run_snapshot_from_row(run) if run is not None else None,
            current_branch_sha=ctx.branch_sha, current_main_filtered_hash=ctx.main_filtered_hash, current_fence_hash=ctx.fence_hash,
        )
        return _format_gate_response(repo_name=repo_path.name, ticket=ticket, mode=mode, verdict=verdict, ctx=ctx, run=run)

    def request_run(self, repo_path: Path, ticket: str) -> tuple[int, dict[str, Any]]:
        """Zleca przebieg (`POST .../run`): 202 lub 409 (`merge_gate_off` / `merge_gate_running`)."""
        mode = read_repo_mode(repo_path.name, self.repo_root)
        if mode == MODE_OFF:
            return 409, {"status": "error", "reason": REASON_OFF, "message": "Bramka scalenia jest wyłączona (tryb off) dla tego repozytorium."}
        ctx = read_repo_context(repo_path, ticket)
        if not ctx.applicable:
            return 202, _format_gate_response(
                repo_name=repo_path.name, ticket=ticket, mode=mode, verdict=VERDICT_NOT_APPLICABLE, ctx=ctx, run=None,
            )
        self._cancel_if_sha_changed(ctx.repo_name, ticket, ctx.branch_sha)
        with self._cond:
            already_running = self._is_in_flight(ctx.repo_name, ticket, ctx.branch_sha)
        if already_running:
            return 409, {"status": "error", "reason": REASON_RUNNING, "message": f"Przebieg bramki dla {ticket} już trwa."}
        self._enqueue(repo_path, ctx)
        return 202, self.get_status(repo_path, ticket)

    def confirm(
        self, repo_path: Path, ticket: str, *, head: str, reason: str, session_id: str,
    ) -> tuple[int, dict[str, Any]]:
        """Zapisuje potwierdzenie człowieka (`POST .../confirm`) dla aktualnego HEAD i drzewa."""
        mode = read_repo_mode(repo_path.name, self.repo_root)
        ctx = read_repo_context(repo_path, ticket)
        run = self._select_run_for_ctx(ctx) if ctx.applicable else None
        snap = run_snapshot_from_row(run) if run is not None else None
        verdict = resolve_verdict(
            mode=mode, applicable=ctx.applicable, run=snap,
            current_branch_sha=ctx.branch_sha,
            current_main_filtered_hash=ctx.main_filtered_hash,
            current_fence_hash=ctx.fence_hash,
        )
        err = validate_confirmation(
            verdict=verdict, run=snap, requested_head=head, current_head=ctx.branch_sha, reason=reason,
        )
        if err is not None:
            code, reason_code, msg = err
            return code, {"status": "error", "reason": reason_code, "message": msg}
        assert run is not None
        now = self.clock()
        self.store.confirm_run(
            ctx.repo_name, ticket, ctx.branch_sha,
            ConfirmRecord(tree_hash=str(run["tree_hash"]), reason=reason.strip(), session_hash=hash_session_id(session_id), now=now),
        )
        if run.get("main_sha"):
            self.store.set_main_anchor(ctx.repo_name, str(run["main_sha"]), now)
        return 200, self.get_status(repo_path, ticket)

    def poll(self, repo_path: Path, tasks: Sequence[Mapping[str, Any]], *, allow_auto: bool = True) -> list[str]:
        """Cykl demona: przerywa nieaktualny przebieg i uruchamia nowe dla `READY_FOR_REVIEW` z recenzentem."""
        started: list[str] = []
        mode = read_repo_mode(repo_path.name, self.repo_root)
        if mode == MODE_OFF:
            return started
        for task in tasks:
            ticket = str(task.get("ticket") or "")
            if not ticket:
                continue
            try:
                if self._poll_one(repo_path, task, mode, allow_auto):
                    started.append(ticket)
            except Exception as exc:
                logger.warning("Bramka scalenia poll %s/%s: %s", repo_path.name, ticket, exc)
        return started

    def _poll_one(self, repo_path: Path, task: Mapping[str, Any], mode: str, allow_auto: bool) -> bool:
        ticket = str(task["ticket"])
        with self._cond:
            in_flight = self._is_in_flight(repo_path.name, ticket)
        is_auto_candidate = task.get("status") == "READY_FOR_REVIEW" and bool(task.get("verifier_role"))
        if not in_flight and (not allow_auto or not is_auto_candidate):
            return False
        ctx = read_repo_context(repo_path, ticket)
        if not ctx.applicable:
            return False
        self._cancel_if_sha_changed(ctx.repo_name, ticket, ctx.branch_sha)
        if not allow_auto or not is_auto_candidate:
            return False
        run = self._select_run_for_ctx(ctx)
        verdict = resolve_verdict(
            mode=mode, applicable=True,
            run=run_snapshot_from_row(run) if run is not None else None,
            current_branch_sha=ctx.branch_sha,
            current_main_filtered_hash=ctx.main_filtered_hash,
            current_fence_hash=ctx.fence_hash,
        )
        if verdict in (VERDICT_MISSING, VERDICT_STALE):
            return self._enqueue(repo_path, ctx)
        return False


_REGISTRY_LOCK = threading.Lock()
_ACTIVE_SERVICE: MergeGateService | None = None


def get_merge_gate_service() -> MergeGateService | None:
    """Zwraca zainstalowany serwis bramki scalenia albo `None`."""
    with _REGISTRY_LOCK:
        return _ACTIVE_SERVICE


def set_merge_gate_service(service: MergeGateService | None) -> None:
    """Rejestruje aktywny serwis bramki scalenia procesu (wołane przez `create_server`)."""
    global _ACTIVE_SERVICE
    with _REGISTRY_LOCK:
        _ACTIVE_SERVICE = service


def reset_merge_gate_service() -> None:
    """Testy: zatrzymuje i odpina serwis bramki między testami."""
    global _ACTIVE_SERVICE
    with _REGISTRY_LOCK:
        prev = _ACTIVE_SERVICE
        _ACTIVE_SERVICE = None
    if prev is not None:
        prev.stop()
