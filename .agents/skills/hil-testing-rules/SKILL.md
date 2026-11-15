---
name: hil-testing-rules
description: >-
  Zasady budowy testów kontraktowych (pr-safe) oraz testów sprzętowych HIL (live-bench).
  Aktywuj przy tworzeniu testów w tests/contract/ oraz tests/external/.
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-24
  triggers: pytest, contract, parity, hil, live-bench, mutacja, wyrocznia
  role: specialist
  scope: testing
---
# Zasady Testów Kontraktowych i Sprzętowych (HIL)

1. **Niezależna wyrocznia:** Test nigdy nie kopiuje wzorca z kodu produkcyjnego. Wyrocznią jest plik w `contracts/*.json`, pomiar z urządzenia lub specyfikacja protokołu.
2. **Zakaz usypiania w testach pr-safe:** W katalogach testów jednostkowych i kontraktowych obowiązuje bezwzględny zakaz używania `time.sleep()`. Używaj zegara wirtualnego lub wyzwalania zdarzeń.
3. **Kontrola mutacyjna (Stopka `Mutacja:`):** Przed zatwierdzeniem nowego testu celowo zepsuj kod produkcyjny (np. zmień znak, przesuń bit, zakomentuj warunek) i upewnij się, że test robi się czerwony.
4. **Dowód sprzętowy (`live-*`):** Skrypty w `tests/external/` zapisują surowe ślady komunikacji oraz wyliczają sumę kontrolną SHA-256 na potrzeby stopki `Na-stanowisku:` i `RELEASES.md`.
