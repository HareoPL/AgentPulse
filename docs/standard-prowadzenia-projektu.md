# Standard prowadzenia projektu — przewodnik dla zespołu

Ten dokument wyjaśnia, **po co** wprowadzamy nowy porządek prowadzenia projektu, **jak** wygląda praca według
niego i **co się wydarzy** podczas wdrożenia. Szczegółowe reguły trafią do repozytorium i będą egzekwowane
automatycznie — tu jest ich sens.

---

## 1. Po co

Projekty rozwijane przez kilka osób i asystentów AI chorują na te same przypadłości. Każda z nich kosztuje
dopiero później — zwykle u kogoś innego niż autor.

| Objaw | Co się dzieje | Odpowiedź standardu |
|---|---|---|
| „U mnie działa” | autor sprawdził zmianę w słabszym środowisku niż następna osoba; wada wychodzi u recenzenta, w CI albo u klienta | jedna komenda testów w kontenerze z przypiętymi wersjami — ten sam wynik u każdego |
| Dwa komponenty rozumieją to samo inaczej | identyfikator pola, jednostka, skala albo brzmienie komendy zapisane w dwóch miejscach rozjeżdżają się po cichu; odbiorca widzi 1/10 wartości, bo jedna strona liczy w jednostkach, a druga w dziesiątych | **kontrakt** jako plik maszynowy + test, który czyta kod obu stron |
| Testy zielone, a błąd jest | test porównuje kod z nim samym albo pominięto go „na chwilę”; pierwszy zestaw testów dekodera przechodził na wadliwym dekoderze | wyrocznia niezależna od kodu, **kontrola mutacyjna**, zero pominięć bez ticketu |
| Nie wiadomo, co jest wdrożone | artefakt zbudowany z niezacommitowanego stanu; wersja się nie zmieniła, a kod tak | każda zmiana kodu podbija wersję; wdrażamy tylko z tagu; `RELEASES.md` z sumą SHA-256 |
| Zielone testy na laptopie, urządzenie niesprawdzone | firmware nie zbuduje się w kontenerze; „testy przeszły” znaczy tylko „testy hosta przeszły” | komponent nietestowalny na hoście ma osobny odbiór: build 0/0, artefakt z SHA-256, przebieg na urządzeniu z dowodem |
| Dziesiątki gałęzi | nikt nie wie, które są aktualne, które scalone, które zawierają jedyną kopię czyjejś pracy | **jedna linia** `main`, krótkie gałęzie robocze, historia w **tagach archiwalnych** |
| Dokumentacja kłamie | wiki i Confluence opisują stan sprzed roku; nikt nie wie, która wersja jest prawdziwa | repozytorium źródłem prawdy, Confluence publikacją z repo z oznaczeniem wersji |
| Wiedza ginie | pułapka platformy odkryta po dwóch dniach debugowania zostaje w głowie albo w czacie | wiedza trafia od razu do reguły komponentu, którą czyta każdy (także AI) |
| AI robi „po swojemu” | asystent w każdej sesji zaczyna od zera, pomija testy, dopisuje obejścia, commituje bałagan | kanon w repo (`CLAUDE.md` + reguły) czytany automatycznie + bramki, których AI nie obejdzie |
| Bramka obiecuje coś, czego nie robi | dokument mówi „hook sprawdza X”, hook sprawdza Y; nikt nie porównuje | samotest bramek (`selftest.sh`): przypadek negatywny każdej bramki jako kod + kontrola, że dokumenty zgadzają się z `gates.conf` |

**Cel:** jakość, która nie zależy od pamięci i dyscypliny pojedynczej osoby, bo jest wbudowana w repozytorium.

---

## 2. Dziewięć zasad

1. **Repozytorium jest źródłem prawdy** — kodu, kontraktów, dokumentacji i instrukcji dla AI.
2. **Kontrakt na każdej granicy** — co rozumieją dwa komponenty, jest zapisane raz, w pliku maszynowym,
   i sprawdzane testem.
3. **Zmiana kodu = test + wersja + changelog w tym samym commicie.**
4. **Testy mają sens** — niezależna wyrocznia, kontrola mutacyjna, zero pominięć bez ticketu, czerwony test
   zatrzymuje pracę.
5. **Jedna komenda, jeden wynik** — testy w kontenerze z przypiętymi wersjami; to samo u autora, recenzenta i w CI.
6. **Bramki zamiast dobrej woli** — hooki git blokują commit, który łamie zasady; `--no-verify` jest zakazane.
7. **Jedna linia rozwoju** — `main` plus krótkie gałęzie robocze; historia w tagach, nie w gałęziach.
8. **Nic nieodwracalnego bez właściciela** — push, usuwanie, publikacja, przepisanie historii wymagają zgody.
9. **Wiedza i decyzje są zapisane** — rejestr decyzji (D-NN), backlog z kryteriami zamknięcia, reguły komponentów.

---

## 3. Jak wygląda dzień pracy

Przykład: poprawka błędu przekroczenia czasu połączenia.

0. **Raz, po sklonowaniu repozytorium**: `bash scripts/hooks/install.sh`. Instaluje bramki lokalne (są per klon,
   nie przychodzą z `git clone`) i ustawia `pull.rebase=true`. Bez tego CI wyłapie błąd dopiero w PR — później
   i drożej.
1. **Ticket** `AGP-142` w trackerze (albo w `docs/plans/backlog.md`).
2. **Gałąź** od świeżego `main`: `fix/AGP-142-timeout-polaczenia`.
3. **Zmiana**: najpierw test, który odtwarza błąd (czerwony), potem poprawka (zielony). Podbicie wersji
   komponentu (np. `2.4.7 → 2.4.8`), wpis w `docs/CHANGELOG.md`.
4. **Commit**: `fix(siec): ponowienie połączenia po przekroczeniu czasu`; w treści przyczyna i dowód
   („test_connect: 3 nowe przypadki, mutacja — usunięcie ponowienia czerwieni 2 z 3”); stopka `Refs: AGP-142`.
   Hook sprawdza: sekrety, testy zmienionego zakresu, podbicie wersji, changelog, format komunikatu.
5. **Przebieg recenzenta** przed PR: `sh docker/run-tests.sh`.
6. **PR** → CI uruchamia tę samą komendę → przegląd → scalenie (rebase, gdy commity PR są celowo atomowe;
   squash, gdy historia PR jest robocza) → gałąź znika automatycznie.
7. **Wydanie** (gdy przyszła pora): tag `v2.4.8` na `main`, artefakt z tego tagu, wpis w `RELEASES.md`
   (commit, SHA-256, gdzie wdrożono), publikacja notatki wydania w Confluence.

Gałąź żyje dni, nie tygodnie. Duże zadanie dzielimy na kroki, z których każdy jest kompletny i może trafić
na `main` samodzielnie.

---

### Cztery nawyki seniora — luka przed commitem

Bramki z §7 pilnują commita. Luka jest wcześniej: **skąd wiadomo, co kod ma robić, co naprawdę uruchomiono
i czego nie wolno ruszyć**. Osoba na poziomie medium z asystentem domknie składnię, API i test na hoście; asystent
chętnie dopisze pewny tekst tam, gdzie brakuje faktu (nieznana logika starej wersji, błąd linii bazowej wzięty
za błąd nowej implementacji, zielony test na laptopie przy jednej licencji kompilatora). Standard wymusza cztery
nawyki w momencie, w którym sięgasz po asystenta:

| Nawyk | Co robisz | Co pilnuje |
|---|---|---|
| **Karta wyroczni** | przed zmianą zachowania zapisujesz, co ma być widać i **skąd to wiesz**: pomiar na stanowisku (data, ślad), tag bazowy z wynikiem, kontrakt, norma | stopka `Wyrocznia:` w commicie; „ustnie”/„z kodu” zatrzymuje commit |
| **Płot zadania** | przed pierwszym diffem asystenta wpisujesz w `docs/tasks/<ticket>.md` dozwolone pliki, jedną funkcję i decyzje, których asystent nie podejmuje (kolejna funkcja, protokół, flota, kasowanie gałęzi, „poprawa przy okazji”) | diff poza płotem = czerwony; rozszerzenie płotu to Twoja decyzja w pliku |
| **Stopka stanowiska** | `Na-stanowisku: wersja, płytka, co zaobserwowano` **albo** `Nie-na-urządzeniu: powód` | wymagana przy zmianach w ścieżkach sprzętowych; „nie uruchomiono” jest uczciwym wynikiem dnia, nie dziurą do zamalowania słowem „przetestowane” |
| **Stopka bazy** | przy poprawce: ten sam scenariusz na tagu bazowym — `Baza: <tag> <wynik>`, albo jawne `Baza: nieustalona — powód` | bez tego recenzja zapisze dług starej linii jako błąd nowej implementacji |
| **Odbiór autora** | w opisie PR pięć linijek **własnych**: co zmieniono, co zmierzono, czego nie uruchomiono, co by to obaliło | asystent ma zakaz pisania tej sekcji; CI sprawdza, że jest i odpowiada na cztery pytania; recenzent pyta Cię o „co by obaliło” — to jedyne miejsce, gdzie ćwiczysz osąd seniora bez modelu |

Stopki są samoraportowane — jak `Bez-testu:`. Ich wartość: zmuszają do decyzji i zostawiają ślad w historii,
a kłamstwo w stopce jest widoczne. Dowodem pozostaje `tests/external/` z sumą SHA-256.

## 4. Model gałęzi i tagów

```text
main      ──●──●──●──●──●──●──●──●──●──►   jedyna gałąź długotrwała, zawsze zielona, historia liniowa
             \    ↑  \      ↑     │
 fix/AGP-142  ●──●┘   \     │     │        gałąź robocza: dni, nie tygodnie; usuwana po scaleniu
 feat/AGP-150          ●──●─┘     │
                                  ● tag v2.4.8                 wydanie: artefakt tylko z tagu
 maint/2.3   ──●──●──►  (tylko gdy 2.3 jest w terenie i wymaga poprawek; decyzja D-NN z datą końca)

 tag archive/feat/AGP-099   ●     porzucona gałąź: zachowana w tagu, usunięta z listy gałęzi
```

**Dlaczego tagi zamiast gałęzi?** Gałąź to obietnica „ktoś tu jeszcze pracuje”. Trzydzieści gałęzi to
trzydzieści niejasnych obietnic. Tag `archive/<nazwa>` zachowuje każdy commit (nic nie ginie, przywrócenie to
jedna komenda), ale znika z listy rzeczy w toku. Lista gałęzi znowu mówi prawdę: co jest teraz rozwijane.

**Dlaczego historia liniowa?** `git log` na `main` czyta się jak dziennik zmian: jeden commit = jedna
kompletna zmiana z testem i wersją. Łatwo znaleźć, kiedy coś się zepsuło (`git bisect`), łatwo cofnąć.

**Nazwy:** gałęzie `<typ>/<KLUCZ>-<nr>-<opis>` (`feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `build`, `ci`, `chore`);
tagi `vX.Y.Z` (lub `<komponent>/vX.Y.Z` w repo z kilkoma niezależnie wydawanymi komponentami) i `archive/<gałąź>`.
Tagi są niezmienne.

---

## 5. Role

| Czynność | Właściciel | Deweloper | Asystent AI | Recenzent |
|---|---|---|---|---|
| Decyzje (D-NN), wyjątki od standardu | **decyduje** | proponuje | proponuje z rekomendacją | — |
| Zmiana kodu + test + wersja + changelog | — | **wykonuje** | **wykonuje** | sprawdza |
| Commit lokalny | — | wykonuje | wykonuje (wariant A) albo przygotowuje (wariant B) | — |
| Push, PR, scalenie, tag wydania | zatwierdza | wykonuje | tylko po zgodzie, dla każdej operacji | zatwierdza PR |
| Archiwizacja i usuwanie gałęzi | **zatwierdza plan** | uzgadnia swoje gałęzie | przygotowuje plan, wykonuje po zgodzie | — |
| Przepisanie historii, ustawienia GitHub | **decyduje i wykonuje** (lub zleca) | — | proponuje | — |
| Publikacja w Confluence | **zleca** | publikuje | przygotowuje treść; publikuje na polecenie | — |
| Utrzymanie reguł w repo | zatwierdza | zgłasza wiedzę | dopisuje wiedzę do reguł | sprawdza |

**Właściciel** to jedna osoba wyznaczona dla projektu (może to być lider). Bez niej asystent AI zatrzyma się
na pierwszej decyzji, której nie wolno mu podjąć — i dobrze.

---

## 6. Jak przebiega wdrożenie

Wdrożenie prowadzi asystent AI według instrukcji z pakietu; zespół odpowiada na pytania i zatwierdza decyzje.

| Faza | Co robi AI | Co robicie wy | Co zmienia się w repo |
|---|---|---|---|
| 1. Charakterystyka | czyta repozytorium, uruchamia istniejące testy, wypełnia profil projektu; pyta tylko o to, czego nie wyczyta | odpowiadacie na pytania: prefiks ticketów, właściciel, Docker/CI, starsze wersje w terenie, polityka AI | nic |
| 2. Inwentaryzacja | raport „stan zastany vs standard”: testy, gałęzie, wersje, dokumentacja, sekrety — z dowodami | czytacie raport, prostujecie błędne założenia | nic |
| 3. Plan | plan etapów E1–E9 z zakresem i ryzykiem | właściciel zatwierdza (albo zmienia) | nic |
| 4. Wdrożenie | etapami, małymi commitami: bramki → układ repo → testy i kontener → kontrakty → instrukcje AI → dokumentacja | przeglądacie commity; autorzy gałęzi uzgadniają ich los | tak, krok po kroku |
| 4. E7–E9 | plan porządkowania gałęzi (podgląd), lista ustawień GitHub, mapa Confluence | właściciel zatwierdza każdą operację na remote | gałęzie → tagi `archive/*`; ustawienia |
| 5. Odbiór | raport z listą kontrolną i dowodami | właściciel odbiera | — |

Co warto przygotować przed startem: wyznaczyć właściciela, mieć listę wersji działających u klientów
(urządzenia, serwery), wiedzieć, czy na stanowiskach wolno używać Dockera, wskazać środowiska, których AI nie
może dotykać (produkcja, urządzenia u klientów), i powiedzieć AI o znanych pułapkach platformy. Po etapie E1
każdy członek zespołu uruchamia u siebie `bash scripts/hooks/install.sh`.

**Bezpieczeństwo pracy:** fazy 1–3 niczego nie zmieniają. Porządkowanie gałęzi zaczyna się od podglądu, a każda
gałąź niescalona dostaje tag `archive/...` **zanim** zniknie — nic nie przepada.

---

## 7. Bramki — co blokują i co wtedy zrobić

| Komunikat bramki | Przyczyna | Co zrobić |
|---|---|---|
| Wzorzec sekretu w dodawanych liniach | hasło, token, klucz w kodzie | usunąć; wartość do zmiennej środowiskowej / magazynu sekretów; jeśli wyciekł — zgłosić do rotacji |
| Zmiana kodu w `VERSION@@` bez podbicia wersji / bez wpisu w CHANGELOG | zmiana w ścieżce objętej `VERSION@@` (także usunięcie pliku) niewidoczna w wersji | podbić wersję komponentu, dopisać wpis; zmiana bez wpływu na zachowanie → stopka `Bez-wersji: <przyczyna>` (ścieżki wyłącznie w `PROD_PATHS` nie wymagają podbicia wersji ani wpisu w CHANGELOG) |
| Kod produkcyjny bez pliku testowego | zmiana logiki bez zmiany testu | dopisać/zmienić test; jeśli naprawdę nie dotyka logiki → stopka `Bez-testu: <przyczyna>` |
| Nowy plik testowy albo test z ubytkiem asercji bez stopki `Mutacja:` | brak śladu kontroli mutacyjnej / osłabienie testu | celowo zepsuć badaną własność, zapisać, które testy padły |
| Usunięty plik testowy bez stopki `Test-usunięty:` | usunięcie testu nie liczy się jako „test jest” | zapisać, co pokrywa tę logikę teraz |
| Push na `main` / `maint/*` | integracja wyłącznie przez PR | gałąź robocza + PR; po `git rebase main` własną gałąź wysyłamy `git push --force-with-lease` |
| Drzewo robocze różni się od indeksu (tryb `TEST_ON_INDEX=0`) | testy opisywałyby coś innego niż commit | `git stash -k` albo dodać resztę do indeksu |
| Pominięty test bez ticketu | `skip`/`@Disabled` „na chwilę” | naprawić test albo założyć ticket i wpisać go w tej linii |
| Znacznik długu bez ticketu | `TODO`, `FIXME` bez numeru | `TODO(AGP-NNN): czynność` albo zrobić od razu |
| Parzystość kontraktów czerwona | kod jednej strony granicy zmienił się bez kontraktu | zaktualizować kontrakt (i drugą stronę) albo wpisać odstępstwo z ticketem |
| Konstrukcja zakazana na platformie | coś, co działa na hoście, a pada na urządzeniu | użyć alternatywy z komunikatu |
| Temat commita / nazwa gałęzi poza formatem | brak typu, zbyt długi temat, brak numeru ticketu | poprawić komunikat (`git commit --amend` przed pushem) / zmienić nazwę gałęzi |
| Merge commit | `git merge` albo `git pull` bez rebase — historia ma być liniowa | `git rebase main` (po `install.sh` zwykły `git pull` już robi rebase) |
| Zmieniona reguła bez podbicia wersji | edycja `.claude/rules/*.md` bez `version` | podbić `metadata.version` reguły |
| Usunięcie niescalonej gałęzi bez archiwum | praca mogłaby zginąć | `scripts/git/archive-branches.sh` |
| `[jakość] ✗ BLOCK <pozycja> <metryka>=…` (bramka jakości, `QUALITY_GATE=block`) | nowy plik / nowa funkcja albo pozycja spoza listy startowej ponad progiem blokady normy jakości kodu | podzielić funkcję / plik pod próg; świadomy wyjątek — stopka `Wyjątek-jakości: <pozycja> — <powód>` i pozycja dopisana do listy startowej w tym samym commicie (decyzja człowieka) |
| `[jakość] ✗ … pozycja dopisana do listy startowej bez stopki` | lista startowa rośnie bez śladu decyzji | dodać stopkę `Wyjątek-jakości:` z powodem albo cofnąć dopisanie |
| `[jakość] ⚠ …` | pozycja z listy startowej ponad progiem, tryb `warn` albo „usuń z listy” | nic nie blokuje; pozycję pod progiem usunąć z listy w tym samym commicie |
| `bramka jakości pominięta: brak python3 ≥ 3.9` | brak Pythona ≥ 3.9 (`python3` / `python`); w `block` = ✗ | zainstalować Pythona ≥ 3.9 |
| `✗ REGISTRY_GUARD: z rejestru '<nazwa>' znika N wpisów` | commit usuwa wpisy z backlogu, decyzji lub rejestru (także nadpisanie pliku albo zmiana formatu linii) | sprawdzić `git diff --cached --stat`, cofnąć przypadek (`git checkout HEAD -- <plik>`); przy celowym usunięciu dodać stopkę `Usuniecie-wpisu: <ID>[, <ID>…] — <powód, ≥ 10 znaków>` |
| `✗ [SECURITY_GATE <nazwa>] <zamiennik>` | dodawana linia kodu poza testami zawiera niebezpieczną konstrukcję z katalogu `scripts/hooks/security-catalog.txt` dla włączonego profilu (`SECURITY_PROFILES`) | użyć bezpiecznego zamiennika z komunikatu; świadome użycie wymaga wpisu w tej samej linii: `bezpieczne(<KLUCZ>-<numer>): <powód, ≥ 10 znaków>` |

**Dlaczego `--no-verify` jest zakazane?** Bramka, którą można ominąć „tylko tym razem”, przestaje być bramką.
Jeśli bramka jest błędna albo zbyt ostra — zgłaszamy to właścicielowi i poprawiamy bramkę w osobnym commicie.

### Bramka jakości kodu (od 1.9.0)

Bramka jakości mierzy kod tak samo dla każdego: złożoność, zagnieżdżenie, liczbę parametrów i długość funkcji, długość
pliku i rozmiar zmiany. Progi i definicje liczenia pochodzą z **normy jakości kodu Second Brain**
(`02_Areas/Code_Quality/quality-limits.md` i `quality-new-vs-existing.md`) — standard ich nie ustala, tylko wywołuje
narzędzie `scripts/hooks/check_quality.py`. Przykład progu: funkcja dłuższa niż 50 linii daje ostrzeżenie, dłuższa niż
100 linii — blokadę.

- **Trzy dyrektywy w `gates.conf`:** `QUALITY_GATE` — tryb `off` (domyślnie), `warn` (tylko ostrzeżenia) albo `block`
  (blokada); `QUALITY_BASELINE` — plik listy startowej (`scripts/hooks/quality-baseline.txt`); `QUALITY_EXCLUDE` —
  ścieżki dołączonych bibliotek wyłączone z pomiaru (`vendor/`, `third_party/`, `generated/` na każdym poziomie).
- **Lista startowa** to dług zastany w chwili włączenia bramki: pliki i funkcje już ponad progiem ostrzeżenia. Pozycja
  z listy daje tylko ostrzeżenie; lista może tylko maleć. Nowy kod ponad próg blokady jest zatrzymywany od pierwszego
  commita.
- **Wyjątek** to świadoma decyzja z powodem: stopka `Wyjątek-jakości: <ścieżka>[::<funkcja>] — <powód>` i ta pozycja
  dopisana do listy startowej w tym samym commicie. Dopisanie do listy bez stopki bramka zatrzymuje.
- **Gdzie działa:** przy commicie (`commit-msg`), przy pushu (`pre-push`) i w CI (`check-range.sh`). Wymaga Pythona ≥ 3.9;
  bez niego tryb `warn` pomija bramkę z ostrzeżeniem, a `block` zatrzymuje.
- **Kolejność włączania w projekcie:** najpierw lista startowa (`check_quality.py --write-baseline`), potem `warn` na czas
  wdrożenia listy (jedyny dopuszczony tryb doradczy), na końcu `block`. Projekt, który bramki nie włączył, działa jak
  dotąd — tryb domyślny to `off`.

---

## 8. Dokumentacja: repozytorium i Confluence

| Pytanie | Gdzie szukać |
|---|---|
| Jak zbudować i przetestować? | `README.md` w repo |
| Co się zmieniło w wersji X? | `docs/CHANGELOG.md` (repo) → strona „Wydania” w Confluence |
| Co jest wdrożone i gdzie? | `RELEASES.md` (repo) → „Wydania” w Confluence |
| Jak dwa komponenty się dogadują? | `contracts/` (repo) → „Kontrakty i integracja” w Confluence (generowane) |
| Dlaczego zdecydowano X? | `docs/decisions.md` → „Decyzje” w Confluence |
| Jakie znane odstępstwa i kiedy znikną? | `docs/plans/backlog.md` |

Confluence jest dla odbiorców spoza zespołu deweloperskiego. Każda strona ma nagłówek ze źródłem w repo
i wersją. Poprawki wprowadzamy w repo, potem publikujemy ponownie — inaczej Confluence znowu zacznie kłamać.

---

## 9. Praca z asystentem AI

- AI czyta `CLAUDE.md` i reguły z `.claude/rules/` automatycznie w każdej sesji — **poprawka zachowania AI to
  poprawka reguły w repo**, nie prośba w czacie (prośba w czacie zniknie po zakończeniu sesji).
- AI nie obejdzie bramek; jeśli utknie na czerwonej bramce, zapyta albo zaproponuje rozwiązanie przyczyny.
- AI nie wykona operacji nieodwracalnych ani zewnętrznych bez zgody — także wtedy, gdy uzna je za oczywiste.
- AI ma raportować uczciwie: co uruchomiono, w jakim trybie, co nie przeszło, czego nie sprawdzono.
  Wynik testów na hoście nie jest wynikiem na urządzeniu.
- Wiedzę z debugowania (pułapki platformy, nieoczywiste przyczyny) AI dopisuje do reguły komponentu — kolejna
  sesja (i kolejna osoba) już jej nie odkrywa od nowa.

---

## 9a. Wiedza specjalistyczna: skille i agenci

Kanon (bramki, stopki, kontrakty, git) jest jeden dla wszystkich projektów. Różni się **warstwa wiedzy**:
projekt na STM32 dostaje skille o firmware i ThreadX, projekt na ESP32 — o ESP-IDF, backend — o API i bazach.
Skill to plik z wiedzą ładowany przez asystenta na żądanie; agent specjalistyczny to osobny „recenzent” z tą wiedzą
i prawem tylko do odczytu (np. `firmware-reviewer`, uruchamiany komendą `/review-firmware`, zwraca ustalenia
P0–P3 z `plik:linia`).

Skąd ta wiedza: z pluginu `standard` (wspólne, zredagowane skille organizacji) albo z **dozwolonych** bibliotek
zewnętrznych — przez procedurę importu: tylko źródło z listy i z przypiętym SHA, tylko pliki tekstowe, do
kwarantanny poza katalogiem skilli, skan pod kątem ukrytych instrukcji i pobierania kodu, potem redakcja pod nasz
stos i commit. Dlaczego nie „w locie, gdy agent ma wątpliwość”? Bo skill to **instrukcje wykonywane przez agenta
z Twoimi uprawnieniami** — ściągnięty z sieci bez przeglądu jest łańcuchem dostaw dla promptów; a dwa przebiegi
z różnie dociągniętą wiedzą dają różne wyniki, których recenzent nie odtworzy. Import odbywa się przy budowie
i adaptacji projektu; w trakcie zadania agent mówi „brakuje mi wiedzy o X — proponuję import” i czeka.

Od wersji 1.9.2 każdy skill sprawdza też walidator `scripts/hooks/validate_skill.py` (samotest dla całego
inwentarza, `import-skill.sh` na kwarantannie, ręcznie `bash scripts/hooks/import-skill.sh --validate <katalog-lub-zip>`):
zgodność ze specyfikacją agentskills.io, budżet opisu i długości `SKILL.md`, daty w cudzysłowie, brak ukrytych znaków
Unicode, sekretów, ścieżek z nazwą użytkownika i niewypełnionych placeholderów, działające linki względne. `BLOCK`
zatrzymuje, `WARN` tylko informuje.

## 10. Jak poznać, że standard działa

- Nowa osoba klonuje repo i jedną komendą uruchamia komplet testów — zielony.
- Lista gałęzi zdalnych mieści się na jednym ekranie i każda ma właściciela oraz ticket.
- Dla każdej wersji działającej u klienta da się wskazać tag, commit i sumę SHA-256 artefaktu.
- `git log --oneline main` czyta się jak dziennik zmian.
- Zero testów pominiętych bez ticketu; każdy znacznik długu ma ticket z kryterium zamknięcia.
- Rozjazd między komponentami wychodzi w teście przed commitem, nie u odbiorcy danych.
- Strona Confluence wskazuje wersję, z której powstała, i zgadza się z repo.

---

## 11. Pytania i odpowiedzi

**Moja gałąź ma trzy tygodnie i nie jest skończona. Co z nią?**
Ustalamy z właścicielem: albo dzielimy pracę na kompletne kroki i scalamy je po kolei, albo archiwizujemy
gałąź tagiem (nic nie ginie) i wracamy do niej z nowej gałęzi, gdy przyjdzie pora.

**Mamy starszą wersję u klientów, której nie możemy zaktualizować.**
Wtedy powstaje `maint/X.Y` z decyzją właściciela i datą końca utrzymania. Poprawki trafiają najpierw na `main`,
potem są przenoszone (`cherry-pick -x`). Po końcu utrzymania gałąź staje się tagiem `archive/maint/X.Y`.
Gałąź `maint/*` jest chroniona tak samo jak `main` (PR, brak bezpośredniego pushu) — to ona jest w terenie.

**Dlaczego nie mogę zrobić `git merge main` do swojej gałęzi?**
Bo `main` ma historię liniową: każdy commit to jedna kompletna zmiana, a merge commity to łamią. Zamiast tego
`git rebase main`. Po `install.sh` zwykły `git pull` robi to automatycznie.

**Moją gałąź scalono przez squash i nie mogę jej ręcznie usunąć.**
Po scaleniu PR gałąź usuwa GitHub sam. Jeśli trzeba usunąć ręcznie, bramka wymaga tagu `archive/...`, bo po
squash nie potrafi odróżnić gałęzi scalonej od porzuconej — `scripts/git/archive-branches.sh` robi to bezpiecznie.

**Czy podbijać wersję przy poprawce literówki w komentarzu?**
Nie — ale commit musi mieć stopkę `Bez-wersji: <przyczyna>` (co najmniej 10 znaków). Bramka nie przepuści
zmiany kodu bez wersji ani bez tej stopki; stopka zostaje w historii, więc recenzent widzi, kto i dlaczego.
Każda zmiana zachowania wymaga podbicia.

**Zmieniłem tylko komunikat logu, nie ma czego testować.**
To samo mechanizm: stopka `Bez-testu: <przyczyna>`. Bramka wymusza decyzję i jej ślad; recenzent ocenia, czy
„nie ma czego testować” jest prawdą.

**Co bramki naprawdę sprawdzają?**
Obecność: dodanego/zmienionego testu w commicie (usunięty się nie liczy — wymaga `Test-usunięty:`), podbicia
wersji, wpisu w CHANGELOG, stopek z przyczyną, braku sekretów i pominięć, ubytku asercji w istniejącym teście.
Nie sprawdzają jakości testu ani tego, czy opisana w `Mutacja:` kontrola rzeczywiście zaczerwieniła test — to
robi przegląd PR. Standard nie twierdzi, że zautomatyzował przegląd.

**Zrobiłem `git commit --no-verify`. Co teraz?**
Lokalnie przeszło, ale PR nie przejdzie: workflow `gates` uruchamia te same bramki na diffie PR i każdym
commicie (`scripts/hooks/check-range.sh`). Napraw commity (`git rebase -i` na własnej gałęzi, potem
`--force-with-lease`). Zakaz `--no-verify` jest w dokumencie, kontrola jest w CI.

**Skąd wiadomo, że same bramki działają?**
`scripts/hooks/selftest.sh` uruchamia w repozytorium tymczasowym przypadek negatywny i pozytywny każdej bramki
i sprawdza, czy dokumenty zgadzają się z `gates.conf` (typy gałęzi, nazwy stopek). Biegnie przy każdej zmianie
hooków i w CI. Bramka bez przypadku negatywnego nie trafia do pakietu.

**Commit hooków „stoi” kilkanaście minut — co się dzieje?**
To samotest (ok. 130 przypadków, każdy to prawdziwy `git commit` przez hooki w repo tymczasowym). Od 1.8 widać
postęp: linia na sekcję ze stemplem czasu, numerem `sekcja n/11`, licznikiem ✓/✗ i czasem od startu, kropka na
każdy zaliczony przypadek, ✗ z fragmentem logu na niezaliczony. Jeśli przez kilka minut nie przybywa kropek —
coś wisi; pełny log jest w pliku wskazanym w komunikacie.
Jeśli commit robi asystent, a Ty nie widzisz postępu — to nie hooki milczą, lecz asystent uruchomił przebieg
w tle i nie przekazuje komunikatów. Standard (`DLA_AI.md`, Faza 4) wymaga od niego linii stanu po każdej
sekcji; brak takich linii to uwaga do pracy asystenta, nie do bramek.
Od 1.8.4 samotest biegnie w kontenerze Dockera, jeśli Docker działa (ok. 15–60 s zamiast 25 min w Git Bash na
Windows — ta sama praca, różnica to koszt uruchamiania procesów); pierwszy bieg buduje mały obraz `standard-selftest:local`.

**Nie możemy używać Dockera na stanowiskach.**
Profil projektu to uwzględnia: komplet testów jedną komendą lokalnie, z wersjami przypiętymi w manifeście,
a kontener w CI. Zasada „ten sam wynik u każdego” zostaje.

**Czy to nie spowolni pracy?**
Pierwsze dni — trochę. Potem przyspiesza: mniej regresji, mniej „u mnie działa”, mniej szukania, co jest
wdrożone, mniej przepisywania wiedzy od nowa. Koszt bramki płaci autor zmiany w sekundach; koszt jej braku
płaci ktoś inny w godzinach.

**Kto może zmienić standard?**
Właściciel. Propozycja zmiany = zmiana reguły w repo (z podbiciem jej wersji) w osobnym commicie.

---

## Słownik

| Pojęcie | Znaczenie |
|---|---|
| Kontrakt | plik maszynowy w `contracts/` opisujący to, co dwa komponenty muszą rozumieć identycznie |
| Test parzystości | test czytający kod każdej strony i sprawdzający zgodność z kontraktem |
| Odstępstwo | znany rozjazd kodu z kontraktem, zapisany jawnie z ticketem i kryterium zamknięcia |
| Wyrocznia | źródło oczekiwanej wartości w teście; musi być niezależne od testowanego kodu |
| Kontrola mutacyjna | celowe zepsucie kodu, by sprawdzić, że test to wykrywa |
| `pr-safe` / `live-*` | tryb testów bez sprzętu i sieci / tryb ze sprzętem lub środowiskiem docelowym |
| Bramka | automatyczne sprawdzenie (hook, CI), które blokuje zmianę łamiącą zasady |
| Lista startowa | pliki i funkcje ponad progiem ostrzeżenia normy jakości kodu w chwili włączenia bramki jakości; dają tylko ostrzeżenie |
| D-NN | numer decyzji właściciela w `docs/decisions.md` |
| Tag archiwalny | `archive/<gałąź>` — trwały ślad zarchiwizowanej gałęzi |
| Właściciel | osoba rozstrzygająca decyzje i zatwierdzająca operacje nieodwracalne |
