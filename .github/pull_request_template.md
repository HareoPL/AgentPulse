## Co i dlaczego

<!-- Jedno–trzy zdania: zmiana zachowania i jej przyczyna. Ticket: -->
Refs: {{KLUCZ}}-NNN

## Dowód

<!-- Które testy, jaki tryb (pr-safe / live-*), wynik. Wynik pr-safe nie jest opisywany jako live-*.
     Komponent nietestowalny na hoście (firmware): build 0 błędów / 0 ostrzeżeń, SHA-256 artefaktu, przebieg na urządzeniu. -->
- [ ] `sh docker/run-tests.sh` zielone (checki `tests` i `gates` zielone)
- [ ] Nowe/zmienione testy; kontrola mutacyjna wykonana (stopki `Mutacja:` w commitach opisują, co zepsuto i co padło)

## Odbiór autora

<!-- PISZE CZŁOWIEK, NIE ASYSTENT (zakaz w CLAUDE.md i skillach). Pięć linijek własnym zdaniem — to jedyne miejsce,
     w którym autor broni zmiany bez modelu. CI (gates) sprawdza, że sekcja jest i odpowiada na cztery pytania;
     autorstwa nie sprawdzi — pilnuje recenzent, pytając o „co by to obaliło”. -->
- zmieniono:
- zmierzono (gdzie, czym, wynik):
- nie uruchomiono (i dlaczego):
- co by tę zmianę obaliło:

## Stopki decyzji z commitów tego PR

<!-- Przy scalaniu przez squash GitHub składa commit z tytułu i tego opisu — przenieś tu stopki Bez-testu: /
     Bez-wersji: / Test-usunięty: / Mutacja: ze wszystkich commitów, inaczej znikną z historii main.
     Przy rebase merge (domyślnie) stopki zostają w commitach — sekcję usuń. -->

## Lista kontrolna

- [ ] Wersja komponentu podbita, wpis w `docs/CHANGELOG.md` (albo stopka `Bez-wersji:` z przyczyną, którą recenzent akceptuje)
- [ ] Kontrakt zaktualizowany albo odstępstwo z ticketem (jeśli zmiana dotyka granicy komponentów)
- [ ] Dokumentacja (README / `docs/`) zgodna ze zmianą
- [ ] Brak `skip` bez ticketu, brak sekretów, brak odwołań do planów w kodzie
- [ ] Gałąź `<typ>/{{KLUCZ}}-NNN-<opis>`, zrebase'owana na aktualny `main`
