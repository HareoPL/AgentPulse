"""Lekki serwer HTTP REST AgentPulse wystawiający endpoint GET /api/pulse oraz zasoby statyczne.

Zgodny z decyzją D-01 (zero zewnętrznych zależności, czysty Python)
oraz maszynowym kontraktem contracts/pulse-api.json (D-03).

Endpoint GET /api/pulse zwraca strukturę JSON z kluczami:
- status
- timestamp
- version
- summary
- repositories
"""
from __future__ import annotations

import argparse
import json
import logging
import sqlite3
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from typing import Any

from src.__version__ import __version__
from src.db import build_pulse_payload, init_schema, open_db
from src.scanner import scan_and_save

logger = logging.getLogger("agentpulse.server")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


class PulseRequestHandler(SimpleHTTPRequestHandler):
    """Handler zapytań HTTP dla serwera AgentPulse."""

    server_version = f"AgentPulse/{__version__}"

    def __init__(
        self,
        *args: Any,
        directory: str | Path | None = None,
        db_path: str | Path | None = None,
        db_conn: sqlite3.Connection | None = None,
        repo_root: Path | None = None,
        **kwargs: Any,
    ) -> None:
        self.db_path = db_path
        self.db_conn = db_conn
        self.repo_root = repo_root or Path.cwd()
        # Bezpieczne ustawienie katalogu web/
        web_dir = Path(directory) if directory else (self.repo_root / "web")
        if not web_dir.exists():
            web_dir.mkdir(parents=True, exist_ok=True)
        super().__init__(*args, directory=str(web_dir), **kwargs)

    def do_GET(self) -> None:
        """Obsługuje zapytania GET do REST API oraz plików statycznych."""
        parsed_path = self.path.split("?")[0]

        if parsed_path in ("/api/pulse", "/api/pulse/"):
            self._handle_pulse()
            return

        # Domyślne serwowanie plików statycznych z web/
        super().do_GET()

    def do_OPTIONS(self) -> None:
        """Obsługa CORS preflight dla zapytań przeglądarkowych."""
        self.send_response(204)
        self._send_cors_headers()
        self.end_headers()

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def _handle_pulse(self) -> None:
        """Obsługuje endpoint GET /api/pulse zwracający status, timestamp, summary, repositories."""
        conn = None
        should_close = False
        try:
            if self.db_path:
                conn = open_db(self.db_path)
                should_close = True
            elif self.db_conn:
                conn = self.db_conn
            else:
                actual_db_path = self.repo_root / "agentpulse.db"
                conn = open_db(actual_db_path)
                should_close = True
                init_schema(conn)
                scan_and_save(self.repo_root, conn)

            # Generowanie danych odpowiedzi: status, timestamp, version, summary, repositories
            payload = build_pulse_payload(conn, version=__version__)

            body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(body)
        except Exception as e:
            logger.exception("Błąd podczas generowania odpowiedzi GET /api/pulse")
            err_body = json.dumps(
                {
                    "status": "error",
                    "timestamp": "",
                    "summary": {},
                    "repositories": [],
                    "message": str(e),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(500)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(err_body)))
            self._send_cors_headers()
            self.end_headers()
            self.wfile.write(err_body)
        finally:
            if should_close and conn is not None:
                conn.close()


def create_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: str | Path | None = None,
    db_conn: sqlite3.Connection | None = None,
    web_dir: str | Path | None = None,
    repo_root: Path | None = None,
) -> HTTPServer:
    """Tworzy instancję serwera HTTP AgentPulse."""

    def handler_factory(*args: Any, **kwargs: Any) -> PulseRequestHandler:
        return PulseRequestHandler(
            *args,
            directory=web_dir,
            db_path=db_path,
            db_conn=db_conn,
            repo_root=repo_root,
            **kwargs,
        )

    return HTTPServer((host, port), handler_factory)


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    db_path: Path | None = None,
    web_dir: Path | None = None,
) -> None:
    """Uruchamia serwer HTTP w pętli obsługi zdarzeń."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    repo_root = Path.cwd()
    actual_db_path = db_path or (repo_root / "agentpulse.db")
    conn = open_db(actual_db_path)
    init_schema(conn)

    # Inicjalny skan repozytorium
    scan_and_save(repo_root, conn)
    conn.close()

    server = create_server(host, port, db_path=actual_db_path, web_dir=web_dir, repo_root=repo_root)
    actual_port = server.server_address[1]
    logger.info("Uruchomiono serwer AgentPulse na http://%s:%d (REST API: /api/pulse)", host, actual_port)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Zamykanie serwera AgentPulse...")
    finally:
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Serwer HTTP REST i Dashboard AgentPulse")
    parser.add_argument("--host", default=DEFAULT_HOST, help="Adres nasłuchu")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="Port serwera")
    parser.add_argument("--db", type=Path, default=None, help="Ścieżka do bazy SQLite")
    parser.add_argument("--web", type=Path, default=None, help="Katalog zasobów WWW")
    args = parser.parse_args()

    run_server(args.host, args.port, args.db, args.web)
