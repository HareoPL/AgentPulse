# Backlog — tickety zadań, odstępstw i długu z kryterium zamknięcia (AgentPulse)

Każde odstępstwo zarejestrowane w `contracts/*.json` (sekcja `deviations`), każde pominięcie testu i każdy znacznik `TODO(AGP-NNN)` wskazuje ticket z tej listy.

| Ticket | Temat | Zakres zmiany | Kryterium zamknięcia |
|---|---|---|---|
| `AGP-001` | Inicjalizacja repozytorium i przykładowego kontraktu | Struktura Standardu 1.8.5, hooki Git, zamknięcie przykładowego odstępstwa w `contracts/example-fields.json` | **ZAMKNIĘTY** — zielony `scripts/hooks/selftest.sh` oraz `pytest tests/contract -q` |
| `AGP-002` | Kontrakt maszynowy Pulse REST API i test parzystości | `contracts/pulse-api.json`, `contracts/pulse-api.schema.json`, `contracts/README.md`, `tests/contract/test_pulse_contract.py` | **ZAMKNIĘTY** — Walidacja schematu JSON Schema i zielony wynik `pytest tests/contract/test_pulse_contract.py -q` (`docs/tasks/AGP-002.md`) |
| `AGP-003` | Skaner repozytoriów Git i baza danych SQLite WAL | `src/__init__.py`, `src/__version__.py`, `src/db.py`, `src/scanner.py`, `tests/test_db.py`, `tests/test_scanner.py` | **ZAMKNIĘTY** — Aktywne `PRAGMA journal_mode=WAL` i `busy_timeout=5000` (wg `D-02`), ekstrakcja płotów i stopek Git, zielony `pytest tests/test_db.py tests/test_scanner.py -q` (`docs/tasks/AGP-003.md`) |
| `AGP-004` | Serwer HTTP REST (`GET /api/pulse`) | `src/server.py`, `src/__version__.py`, `tests/test_server.py`, `tests/contract/test_pulse_contract.py`, `contracts/pulse-api.json` | **ZAMKNIĘTY** — Endpoint `GET /api/pulse` zgodny ze schematem `contracts/pulse-api.schema.json`, zamknięte odstępstwa producenta i zielony `pytest tests/ -q` (`docs/tasks/AGP-004.md`) |
| `AGP-005` | Dashboard WWW (HTML5 / CSS3 / Vanilla JS) | `web/index.html`, `web/styles.css`, `web/app.js`, `src/__version__.py`, `tests/contract/test_pulse_contract.py`, `contracts/pulse-api.json` | **ZAMKNIĘTY** — Wizualizacja metryk w przeglądarce bez zewnętrznych zależności (`D-01`), `"deviations": []` w `contracts/pulse-api.json` i zielony `pytest tests/contract/test_pulse_contract.py -q` (`docs/tasks/AGP-005.md`) |
