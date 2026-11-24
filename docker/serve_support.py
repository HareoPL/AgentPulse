#!/usr/bin/env python3
"""Narzędzie pomocnicze pętli `docker/serve.sh`: zapis restartów i strona awaryjna 503 (AGP-135).

Moduł używa wyłącznie biblioteki standardowej Pythona (bez importu `src/`), ponieważ musi działać
również wtedy, gdy kod w `src/` nie daje się zaimportować (np. błąd składni po odbiorze).
"""
from __future__ import annotations

import argparse
import html
import json
import logging
import os
import re
import signal
import sys
import threading
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Sequence

logger = logging.getLogger("agentpulse.serve_support")

MAX_RESTART_ROWS = 200
RETRY_AFTER_SECONDS = "60"
APP_PREFIX = "/app/"
VALID_KINDS = ("reload", "exit", "failed_start", "fallback")
EXCEPTION_RE = re.compile(r"^([A-Za-z_]\w*(?:Error|Exception|Exit))\b(?::|\s*$)")
FILE_LINE_RE = re.compile(r'File "([^"]+)", line (\d+)')


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _restarts_path() -> Path:
    ws_root = os.environ.get("AGENTPULSE_WORKSPACE_ROOT") or "/workspace"
    return Path(ws_root) / ".apcfg" / "server_restarts.jsonl"


def _normalize_trace_path(raw_path: str) -> str:
    normalized = raw_path.replace("\\", "/")
    if normalized.startswith(APP_PREFIX):
        return normalized[len(APP_PREFIX):]
    return normalized


def extract_error(stderr_text: str, rc: int, kind: str) -> str | None:
    """Wyciąga typ ostatniego wyjątku i ostatni wpis `File ..., line ...` (bez treści komunikatu)."""
    if kind == "reload":
        return None
    exc_type: str | None = None
    last_location: tuple[str, str] | None = None
    for line in stderr_text.splitlines():
        file_match = FILE_LINE_RE.search(line)
        if file_match:
            last_location = (_normalize_trace_path(file_match.group(1)), file_match.group(2))
        exc_match = EXCEPTION_RE.match(line)
        if exc_match:
            exc_type = exc_match.group(1)
    if exc_type is None:
        return f"kod wyjścia {rc}"
    if last_location is not None:
        return f"{exc_type} w {last_location[0]}:{last_location[1]}"
    return exc_type


def _read_stderr_file(stderr_path: Path | None) -> str:
    if stderr_path is None or not stderr_path.is_file():
        return ""
    try:
        return stderr_path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("Nie odczytano pliku stderr %s: %s", stderr_path, exc)
        return ""


def _write_lines_atomic(target: Path, lines: list[str]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_name(f"{target.name}.{os.getpid()}.tmp")
    content = "\n".join(lines) + "\n"
    try:
        with open(tmp_path, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def record_restart(
    kind: str,
    rc: int,
    ran_s: float,
    attempts: int,
    stderr_path: Path | None,
) -> int:
    """Dopisuje wpis restartu do `.apcfg/server_restarts.jsonl` (atomowo, limit 200 wierszy)."""
    stderr_text = _read_stderr_file(stderr_path)
    error = extract_error(stderr_text, rc, kind)
    entry: dict[str, Any] = {
        "ts": _utc_now_iso(),
        "kind": kind,
        "rc": int(rc),
        "ran_s": round(float(ran_s), 3),
        "attempts": int(attempts),
        "error": error,
    }
    target = _restarts_path()
    try:
        existing: list[str] = []
        if target.is_file():
            existing = [ln for ln in target.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
        existing.append(json.dumps(entry, ensure_ascii=False))
        _write_lines_atomic(target, existing[-MAX_RESTART_ROWS:])
    except OSError as exc:
        logger.error("Nie zapisano zdarzenia restartu do %s: %s", target, exc)
    if error is not None:
        sys.stdout.write(error + "\n")
        sys.stdout.flush()
    return 0


def render_fallback_html(since: str, attempts: int, error: str) -> str:
    """Buduje statyczną stronę awaryjną 503 bez skryptów, formularzy i śladu stosu."""
    safe_since = html.escape(since, quote=True)
    safe_error = html.escape(error, quote=True)
    return (
        "<!DOCTYPE html>\n"
        '<html lang="pl">\n'
        "<head>\n"
        '  <meta charset="utf-8">\n'
        '  <meta name="viewport" content="width=device-width, initial-scale=1">\n'
        "  <title>AgentPulse — serwer nie wstaje</title>\n"
        "  <style>\n"
        "    body { font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; margin: 0; padding: 2rem; }\n"
        "    main { max-width: 40rem; margin: 4rem auto; background: #1e293b; border: 1px solid #334155; border-radius: 12px; padding: 2rem; }\n"
        "    h1 { margin-top: 0; font-size: 1.5rem; color: #f87171; }\n"
        "    dl { display: grid; grid-template-columns: max-content 1fr; gap: 0.5rem 1rem; }\n"
        "    dt { color: #94a3b8; font-weight: 600; }\n"
        "    dd { margin: 0; }\n"
        "    code { background: #0f172a; padding: 0.15rem 0.35rem; border-radius: 4px; }\n"
        "    p { line-height: 1.5; }\n"
        "  </style>\n"
        "</head>\n"
        "<body>\n"
        "  <main>\n"
        "    <h1>AgentPulse — serwer nie wstaje</h1>\n"
        "    <dl>\n"
        f"      <dt>Od:</dt><dd>{safe_since}</dd>\n"
        f"      <dt>Liczba prób:</dt><dd>{int(attempts)}</dd>\n"
        f"      <dt>Ostatni błąd:</dt><dd><code>{safe_error}</code></dd>\n"
        "    </dl>\n"
        "    <p>Herdr i workerzy działają dalej, start serwera ponawiany co minutę.</p>\n"
        "    <p>Wskazówka: cofnij zmianę na <code>main</code> albo sprawdź <code>docker logs agentpulse-appliance</code>.</p>\n"
        "  </main>\n"
        "</body>\n"
        "</html>\n"
    )


class _FallbackHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        handler_cls: type[BaseHTTPRequestHandler],
        *,
        since: str,
        attempts: int,
        error: str,
    ) -> None:
        super().__init__(server_address, handler_cls)
        self.fallback_since = since
        self.fallback_attempts = attempts
        self.fallback_error = error


class _FallbackRequestHandler(BaseHTTPRequestHandler):
    """Celowo działa bez straży D-19: zwraca wyłącznie 503 z `since`, `attempts` i typem błędu."""

    server: _FallbackHTTPServer

    def log_message(self, format: str, *args: object) -> None:
        return

    def _reply(self, *, send_body: bool) -> None:
        path = self.path.split("?", 1)[0]
        if path.startswith("/api/"):
            payload = {
                "status": "server_down",
                "since": self.server.fallback_since,
                "attempts": self.server.fallback_attempts,
                "error": self.server.fallback_error,
            }
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            content_type = "application/json; charset=utf-8"
        else:
            body = render_fallback_html(
                self.server.fallback_since,
                self.server.fallback_attempts,
                self.server.fallback_error,
            ).encode("utf-8")
            content_type = "text/html; charset=utf-8"
        self.send_response(503)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", RETRY_AFTER_SECONDS)
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def do_GET(self) -> None:
        self._reply(send_body=True)

    def do_POST(self) -> None:
        self._reply(send_body=True)

    def do_HEAD(self) -> None:
        self._reply(send_body=False)

    def do_PUT(self) -> None:
        self._reply(send_body=True)

    def do_DELETE(self) -> None:
        self._reply(send_body=True)

    def do_OPTIONS(self) -> None:
        self._reply(send_body=True)


def run_fallback(since: str, attempts: int, error: str, port: int, host: str = "0.0.0.0") -> int:
    """Uruchamia serwer strony awaryjnej 503 i zamyka go czysto po sygnale TERM/INT."""
    server = _FallbackHTTPServer(
        (host, port),
        _FallbackRequestHandler,
        since=since,
        attempts=attempts,
        error=error,
    )
    stopping = threading.Event()

    def _on_signal(_signum: int, _frame: Any) -> None:
        if stopping.is_set():
            return
        stopping.set()
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _on_signal)
    signal.signal(signal.SIGINT, _on_signal)
    try:
        server.serve_forever()
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Wsparcie pętli serve.sh: zapis restartów i strona awaryjna 503")
    sub = parser.add_subparsers(dest="command", required=True)

    rec = sub.add_parser("record", help="Zapisz zdarzenie restartu do server_restarts.jsonl")
    rec.add_argument("--kind", required=True, choices=VALID_KINDS)
    rec.add_argument("--rc", required=True, type=int)
    rec.add_argument("--ran", required=True, type=float)
    rec.add_argument("--attempts", required=True, type=int)
    rec.add_argument("--stderr", type=Path, default=None)

    fb = sub.add_parser("fallback", help="Uruchom stronę awaryjną 503")
    fb.add_argument("--since", required=True)
    fb.add_argument("--attempts", required=True, type=int)
    fb.add_argument("--error", required=True)
    fb.add_argument("--port", required=True, type=int)
    fb.add_argument("--host", default="0.0.0.0")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, format="[serve-support] %(levelname)s: %(message)s")
    args = build_parser().parse_args(argv)
    if args.command == "record":
        return record_restart(args.kind, args.rc, args.ran, args.attempts, args.stderr)
    return run_fallback(args.since, args.attempts, args.error, args.port, host=args.host)


if __name__ == "__main__":
    sys.exit(main())
