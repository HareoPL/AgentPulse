# Backlog — tickety odstępstw i długu z kryterium zamknięcia (AgentPulse)

Każde odstępstwo zarejestrowane w `contracts/*.json` (sekcja `deviations`), każde pominięcie testu i każdy znacznik `TODO(AGP-NNN)` wskazuje ticket z tej listy.

| Ticket | Temat | Zakres zmiany | Kryterium zamknięcia |
|---|---|---|---|
| AGP-001 | Przykładowe odstępstwo skali paliwa ze starter-kitu | `contracts/example/consumer.py`, `contracts/example-fields.json` | Poprawa skali w konsumencie na 0.1, usunięcie wpisu z `deviations`, zielony `pytest tests/contract` |
