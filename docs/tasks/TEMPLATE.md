# AGP-NNN — <!-- WYPEŁNIJ: jedna funkcja, jedno zdanie -->

> **Rola:** <!-- WYPEŁNIJ: nazwa agenta ze standardu, np. ui-developer, fw-core-developer, fw-bsp-developer, architect-planner, qa-hil-engineer; z recenzentem (D-09) format wielorolowy `wykonawca ➔ recenzent` (także `->`, `→`), np. `> **Rola:** python-backend-developer ➔ contract-fence-reviewer`, albo dwie linie `> **Rola implementacji:** <a>` i `> **Rola weryfikacji:** <b>`; recenzent wymaga stopek `Etap: implementacja-gotowa` oraz `Weryfikacja: PASS|FAIL` + `Recenzent: <rola>` -->
> **Wymaga:** <!-- WYPEŁNIJ: wyłącznie identyfikatory oddzielone przecinkami (TICKET-1, TICKET-2) lub brak; objaśnienia w osobnym akapicie pod nagłówkiem -->
> **Model:** <!-- OPCJONALNIE: narzędzie:model/effort wykonawcy, z recenzentem po ➔, np. claude:opus/high ➔ claude:sonnet/high -->

Płot zadania: pisze **człowiek / architekt** przed pierwszym diffem asystenta. `commit-msg` czyta `Refs: AGP-NNN`
i odrzuca diff poza sekcją „Dozwolone ścieżki”. Rozszerzenie płotu = zmiana tego pliku przez człowieka.

## Cel
<!-- Co ma być widać po zmianie (jedno zachowanie). Karta wyroczni: skąd to wiemy — pomiar / tag / kontrakt / norma. -->

## Dozwolone ścieżki
- `<!-- WYPEŁNIJ: ERE ścieżki, np. app/src/parser\.py -->`
- `<!-- WYPEŁNIJ: test, np. app/tests/test_parser\.py -->`
- `docs/CHANGELOG\.md`
- `docs/plans/backlog\.md`

## Decyzje, których asystent nie podejmuje
- kolejna funkcja / rozszerzenie zakresu
- zmiana protokołu, kontraktu, formatu ramki
- cokolwiek na urządzeniach w terenie / flocie
- usuwanie gałęzi, tagów, przepisywanie historii
- „poprawa przy okazji” sąsiedniego modułu

## Wyrocznia
<!-- Źródło oczekiwanego wyniku: pomiar <stanowisko> <data> <plik śladu> | tag <v…> + wynik | kontrakt <plik> | norma | dokument dostawcy -->

## Odbiór (po zmianie, pisze człowiek)
- zmieniono:
- zmierzono:
- nie uruchomiono:
- co by to obaliło:
