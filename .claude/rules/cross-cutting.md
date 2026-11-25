---
description: Reguły przekrojowe projektu AgentPulse i cztery nawyki seniora
metadata:
  version: "1.2.0"
  last-reviewed: 2026-11-25
---
# Reguły przekrojowe (AgentPulse)

1. **Ślad zamiast obejścia:** Każde odstępstwo od standardu wymaga jawnej stopki w komunikacie commita (`Bez-testu`, `Bez-wersji`, `Mutacja`, `Test-usunięty`, `Wyrocznia`, `Na-stanowisku`, `Nie-na-urządzeniu`, `Baza`, `Wyjątek-jakości`). Przy włączonej bramce jakości (`QUALITY_GATE` = `warn` / `block`) nowy plik / nowa funkcja i pozycja spoza listy startowej muszą mieścić się poniżej progu blokady normy jakości kodu; wyjątek wymaga stopki `Wyjątek-jakości: <pozycja> — <powód>` i dopisania pozycji do listy startowej (`QUALITY_BASELINE`) w tym samym commicie.
2. **Płot zadania (`FENCE_REQUIRED=1`):** Żaden agent wykonawczy nie modyfikuje plików spoza sekcji `## Dozwolone ścieżki` w `docs/tasks/AGP-NNN.md`. **Pre-flight płotu:** agent wykonawczy przed pierwszą zmianą pliku czyta cały płot i porównuje go z kodem gałęzi; gdy wymaganie potrzebuje pliku spoza `## Dozwolone ścieżki`, „Decyzje, których asystent nie podejmuje” zabraniają tego, czego wymaga sekcja zachowania albo „Wyrocznia”, „Stan obecny” opisuje inne zachowanie niż kod (inne numery linii to nie rozbieżność) albo zadanie z `> **Wymaga:**` nie jest zamknięte — zatrzymuje się bez zmian w plikach, opisuje rozbieżność i pyta Właściciela. Płot zmienia tylko człowiek. Granica kodu produkcyjnego to `PROD_PATHS` (`^(src/|web/)`) ∪ `VERSION@@`; przy `FENCE_LOCK=1` na gałęzi zadania „Dozwolone ścieżki” czytane są z `main`, a zmiana własnego płotu dozwolona jest wyłącznie w sekcji `## Odbiór` (droga człowieka: commit płotu z `Refs: AGP-001` na `main`).
