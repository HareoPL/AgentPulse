"""Testy czystej logiki `web/server_reload.js` w `node` (AGP-161, Wyrocznia c).

Ładuje moduł przez `require` (bez przeglądarki) i sprawdza brak globali, filtrowanie niepotwierdzonych
restartów, agregację banera zgodną z `docker/serve.sh` (w tym brak dublowania `fallback`),
formatowanie błędów `409 server_busy`/`reload_pending` oraz baner `503 server_down`.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
SERVER_RELOAD_JS = ROOT / "web" / "server_reload.js"
NODE = shutil.which("node")
NODE_TIMEOUT_S = 30

pytestmark = pytest.mark.skipif(NODE is None, reason="AGP-161: brak node — pomiar powtórzyć w Docker Appliance")


def _run_node(script: str) -> Any:
    prelude = f"const SR = require({json.dumps(str(SERVER_RELOAD_JS))});\n"
    proc = subprocess.run(
        [NODE, "-e", prelude + script],
        capture_output=True,
        text=True,
        timeout=NODE_TIMEOUT_S,
        check=False,
        cwd=ROOT,
    )
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _call_with_utc_fmt(fn: str, payload: dict[str, Any]) -> Any:
    script = (
        "const fmt = (ts) => (typeof ts === 'string' && ts.length >= 16) ? ts.slice(11, 16) : '—';\n"
        f"console.log(JSON.stringify(SR.{fn}({json.dumps(payload)}, fmt)));\n"
    )
    return _run_node(script)


def test_c1_iife_exports_and_no_node_globals() -> None:
    """Wyrocznia (c) 1: brak deklaracji poza IIFE i brak globali w `node`."""
    source = SERVER_RELOAD_JS.read_text(encoding="utf-8")
    code = re.sub(r"/\*.*?\*/", "", source, flags=re.S).strip()
    assert code.startswith("(function (root) {")
    assert code.endswith("})(typeof window !== 'undefined' ? window : null);")
    assert not re.search(r"^(?:async\s+)?(?:function|const|let|var|class)\b", source, re.M)

    kinds = _run_node("console.log(JSON.stringify(Object.fromEntries(Object.entries(SR).map(([k, v]) => [k, typeof v]))));")
    for name in (
        "filterUnacknowledgedRestarts",
        "summarizeRestartsBanner",
        "formatBusyError",
        "formatServerDownBanner",
        "refreshRestarts",
        "requestReload",
        "acknowledgeRestarts",
        "showServerDown",
    ):
        assert kinds[name] == "function", f"brak funkcji {name}"
    assert _run_node("console.log(JSON.stringify(typeof globalThis.ServerReload));") == "undefined"


def test_c2_filter_unacknowledged_restarts() -> None:
    """Wyrocznia (c) 2: `null` ⇒ wszystkie, równe najnowszemu ⇒ `[]`, nowszy wpis ⇒ tylko nowszy."""
    rows = [
        {"ts": "2026-11-26T10:05:00Z", "kind": "reload", "rc": 3, "ran_s": 50.0, "attempts": 0, "error": None},
        {"ts": "2026-11-26T10:00:00Z", "kind": "exit", "rc": 1, "ran_s": 12.0, "attempts": 0, "error": "boom"},
    ]
    all_rows = _run_node(f"console.log(JSON.stringify(SR.filterUnacknowledgedRestarts({json.dumps(rows)}, null)));")
    assert [r["ts"] for r in all_rows] == ["2026-11-26T10:05:00Z", "2026-11-26T10:00:00Z"]

    none_rows = _run_node(
        f"console.log(JSON.stringify(SR.filterUnacknowledgedRestarts({json.dumps(rows)}, '2026-11-26T10:05:00Z')));"
    )
    assert none_rows == [], "wpis równy acknowledged_ts musi być odfiltrowany (ścisłe >)"

    newer_only = _run_node(
        f"console.log(JSON.stringify(SR.filterUnacknowledgedRestarts({json.dumps(rows)}, '2026-11-26T10:00:00Z')));"
    )
    assert [r["ts"] for r in newer_only] == ["2026-11-26T10:05:00Z"]


def test_c3_summarize_restarts_banner_serve_sh_series_fallback_reload_and_empty() -> None:
    """Wyrocznia (c) 3: 5× `failed_start` + 1× `fallback` ⇒ `count === 5`; sam `fallback`; pojedynczy `reload`; brak wpisów."""
    # Najnowszy najpierw (kolejność `read_recent_restarts` po zapisie z `docker/serve.sh:180-191`).
    serve_sh_series = [
        {"ts": "2026-11-26T10:04:00Z", "kind": "fallback", "rc": 1, "ran_s": 0.4, "attempts": 5, "error": "SyntaxError w src/server.py:123"},
        {"ts": "2026-11-26T10:04:00Z", "kind": "failed_start", "rc": 1, "ran_s": 0.4, "attempts": 5, "error": "SyntaxError w src/server.py:123"},
        {"ts": "2026-11-26T10:03:00Z", "kind": "failed_start", "rc": 1, "ran_s": 0.3, "attempts": 4, "error": "SyntaxError w src/server.py:123"},
        {"ts": "2026-11-26T10:02:00Z", "kind": "failed_start", "rc": 1, "ran_s": 0.3, "attempts": 3, "error": "SyntaxError w src/server.py:123"},
        {"ts": "2026-11-26T10:01:00Z", "kind": "failed_start", "rc": 1, "ran_s": 0.3, "attempts": 2, "error": "SyntaxError w src/server.py:123"},
        {"ts": "2026-11-26T10:00:00Z", "kind": "failed_start", "rc": 1, "ran_s": 0.2, "attempts": 1, "error": "SyntaxError w src/server.py:123"},
    ]
    res = _call_with_utc_fmt(
        "summarizeRestartsBanner",
        {"started_at": "2026-11-26T10:05:00Z", "restarts": serve_sh_series, "acknowledged_ts": None},
    )
    assert res["visible"] is True
    assert res["severity"] == "critical"
    assert res["count"] == 5
    assert "Serwer padał 5 razy 10:00–10:04 (SyntaxError w src/server.py:123), działa od 10:05" == res["headline"]
    assert res["latestTs"] == "2026-11-26T10:04:00Z"
    assert len(res["details"]) == 6

    only_fallback = _call_with_utc_fmt(
        "summarizeRestartsBanner",
        {
            "started_at": "2026-11-26T10:06:00Z",
            "restarts": [{"ts": "2026-11-26T10:04:00Z", "kind": "fallback", "rc": 1, "ran_s": 0.4, "attempts": 5, "error": "crash"}],
            "acknowledged_ts": None,
        },
    )
    assert only_fallback["visible"] is True
    assert only_fallback["severity"] == "critical"
    assert only_fallback["count"] == 5

    single_exit = _call_with_utc_fmt(
        "summarizeRestartsBanner",
        {
            "started_at": "2026-11-26T10:06:00Z",
            "restarts": [{"ts": "2026-11-26T10:04:00Z", "kind": "exit", "rc": 1, "ran_s": 300.0, "attempts": 0, "error": "OOM"}],
            "acknowledged_ts": None,
        },
    )
    assert single_exit["visible"] is True and single_exit["severity"] == "warning" and single_exit["count"] == 1
    assert single_exit["headline"] == "Serwer zrestartował się po awarii o 10:04 (OOM), działa od 10:06"

    single_reload = _call_with_utc_fmt(
        "summarizeRestartsBanner",
        {
            "started_at": "2026-11-26T10:10:00Z",
            "restarts": [{"ts": "2026-11-26T10:09:00Z", "kind": "reload", "rc": 3, "ran_s": 120.0, "attempts": 0, "error": None}],
            "acknowledged_ts": None,
        },
    )
    assert single_reload["visible"] is True and single_reload["severity"] == "info" and single_reload["count"] == 1
    assert single_reload["headline"] == "Serwer przeładowany (1×, ostatnio 10:09), działa od 10:10"

    mixed = _call_with_utc_fmt(
        "summarizeRestartsBanner",
        {
            "started_at": "2026-11-26T10:12:00Z",
            "restarts": [
                {"ts": "2026-11-26T10:11:00Z", "kind": "reload", "rc": 3, "ran_s": 40.0, "attempts": 0, "error": None},
                {"ts": "2026-11-26T10:04:00Z", "kind": "exit", "rc": 1, "ran_s": 300.0, "attempts": 0, "error": "OOM"},
            ],
            "acknowledged_ts": None,
        },
    )
    assert mixed["visible"] is True and mixed["severity"] == "warning" and mixed["count"] == 1
    assert "przeładowań: 1" in mixed["headline"] and mixed["latestTs"] == "2026-11-26T10:11:00Z"

    empty = _call_with_utc_fmt(
        "summarizeRestartsBanner",
        {
            "started_at": "2026-11-26T10:12:00Z",
            "restarts": [{"ts": "2026-11-26T10:09:00Z", "kind": "reload", "rc": 3, "ran_s": 120.0, "attempts": 0, "error": None}],
            "acknowledged_ts": "2026-11-26T10:09:00Z",
        },
    )
    assert empty["visible"] is False and empty["count"] == 0 and empty["latestTs"] is None


def test_c4_format_busy_error_all_kinds_and_reload_pending() -> None:
    """Wyrocznia (c) 4: opisy wszystkich 4 rodzajów blokad (`signoff`, `launch`, `qa`, `scan`) oraz `reload_pending`."""
    busy_payload = {
        "status": "error",
        "reason": "server_busy",
        "busy": [
            {"kind": "signoff", "repo": "AgentPulse", "ticket": "AGP-161"},
            {"kind": "launch", "repo": "agentpulse", "ticket": "AGP-120"},
            {"kind": "qa"},
            {"kind": "scan"},
        ],
    }
    text = _run_node(f"console.log(JSON.stringify(SR.formatBusyError({json.dumps(busy_payload)}, 409)));")
    for expected in (
        "odbiór AgentPulse/AGP-161",
        "start workera agentpulse/AGP-120",
        "weryfikacja QA",
        "skan repozytoriów",
    ):
        assert expected in text, f"brak '{expected}' w: {text}"

    pending = _run_node(
        "console.log(JSON.stringify(SR.formatBusyError({ status: 'error', reason: 'reload_pending' }, 409)));"
    )
    assert "przeładowanie serwera" in pending.lower()


def test_c5_format_server_down_banner() -> None:
    """Wyrocznia (c) 5: `503 server_down` zwraca `critical`, liczbę prób, `since`, `error` i wskazówkę Herdr/workerów."""
    payload = {
        "status": "server_down",
        "since": "2026-11-26T10:00:00Z",
        "attempts": 5,
        "error": "SyntaxError w src/server.py:123",
    }
    banner = _call_with_utc_fmt("formatServerDownBanner", payload)
    assert banner == {
        "visible": True,
        "severity": "critical",
        "headline": "Serwer AgentPulse nie wstaje (prób: 5, od 10:00): SyntaxError w src/server.py:123",
        "hint": "Herdr i workerzy działają dalej, start serwera ponawiany co minutę.",
    }
