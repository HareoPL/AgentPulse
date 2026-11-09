---
description: Reguły przekrojowe projektu AgentPulse i cztery nawyki seniora
metadata:
  version: "1.0.1"
  last-reviewed: 2026-11-09
---
# Reguły przekrojowe (AgentPulse)

1. **Ślad zamiast obejścia:** Każde odstępstwo od standardu wymaga jawnej stopki w komunikacie commita (`Bez-testu`, `Bez-wersji`, `Mutacja`, `Test-usunięty`, `Wyrocznia`, `Na-stanowisku`, `Nie-na-urządzeniu`, `Baza`).
2. **Płot zadania (`FENCE_REQUIRED=1`):** Żaden agent wykonawczy nie modyfikuje plików spoza sekcji `## Dozwolone ścieżki` w `docs/tasks/AGP-NNN.md`. **Pre-flight płotu:** agent wykonawczy przed pierwszą zmianą pliku czyta cały płot i porównuje go z kodem gałęzi; gdy wymaganie potrzebuje pliku spoza `## Dozwolone ścieżki`, „Decyzje, których asystent nie podejmuje” zabraniają tego, czego wymaga sekcja zachowania albo „Wyrocznia”, „Stan obecny” opisuje inne zachowanie niż kod (inne numery linii to nie rozbieżność) albo zadanie z `> **Wymaga:**` nie jest zamknięte — zatrzymuje się bez zmian w plikach, opisuje rozbieżność i pyta Właściciela. Płot zmienia tylko człowiek.
