# tests/ — testy ponad granicami modułów

Testy jednostkowe modułu leżą obok modułu (<!-- WYPEŁNIJ: katalogi per komponent -->). Tutaj są testy, które
spinają kilka komponentów albo wymagają środowiska:

| Podkatalog | Zakres | Tryb |
|---|---|---|
| `contract/` | parzystość `contracts/` z kodem każdej strony granicy | `pr-safe` |
| `browser/` | GUI w przeglądarce (Chromium Headless Shell): obraz z profilem `gui-test` i obraz testowy; bez profilu pomijane z tokenem AGP-119 | `pr-safe` |
| <!-- WYPEŁNIJ: atrapy platformy (shim/stub) --> | emulacja platformy docelowej na hoście | `pr-safe` |
| `external/` | programy testów odbiorczych w rygorze dowodu + skrypty dowodowe | `live-*` |

## Uruchamianie

- Komplet `pr-safe`: `sh docker/run-tests.sh` (kontener z przypiętymi wersjami — ten sam przebieg u autora,
  recenzenta i w CI).
- <!-- WYPEŁNIJ: komendy lokalne i tryby live-* z wymaganymi zmiennymi środowiskowymi -->

Zasady pisania testów: `.claude/rules/tests.md` (jeden plik na moduł, wyrocznia niezależna, zero pominięć bez
ticketu, kontrola mutacyjna, determinizm, dowód testu zewnętrznego).

## Strażnik terminala (`tests/conftest.py`, AGP-033)

- **Co blokuje:** fixture `autouse` `_no_real_terminal_spawn` działa w każdym teście. Podmienia `subprocess.Popen`
  widziane przez `src.launcher` i `src.terminal_bridge` i przechwytuje uruchomienia `wt`, `agy`, `claude`, `herdr`, `hc`
  oraz powłoki (`bash`, `sh`, `zsh`, `dash`, `$SHELL`), której polecenie uruchamia `agy`/`claude`.
  Zamiast procesu test dostaje atrapę, a polecenie trafia do listy zwracanej przez fixture.
- **Co przepuszcza:** git, `subprocess.run`, zwykłe sesje PTY powłoki i każde inne polecenie.
  Jeśli test sam zamockował `subprocess.Popen`, to jego mock dostaje wywołanie.
- **Jak wyłączyć:** `AGENTPULSE_ALLOW_REAL_TERMINAL=1 pytest ...`, tylko do świadomych testów ręcznych na stanowisku.
- **Dlaczego:** launcher przy `dry_run=False` naprawdę uruchamia proces powłoki z agentem. Bez strażnika pełny
  `pytest tests/` uruchamiałby procesy agentów w katalogach tymczasowych testów.
