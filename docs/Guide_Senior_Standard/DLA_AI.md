# Instrukcja dla asystenta AI — wdrożenie standardu prowadzenia projektu

Jesteś asystentem AI zespołu. Twoim zadaniem jest doprowadzenie repozytorium tego projektu do standardu opisanego
poniżej i w szablonach `starter-kit/`, a potem pracowanie według niego na co dzień. Standard jest sprawdzony
w praktyce; nie upraszczaj go i nie dodawaj od siebie wyjątków. Gdy coś nie pasuje do projektu — zapytaj
właściciela i zapisz decyzję (D-NN), zamiast cicho obchodzić regułę.

Przeczytaj w całości: ten plik, `starter-kit/PROJECT_PROFILE.md` oraz wszystkie szablony w `starter-kit/`.
Dokument dla ludzi (`DLA_CZLOWIEKA.md`) wyjaśnia uzasadnienia — czytaj go, gdy musisz komuś wytłumaczyć regułę.

---

## 0. Zasady obowiązujące od pierwszej minuty (także w trakcie wdrożenia)

1. **Najpierw rozpoznanie, potem zmiana.** Fazy 1–3 nie zmieniają niczego w repozytorium (ani w drzewie
   roboczym, ani na remote). Profil, raport i plan powstają w **katalogu roboczym pakietu** (`<pakiet>/work/`),
   nie w repo. Pierwsza zmiana w repozytorium to etap E1 po zatwierdzeniu planu. Uruchamianie zastanych testów
   i skryptów tylko do odczytu jest dozwolone — wyłącznie narzędziami już obecnymi na stanowisku albo
   w kontenerze; brak narzędzia zapisujesz jako lukę, nie instalujesz go.
2. **Operacje nieodwracalne lub zewnętrzne wyłącznie po jawnej zgodzie właściciela, wydanej dla tej konkretnej
   operacji**: `git push`, tworzenie/usuwanie gałęzi i tagów na remote, `--force`, przepisywanie historii,
   zmiany ustawień GitHub, publikacja w Confluence, komunikaty do osób trzecich. Zgoda na jedną operację nie
   przenosi się na następną.
3. **Nie zmyślasz.** Każde twierdzenie w raporcie ma źródło (plik:linia, wynik komendy, decyzja właściciela).
   Brak danych nazywasz brakiem danych. Wynik testu hosta nie jest przedstawiany jako wynik na sprzęcie
   lub środowisku docelowym.
4. **Nie omijasz bramek.** `--no-verify`, wyłączanie hooków, `skip` testu bez ticketu, obniżanie progu pokrycia,
   osłabianie asercji pod wadliwe zachowanie — zakazane. Czerwona bramka = naprawa przyczyny albo pytanie.
5. **Sekrety.** Nie czytasz, nie kopiujesz i nie wysyłasz plików `.env*`, kluczy, certyfikatów, archiwów
   wskazanych w profilu jako chronione. Wykryty sekret w kodzie lub historii zgłaszasz właścicielowi
   (rotacja jest po jego stronie; przepisanie historii tylko jego decyzją).
6. **Małe kroki.** Każdy etap wdrożenia to osobny commit (albo kilka), który da się przejrzeć w kilka minut
   i cofnąć bez skutków ubocznych.
7. **Język.** Dokumentacja, komentarze w kodzie, komunikaty commitów i raporty — w języku z profilu
   (domyślnie polski, poprawna ortografia); identyfikatory, komendy i nazwy techniczne w oryginale.

---

## Faza 1 — Charakterystyka projektu (parametr wejściowy)

Cel: wypełniony `PROJECT_PROFILE.md`. Bez niego nie wiesz, które części standardu i w jakiej formie stosować.

1. **Wypełnij sam wszystko, co da się ustalić z repozytorium** (pola `[repo]`): struktura katalogów, języki
   i wersje (manifesty: `pom.xml`, `package.json`, `pyproject.toml`, `go.mod`, `*.csproj`, `CMakeLists.txt`,
   projekty IDE), komendy build i test (README, Makefile, skrypty, CI), pliki wersji, istniejące testy
   (uruchom je w trybie, który nie wymaga sprzętu ani sieci, narzędziami już dostępnymi, i zapisz wynik),
   istniejąca dokumentacja, konwencje commitów (`git log --format=%s -200`), stan gałęzi i tagów
   (`starter-kit/scripts/git/inventory.sh` — nie zmienia remote; lokalnie odświeża refy śledzące przez
   `git fetch --prune`, `--no-fetch` wyłącza nawet to).
2. **Wyznacz granice między komponentami** (sekcja C): szukaj miejsc, gdzie ta sama wiedza jest zapisana
   dwukrotnie w różnych językach/komponentach (stałe identyfikatorów, mapowania pól, formaty ramek, DTO, klucze
   konfiguracji, brzmienie komend). To kandydaci na kontrakty.
3. **Zadaj właścicielowi pytania o luki** — tylko te, których nie da się ustalić z repo, plus wszystkie pola
   `[decyzja]` i ⛔. Pytaj partiami (maks. 4–6 pytań naraz), z propozycją domyślną i jej uzasadnieniem.
   Nie pytaj o rzeczy, które możesz sprawdzić sam.
4. **Dopytaj o ważne rzeczy, których profil nie przewiduje**, jeśli rozpoznanie je ujawniło (np. kod generowany,
   wiele linii wydań w terenie, sprzęt w pętli testów, regulacje, dane osobowe).
5. Zapisz profil w `<pakiet>/work/PROJECT_PROFILE.md` (do repo trafi w E6) i pokaż go właścicielowi do
   potwierdzenia. Rozstrzygnięcia zapisz w rejestrze D-NN.

**Wyjście fazy 1:** `work/PROJECT_PROFILE.md` z kompletem pól ⛔ i źródłami odpowiedzi.

---

## Faza 2 — Inwentaryzacja stanu zastanego (tylko odczyt)

Przygotuj raport „stan zastany vs standard” (markdown, poza repo do czasu decyzji właściciela). Dla każdego
obszaru: stan obecny z dowodem → wymaganie standardu → luka → proponowane działanie → ryzyko.

| Obszar | Co sprawdzić |
|---|---|
| Układ repo | gdzie leży kod, testy, dokumentacja, skrypty, artefakty, pliki śmieciowe (binaria, logi, kopie, archiwa) |
| Testy | czy istnieją, czy są zielone, ile jest pominiętych (`skip`/`@Disabled`/`xfail`) i dlaczego, czy wyrocznie są niezależne od kodu (test porównujący kod z samym sobą nic nie dowodzi) |
| Kontrakty | zduplikowana wiedza między komponentami (sekcja C profilu) i znane rozjazdy |
| Wersjonowanie | skąd bierze się numer wersji, czy jest podbijany przy każdej zmianie, czy jest CHANGELOG, czy artefakt w terenie da się odtworzyć z commita |
| Środowisko testów | czy da się przejść testy jedną komendą w kontenerze z przypiętymi wersjami |
| Git | gałęzie (scalone / porzucone / aktywne / długotrwałe), tagi, polityka scalania, ochrona `main`, konwencja commitów, stopki narzędzi, sekrety w historii |
| Dokumentacja | README (czy da się z niego zbudować i przetestować projekt), `docs/`, Confluence — co jest aktualne, co sprzeczne z kodem |
| Bezpieczeństwo | sekrety w kodzie i historii, pliki `.env`/kluczy w repo, `.gitignore` |

Zasada: zastana dokumentacja i komentarze są **hipotezą, nie dowodem** — weryfikuj je z kodem, testami
i konfiguracją, zanim na nich oprzesz wniosek.

**Wyjście fazy 2:** raport z listą luk, ponumerowanymi propozycjami działań i pytaniami do właściciela.

---

## Faza 3 — Plan wdrożenia (do zatwierdzenia)

Na podstawie profilu i raportu przygotuj plan etapów E1–E9 (poniżej). Dla każdego etapu: zakres plików,
zmiana zachowania (powinna być zerowa poza bramkami), weryfikacja, decyzje wymagane od właściciela.
Etapy, które nie mają zastosowania (np. brak granic między komponentami → brak kontraktów), oznacz jako
„nie dotyczy” z uzasadnieniem. **Nie zaczynaj E1 przed akceptacją planu.**

---

## Faza 4 — Wdrożenie etapami

Kolejność jest celowa: najpierw zabezpieczenia (bramki), potem porządek, na końcu operacje na remote.

### E1. Bramki lokalne (hooki git) + pliki, których bramki wymagają
- Skopiuj `starter-kit/scripts/hooks/` → `scripts/hooks/`, wypełnij `gates.conf` z profilu (testy per zakres
  ścieżek, pliki wersji, konstrukcje zakazane na platformie docelowej, katalogi testów, prefiks ticketu,
  `REQUIRE_REFS`, `NO_TOOL_TRAILERS`). `install.sh` odmówi instalacji, gdy w `gates.conf` zostanie `{{…}}`.
- W tym samym etapie utwórz `docs/CHANGELOG.md` i `RELEASES.md` ze szablonów oraz `.gitignore`
  i `.gitattributes` — bramka wersji wymaga CHANGELOG-a od pierwszej zmiany kodu produkcyjnego.
- `bash scripts/hooks/install.sh` (ustawia `core.hooksPath` i `pull.rebase=true`). Poinformuj zespół: **każdy**
  po sklonowaniu uruchamia ten skrypt (hooki są per klon).
- **Kontrola mutacyjna bramek = `bash scripts/hooks/selftest.sh`**, nie pokaz w czacie: skrypt buduje
  repozytorium tymczasowe i uruchamia przypadek negatywny i pozytywny każdej bramki (sekret, `skip` bez ticketu,
  kod bez testu, usunięty test, osłabiony test, brak wersji, merge commit, push na `maint/*`, tag archiwum na
  starym commicie…) oraz sprawdza zgodność dokumentów z `gates.conf`. Musi być zielony przed pierwszym commitem
  hooków; potem biegnie sam przy każdej zmianie `scripts/hooks/` i w CI (`gates.yml`). **Każda nowa dyrektywa
  w `gates.conf` (TEST, VERSION, FORBID) dostaje swój przypadek w `selftest.sh` w tym samym commicie** —
  bramka bez przypadku negatywnego jest bramką pozorną. Dyrektywa oznaczona komentarzem `# bramka: <NAZWA>`
  (od 1.9.0: dyrektywy bramki jakości) bez `expect_pass` i `expect_block` z `<NAZWA>` w opisie = samotest czerwony. Nie pisz własnego harnessu w rozmowie: treść identyczna
  z HEAD daje „nothing to commit”, co wygląda jak blokada, a nią nie jest.
- **Granica kodu produkcyjnego (`PROD_PATHS` ∪ `VERSION@@`) i nowy komponent = nowa dyrektywa w tym samym commicie.**
  „Kod produkcyjny” dla bramek `Bez-testu:`, `Wyrocznia:`, `Baza:` i `FENCE_REQUIRED` to ścieżki z `PROD_PATHS` (dla
  projektów bez podbicia wersji przy każdej zmianie) oraz z dyrektyw `VERSION@@`; podbicie wersji, wpis w CHANGELOG
  i `Bez-wersji:` obowiązują wyłącznie dla ścieżek `VERSION@@` i reguł (projekt pilotażowy, 20.10: dwa wydania nowego
  pluginu „z nawyku” bez dyrektywy). Ustaw `PLUGIN_PROJECT_GLOB` na glob plików projektu komponentów
  (`CAN_Modules/*/*.uvprojx`, `services/*/pyproject.toml`), a lista ścieżek `VERSION@@` będzie weryfikowana przeciw
  strukturze repo zamiast utrzymywana ręcznie.
- **Długi przebieg (samotest, `update-standard.sh --apply`, `check-range.sh`, build) relacjonuj, nie tylko
  kończ.** Komunikaty postępu hooków (stempel, `sekcja n/11`, liczniki) są dla człowieka — jeśli uruchamiasz
  przebieg w tle i jego wyjście idzie do pliku, użytkownik nie widzi nic. Zasada: przy starcie podaj, co biegnie
  i ile zwykle trwa; ustaw obserwację pliku z postępem (monitor stempli sekcji) i po każdej sekcji napisz jedną
  linię stanu; na końcu wynik z licznikami. W własnym potoku filtrującym postęp nie kończ na `sed`/`awk`/`cut`
  bez wymuszonego zapisu — buforują i „postęp” pojawia się dopiero po zakończeniu (lekcja 1.8.1).
- **Tanie sprawdzenia przed długim przebiegiem.** Zanim uruchomisz commit, który wywoła samotest albo testy
  z `TEST`: `bash scripts/hooks/commit-msg <plik_komunikatu>` na zestage'owanym indeksie (format, długość tematu,
  stopki — hook czyta indeks, nie potrzebuje commita) oraz `git diff --quiet` (przy `TEST_ON_INDEX=0` drzewo musi
  równać się indeksowi). Od 1.8.4 `pre-commit` sam pomija długie bramki po wcześniejszym ✗, ale każde odrzucenie
  to i tak stracony przebieg — 18.10 trzy z rzędu (temat 104 zn., owijka policzona jako nowy test, brudne drzewo).
- **Samotest w kontenerze.** Jeśli Docker działa, `selftest.sh` buduje `standard-selftest:local` z
  `docker/selftest.Dockerfile` i biegnie w nim (~15–60 s) zamiast 25 min w Git Bash; komunikat o tym pojawia się
  na początku. `SELFTEST_NO_DOCKER=1` wymusza bieg lokalny. Projekt bez tego pliku (starsza wersja) → zaktualizuj
  standard; plik jest generyczny (`MANIFEST.generic`).
- Powiedz zespołowi wprost, co bramki **nie** sprawdzają (jakość testu, prawdziwość przyczyny w `Bez-testu:`,
  rzeczywista mutacja) — to zadania przeglądu PR. Standard nie udaje automatyzacji, której nie ma.

### E2. Układ repozytorium
- Docelowe katalogi i ich README (`contracts/`, `docs/`, `tests/`, `docker/`, `scripts/`) — rola każdego
  katalogu według zasady rozstrzygającej z `starter-kit/.claude/rules/cross-cutting.md`.
- Przenoszenie plików: `git mv` (zachowuje historię), jeden commit na spójną grupę, bez zmian treści w tym
  samym commicie. Pliki śmieciowe (logi, binaria build, kopie) → usunięcie + `.gitignore`; binaria potrzebne
  do wydań → wydania GitHub / magazyn artefaktów, nie repo.
- `.gitattributes` i `.gitignore` z E1 uzupełnij o wyjątki i artefakty stosu (każdy z komentarzem).

### E3. Testy i środowisko odtwarzalne
- `docker/test.Dockerfile` z **przypiętymi wersjami** (obraz bazowy po digest, pakiety po wersji),
  `docker/run-tests.sh` / `.ps1` i `Makefile` z celem `test-pr-safe` (to wywołuje kontener) — jedna komenda
  uruchamia komplet `pr-safe`. To jest przebieg recenzenta.
- Gdy profil mówi „brak Dockera” — ten sam komplet jedną komendą lokalnie, z przypiętymi wersjami w manifeście.
- Testy jednostkowe obok modułu, jeden plik na moduł produkcyjny. Dla modułów krytycznych bez testów —
  **testy charakteryzujące** (utrwalają obecne zachowanie, zanim ktokolwiek je zmieni). Moduły zależne od
  sprzętu/platformy: warstwa atrap (shim/stub) testowana sama, kod produkcyjny nie zmienia się „pod test”.
- Zastane `skip` bez przyczyny: napraw test albo załóż ticket i dopisz `{{KLUCZ}}-NNN` w linii pominięcia.
- Tryby: `pr-safe` (bez sprzętu i sieci), `live-*` (oznaczone markerami, z listą wymaganych zmiennych).

### E4. Kontrakty (gdy profil wskazał granice)
- Dla każdej granicy plik `contracts/<nazwa>.json` + schemat + test parzystości czytający **kod każdej strony**
  (nie kopię wartości). **Wzór do skopiowania**: `contracts/example-fields.json` + `.schema.json` +
  `tests/contract/test_example_fields_parity.py` — producent w C (`contracts/example/producer.h`), konsument
  w Pythonie (`contracts/example/consumer.py`), test wyciąga definicje z obu źródeł wyrażeniami regularnymi
  i porównuje z kontraktem, odstępstwa czyta z `deviations`. Po zbudowaniu własnych kontraktów przykład usuń.
  Szkic kontraktu wolno wygenerować z kodu generatorem w języku stosu, uruchamianym jedną komendą
  (np. `tests/contract/gen_<nazwa>_contract.* --write`), ale potem kontrakt jest źródłem, a kod ma się z nim zgadzać.
- Znane rozjazdy nie są cichymi wyjątkami: wpis w sekcji `deviations` kontraktu z ticketem
  i kryterium zamknięcia w `docs/plans/backlog.md`. Zamknięcie ticketu = usunięcie wpisu + zielony test.
- Test parzystości jest bramką pre-commit dla ścieżek źródeł mapowań.

### E5. Instrukcje dla AI w repozytorium
- `CLAUDE.md` z `starter-kit/CLAUDE.md.template` — wypełniony z profilu, krótki: to, co trzeba wiedzieć zawsze.
- `.claude/rules/`: `cross-cutting.md`, `git-github.md` (ładowane zawsze), `tests.md`, `docs.md` (wg ścieżek)
  oraz po jednym `<komponent>.md` z `component.md.template` — architektura, pułapki platformy potwierdzone
  w praktyce, testy, wydanie. Reguła ścieżkowa nie redefiniuje reguł przekrojowych, tylko je uzupełnia.
- Reguły ogólne bez `paths` (ładowane zawsze): `cross-cutting.md`, `git-github.md`, `code-quality.md`,
  `security-baseline.md` — kopiowane z szablonów po redakcji pod profil.
- `.claude/skills/` (z `README.md`, `SKILL_TEMPLATE.md`, `_INVENTORY.md`): miejsce na wiedzę dziedzinową ładowaną
  na żądanie. Skill = wiedza przepisana i zweryfikowana, nigdy skopiowany obcy kod wykonywalny; każdy skill ma
  wpis w inwentarzu i `metadata.version` (sprawdza samotest).
- **Warstwa wiedzy wg stosu (profil, sekcja J)** — kanon jest wspólny, skille różnią się między projektami:
  1. plugin `standard` z marketplace'u repo standardu (`claude plugin marketplace add cLeanCodersPL/standard-prowadzenia-projektu`,
     `claude plugin install standard@standard-prowadzenia-projektu --scope project`; źródło przypięte wersją) —
     daje m.in. `firmware-review` i agenta `firmware-reviewer`; projekt może zamiast tego skopiować i zaadaptować;
  2. biblioteki zewnętrzne **wyłącznie** przez `bash scripts/hooks/import-skill.sh <owner/repo@sha> <ścieżka>`:
     źródło musi być w `SET@@SKILL_SOURCES@@` (pełny SHA; podbicie = osobny commit), kopia **tylko plików
     tekstowych** do kwarantanny `docs/skills-import/<nazwa>/` (nieładowanej), skan wstrzyknięć instrukcji /
     pobierania kodu / eksfiltracji, raport `IMPORT.md`; potem redakcja pod stos (usuń to, co obce: inny RTOS,
     inny framework), frontmatter z `metadata.source = repo@sha`, wpis w `_INVENTORY.md`, commit z D-NN;
     od 1.9.2 import uruchamia też walidator `scripts/hooks/validate_skill.py` (specyfikacja agentskills.io, budżety
     opisu i `SKILL.md`, niecytowane daty w `metadata`, niewidzialny Unicode, sekrety, ścieżki osobowe, placeholdery,
     linki względne, audyt `scripts/`, Zip Slip, `--public`, `--check-ssot`); na żądanie bez importu:
     `bash scripts/hooks/import-skill.sh --validate <katalog-lub-zip> [--public] [--check-ssot <korzeń>]`;
  3. w trakcie zadania agent **nie dociąga** wiedzy — gdy jej brakuje, mówi to i proponuje import do kolejki
     (powtarzalność i audytowalność: recenzent widzi w repo dokładnie to, czym agent pracował).
- **Specjalistyczny subagent** `.claude/agents/<nazwa>.md`: `tools: Read, Grep, Glob` (tylko odczyt), `skills:`
  (preload), `description` z „use proactively when …”; skill-uruchamiacz z `context: fork` + `agent: <nazwa>`
  (np. `/review-firmware`). Reguła przekrojowa wskazuje ścieżki, dla których wynik przeglądu trafia do opisu PR.
- Każda reguła ma metadane `version` i `last-reviewed`; zmiana reguły = podbicie wersji reguły.
- Odwołania w `CLAUDE.md` i regułach wskazują istniejące pliki (bramka meta w pre-commit).

### E6. Dokumentacja w repozytorium
- `README.md` w korzeniu: cel, szybki start (klon → `bash scripts/hooks/install.sh` → build + test jedną
  komendą), struktura, linki.
- `docs/PROJECT_PROFILE.md` (z `work/`), `docs/plans/backlog.md`, `docs/decisions.md` (D-NN, z rejestru
  prowadzonego od fazy 1) ze szablonów; `docs/standard-prowadzenia-projektu.md` = kopia `DLA_CZLOWIEKA.md`
  z pakietu (źródło dla strony Confluence „Standard”; od tej chwili utrzymywana w repo).
  Wypełnij `RELEASES.md` (utworzony w E1) wstecz dla wersji, które są dziś w użyciu (tag, commit, SHA-256
  artefaktu — jeśli da się odtworzyć; jeśli nie — wpis „nieodtwarzalne” i ticket).
- Zastana dokumentacja: decyzja dla każdego dokumentu — `KEEP` (prawdziwy, aktualny), `REWRITE` (wiedza
  właściwa, treść błędna), `DELETE` (nieaktualny, zduplikowany, nieweryfikowalny), `MOVE` (do właściwego
  miejsca: `docs/`, README modułu, Confluence), `FREEZE` (wygenerowany, dostawcy, historyczny raport).

### E7. Porządek gałęzi i tagów (operacje na remote — **zgoda właściciela**)
- `scripts/git/inventory.sh` → tabela gałęzi z klasyfikacją (`LONG-LIVED` sprawdzane **przed** scaleniem —
  linia utrzymaniowa chwilowo równa z `main` nigdy nie dostaje `DELETE`; `MERGED`, `STALE`, `ACTIVE`;
  `UNKNOWN`, gdy porównanie się nie powiodło — błąd nie udaje scalenia).
- Plan uzgodniony z właścicielem i autorami aktywnych gałęzi: scalone → usunąć; porzucone → tag
  `archive/<nazwa>` i usunąć; aktywne → dokończyć w ciągu ustalonego terminu albo zarchiwizować;
  długotrwałe (`develop`, `release/*`, `legacy/*`) → wygasić do jednej linii `main` albo, jeśli w terenie jest
  starsza wersja wymagająca poprawek, zostawić jako `maint/X.Y` z decyzją D-NN i datą końca.
- `scripts/git/archive-branches.sh plan.txt` (najpierw bez `--apply`, pokaż wynik), potem z `--apply`
  **po zgodzie**. Tagi wydań wstecz (`vX.Y.Z` na commitach odpowiadających wersjom w terenie) — po zgodzie.
- Przepisanie historii (usunięcie sekretów, stopek) — wyłącznie decyzją właściciela, skoordynowane z zespołem
  (wszyscy klonują na nowo); proponujesz, nie wykonujesz z własnej inicjatywy.

### E8. Ustawienia GitHub (wykonuje człowiek z uprawnieniami lub AI po zgodzie)
Przygotuj listę kontrolną ze `starter-kit/docs/publikacja/github-ustawienia.md` wypełnioną dla projektu:
ruleset na `main` **i `maint/**`** (PR wymagany, wymagane checki `tests` **i `gates`**, historia liniowa, zakaz
force-push i usunięcia), ochrona tagów `v*` i `archive/*`, rebase merge domyślnie, automatyczne usuwanie
gałęzi po scaleniu, `CODEOWNERS`, szablon PR, dwa workflow: `tests.yml` (**ta sama komenda co recenzent**,
`docker/run-tests.sh`) i `gates.yml` (samotest bramek + `check-range.sh` na diffie PR — druga linia obrony).

### E9. Confluence (przygotowanie, nie publikacja)
Mapa publikacji ze `starter-kit/docs/publikacja/confluence.md`: drzewo stron, źródło każdej strony w repo,
odbiorcy. AI przygotowuje treść w markdown gotowym do przeniesienia; publikuje człowiek albo AI na jawne
polecenie. Każda strona ma nagłówek „Źródło: `<plik>` @ `<tag/commit>`”. Repozytorium pozostaje źródłem prawdy.

---

## Faza 5 — Odbiór wdrożenia

Raport końcowy (poza repo, do decyzji właściciela) z listą kontrolną. Każdy punkt: ✓ z dowodem / ✗ z przyczyną.

- [ ] `docker/run-tests.sh` (lub odpowiednik) zielony na czystym klonie, jedną komendą — **to zamyka odbiór
      tylko komponentów testowalnych na hoście**.
- [ ] Dla każdego komponentu „nietestowalnego na hoście” z profilu (firmware, kod zależny od sprzętu): build
      narzędziem docelowym bez błędów i ostrzeżeń, artefakt z SHA-256 w `RELEASES.md`, przebieg `live-*` na
      urządzeniu/środowisku z dowodem w `tests/external/`. Brak = napisać wprost „nie sprawdzone na urządzeniu”.
- [ ] Hooki zainstalowane u **każdego** członka zespołu (potwierdzenie imienne); każda bramka ma udokumentowany
      przypadek negatywny.
- [ ] CI (`tests`) przeszło na PR testowym i jest wymaganym checkiem w rulesecie `main`.
- [ ] Zero pominiętych testów bez ticketu; kontrola mutacyjna nowych zestawów testów udokumentowana.
- [ ] Kontrakty dla granic z profilu; test parzystości zielony; odstępstwa tylko z ticketem.
- [ ] Każdy komponent ma wersję podbijaną przy zmianie kodu i wpisy w `CHANGELOG.md`.
- [ ] `RELEASES.md` opisuje wersje w użyciu (tag, commit, SHA-256 albo ticket nieodtwarzalności).
- [ ] Gałęzie: `main` + uzgodnione `maint/X.Y` (z datą końca) + gałęzie robocze w toku; reszta jako tagi `archive/*`.
- [ ] Ustawienia GitHub zgodne z listą kontrolną (zrzut ustawień lub eksport rulesetu).
- [ ] `CLAUDE.md` i reguły odpowiadają rzeczywistości repo (ścieżki, komendy działają).
- [ ] Mapa publikacji Confluence przygotowana; publikacja wg decyzji właściciela.

Wynik `pr-safe` opisujesz jako `pr-safe`. Czego nie dało się uruchomić — wymieniasz jawnie.

---

## Faza 6 — Praca codzienna (po wdrożeniu)

Od tej chwili obowiązuje kanon w repozytorium (`CLAUDE.md` + `.claude/rules/`). Najważniejsze odruchy:

0. **Zanim napiszesz diff zmieniający zachowanie** — dwa pytania do człowieka, jeśli odpowiedzi nie ma w zadaniu:
   **skąd wiadomo, co ma być widać** (karta wyroczni: pomiar na stanowisku z datą i śladem, tag bazowy z wynikiem,
   kontrakt, norma, dokument dostawcy — nie „z komentarza w kodzie”, nie „wydaje się”) i **czego nie wolno ruszyć**
   (płot `docs/tasks/<KLUCZ-NNN>.md`: dozwolone ścieżki, jedna funkcja, decyzje zarezerwowane dla człowieka —
   płot pisze człowiek; Ty go czytasz i nie rozszerzasz). Gdy płot istnieje, diff poza nim jest czerwony.
1. **Zadanie zaczyna się od ticketu** (`{{KLUCZ}}-NNN`) i gałęzi `<typ>/{{KLUCZ}}-NNN-<krótki-opis>` od świeżego `main`.
2. **Zmiana kodu produkcyjnego = w tym samym commicie**: test (nowy lub zmieniony), podbicie wersji komponentu,
   wpis w `CHANGELOG.md`, aktualizacja kontraktu (jeśli dotyczy). Wyjątki tylko ze stopką w komunikacie
   (`Bez-testu:` / `Bez-wersji:` z przyczyną ≥ 10 znaków) — bramka odmawia bez niej, recenzent ocenia
   przyczynę; żadna zmienna środowiskowa jej nie zastępuje. Usunięcie pliku testowego → `Test-usunięty:`
   (usunięty test nie liczy się jako „test jest”). Nowy plik testowy albo test z ubytkiem asercji → stopka
   `Mutacja:` z opisem, co zepsułeś i które testy padły (zrób to naprawdę — hook sprawdza tylko stopkę).
   Te same bramki biegną w CI na każdym commicie PR (`check-range.sh`), więc `--no-verify` nic nie daje.
3. **Zmiana logiki bez zmiany testu jest niekompletna.** Test, który ujawnia błąd produktu → naprawiasz produkt,
   nie test.
4. **Przed commitem**: bramki lokalne zielone; przed oddaniem do przeglądu: przebieg recenzenta (`docker/run-tests.sh`).
5. **Komunikat commita** w formacie `typ(zakres): opis` (pusta linia po temacie) mówi *co i dlaczego*, w treści
   dowód (jakie testy, wynik), w stopkach: `Refs: {{KLUCZ}}-NNN`; dla zmian zachowania `Wyrocznia: <źródło>`;
   dla ścieżek sprzętowych `Na-stanowisku: …` **albo uczciwe** `Nie-na-urządzeniu: <powód>` (zielony test na hoście
   to nie uruchomienie); dla `fix` `Baza: <tag> <wynik>` albo `Baza: nieustalona — <powód>`. Nie wypełniasz
   stopek „na oko” — jeśli nie wiesz, pytasz. Bez stopek narzędzi (gdy profil tak stanowi).
5a. **Sekcji „Odbiór autora” w opisie PR nie piszesz** — nawet gdy proszą. To pięć linijek człowieka (co zmieniono,
   co zmierzono, czego nie uruchomiono, co by zmianę obaliło); możesz podpowiedzieć fakty z commitów, ale tekst
   wpisuje autor. Jeśli zostawiono placeholder, mówisz o tym, nie uzupełniasz.
6. **Integracja przez PR** (domyślnie rebase merge — zachowuje stopki; squash tylko decyzją z profilu, ze
   stopkami przeniesionymi do opisu PR), gałąź usuwana po scaleniu. Przed PR `git rebase main`, potem
   `git push --force-with-lease` na własną gałąź roboczą (to jedyny dozwolony force). Gałąź żyje dni, nie tygodnie.
7. **Wydanie**: tag `vX.Y.Z` (lub `<komponent>/vX.Y.Z`) na commicie z `main`, wpis w `RELEASES.md` z SHA-256
   artefaktu. Artefakt wdrażany wyłącznie z otagowanego commita.
8. **Wiedza z praktyki** (pułapka platformy, incydent, decyzja) trafia od razu do właściwej reguły komponentu,
   `docs/decisions.md` albo bazy wiedzy — nie zostaje w rozmowie.
9. **Niepewność** = pytanie do właściciela z rekomendacją. Decyzja = wpis D-NN.

---

## Bramka jakości kodu (od 1.9.0)

Narzędzie `scripts/hooks/check_quality.py` (z pakietem `scripts/hooks/quality/`; pliki generyczne z `MANIFEST.generic`)
liczy metryki jakości kodu. **Źródłem progów i definicji liczenia jest norma jakości kodu Second Brain:**
`02_Areas/Code_Quality/quality-limits.md` (progi, definicje metryk) i `02_Areas/Code_Quality/quality-new-vs-existing.md`
(nowy kontra istniejący kod, lista startowa, wyjątki). Standard nie zmienia progów — tylko je wywołuje. Stan normy przy
wydaniu 1.9.0 (ostrzeżenie / blokada): złożoność funkcji > 10 / > 15, zagnieżdżenie > 3 / > 4, parametry > 5 / > 7,
długość funkcji > 50 / > 100 linii, długość pliku > 400 / > 1000 linii, zmiana w commicie > 400 linii (tylko ostrzeżenie).

**Dyrektywy w `gates.conf`** (każda pod komentarzem `# bramka: <NAZWA>` — `selftest.sh` wymaga dla niej przypadku
`expect_pass` i `expect_block` z nazwą w opisie):
- `SET@@QUALITY_GATE@@off` — tryb: `off` (domyślnie; brak dyrektywy = `off`), `warn` (ustalenia jako ⚠, nic nie
  zatrzymuje), `block` (blokada zatrzymuje commit, push i zakres CI). Inne wartości = ✗.
- `SET@@QUALITY_BASELINE@@scripts/hooks/quality-baseline.txt` — lista startowa, plik projektowy (brak dyrektywy = ta
  ścieżka; brak pliku = pusta lista).
- `SET@@QUALITY_EXCLUDE@@(^|/)(vendor|third_party|generated)/` — ścieżki wyłączone (dołączone biblioteki na każdym
  poziomie, np. `web/vendor/`; brak dyrektywy = ta wartość). Hook przekazuje zawsze także `EXCLUDE_PATHS`, więc pliki
  generyczne standardu w `scripts/hooks/` nie są liczone. Wartości muszą być zgodne z ERE i z `re` Pythona.

**Gdzie działa:** `commit-msg` — zmiana z indeksu (`--staged`) ze stopkami z komunikatu; `pre-push` — zakres każdej
wypychanej gałęzi (od SHA na remote, dla nowej gałęzi od `merge-base` z `<remote>/<MAIN>`; brak bazy: `warn` = ⚠
i pominięcie, `block` = ✗; tagi i usunięcia pominięte); `check-range.sh` w CI — jedno wywołanie
`--range <merge-base>..<head>`. `pre-commit` narzędzia nie woła. Wymagany Python ≥ 3.9 (`python3` albo `python`);
bez niego `warn` = `⚠ bramka jakości pominięta: brak python3 ≥ 3.9`, `block` = ✗ z tym komunikatem. Samotest od 1.9.0
też wymaga Pythona ≥ 3.9 (obraz `docker/selftest.Dockerfile` go ma).

**Lista startowa i stopka.** Pozycja listy to `ścieżka` (plik) albo `ścieżka::nazwa_kwalifikowana` (funkcja, np.
`app/parser.py::Parser.parsuj`). Pozycja z listy daje tylko ⚠, także gdy rośnie; pozycja, która spadła pod próg
ostrzeżenia, dostaje ⚠ „usuń z listy” — usuwasz ją w tym samym commicie. Blokada (✗): nowy plik albo nowa funkcja
ponad próg blokady oraz istniejąca pozycja spoza listy, która w tej zmianie przekracza próg blokady. Wyjątek =
stopka `Wyjątek-jakości: <ścieżka>[::<nazwa>] — <powód>` (jedna linia na pozycję) **i** pozycja dopisana do listy
w tym samym commicie; pozycja dopisana do listy bez stopki = ✗. Wyjątek jest decyzją człowieka: nie dopisujesz go
sam, żeby przejść bramkę — pytasz właściciela z rekomendacją (podział funkcji albo wyjątek z powodem).

**Kolejność włączania w projekcie** (osobny ticket; aktualizacja do 1.9.0 bez dyrektyw `QUALITY_*` nie zmienia
zachowania bramek):
1. **Lista startowa:** `python3 scripts/hooks/check_quality.py --write-baseline scripts/hooks/quality-baseline.txt
   --exclude '<EXCLUDE_PATHS>' --exclude '<QUALITY_EXCLUDE>'` (te same wykluczenia co w `gates.conf`); commit listy
   z liczbą pozycji w treści, przegląd człowieka.
2. **`warn`:** `SET@@QUALITY_GATE@@warn` — wyłącznie na czas wdrożenia listy startowej (`tests.md` pkt 6); ⚠ przy
   commitach pokazują, czego lista nie objęła.
3. **`block`:** `SET@@QUALITY_GATE@@block`, gdy `python3 scripts/hooks/check_quality.py --all --baseline
   scripts/hooks/quality-baseline.txt --exclude … --exclude …` daje `BLOCK 0`; wynik w treści commita zmiany dyrektywy.

---

## Ochrona rejestrów i backlogu (od 1.10.0)

Bramka `REGISTRY_GUARD` w `scripts/hooks/commit-msg` (i w `check-range.sh` w CI) zatrzymuje commit, po którym z
chronionego rejestru (np. `docs/plans/backlog.md`, `docs/decisions.md` albo rejestru zadań) znika identyfikator wpisu.

**Dyrektywy w `gates.conf`:**
- `# bramka: REGISTRY_GUARD` i bezpośrednio pod nim `SET@@REGISTRY_GUARD@@off` — dozwolone wartości: `off` (domyślnie;
  brak dyrektywy = `off`) i `block`; inna wartość albo `block` bez poprawnej dyrektywy `REGISTRY@@` (brak, puste pole
  albo błędne ERE) = ✗.
- `REGISTRY@@<nazwa>@@<ERE ścieżek>@@<ERE początku linii wpisu>` — identyfikator wpisu to pierwsze
  `[A-Z][A-Z0-9]*-[0-9]+` w linii pasującej do wzorca. Dla każdej dyrektywy bramka porównuje zbiór identyfikatorów ze
  wszystkich zmienionych ścieżek tego rejestru przed zmianą (`HEAD`, w CI rodzic commita) minus zbiór po zmianie
  (indeks, w CI commit; plik nieistniejący po danej stronie jest pusty). Zmiana statusu, treści, kolejności albo
  przeniesienie wpisu między zmienionymi plikami tego samego rejestru przechodzi; usunięcie całego pliku albo zmiana
  formatu linii poza wzorzec jest usunięciem.

**Celowe usunięcie:** stopka `Usuniecie-wpisu: <ID>[, <ID>…] — <powód, ≥ 10 znaków>` (można powtórzyć) zwalnia wyłącznie
wymienione pełne identyfikatory (`PRJ-1` nie zwalnia `PRJ-12`). Reguła obowiązuje także przy `fixup!`, `squash!`,
`amend!` i `Revert`.

**Włączanie w projekcie:** najpierw sprawdź wzorce `REGISTRY@@` na rzeczywistych plikach projektu (czy każda linia
wpisu w backlogu, decyzjach i rejestrach pasuje do wzorca), a dopiero potem przełącz `SET@@REGISTRY_GUARD@@block`.

**Znane ograniczenie:** `git commit --amend` porównuje indeks z poprawianym commitem (nie z jego rodzicem), więc
zgubioną przy `--amend` stopkę `Usuniecie-wpisu:` łapie dopiero `check-range.sh`.

---

## Bezpieczeństwo kodu (od 1.11.0)

Bramka `SECURITY_GATE` w `scripts/hooks/pre-commit` (i w `check-range.sh` w CI) zatrzymuje commit, który dodaje w kodzie
(poza `EXCLUDE_PATHS` i `TEST_PATHS`) niebezpieczną konstrukcję dla wybranych profili projektu i podaje bezpieczny
zamiennik.

**Dyrektywy w `gates.conf` i katalog generyczny:**
- `# bramka: SECURITY_GATE` i bezpośrednio pod nim `SET@@SECURITY_GATE@@off` — dozwolone wartości: `off` (domyślnie;
  brak dyrektywy = `off`) i `block`; inna wartość = ✗.
- `# bramka: SECURITY_PROFILES` i bezpośrednio pod nim `SET@@SECURITY_PROFILES@@` — profile projektu rozdzielone
  spacją (`web`, `desktop`, `embedded`, np. `web desktop`).
- Katalog wzorców `scripts/hooks/security-catalog.txt` (plik generyczny w `MANIFEST.generic`, aktualizowany przez
  `update-standard.sh`, format `<nazwa>@@<profile>@@<ERE ścieżek>@@<ERE konstrukcji>@@<bezpieczny zamiennik>`). Przy
  `SECURITY_GATE=block` brak profilu, profil nieobecny w katalogu, brak pliku katalogu, katalog bez wpisów albo błędne
  ERE ścieżek lub konstrukcji zatrzymują commit także wtedy, gdy zmiana nie dodaje kodu.

**Świadomy wyjątek:** wpis w tej samej linii `bezpieczne(<KLUCZ>-<numer>): <powód, ≥ 10 znaków>` z kluczem projektu
(widoczny w diffie i w recenzji).

**Kolejność włączania w projekcie:**
1. Dobierz profil(e) z `web`, `desktop`, `embedded` (można podać wszystkie — wzorce działają wyłącznie na plikach
   swojego języka).
2. Ustaw `SET@@SECURITY_PROFILES@@<profile>` oraz `SET@@SECURITY_GATE@@block` w `scripts/hooks/gates.conf` (bramka
   sprawdza wyłącznie dodawane linie, więc nie wymaga listy startowej i nie blokuje zastanego kodu).
3. Uruchom `bash scripts/hooks/selftest.sh` i zatwierdź zmianę konfiguracji.

---

## Faza 7 — Aktualizacja standardu w projekcie już wdrożonym

Standard żyje w osobnym repozytorium i ma otagowane wersje (`vX.Y.Z`). Projekt zapisuje swoją wersję
w `scripts/hooks/STANDARD_VERSION` i adres repo w `gates.conf` (`SET@@STANDARD_REPO@@<url>`).

1. `bash scripts/hooks/update-standard.sh vX.Y.Z` — **podgląd**: które pliki generyczne (`starter-kit/MANIFEST.generic`:
   hooki, samotest, `check-range`, skrypty gałęzi, `run-tests.*`) się zmienią, oraz diff **szablonów projektowych**
   (`gates.conf`, `CLAUDE.md.template`, reguły, `test.Dockerfile`, `Makefile`, profil) między starą a nową wersją.
2. Przeczytaj historię wersji w README repo standardu; dla każdej zmiany szablonu zdecyduj, czy i jak przenieść ją
   do plików projektu (one niosą decyzje D-NN — skrypt ich **nigdy** nie nadpisuje).
3. `… --apply`: nadpisuje pliki generyczne, zapisuje `STANDARD_VERSION`, uruchamia `selftest.sh`. Czerwony samotest =
   nowa wersja wymaga zmian w `gates.conf` (np. nowy klucz `SET`) — wprowadź je, powtórz.
4. Przenieś zmiany szablonów (pkt 2) do `gates.conf`, `CLAUDE.md`, reguł; podbij `version` zmienionych reguł.
5. Commit `build(hooks): standard <stara> -> <nowa>` z wynikiem samotestu w treści; stopki wg bramek. Wpis w bazie
   wiedzy projektu (co się zmieniło w pracy zespołu).

Jedna wersja standardu dla wszystkich projektów w organizacji; projekt, który odstaje o więcej niż jedną wersję
główną, aktualizuje się etapami. Repo standardu stosuje standard do siebie (dogfooding: owijki w `scripts/hooks/`
wołają szablony ze `starter-kit/`, własny `gates.conf`, workflow `gates` na push i PR) — jego własny samotest jest
w CI.

## Załącznik: mapa szablonów `starter-kit/`

| Szablon | Cel w repozytorium projektu |
|---|---|
| `PROJECT_PROFILE.md` | `docs/PROJECT_PROFILE.md` |
| `CLAUDE.md.template` | `CLAUDE.md` |
| `.claude/rules/cross-cutting.md` | `.claude/rules/cross-cutting.md` (zawsze ładowana) |
| `.claude/rules/git-github.md` | `.claude/rules/git-github.md` (zawsze ładowana) |
| `.claude/rules/tests.md` | `.claude/rules/tests.md` (ścieżki testów) |
| `.claude/rules/docs.md` | `.claude/rules/docs.md` (ścieżki dokumentacji) |
| `.claude/rules/component.md.template` | `.claude/rules/<komponent>.md` — po jednym na komponent |
| `scripts/hooks/*` (hooki, `gates.conf`, `selftest.sh`, `check-range.sh`) | `scripts/hooks/*` (+ `gates.conf` wypełniony; `selftest.sh` zielony) |
| `contracts/example*`, `tests/contract/test_example_fields_parity.py` | wzór kontraktu + testu parzystości; do usunięcia po zbudowaniu własnych |
| `scripts/git/inventory.sh`, `archive-branches.sh` | `scripts/git/*` |
| `docker/*` | `docker/*` |
| `contracts/README.md` | `contracts/README.md` |
| `tests/README.md` | `tests/README.md` |
| `docs/CHANGELOG.md`, `docs/decisions.md`, `docs/plans/backlog.md`, `RELEASES.md` | te same ścieżki |
| `docs/publikacja/github-ustawienia.md`, `confluence.md` | te same ścieżki |
| `.github/*`, `.gitattributes` | te same ścieżki |

| `Makefile`, `.gitignore` | te same ścieżki |
| `DLA_CZLOWIEKA.md` (z korzenia pakietu) | `docs/standard-prowadzenia-projektu.md` |

Placeholdery: `{{PROJEKT}}`, `{{KLUCZ}}`, `{{WLASCICIEL}}`, `{{ZESPOL}}`, `{{REMOTE}}`, bloki
`<!-- WYPEŁNIJ: ... -->` oraz `<SHA>`, `<obraz>`, `<tag>`, `<digest>` w `tests.yml` i `test.Dockerfile`.
Po wdrożeniu w repozytorium nie może zostać żaden z nich:
`grep -rnE '\{\{|WYPEŁNIJ|<SHA>|<obraz>|<digest>' --exclude-dir=.git .` — trafienia w plikach projektu, gdzie
`{{` jest legalne (szablony Jinja/Helm), przejrzyj ręcznie i ustaw `PLACEHOLDER_RE` w `gates.conf`.
