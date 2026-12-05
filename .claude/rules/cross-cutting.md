---
description: Zasady przekrojowe AgentPulse — układ repo, obowiązki przed commitem, tryby testów, wersje, kontrakty, nawyki
metadata:
  version: "1.3.0"
  last-reviewed: "2026-12-04"
---

# AgentPulse — zasady przekrojowe

## Układ repozytorium
`contracts/` — artefakty maszynowe czytane przez testy, bramki, build; `docs/` — dla człowieka (`plans/backlog.md`,
`decisions.md`, `CHANGELOG.md`, `tasks/`); `tests/` — `contract/`, atrapy, `external/` z dowodami; `<komponent>/tests/` —
jednostkowe przy module; `docker/` — przebieg recenzenta; `scripts/hooks/`, `scripts/git/` — bramki bez sieci;
`.claude/rules/` — kanon AI; `.claude-notes/` (opcja) — baza wiedzy. Bramki, testy i build zależą tylko od plików
jadących z produktem; plany robocze i raporty poza repo.

## Przed każdym commitem
`scripts/hooks/pre-commit` (po klonie `bash scripts/hooks/install.sh`) uruchamia bramki wg `scripts/hooks/gates.conf`;
**`git commit --no-verify` jest zakazane**, a CI (`check-range.sh`) powtarza bramki na diffie PR.

| Zmiana w… | Obowiązkowe |
|---|---|
| `src/`, `web/` (`PROD_PATHS`, bez `VERSION@@`) | `pytest tests/` zielone, wpis w `docs/CHANGELOG.md`, zmiana logiki = zmiana testu; `src/__version__.py` wg płotu |
| kod produkcyjny (`PROD_PATHS` ∪ `VERSION@@`) bez zmiany testu | `Bez-testu: <przyczyna>`; `Wyrocznia:`, `Baza:`, `FENCE_REQUIRED` dla obu |
| `VERSION@@` albo reguła | podbicie wersji (reguła: `metadata.version`) i CHANGELOG albo `Bez-wersji: <przyczyna>`; sama `PROD_PATHS` — bez wersji |
| testy | `skip`/`xfail`/`@Disabled` tylko z `AGP-NNN`; wyrocznia niezależna od kodu; nowy → `Mutacja:`, usunięty → `Test-usunięty:` |
| kod przy `QUALITY_GATE` = `warn`/`block` | poniżej progu blokady albo `Wyjątek-jakości:` + pozycja w `QUALITY_BASELINE` w tym samym commicie |
| `*.sh` | bash 3.2 / BSD: bez `mapfile`, `declare -A`, `${x^^}`, `readlink -f`, `sed -i`, `grep -P`, `xargs -r`, `sort -V`; wyjątek `# portable-ok` |
| `scripts/hooks/**` | `selftest.sh` zielony (przypadek negatywny i pozytywny każdej bramki) |
| `.claude/skills/**` | wpis w `_INVENTORY.md`; import tylko `scripts/hooks/import-skill.sh` (`SKILL_SOURCES`, kwarantanna, `validate_skill.py`, D-NN), nigdy w trakcie zadania |
| `contracts/` | `tests/contract` zielone; rozjazd = aktualizacja kontraktu albo odstępstwo z ticketem |
| `CLAUDE.md`, `.claude/rules/`, `docker/` | odwołania istnieją, bez niewypełnionych znaczników szablonu (`PLACEHOLDER_RE` w `gates.conf`, `<SHA>`) |

Bramka TEST biegnie na eksporcie indeksu (`TEST_ON_INDEX=1`), zakres obejmuje usunięcia. Hook sprawdza obecność testu,
wersji i stopek, nie ich jakość (to przegląd PR). Przy `FENCE_LOCK=1` „Dozwolone ścieżki” czytane są z `MAIN`, a własny
płot zmienia się tylko w `## Odbiór`. `PLUGIN_PROJECT_GLOB` pilnuje, by nowy komponent miał dyrektywę `VERSION@@`.

## Tryby testów
`pr-safe` — bez sprzętu, sieci i `sleep` jako synchronizacji; `live-*` — brak (projekt bez sprzętu, profil D). Wynik `pr-safe` nigdy
nie udaje `live-*`; czego nie uruchomiono — mówimy wprost. Komponent nietestowalny na hoście jest „gotowy” dopiero po
buildzie bez ostrzeżeń, artefakcie z SHA-256 i przebiegu `live-*` z dowodem w `tests/external/`.

## Wersje, środowiska, kontrakty
- Plik wersji: `src/__version__.py` (wspólny dla `src/` i `web/`). Wdrożenie tylko z tagu na `main`/`maint/X.Y`, wpis w `RELEASES.md`
  (wersja, tag, commit, SHA-256, gdzie, kiedy), po zgodzie właściciela z planem wycofania; wersja w artefakcie = tag (`TAG_VERSION`).
- Narzędzia w kontenerach z przypiętymi wersjami, każde sprawdzenie ma odpowiednik lokalny.
- **Kontrakty = jedno źródło prawdy**: wiedza dzielona przez komponenty (pola, jednostki, ramki, komendy, DTO) w
  `contracts/*.json`, parzystość sprawdza test; odstępstwo = wpis w `deviations` z ticketem, nie cicha poprawka.

## Nawyki seniora (stopki to ślad decyzji, nie dowód)
- `Wyrocznia: <pomiar | tag | kontrakt | norma | dokument | specyfikacja | test-krzyżowy> <odwołanie>` (feat/fix/perf);
  „ustnie”, „z kodu” = ✗.
- Płot `docs/tasks/<KLUCZ-NNN>.md` pisze człowiek przed pierwszym diffem; diff poza „Dozwolone ścieżki” = ✗;
  pre-flight płotu przed pierwszą zmianą pliku wg `CLAUDE.md` pkt 2.
- `Na-stanowisku:` / `Nie-na-urządzeniu:` (`BENCH_PATHS`); `Baza:` (fix, `REQUIRE_BASE`).
- Odbiór autora w opisie PR (zmieniono / zmierzono / nie uruchomiono / co by obaliło) — asystent go nie pisze.

Publikacja na zewnątrz i niejasności zmieniające wynik — decyzja właściciela (D-NN w `docs/decisions.md`).
