---
description: Reguły Git, gałęzi, commitów i stopek decyzji w projekcie AgentPulse
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-29
---
# Reguły Git i GitHub (AgentPulse)

1. **Nazwy gałęzi roboczych:** `<typ>/AGP-<NNN>-<opis>`, gdzie dozwolone typy to:
   `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build`, `ci`, `chore` (oraz `revert` w tematach commitów).
2. **Historia liniowa:** Zakaz merge commitów; aktualizacja gałęzi przez `git rebase main` i `git push --force-with-lease`.
3. **Stopki decyzji wymuszane przez bramki (`commit-msg`):**
   - `Bez-testu`: zmiana kodu produkcyjnego bez dodanego/zmienionego testu (wymaga przyczyny ≥ 10 znaków),
   - `Bez-wersji`: zmiana bez podbicia wersji komponentu,
   - `Mutacja`: nowy plik testowy lub test z ubytkiem asercji (opis kontroli mutacyjnej),
   - `Test-usunięty`: usunięcie pliku testowego (wskazanie, co pokrywa logikę teraz),
   - `Wyrocznia`: sprawdzalne źródło prawdy (`pomiar`, `tag`, `kontrakt`, `norma`, `dokument`, `specyfikacja`, `test-krzyżowy`),
   - `Na-stanowisku` / `Nie-na-urządzeniu`: status weryfikacji na sprzęcie dla ścieżek `BENCH_PATHS`,
   - `Baza`: zachowanie wersji bazowej dla poprawek `fix`,
   - `Refs`: odwołanie do zadania `AGP-NNN`.
4. **Archiwizacja gałęzi:** Gałęzie utrzymaniowe `maint/X.Y` po zakończeniu wsparcia archiwizujemy tagiem `archive/maint/X.Y`.
