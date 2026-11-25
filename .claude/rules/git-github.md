---
description: Reguły Git, gałęzi, commitów i stopek decyzji w projekcie AgentPulse
metadata:
  version: "1.1.1"
  last-reviewed: 2026-11-25
---
# Reguły Git i GitHub (AgentPulse)

1. **Nazwy gałęzi roboczych:** `<typ>/AGP-<NNN>-<opis>`, gdzie dozwolone typy to:
   `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build`, `ci`, `chore` (oraz `revert` w tematach commitów).
2. **Historia liniowa:** Zakaz merge commitów; aktualizacja gałęzi przez `git rebase main` i `git push --force-with-lease`.
3. **Stopki decyzji wymuszane przez bramki (`commit-msg`):**
   - `Bez-testu`: zmiana kodu produkcyjnego bez dodanego/zmienionego testu (wymaga przyczyny ≥ 10 znaków),
   - `Bez-wersji`: zmiana w ścieżce `VERSION@@` lub regule bez podbicia wersji komponentu (ścieżki wyłącznie w `PROD_PATHS` nie wymagają podbicia wersji ani wpisu w CHANGELOG),
   - `Mutacja`: nowy plik testowy lub test z ubytkiem asercji (opis kontroli mutacyjnej),
   - `Test-usunięty`: usunięcie pliku testowego (wskazanie, co pokrywa logikę teraz),
   - `Wyrocznia`: sprawdzalne źródło prawdy (`pomiar`, `tag`, `kontrakt`, `norma`, `dokument`, `specyfikacja`, `test-krzyżowy`),
   - `Na-stanowisku` / `Nie-na-urządzeniu`: status weryfikacji na sprzęcie dla ścieżek `BENCH_PATHS`,
   - `Baza`: zachowanie wersji bazowej dla poprawek `fix`,
   - `Wyjątek-jakości`: (`QUALITY_GATE` = `warn` / `block` w `gates.conf`; `commit-msg`, `pre-push`, `check-range.sh`): `Wyjątek-jakości: <ścieżka>[::<nazwa_kwalifikowana>] — <powód>` — jedna linia na pozycję ponad progiem blokady normy jakości kodu, razem z dopisaniem tej pozycji do listy startowej (`QUALITY_BASELINE`) w tym samym commicie; pozycja dopisana do listy bez stopki = ✗. Wyjątek to decyzja człowieka, nie sposób na przejście bramki,
   - `Refs`: odwołanie do zadania `AGP-NNN`.
4. **Archiwizacja gałęzi:** Gałęzie utrzymaniowe `maint/X.Y` po zakończeniu wsparcia archiwizujemy tagiem `archive/maint/X.Y`.
