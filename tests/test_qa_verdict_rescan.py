"""Natychmiastowe odświeżenie stanu w SQLite po werdykcie QA (AGP-052, pkt 10 płotu; Wyrocznia f, g).

(f) `QASupervisor` z atrapą `review_fn`: słuchacz werdyktu wołany raz z `repo_path` po PASS i FAIL **przed** `_apply`
    (wpis nadzoru jeszcze sprzed zmiany), nie wołany po próbie nieudanej; wyjątek słuchacza nie blokuje `_apply`.
(g) `create_server` z `db_path` podpina słuchacza, który zapisuje w SQLite status po werdykcie bez `BackgroundScanner`;
    bez `db_path` słuchacza nie ma; `rescan_repo_into_db` przy błędzie skanu zwraca `False` bez wyjątku.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest

import src.server as srv
from src.db import init_schema, open_db
from src.server import create_server, rescan_repo_into_db
from tests.test_qa_handoff import TICKET, build_repo, run_git
from tests.test_qa_supervisor import make_supervisor, make_task

WAIT_S = 10.0


class RecordingListener:
    """Słuchacz zapisujący `repo_path` i wpis nadzoru widoczny w chwili wywołania."""

    def __init__(self, supervisor_ref: list[Any], *, error: Exception | None = None) -> None:
        self.supervisor_ref = supervisor_ref
        self.error = error
        self.calls: list[tuple[Path, dict[str, Any] | None]] = []

    def __call__(self, repo_path: Path) -> None:
        sup = self.supervisor_ref[0]
        record = sup.store.get(repo_path.name, TICKET)
        self.calls.append((repo_path, dict(record) if record is not None else None))
        if self.error is not None:
            raise self.error


def _run_with_listener(tmp_path: Path, result: dict[str, Any], *, rnd: int = 1, error: Exception | None = None) -> tuple[Any, RecordingListener, Path]:
    repo = tmp_path / "Repo"
    repo.mkdir()
    ref: list[Any] = []
    listener = RecordingListener(ref, error=error)
    sup = make_supervisor(tmp_path, review_fn=lambda **_kw: result, scan=lambda _r: [make_task(rnd=rnd)])
    ref.append(sup)
    sup.set_verdict_listener(listener)
    accepted = sup.request(repo, TICKET)
    assert accepted.accepted
    assert sup.wait_idle(WAIT_S)
    return sup, listener, repo


# ---------------------------------------------------------------- (f)

def test_f_pass_calls_listener_once_before_record_is_deleted(tmp_path: Path) -> None:
    sup, listener, repo = _run_with_listener(tmp_path, {"status": "ok", "verdict": "PASS"})
    assert len(listener.calls) == 1
    called_path, record = listener.calls[0]
    assert called_path == repo
    assert record is not None, "(f) słuchacz przed _apply: wpis PASS jeszcze nieusunięty"
    assert sup.store.get(repo.name, TICKET) is None, "_apply po słuchaczu usuwa wpis"


@pytest.mark.parametrize(("rnd", "final_state"), [(1, "awaiting_fix"), (2, "escalated")])
def test_f_fail_calls_listener_before_state_change(tmp_path: Path, rnd: int, final_state: str) -> None:
    sup, listener, repo = _run_with_listener(tmp_path, {"status": "fail", "verdict": "FAIL"}, rnd=rnd)
    assert len(listener.calls) == 1 and listener.calls[0][0] == repo
    record = listener.calls[0][1]
    assert record is not None and record["state"] not in ("awaiting_fix", "escalated"), "(f) słuchacz przed _apply"
    assert sup.store.get(repo.name, TICKET)["state"] == final_state


def test_f_failed_attempt_does_not_call_listener(tmp_path: Path) -> None:
    sup, listener, repo = _run_with_listener(tmp_path, {"status": "no_verdict", "message": "no_verdict"})
    assert listener.calls == []
    assert sup.store.get(repo.name, TICKET)["state"] == "cooldown"


def test_f_listener_error_is_logged_and_apply_still_runs(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="agentpulse.qa_supervisor")
    sup, listener, repo = _run_with_listener(tmp_path, {"status": "ok", "verdict": "PASS"}, error=RuntimeError("baza zajęta"))
    assert len(listener.calls) == 1
    assert sup.store.get(repo.name, TICKET) is None, "wyjątek słuchacza nie zatrzymuje _apply"
    assert any("słuchacz werdyktu" in r.getMessage() and "baza zajęta" in r.getMessage() for r in caplog.records)
    assert not any("unexpected_error" in r.getMessage() for r in caplog.records)


def test_f_without_listener_behaves_as_before(tmp_path: Path) -> None:
    repo = tmp_path / "Repo"
    repo.mkdir()
    sup = make_supervisor(tmp_path, review_fn=lambda **_kw: {"status": "ok", "verdict": "PASS"}, scan=lambda _r: [make_task()])
    assert sup.verdict_listener is None
    assert sup.request(repo, TICKET).accepted and sup.wait_idle(WAIT_S)
    assert sup.store.get(repo.name, TICKET) is None


# ---------------------------------------------------------------- (g)

def _db_status(db_path: Path, repo_name: str, ticket: str) -> str | None:
    conn = open_db(db_path)
    try:
        row = conn.execute("SELECT status FROM tasks WHERE repo_name = ? AND ticket = ?", (repo_name, ticket)).fetchone()
        return row[0] if row else None
    finally:
        conn.close()


def _server(tmp_path: Path, **kwargs: Any) -> Any:
    root = tmp_path / "server-root"
    root.mkdir(exist_ok=True)
    return create_server(host="127.0.0.1", port=0, repo_root=root, **kwargs)


def test_g_create_server_with_db_path_attaches_listener_that_saves_status(tmp_path: Path) -> None:
    db_path = tmp_path / "agentpulse.db"
    conn = open_db(db_path)
    init_schema(conn)
    conn.close()
    repo = build_repo(tmp_path / "Repo")
    server = _server(tmp_path, db_path=db_path)
    try:
        listener = server.qa_supervisor.verdict_listener
        assert listener is not None
        listener(repo)
        assert _db_status(db_path, repo.name, TICKET) == "IN_VERIFICATION"
        run_git(repo, "commit", "--allow-empty", "-m",
                f"docs(qa): werdykt {TICKET} (PASS)\n\nEtap: weryfikacja\nWeryfikacja: PASS\nRecenzent: contract-fence-reviewer\nRefs: {TICKET}")
        listener(repo)
        assert _db_status(db_path, repo.name, TICKET) == "READY_FOR_REVIEW", "(g) status po werdykcie bez BackgroundScanner"
    finally:
        server.server_close()


def test_g_create_server_without_db_path_has_no_listener(tmp_path: Path) -> None:
    conn = open_db(":memory:")
    init_schema(conn)
    server = _server(tmp_path, db_conn=conn)
    try:
        assert server.qa_supervisor.verdict_listener is None
    finally:
        server.server_close()
        conn.close()


def test_g_rescan_repo_into_db_returns_false_on_scan_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken_scan(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("skan nieudany")

    monkeypatch.setattr(srv, "scan_and_save", broken_scan)
    repo = tmp_path / "Repo"
    repo.mkdir()
    assert rescan_repo_into_db(repo, tmp_path / "agentpulse.db") is False
