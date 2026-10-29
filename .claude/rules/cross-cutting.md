---
description: Reguły przekrojowe projektu AgentPulse i cztery nawyki seniora
metadata:
  version: "1.0.0"
  last-reviewed: 2026-10-29
---
# Reguły przekrojowe (AgentPulse)

1. **Ślad zamiast obejścia:** Każde odstępstwo od standardu wymaga jawnej stopki w komunikacie commita (`Bez-testu`, `Bez-wersji`, `Mutacja`, `Test-usunięty`, `Wyrocznia`, `Na-stanowisku`, `Nie-na-urządzeniu`, `Baza`).
2. **Płot zadania (`FENCE_REQUIRED=1`):** Żaden agent wykonawczy nie modyfikuje plików spoza sekcji `## Dozwolone ścieżki` w `docs/tasks/AGP-NNN.md`.
