"""Testy adaptera odczytu tabeli procesów z katalogu `proc` (AGP-131)."""
from __future__ import annotations

import dataclasses
import logging
import os
from pathlib import Path

from src.adapters.proc_table import ProcTable


def _stat_line(pid: int, comm: str, state: str, ppid: int, start_time: int) -> str:
    # Pola 3..22: state (3), ppid (4), 17 pól wypełniających (5..21), start_time (22).
    filler = " ".join(["0"] * 17)
    return f"{pid} ({comm}) {state} {ppid} {filler} {start_time} 0 0\n"


@dataclasses.dataclass(frozen=True)
class _FakeProcSpec:
    pid: int
    comm: str
    ppid: int = 1
    state: str = "S"
    start_time: int = 5000
    cmdline: bytes = b""
    environ: bytes = b""
    cwd_target: str | None = None


def _make_fake_proc(proc_root: Path, spec: _FakeProcSpec) -> Path:
    pdir = proc_root / str(spec.pid)
    pdir.mkdir()
    (pdir / "stat").write_text(
        _stat_line(spec.pid, spec.comm, spec.state, spec.ppid, spec.start_time),
        encoding="utf-8",
    )
    (pdir / "comm").write_text(f"{spec.comm}\n", encoding="utf-8")
    (pdir / "cmdline").write_bytes(spec.cmdline)
    (pdir / "environ").write_bytes(spec.environ)
    if spec.cwd_target is not None:
        os.symlink(spec.cwd_target, pdir / "cwd")
    return pdir


def test_proc_table_reads_fields_herdr_server_and_deleted_cwd(tmp_path: Path) -> None:
    uid = os.getuid()
    _make_fake_proc(
        tmp_path,
        _FakeProcSpec(
            pid=101,
            comm="herdr",
            ppid=10,
            state="S",
            start_time=9999,
            cmdline=b"/usr/local/bin/herdr\x00server\x00--socket\x00/tmp/h.sock\x00",
            cwd_target="/workspace",
        ),
    )
    _make_fake_proc(
        tmp_path,
        _FakeProcSpec(
            pid=202,
            comm="a (b) c",
            ppid=101,
            state="R",
            start_time=12345,
            cmdline=b"/usr/bin/sleep\x00603\x00",
            environ=b"PATH=/usr/bin\x00HERDR_PANE_ID=w1:p7\x00HOME=/tmp\x00",
            cwd_target="/tmp/wt/.worktrees/TST-TST-131 (deleted)",
        ),
    )
    (tmp_path / "self").mkdir()  # katalog nieliczbowy pominięty

    table = ProcTable(root=tmp_path, uid=uid)
    by_pid = {p.pid: p for p in table.list_processes()}

    assert set(by_pid) == {101, 202}
    h = by_pid[101]
    assert h.herdr_server is True
    assert h.program == "herdr"
    assert h.ppid == 10
    assert h.start_time == 9999
    assert h.herdr_pane_id is None

    w = by_pid[202]
    assert w.comm == "a (b) c"
    assert w.program == "sleep"
    assert w.state == "R"
    assert w.herdr_server is False
    assert w.herdr_pane_id == "w1:p7"
    assert w.cwd == "/tmp/wt/.worktrees/TST-TST-131 (deleted)"
    assert table.identity(202) == (12345, "R")
    assert table.identity(99999) is None


def test_proc_table_skips_other_uid_and_broken_entries(tmp_path: Path) -> None:
    _make_fake_proc(tmp_path, _FakeProcSpec(pid=301, comm="sleep", cmdline=b"sleep\x0010\x00"))
    broken = tmp_path / "302"
    broken.mkdir()
    (broken / "stat").write_text("bad stat without parens", encoding="utf-8")

    # Inny uid niż właściciel katalogów w tmp_path ⇒ nic nie jest zwracane.
    other_uid_table = ProcTable(root=tmp_path, uid=os.getuid() + 1)
    assert other_uid_table.list_processes() == []
    assert other_uid_table.identity(301) is None

    # Własny uid: uszkodzony 302 pominięty, 301 odczytany.
    own_table = ProcTable(root=tmp_path, uid=os.getuid())
    assert [p.pid for p in own_table.list_processes()] == [301]


def test_proc_table_never_retains_or_logs_secrets_or_cmdline_tokens(tmp_path: Path, caplog) -> None:
    _make_fake_proc(
        tmp_path,
        _FakeProcSpec(
            pid=401,
            comm="python3",
            cmdline=b"/usr/bin/python3\x00--token=super-secret-token-value\x00app.py\x00",
            environ=b"SECRET=very-sensitive-secret\x00HERDR_PANE_ID=w1:p9\x00API_KEY=leaked\x00",
            cwd_target="/tmp",
        ),
    )

    with caplog.at_level(logging.DEBUG):
        records = ProcTable(root=tmp_path, uid=os.getuid()).list_processes()

    assert len(records) == 1
    rec = records[0]
    assert rec.program == "python3"
    assert rec.herdr_pane_id == "w1:p9"
    dumped = f"{rec!r} {dataclasses.asdict(rec)!r} {caplog.text}"
    for forbidden in ("SECRET", "very-sensitive-secret", "--token", "super-secret-token-value", "API_KEY", "leaked"):
        assert forbidden not in dumped
