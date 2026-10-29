# CLAUDE.md — Kanon pracy w repozytorium AgentPulse (AGP)

Charakterystyka projektu: [docs/PROJECT_PROFILE.md](docs/PROJECT_PROFILE.md).
Przewodnik standardu dla ludzi: [docs/standard-prowadzenia-projektu.md](docs/standard-prowadzenia-projektu.md).
Procedura wdrożeniowa i operacyjna AI: [docs/Guide_Senior_Standard/DLA_AI.md](docs/Guide_Senior_Standard/DLA_AI.md).

## Układ repozytorium i Orkiestra Agentów
| Katalog | Zawartość | Odpowiedzialny Agent |
|---|---|---|
| `contracts/` | kontrakty maszynowe JSON + schematy (jedno źródło prawdy) | `architect-planner` / `contract-fence-reviewer` |
| `docs/tasks/` | **Płoty zadań** (`AGP-NNN.md`) — wyznaczają dozwolone ścieżki | pisze Człowiek / proponuje `architect-planner` |
| `docs/` | `CHANGELOG.md`, `decisions.md` (D-NN), `plans/backlog.md` | wszyscy wg płotu |
| `tests/` | `contract/` (parzystość), `external/` (dowody sprzętowe HIL) | `qa-hil-engineer` |
| `.claude/agents/` | definicje wyspecjalizowanych agentów wykonawczych i recenzentów | właściciel |
| `.claude/skills/` | zweryfikowana wiedza domenowa (sprawdzana przez `_INVENTORY.md`) | import przez `import-skill.sh` |

## Przed każdym commitem (Nienaruszalne zasady Standardu 1.8.5)
1. Hooki instalowane po sklonowaniu: `bash scripts/hooks/install.sh`. **`--no-verify` jest bezwzględnie zakazane.**
2. **Płot zadania (`FENCE_REQUIRED=1`):** Każdy commit produkcyjny wymaga `Refs: AGP-NNN` i pliku `docs/tasks/AGP-NNN.md`. Zmiana pliku poza sekcją `## Dozwolone ścieżki` jest automatycznie odrzucana przez hook `commit-msg`.
3. **Zmiana kodu produkcyjnego:** wymaga w tym samym commicie testu, podbicia wersji komponentu i wpisu w `docs/CHANGELOG.md` (wyjątki wyłącznie ze stopką `Bez-testu:` / `Bez-wersji:` ≥ 10 znaków; nowy test wymaga stopki `Mutacja:`).
4. **Cztery nawyki seniora:**
   - `feat`/`fix`/`perf` wymaga stopki `Wyrocznia: <pomiar|tag|kontrakt|norma|dokument|specyfikacja|test-krzyżowy> ...`,
   - ścieżki sprzętowe (`fw/`, `bsp/`, `drivers/`, `hw/`) wymagają `Na-stanowisku: ...` albo uczciwego `Nie-na-urządzeniu: ...`,
   - każdy `fix` wymaga stopki `Baza: ...`.
5. **Przegląd subagenta:** Przed commitem dotykającym ISR, DMA, RTOS, muteksów lub rejestrów uruchom `/review-firmware --diff`.
6. **Odbiór autora w PR:** Sekcji `## Odbiór autora` w opisie PR asystent AI nigdy nie wypełnia.
