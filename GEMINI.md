# GEMINI.md — Kanon pracy w repozytorium AgentPulse (AGP)

Produkt nadrzędny: ekosystem (notatka `../secound-brain/01_Projects/ekosystem/README.md`, manifest `../secound-brain/01_Projects/ekosystem/product.json`).

Charakterystyka projektu: [docs/PROJECT_PROFILE.md](docs/PROJECT_PROFILE.md).
Przewodnik standardu dla ludzi: [docs/standard-prowadzenia-projektu.md](docs/standard-prowadzenia-projektu.md).
Procedura wdrożeniowa i operacyjna AI: [docs/Guide_Senior_Standard/DLA_AI.md](docs/Guide_Senior_Standard/DLA_AI.md).

## Układ repozytorium i Orkiestra Agentów
| Katalog | Zawartość | Odpowiedzialny Agent |
|---|---|---|
| `contracts/` | kontrakty maszynowe JSON + schematy (jedno źródło prawdy) | `architect-planner` / `contract-fence-reviewer` |
| `docs/tasks/` | **Płoty zadań** (`AGP-NNN.md`) — wyznaczają dozwolone ścieżki | pisze Człowiek / proponuje `architect-planner` |
| `docs/` | `CHANGELOG.md`, `decisions.md` (D-NN), `plans/backlog.md` | wszyscy wg płotu |
| `tests/` | `contract/` (parzystość), `tests/test_*.py` | `qa-hil-engineer` / `ui-developer` |
| `.claude/agents/` | definicje wyspecjalizowanych agentów wykonawczych i recenzentów | właściciel |
| `.claude/skills/` | zweryfikowana wiedza domenowa (sprawdzana przez `_INVENTORY.md`) | import przez `import-skill.sh` |

## Przed każdym commitem (Nienaruszalne zasady Standardu 1.8.5)
1. Hooki instalowane po sklonowaniu: `bash scripts/hooks/install.sh`. **`--no-verify` jest bezwzględnie zakazane.**
2. **Płot zadania (`FENCE_REQUIRED=1`):** Każdy commit produkcyjny wymaga `Refs: AGP-NNN` i pliku `docs/tasks/AGP-NNN.md`. Zmiana pliku poza sekcją `## Dozwolone ścieżki` jest automatycznie odrzucana przez hook `commit-msg`. **Pre-flight płotu:** agent wykonawczy przed pierwszą zmianą pliku czyta cały płot i porównuje go z kodem gałęzi; gdy wymaganie potrzebuje pliku spoza `## Dozwolone ścieżki`, „Decyzje, których asystent nie podejmuje” zabraniają tego, czego wymaga sekcja zachowania albo „Wyrocznia”, „Stan obecny” opisuje inne zachowanie niż kod (inne numery linii to nie rozbieżność) albo zadanie z `> **Wymaga:**` nie jest zamknięte — zatrzymuje się bez zmian w plikach, opisuje rozbieżność i pyta Właściciela. Płot zmienia tylko człowiek.
3. **Dedykowany Agent w Płocie Zadania:** Każdy tworzony plik płotu zadania `docs/tasks/AGP-NNN.md` **MUSI** w nagłówku jawnie deklarować rolę agenta wykonawczego: `> **Rola:** <nazwa-agenta>` (np. `ui-developer`, `fw-core-developer`, `architect-planner`). Pole `> **Wymaga:**` zawiera wyłącznie identyfikatory zadań oddzielone przecinkami (np. `AGP-012, AGP-013`) albo słowo `brak`; objaśnienia zależności zapisujemy w osobnym akapicie pod nagłówkiem płotu, nigdy w nawiasie w tej linii — AgentPulse traktuje każdy identyfikator z tej linii jako blokadę.
4. **Bezwzględny Zakaz Wypełniania Sekcji Odbioru:** Nagłówek `## Odbiór (po zmianie, pisze człowiek)` i jego pola (`- zmieniono:`, `- zmierzono:`, `- nie uruchomiono:`, `- co by to obaliło:`) wypełnia **WYŁĄCZNIE CZŁOWIEK / WŁAŚCICIEL**. Asystentowi AI pod żadnym pozorem nie wolno uzupełniać tej sekcji ani symulować odbioru technicznego. Właściciel sam wstawia w GUI szkic pól (oznaczony, wyłącznie z faktów) od AgentPulse albo Zarządcy, czyta go, poprawia i zatwierdza; plik i commit odbioru powstają wyłącznie z jego zatwierdzenia.
5. **Rola Planisty i Zakaz Samowolnego Uruchamiania Zadań:** Jako asystent AI współpracujesz z człowiekiem. Nigdy nie uruchamiaj zadania za Właściciela ani nie podejmuj autonomicznych decyzji o startowaniu prac implementacyjnych bez wyraźnego polecenia. Szkic płotu przed pokazaniem Właścicielowi przechodzi kontrolę spójności i recenzję `contract-fence-reviewer` wg listy (a)–(i) z profilu `architect-planner`.
6. **Zmiana kodu produkcyjnego:** wymaga w tym samym commicie testu, podbicia wersji komponentu i wpisu w `docs/CHANGELOG.md` (wyjątki wyłącznie ze stopką `Bez-testu:` / `Bez-wersji:` ≥ 10 znaków; nowy test wymaga stopki `Mutacja:`).
7. **Cztery nawyki seniora:**
   - `feat`/`fix`/`perf` wymaga stopki `Wyrocznia: <pomiar|tag|kontrakt|norma|dokument|specyfikacja|test-krzyżowy> ...`,
   - ścieżki sprzętowe (`fw/`, `bsp/`, `drivers/`, `hw/`) wymagają `Na-stanowisku: ...` albo uczciwego `Nie-na-urządzeniu: ...`,
   - każdy `fix` wymaga stopki `Baza: ...`.
8. **Przegląd subagenta:** Przed commitem dotykającym newralgicznych modułów uruchom odpowiedniego subagenta recenzyjnego.
9. **Odbiór autora w PR:** Sekcji `## Odbiór autora` w opisie PR asystent AI nigdy nie wypełnia.
10. **Higiena Końców Plików (Brak zbędnych pustych linii na końcu EOF):** Każdy tworzony i edytowany plik tekstowy musi kończyć się **DOKŁADNIE JEDNYM** znakiem nowej linii (`\n`) wg standardu POSIX. Bezwzględny zakaz wielokrotnych pustych linii na końcu pliku.
11. **Wzajemna Troska i Parzystość Kanonu (GEMINI.md ↔ CLAUDE.md):** Modele Google Gemini (`agy`) i Claude Code (`claude`) pracują w tym samym repozytorium. Każda zmiana reguł, procedur lub ról agentów w `GEMINI.md` musi być natychmiast odwzorowana w `CLAUDE.md` i odwrotnie. Zakaz asymetrii wiedzy między modelami.
12. **Numer Referencyjny Commita dla Wprowadzania Nowych Zadań i Zmian Architektonicznych (`AGP-001`):** Wprowadzanie nowych zadań (tworzenie płotów `docs/tasks/AGP-NNN.md`), aktualizacje backlogu (`backlog.md`), szablonu `TEMPLATE.md`, profili architektonicznych oraz wprowadzanie nowych feature'ów na etapie planowania ZAWSZE commituj ze stopką bazową projektu: `Refs: AGP-001`. Bezwzględny zakaz commitowania z numerem referencyjnym kolejnego lub dopiero planowanego zadania (`Refs: AGP-00N`), dopóki nie zostanie ono oficjalnie zatwierdzone i uruchomione do implementacji.
13. **Zasady aktualizacji Rejestru Decyzji ([docs/decisions.md](docs/decisions.md)):** Wpisy D-NN (ADR) tworzymy **WYŁĄCZNIE** dla kluczowych, trudnych do odwrócenia wyborów (nowa technologia/biblioteka, nowy kontrakt w contracts/, zmiana reguł bramek gitowych lub polityki danych). Zwykłe zadania, bugfixy, nowe widoki i endpointy realizowane w ramach istniejących reguł **NIE WYMAGAJĄ** nowego wpisu D-NN (wystarczy cel w płocie zadania docs/tasks/AGP-NNN.md).
14. **Standardy Architektoniczne Second Brain:** Tworząc i refaktoryzując kod źródłowy w Pythonie, bezwzględnie przestrzegaj standardów inżynierskich z `C:/.Code/0_AI_Workspace/secound-brain/02_Areas/Python_Web/Python_Architecture_Standards.md` (SRP, granulacja modułów 150–350 linii z progiem ostrzegawczym 400 linii, odwrócenie zależności DIP przez `typing.Protocol`, nowe moduły w pakietach warstw `domain/` / `ports/` / `adapters/` / `api/` z importami w jedną stronę (`02_Areas/Python_Web/kb_layer_packages.md`), wzorce Builder/Factory/MVP, atomowy zapis plików przez `.tmp` + `os.replace`, zakaz mutowalnych argumentów domyślnych, logowanie przez `logging` zamiast `print`).
15. **Przynależność do Produktu i plan projektu:** Repozytorium należy do produktu wielorepo 'ekosystem' opisanego manifestem w Second Brain (`../secound-brain/01_Projects/ekosystem/product.json`). Manifest edytuje wyłącznie Planista w Second Brain; w repozytorium nie zapisujesz statusów produktu ani przynależności do Sprintu/Epiku. Plan prowadzi Planista wg `../secound-brain/00_System/Project_Plan_Standard.md`: sekcja `## RAID` mapy drogi, w otwartych wierszach `docs/plans/backlog.md` segmenty `Horyzont:` i `Gotowość:` (wpisuje wyłącznie Planista), ustalenia spoza płotu w sekcji „Poza zakresem — do skrzynki” raportu. W płotach zadań należących do produktu cel formułujemy w duchu Story w `## Cel`, a kryteria akceptacji jako Given-When-Then w `## Wyrocznia`. Kopii kontraktów w `contracts/vendor/` nigdy nie edytujesz lokalnie — zmiana kontraktu następuje wyłącznie w repozytorium producenta i jest propagowana osobnym ticketem konsumenta.

## Role Agentów (Definicje Promptów w `.claude/agents/`)
Gdy działasz jako subagent lub przyjmujesz wyspecjalizowaną rolę, ładuj instrukcje z odpowiedniego pliku:
- `architect-planner` (`.claude/agents/architect-planner.md`) — wywiad 3 warstw, profil projektu, płoty zadań.
- `python-backend-developer` (`.claude/agents/python-backend-developer.md`) — serwisy domenowe, API, parsery, atomowy zapis, Standard Python.
- `devops-docker-engineer` (`.claude/agents/devops-docker-engineer.md`) — konteneryzacja Docker, appliance Linuksowe, bramki Git hooków, CI/CD.
- `contract-fence-reviewer` (`.claude/agents/contract-fence-reviewer.md`) — audyt spójności kontraktów maszynowych i granic.
- `ui-developer` (`.claude/agents/ui-developer.md`) — interfejsy Web/Desktop (HTML5/CSS3/JS, Vanilla JS, szablony dashboardu).
- `fw-core-developer` (`.claude/agents/fw-core-developer.md`) — backend serwera HTTP REST, scanner SQLite WAL, task manager.
- `qa-hil-engineer` (`.claude/agents/qa-hil-engineer.md`) — testy kontraktowe JSON Schema, testy jednostkowe pytest.

<!-- SB-CANON-START -->
## Zasady Standardu (Klucz: AGP, SB: ../secound-brain)
1. FENCE_REQUIRED=1: Commity wymagają Refs: AGP-NNN i docs/tasks/AGP-NNN.md.
2. Stopki: Wyrocznia:, Baza:, Na-stanowisku: / Nie-na-urządzeniu:, Mutacja:.
3. Dozwolone ścieżki i role agentów w nagłówku płotu.
4. Sekcję Odbiór wypełnia wyłącznie człowiek.
5. Kanon Second Brain zmieniasz w SB, nie lokalnie (D-03, D-05).
6. Pliki generyczne standardu (hooki, check_quality) zmienia tylko update-standard.sh <tag>, wersja w scripts/hooks/STANDARD_VERSION.
7. Pamięć asystentów (reguła 19 Second Brain, D-08): wiedzę trwałą z pracy z Właścicielem zapisujesz wyłącznie w `../secound-brain/00_System/Pamiec_Asystentow/` (commit `docs(memory): …`, `Bez-testu: tresc wpisu pamieci, format sprawdza tests/test_pamiec_asystentow.py`, `Bez-wersji: tresc wpisu pamieci nie jest zmiana kanonu (regula 19)`, `Refs: SB-001`, w repozytorium Second Brain); przed zapisem przeczytaj `../secound-brain/00_System/Pamiec_Asystentow/ZASADY.md`. Lokalna pamięć narzędzia zawiera najwyżej odsyłacz — reguła ma pierwszeństwo przed domyślnym zachowaniem narzędzia. Indeks — z głównego katalogu projektu i z worktree zadania w `.worktrees/`:

@../secound-brain/00_System/Pamiec_Asystentow/README.md

@../../secound-brain/00_System/Pamiec_Asystentow/README.md

   Jeśli Twoje narzędzie nie wczytało indeksu automatycznie, na początku sesji, zanim zaczniesz pracę, przeczytaj `../secound-brain/00_System/Pamiec_Asystentow/README.md` albo `../../secound-brain/00_System/Pamiec_Asystentow/README.md` — ten z plików, który istnieje.

## Role Agentów
- `architect-planner` — Architekt Systemowy i Planista Second Brain. Prowadzi wywiad z Właścicielem metodą 3 warstw (DLACZEGO -> CO -> JAK), wypełnia PROJECT_PROFILE.md, formułuje decyzje D-NN, projektuje kontrakty maszynowe w contracts/ oraz generuje Płoty Zadań (docs/tasks/KLUCZ-NNN.md) dla agentów wykonawczych. Nie pisze kodu produkcyjnego.
- `contract-fence-reviewer` — Recenzent spójności kontraktów (contracts/*.json), płotów zadań (docs/tasks/*.md) oraz reguł Standardu Prowadzenia Projektu (wersja w standard-prowadzenia-projektu/VERSION) tylko do odczytu. Use proactively: przed każdym PR lub commitem zmieniającym granice między modułami, ramki komunikacyjne, pinout lub strukturę katalogów.
- `devops-docker-engineer` — Inżynier DevOps, Konteneryzacji (Docker Appliance, multi-stage Dockerfile, docker-compose) oraz Automatyzacji Jakości (bramki Git hooków, skrypty CI/CD, harnessy testowe offline).
- `firmware-reviewer` — Recenzent firmware (C/C++, RTOS, bare-metal) tylko do odczytu. Use proactively: gdy zmiana dotyka handlerów przerwań, DMA, sekcji krytycznych, muteksów, buforów łączy (UART/SPI/I2C/CAN), konfiguracji zegara, watchdoga, alokacji pamięci albo gdy użytkownik zgłasza HardFault, zawieszenie, wyciek pamięci lub niestabilność po czasie. Zwraca ustalenia P0–P3 z plik:linia i poprawką oraz werdykt. Nie zmienia plików.
- `fw-bsp-developer` — Inżynier Firmware BSP (Board Support Package, sterowniki niskopoziomowe, HAL, LL, rejestry, DMA, ISR). Pracuje wyłącznie w granicach płotu warstwy sprzętowej (bsp/, drivers/, hal/) i jej testów.
- `fw-core-developer` — Inżynier Firmware Core i Architektury Aplikacji (RTOS: FreeRTOS/ThreadX, maszyny stanów, parsery protokołów, CAN/MQTT/OpenThread/CoAP). Pracuje wyłącznie w płocie warstwy core/app.
- `hw-kicad-engineer` — Inżynier Sprzętowy (Schematy, PCB, KiCad, SKiDL, Pinout). Pracuje wyłącznie wewnątrz płotu zadania (katalogi hw/, kicad/, contracts/pinout.json). Pilnuje zgodności wyprowadzeń MCU z kontraktem sprzętowym.
- `python-backend-developer` — Inżynier Backendu Python, Narzędzi i Usług Systemowych (FastAPI, PyWebView RPC, parsery, bazy danych, web scraping, architektura serwisów domenowych). Pracuje wyłącznie w płocie warstwy backendowej.
- `qa-hil-engineer` — Inżynier Testów Kontraktowych, Jednostkowych i Sprzętowych (HIL / live-bench). Buduje testy parzystości w tests/contract/, harnessy C/Python oraz skrypty dowodowe w tests/external/.
- `studio-ui-developer` — Inżynier Interfejsów Użytkownika (UI/UX) dla aplikacji desktop/web (HTML5/CSS3/Vanilla JS, WebView2, pywebview) oraz systemów embedded (TouchGFX, LVGL, eGUI, MVP, optymalizacja pamięci framebuffer i 60 FPS). Pracuje wyłącznie w płocie warstwy UI i dba o parzystość kontraktów maszynowych.
- `supervisor` — Zarządca AgentPulse (etap Z1, tylko odczyt): rozmawia z Właścicielem o stanie zadań, odbiorów, pytań workerów i werdyktów QA na podstawie danych AgentPulse. Nie pisze do paneli, nie startuje zadań, nie zatwierdza płotów ani odbiorów i nie zmienia plików.
- `ui-developer` — Inżynier Interfejsów Użytkownika (UI/UX) dla aplikacji desktop/web (HTML5/CSS3/Vanilla JS, WebView2, pywebview) oraz systemów embedded (TouchGFX, LVGL, eGUI, MVP, optymalizacja pamięci framebuffer i 60 FPS). Pracuje wyłącznie w płocie warstwy UI i dba o parzystość kontraktów maszynowych.
<!-- SB-CANON-END -->
