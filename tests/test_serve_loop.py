"""Testy pętli `docker/serve.sh` przez prawdziwy `bash` (AGP-135, Wyrocznia a).

Wyrocznia: specyfikacja `docs/tasks/AGP-135.md` (punkty 1–2 i Wyrocznia a).
Wszystkie przypadki używają skróconych `AP_SERVE_*`, atrap serwera jako skryptów
w `tmp_path` oraz atrapy `serve_support.py` rejestrującej wywołania.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
SERVE_SH = REPO_ROOT / "docker" / "serve.sh"
BASH = shutil.which("bash")
needs_bash = pytest.mark.skipif(BASH is None, reason="brak bash — serve.sh testowany tylko z bash (AGP-135)")

FAKE_SUPPORT_CODE = """#!/usr/bin/env python3
import argparse
import json
import os
import signal
import sys
import threading
from pathlib import Path

log_path = Path(os.environ["FAKE_SUPPORT_LOG"])


def append_event(event: dict) -> None:
    with open(log_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(event, ensure_ascii=False) + "\\n")
        fh.flush()


parser = argparse.ArgumentParser()
sub = parser.add_subparsers(dest="cmd", required=True)

rec = sub.add_parser("record")
rec.add_argument("--kind", required=True)
rec.add_argument("--rc", required=True, type=int)
rec.add_argument("--ran", required=True, type=float)
rec.add_argument("--attempts", required=True, type=int)
rec.add_argument("--stderr", required=True)

fb = sub.add_parser("fallback")
fb.add_argument("--since", required=True)
fb.add_argument("--attempts", required=True, type=int)
fb.add_argument("--error", required=True)
fb.add_argument("--port", required=True, type=int)

args = parser.parse_args()
if args.cmd == "record":
    stderr_content = Path(args.stderr).read_text(encoding="utf-8", errors="replace") if Path(args.stderr).is_file() else ""
    append_event({
        "cmd": "record",
        "kind": args.kind,
        "rc": args.rc,
        "ran": args.ran,
        "attempts": args.attempts,
        "stderr": stderr_content,
    })
    if args.kind != "reload":
        sys.stdout.write("SyntaxError w src/server.py:123\\n")
        sys.stdout.flush()
    sys.exit(0)

stop_evt = threading.Event()


def on_term(_signum, _frame):
    term_file = os.environ.get("FAKE_FALLBACK_TERM")
    if term_file:
        Path(term_file).write_text("TERM\\n", encoding="utf-8")
    stop_evt.set()


signal.signal(signal.SIGTERM, on_term)
signal.signal(signal.SIGINT, on_term)
append_event({
    "cmd": "fallback",
    "since": args.since,
    "attempts": args.attempts,
    "error": args.error,
    "port": args.port,
})
ready_file = os.environ.get("FAKE_FALLBACK_READY")
if ready_file:
    Path(ready_file).write_text("ready\\n", encoding="utf-8")
stop_evt.wait(timeout=60)
sys.exit(0)
"""


def _write_script(path: Path, content: str) -> Path:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)
    return path


def _wait_for(predicate: Any, timeout_s: float = 15.0, message: str = "warunek nie spełniony") -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError(f"Przekroczono limit {timeout_s}s: {message}")


def _read_support_events(log_path: Path) -> list[dict[str, Any]]:
    if not log_path.is_file():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _start_serve(
    tmp_path: Path,
    server_script: Path,
    extra_env: dict[str, str] | None = None,
) -> tuple[subprocess.Popen[str], Path]:
    support_py = _write_script(tmp_path / "fake_support.py", FAKE_SUPPORT_CODE)
    support_log = tmp_path / "support.jsonl"
    env = {
        **os.environ,
        "AGENTPULSE_WORKSPACE_ROOT": str(tmp_path),
        "AP_SERVE_SUPPORT": str(support_py),
        "AP_SERVE_FAIL_WINDOW_S": "2",
        "AP_SERVE_BACKOFF_STEP_S": "0",
        "AP_SERVE_MAX_FAILS": "5",
        "AP_SERVE_RETRY_S": "1",
        "AP_SERVE_PORT": "18765",
        "FAKE_SUPPORT_LOG": str(support_log),
        "FAKE_FALLBACK_READY": str(tmp_path / "fallback.ready"),
        "FAKE_FALLBACK_TERM": str(tmp_path / "fallback.term"),
    }
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [BASH, str(SERVE_SH), str(server_script)],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    return proc, support_log


def _stop_serve(proc: subprocess.Popen[str]) -> tuple[int, float]:
    t0 = time.monotonic()
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    rc = proc.wait(timeout=5.0)
    elapsed = time.monotonic() - t0
    return rc, elapsed


@needs_bash
def test_a_reload_code_3_records_reload_keeps_fail_count_and_restarts_immediately(tmp_path: Path) -> None:
    """Kod 3 ⇒ zapis `reload`, natychmiastowy restart, licznik porażek bez zmian."""
    counter = tmp_path / "run.count"
    ready3 = tmp_path / "run3.ready"
    t2_exit = tmp_path / "t2.exit"
    t3_start = tmp_path / "t3.start"
    server = _write_script(
        tmp_path / "fake_server.sh",
        f"""#!/usr/bin/env bash
n=0
[ -f "{counter}" ] && n="$(cat "{counter}")"
n=$(( n + 1 ))
printf '%s' "$n" > "{counter}"
if [ "$n" -eq 1 ]; then
  exit 1
fi
if [ "$n" -eq 2 ]; then
  printf '%s' "${{EPOCHREALTIME}}" > "{t2_exit}"
  exit 3
fi
printf '%s' "${{EPOCHREALTIME}}" > "{t3_start}"
printf 'ready\\n' > "{ready3}"
sleep 30 &
spid=$!
trap 'kill "$spid" 2>/dev/null; exit 0' TERM INT
wait "$spid"
""",
    )
    proc, support_log = _start_serve(tmp_path, server)
    try:
        _wait_for(ready3.is_file, timeout_s=8.0, message="serwer nie wystartował trzeci raz po kodzie 3")
        rc, elapsed = _stop_serve(proc)
        assert rc == 0 and elapsed < 2.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)

    events = _read_support_events(support_log)
    records = [e for e in events if e["cmd"] == "record"]
    assert len(records) >= 2
    assert records[0]["kind"] == "failed_start" and records[0]["attempts"] == 1
    assert records[1]["kind"] == "reload" and records[1]["rc"] == 3 and records[1]["attempts"] == 1
    dt = float(t3_start.read_text(encoding="utf-8").replace(",", ".")) - float(t2_exit.read_text(encoding="utf-8").replace(",", "."))
    assert dt < 1.0, f"restart po kodzie 3 miał być natychmiastowy, a trwał {dt:.3f}s"


@needs_bash
def test_b_exit_after_fail_window_records_exit_and_resets_counter(tmp_path: Path) -> None:
    """Przebieg ≥ okno (2 s) z kodem 1 ⇒ zapis `exit`, licznik = 0, ponowny start po 1 s."""
    counter = tmp_path / "run.count"
    ready3 = tmp_path / "run3.ready"
    server = _write_script(
        tmp_path / "fake_server.sh",
        f"""#!/usr/bin/env bash
n=0
[ -f "{counter}" ] && n="$(cat "{counter}")"
n=$(( n + 1 ))
printf '%s' "$n" > "{counter}"
if [ "$n" -eq 1 ]; then
  exit 1
fi
if [ "$n" -eq 2 ]; then
  sleep 2.1
  exit 1
fi
printf 'ready\\n' > "{ready3}"
sleep 30 &
spid=$!
trap 'kill "$spid" 2>/dev/null; exit 0' TERM INT
wait "$spid"
""",
    )
    proc, support_log = _start_serve(tmp_path, server)
    try:
        _wait_for(ready3.is_file, timeout_s=10.0, message="serwer nie wznowił pracy po wyjściu po oknie")
        rc, elapsed = _stop_serve(proc)
        assert rc == 0 and elapsed < 2.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)

    records = [e for e in _read_support_events(support_log) if e["cmd"] == "record"]
    assert records[0]["kind"] == "failed_start" and records[0]["attempts"] == 1
    assert records[1]["kind"] == "exit" and records[1]["rc"] == 1 and records[1]["attempts"] == 0
    assert records[1]["ran"] >= 2.0


@needs_bash
def test_c_five_fast_failures_enter_fallback_and_recover_after_fix(tmp_path: Path) -> None:
    """5 szybkich porażek ⇒ 5× `failed_start`, `fallback`, strona z `--attempts 5`, a po fladze naprawy powrót."""
    fixed_flag = tmp_path / "fixed.flag"
    recovered = tmp_path / "recovered.ready"
    fallback_ready = tmp_path / "fallback.ready"
    server = _write_script(
        tmp_path / "fake_server.sh",
        f"""#!/usr/bin/env bash
if [ ! -f "{fixed_flag}" ]; then
  printf 'Traceback (most recent call last):\\n  File "/app/src/server.py", line 123, in <module>\\nSyntaxError: invalid syntax\\n' >&2
  exit 1
fi
printf 'ok\\n' > "{recovered}"
sleep 30 &
spid=$!
trap 'kill "$spid" 2>/dev/null; exit 0' TERM INT
wait "$spid"
""",
    )
    proc, support_log = _start_serve(tmp_path, server)
    try:
        _wait_for(fallback_ready.is_file, timeout_s=12.0, message="pętla nie weszła w tryb awaryjny po 5 porażkach")
        events_at_fb = _read_support_events(support_log)
        failed_starts = [e for e in events_at_fb if e["cmd"] == "record" and e["kind"] == "failed_start"]
        fb_records = [e for e in events_at_fb if e["cmd"] == "record" and e["kind"] == "fallback"]
        fb_calls = [e for e in events_at_fb if e["cmd"] == "fallback"]
        assert len(failed_starts) == 5
        assert [e["attempts"] for e in failed_starts] == [1, 2, 3, 4, 5]
        assert len(fb_records) == 1 and fb_records[0]["attempts"] == 5
        assert len(fb_calls) == 1 and fb_calls[0]["attempts"] == 5 and fb_calls[0]["port"] == 18765

        fixed_flag.write_text("ok\n", encoding="utf-8")
        _wait_for(recovered.is_file, timeout_s=6.0, message="serwer nie wystartował po naprawie i AP_SERVE_RETRY_S")
        rc, elapsed = _stop_serve(proc)
        assert rc == 0 and elapsed < 2.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)


@needs_bash
def test_d_tee_completes_before_record_captures_full_traceback(tmp_path: Path) -> None:
    """Ślad pisany na stderr tuż przed wyjściem trafia w całości do pliku przekazanego `record` (oczekiwanie na `tee`)."""
    counter = tmp_path / "run.count"
    ready2 = tmp_path / "run2.ready"
    server = _write_script(
        tmp_path / "fake_server.sh",
        f"""#!/usr/bin/env bash
n=0
[ -f "{counter}" ] && n="$(cat "{counter}")"
n=$(( n + 1 ))
printf '%s' "$n" > "{counter}"
if [ "$n" -eq 1 ]; then
  printf 'Traceback (most recent call last):\\n  File "/app/src/server.py", line 123, in <module>\\nSyntaxError: invalid syntax\\n' >&2
  exit 1
fi
printf 'ready\\n' > "{ready2}"
sleep 30 &
spid=$!
trap 'kill "$spid" 2>/dev/null; exit 0' TERM INT
wait "$spid"
""",
    )
    proc, support_log = _start_serve(tmp_path, server)
    try:
        _wait_for(ready2.is_file, timeout_s=8.0, message="drugi start nie nastąpił")
        rc, _ = _stop_serve(proc)
        assert rc == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)

    records = [e for e in _read_support_events(support_log) if e["cmd"] == "record"]
    assert records
    stderr_seen = records[0]["stderr"]
    assert 'File "/app/src/server.py", line 123' in stderr_seen
    assert "SyntaxError: invalid syntax" in stderr_seen


@needs_bash
def test_e_sigterm_during_server_run_forwards_term_and_exits_0(tmp_path: Path) -> None:
    """TERM w stanie serwera ⇒ atrapa serwera dostaje TERM, pętla kończy kodem 0 w < 2 s."""
    ready = tmp_path / "server.ready"
    term_log = tmp_path / "server.term"
    server = _write_script(
        tmp_path / "fake_server.sh",
        f"""#!/usr/bin/env bash
sleep 30 &
spid=$!
trap 'printf "TERM\\n" > "{term_log}"; kill "$spid" 2>/dev/null; exit 0' TERM
printf 'ready\\n' > "{ready}"
wait "$spid"
""",
    )
    proc, _ = _start_serve(tmp_path, server)
    try:
        _wait_for(ready.is_file, timeout_s=5.0, message="serwer nie zgłosił gotowości")
        rc, elapsed = _stop_serve(proc)
        assert rc == 0
        assert elapsed < 2.0
        assert term_log.is_file() and "TERM" in term_log.read_text(encoding="utf-8")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)


@needs_bash
def test_f_sigterm_during_backoff_pause_forwards_term_and_exits_0(tmp_path: Path) -> None:
    """TERM w stanie przerwy (sleep) ⇒ potomek przerwy dostaje TERM, pętla kończy kodem 0 w < 2 s."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    sleep_ready = tmp_path / "sleep.ready"
    sleep_term = tmp_path / "sleep.term"
    _write_script(
        fake_bin / "sleep",
        f"""#!/usr/bin/env bash
trap 'printf "TERM\\n" > "{sleep_term}"; exit 0' TERM
printf 'sleeping\\n' > "{sleep_ready}"
"{sys.executable}" -c "import signal, time; signal.signal(signal.SIGTERM, lambda *_: exit(0)); time.sleep(30)" &
wait $!
""",
    )
    server = _write_script(tmp_path / "fake_server.sh", "#!/usr/bin/env bash\nexit 1\n")
    proc, _ = _start_serve(
        tmp_path,
        server,
        extra_env={
            "PATH": f"{fake_bin}{os.pathsep}{os.environ.get('PATH', '')}",
            "AP_SERVE_BACKOFF_STEP_S": "20",
        },
    )
    try:
        _wait_for(sleep_ready.is_file, timeout_s=5.0, message="pętla nie weszła w przerwę backoff")
        rc, elapsed = _stop_serve(proc)
        assert rc == 0
        assert elapsed < 2.0
        assert sleep_term.is_file() and "TERM" in sleep_term.read_text(encoding="utf-8")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)


@needs_bash
def test_g_sigterm_during_fallback_forwards_term_and_exits_0(tmp_path: Path) -> None:
    """TERM w stanie strony awaryjnej ⇒ strona dostaje TERM, pętla kończy kodem 0 w < 2 s."""
    fallback_ready = tmp_path / "fallback.ready"
    fallback_term = tmp_path / "fallback.term"
    server = _write_script(tmp_path / "fake_server.sh", "#!/usr/bin/env bash\nexit 1\n")
    proc, _ = _start_serve(
        tmp_path,
        server,
        extra_env={
            "AP_SERVE_MAX_FAILS": "1",
            "AP_SERVE_RETRY_S": "30",
        },
    )
    try:
        _wait_for(fallback_ready.is_file, timeout_s=5.0, message="strona awaryjna nie wystartowała")
        rc, elapsed = _stop_serve(proc)
        assert rc == 0
        assert elapsed < 2.0
        assert fallback_term.is_file() and "TERM" in fallback_term.read_text(encoding="utf-8")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3.0)
