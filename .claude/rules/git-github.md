---
description: Gałęzie, tagi i commity AgentPulse; operacje git asystenta AI; ustawienia GitHub
metadata:
  version: "1.3.0"
  last-reviewed: "2026-12-18"
---

# Git i GitHub

## Gałęzie
- `main` — jedyna długotrwała, zielona, liniowa (PR przez rebase merge; squash tylko decyzją z profilu, wtedy stopki
  commitów idą do opisu PR). Push na `main` i `maint/*` blokuje `BLOCK_DIRECT_PUSH=1` (`gates.conf`); hotfix bez PR tylko jako D-NN.
  Bez `develop`, `staging`, gałęzi osobistych. Metoda scalania: rebase.
- `maint/X.Y` tylko dla wersji w terenie: D-NN z datą końca, z tagu `vX.Y.Z`, poprawka na `main`, potem
  `git cherry-pick -x`. Koniec → tag `archive/maint/X.Y` i usunięcie gałęzi. Aktualne: brak.
- Robocza `<typ>/AGP-<nr>-<opis-kebab>`, typ: `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build`, `ci`,
  `chore` (`revert` tylko w commitach); inne odrzuca `pre-push`. Od świeżego `origin/main`, jedno zadanie, dni życia
  (14 dni bez commita → przegląd, 90 → `scripts/git/inventory.sh`). Usunięcie niescalonej wyłącznie przez
  `scripts/git/archive-branches.sh` (tag `archive/<gałąź>`).

## Tagi
Adnotowane i niezmienne (`pre-push`, ruleset): wydanie `vX.Y.Z` (monorepo `<komponent>/vX.Y.Z`) na commicie z `main`
lub `maint/X.Y` z wpisem w `RELEASES.md`; `archive/<gałąź>` z powodem i datą.

## Commity
- `typ(zakres): opis` (≤ 100 znaków), pusta linia, przyczyna i dowód, `Refs: AGP-NNN`
  (bramka przy `REQUIRE_REFS=1`: włączona; przy `FENCE_REQUIRED=1` także plik `docs/tasks/AGP-NNN.md`).
- Stopki (`commit-msg`, `check-range.sh`; przyczyna ≥ 10 znaków): `Bez-testu:` — kod produkcyjny bez zmiany testu;
  `Bez-wersji:` — `VERSION@@` albo reguła bez podbicia wersji (jedyna droga); `Test-usunięty:` — usunięty test;
  `Mutacja:` — nowy test albo ubytek asercji; `Wyrocznia: <źródło> <odwołanie>` — feat/fix/perf z kodem produkcyjnym;
  `Baza: <tag> <wynik>` albo `Baza: nieustalona — <powód>` — fix; `Na-stanowisku:` / `Nie-na-urządzeniu:` — `BENCH_PATHS`;
  `Wyjątek-jakości: <ścieżka> — <powód>` — pozycja ponad progiem `QUALITY_GATE`, dopisana w tym commicie do `QUALITY_BASELINE`;
  `Usuniecie-wpisu: <ID>[, <ID>…] — <powód>` — celowe usunięcie wpisów z chronionego rejestru (`REGISTRY_GUARD=block`,
  zwalnia wyłącznie wymienione identyfikatory).
  `fixup!`/`squash!`/`Revert` zwalniają tylko z formatu tematu, nie ze stopek.
- Commit atomowy (kod + test + wersja + changelog), `git mv` osobno. Merge commity odrzucane (`pull.rebase=true`).
  Bez stopek narzędzi (`Co-Authored-By`; `NO_TOOL_TRAILERS=1`).
- Nigdy: `--no-verify`, `git add -A` / `git add .`, pliki `.env*`, klucze, `credentials.*`, artefakty build.

## Zakazane bez decyzji właściciela
`push --force` poza własną gałęzią (na `main`/`maint/*` zawsze; po rebase własnej — `--force-with-lease`), `reset --hard`,
`clean -f` bez `-n`, przepisywanie historii współdzielonej, usuwanie tagów, zmiany rulesetów GitHub.

## Asystent AI a git
**Wariant A (profil H).** AI commituje lokalnie po zielonych bramkach; push, PR, scalenie, tagi, usuwanie gałęzi — każda
operacja po zgodzie właściciela. Remote: `origin` (`github.com/HareoPL/AgentPulse`).

## GitHub
`docs/publikacja/github-ustawienia.md`: ruleset `main` (PR, check `tests`, liniowo, bez force-push), ochrona tagów
`v*`, `*/v*`, `archive/*`, auto-usuwanie gałęzi, `CODEOWNERS`, CI = `sh docker/run-tests.sh`.
