# tests/ — testy ponad granicami modułów

Testy jednostkowe modułu leżą obok modułu (<!-- WYPEŁNIJ: katalogi per komponent -->). Tutaj są testy, które
spinają kilka komponentów albo wymagają środowiska:

| Podkatalog | Zakres | Tryb |
|---|---|---|
| `contract/` | parzystość `contracts/` z kodem każdej strony granicy | `pr-safe` |
| <!-- WYPEŁNIJ: atrapy platformy (shim/stub) --> | emulacja platformy docelowej na hoście | `pr-safe` |
| `external/` | programy testów odbiorczych w rygorze dowodu + skrypty dowodowe | `live-*` |

## Uruchamianie

- Komplet `pr-safe`: `sh docker/run-tests.sh` (kontener z przypiętymi wersjami — ten sam przebieg u autora,
  recenzenta i w CI).
- <!-- WYPEŁNIJ: komendy lokalne i tryby live-* z wymaganymi zmiennymi środowiskowymi -->

Zasady pisania testów: `.claude/rules/tests.md` (jeden plik na moduł, wyrocznia niezależna, zero pominięć bez
ticketu, kontrola mutacyjna, determinizm, dowód testu zewnętrznego).
