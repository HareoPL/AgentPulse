# Charakterystyka projektu — AgentPulse (AGP)

## A. Identyfikacja

| Pole | Wartość | Źródło |
|---|---|---|
| ⛔ Nazwa projektu (`AgentPulse`) | AgentPulse | Właściciel |
| ⛔ Prefiks ticketów (`AGP`, np. `PRJ` → `AGP-123`) | AGP | Właściciel |
| ⛔ Właściciel decyzji (rozstrzyga D-NN, zatwierdza operacje nieodwracalne) | Właściciel (Jan) | Właściciel |
| Zespół (osoby, role) | Właściciel + Zespół Agentów AI | Właściciel |
| ⛔ Repozytoria (lista; monorepo czy wiele repo; które są w zakresie) | Monorepo `AgentPulse` | Właściciel |
| ⛔ Remote i gospodarz | Lokalne repozytorium Git (opcjonalny remote GitHub) | Właściciel |
| Tracker zadań | `docs/plans/backlog.md` + Płoty zadań `docs/tasks/AGP-NNN.md` | Standard (`scripts/hooks/STANDARD_VERSION`) |
| Język dokumentacji i komentarzy | Polski (kod i identyfikatory techniczne po angielsku) | Standard (`scripts/hooks/STANDARD_VERSION`) |

## B. Komponenty

| Komponent | Katalog | Typ | Język i stos | Build | Testy dziś | Testowalny na hoście? | Plik wersji | Artefakt |
|---|---|---|---|---|---|---|---|---|
| Core Backend / Scanner | `src/` | narzędzie / backend | Python 3.10+, SQLite (WAL) | brak (skryptowy) | `pytest tests/` | Tak (100% bez sieci) | `src/__version__.py` | pakiet / moduł |
| Web Dashboard | `web/` | frontend | HTML5, CSS3, Vanilla JS | brak (statyczny) | testy kontraktowe | Tak | `src/__version__.py` | pliki statyczne |

## C. Granice między komponentami — kandydaci na kontrakty

| Granica | Producent → konsument(y) | Gdzie zdefiniowana | Czy rozjazd już się zdarzył? | Kontrakt? |
|---|---|---|---|---|
| Pulse REST API | `src/server.py` → `web/app.js` | `contracts/pulse-api.json` | Nie (nowy projekt) | Tak (`contracts/pulse-api.json` + `contracts/pulse-api.schema.json`) |

## D. Środowiska i tryby testów

| Pole | Wartość |
|---|---|
| ⛔ Czy można uruchamiać Docker na stanowiskach? | Nie wymagany (100% testowalny lokalnie w Pythonie) |
| ⛔ Czy jest CI? | Lokalne bramki Git hooks (pre-commit, commit-msg, selftest.sh) |
| Tryb `pr-safe` (bez sprzętu i sieci) — co obejmie | Wszystkie testy jednostkowe skanera, bazy SQLite i kontraktu API (`pytest tests/`) |
| Tryby `live-*` | N/A (brak fizycznego sprzętu w tym projekcie) |
| Narzędzia lokalne | Python 3.10+, Git |

## E. Wydania i wersje

| Pole | Wartość |
|---|---|
| Schemat wersji | SemVer (`0.1.0`, `0.2.0`...) |
| Starsze linie wymagające poprawek | Brak |
| Wdrożenie | Uruchomienie lokalne: `python -m src.server` |
| Rollback | Git revert / checkout |

## F. Git — stan docelowy

| Pole | Wartość |
|---|---|
| Nazwa gałęzi głównej | `main` |
| Docelowa metoda scalania PR | **rebase** (zachowuje commity ze stopkami `Wyrocznia:`, `Mutacja:`) |
| Progi życia gałęzi | 14 dni przegląd, 90 dni archiwizacja |
| Ochrona gałęzi | `BLOCK_DIRECT_PUSH=0` w `scripts/hooks/gates.conf` (od inicjalizacji): admin pracujący sam integruje `ff-only` na `main`; PR i ochrona `main` po przejściu na Gitea w S-17 (D-22 mapy drogi `ekosystem`) |

## H. Polityka pracy AI

| Pole | Wybór |
|---|---|
| ⛔ Integracja wyłącznie przez PR | **nie (dziś)** — `BLOCK_DIRECT_PUSH=0`, `ff-only` admina; PR dla pozostałych użytkowników po S-17 (D-22 mapy drogi `ekosystem`) |
| ⛔ Operacje git wykonywane przez AI | **A**: AI commituje lokalnie na gałęzi roboczej; push i merge po decyzji właściciela |
| Stopki narzędzi w commitach | **zakazane** (czysta historia autora) |
| Stopka `Refs: KLUCZ-NNN` w commitach | **wymagana** (`REQUIRE_REFS=1`) |
| Cztery nawyki seniora | `REQUIRE_ORACLE=1`, `REQUIRE_BASE=1`, `FENCE_REQUIRED=1` |

## J. Biblioteki wiedzy (skille)

Warstwa wiedzy dobrana do stosu z sekcji B (Python + Web, bez sprzętu). Synchronizację skilli i ról z Second Brain
wykonuje `sync_canon.py` wg profilu kanonu; import nowych skilli wyłącznie przez `scripts/hooks/import-skill.sh`.

| Pole | Wartość |
|---|---|
| Dozwolone biblioteki zewnętrzne (`SET@@SKILL_SOURCES@@owner/repo@<sha> …`) | `secondbrain/skills` (pełny SHA w `scripts/hooks/gates.conf`) |
| Skille projektu | `kb-note-authoring`, `three-layers-planning` (`.claude/skills/_INVENTORY.md`) |
| Profil kanonu (`full` domyślnie · `python-web` · `embedded` · `kicad`, lista po przecinku) | python-web |

## I. Rejestr decyzji właściciela

| ID | Pytanie | Decyzja | Data |
|---|---|---|---|
| D-01 | Jaki stos technologiczny dla interfejsu? | Zero zewnętrznych zależności frontendowych (Vanilla JS/CSS, serwowane z Pythona). | 2026-10-29 |
| D-02 | Jak zarządzać współbieżnością SQLite? | Wymuszony tryb WAL (`PRAGMA journal_mode=WAL;`) i `busy_timeout=5000;` wg wzorca z Second Brain. | 2026-10-29 |
| D-03 | Jak zabezpieczyć granice API? | Maszynowy kontrakt JSON Schema `contracts/pulse-api.schema.json` walidowany w testach `pytest`. | 2026-10-29 |
| D-04 | Poziom rygoru bramek Git? | Pełne uzbrojenie Standardu 1.8.5 (`BLOCK_DIRECT_PUSH=1`, `FENCE_REQUIRED=1`, `REQUIRE_ORACLE=1`, `REQUIRE_REFS=1`). Adnotacja 2026-12-05: `gates.conf` od inicjalizacji ma `BLOCK_DIRECT_PUSH=0` (`ff-only` admina, D-22 mapy drogi `ekosystem`); wersja standardu w `scripts/hooks/STANDARD_VERSION`. | 2026-10-29 |
