# Rejestr decyzji — AgentPulse

Decyzje właściciela, które zmieniają sposób działania produktu, kontraktu lub procesu.
Numeracja ciągła (D-01, D-02, …), bez ponownego użycia. Decyzji nie usuwamy — zastąpioną oznaczamy „zastąpiona przez D-NN”.

| ID | Data | Kontekst (pytanie, fakty) | Decyzja | Skutki (co zmienia, czego nie robimy) | Status |
|---|---|---|---|---|---|
| D-01 | 2026-10-29 | Jaki stos technologiczny dla interfejsu webowego? | Zero zewnętrznych zależności frontendowych (Vanilla JS/CSS, serwowane z Pythona) | Brak bundlerów i zależności npm; statyczne pliki w `web/` walidowane testami kontraktowymi | obowiązuje |
| D-02 | 2026-10-29 | Jak zarządzać współbieżnością SQLite? | Wymuszony tryb WAL (`PRAGMA journal_mode=WAL;`) i `busy_timeout=5000;` wg wzorca z Second Brain | Bezpieczny równoległy odczyt/zapis skanera i serwera HTTP bez zewnętrznego silnika DB | obowiązuje |
| D-03 | 2026-10-29 | Jak zabezpieczyć granice API? | Maszynowy kontrakt JSON Schema `contracts/pulse-api.schema.json` walidowany w testach `pytest` | Każda zmiana endpointu lub pola wymaga najpierw aktualizacji kontraktu i testu parzystości | obowiązuje |
| D-04 | 2026-10-29 | Poziom rygoru bramek Git i Orkiestry Agentów? | Pełne uzbrojenie Standardu 1.8.5 (`FENCE_REQUIRED=1`, `REQUIRE_ORACLE=1`, `REQUIRE_BASE=1`, `REQUIRE_REFS=1`) oraz autoryzacja biblioteki skilli Second Brain | Każdy commit produkcyjny wymaga płotu w `docs/tasks/AGP-NNN.md` i stopki wyroczni | obowiązuje |
