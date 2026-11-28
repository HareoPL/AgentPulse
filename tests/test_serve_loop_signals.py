"""Sygnały pętli `docker/serve.sh`: TERM w stanie serwera, przerwy i strony awaryjnej (AGP-135, Wyrocznia a).

Podział `tests/test_serve_loop.py` (AGP-098); atrapy i pomocniki zostają w pliku oryginalnym.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from tests.test_serve_loop import _start_serve, _stop_serve, _wait_for, _write_script, needs_bash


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
