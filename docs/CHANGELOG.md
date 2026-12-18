# Historia zmian — AgentPulse

Wpis przy każdej zmianie kodu produkcyjnego (bramka pre-commit). Najnowsze na górze, sekcja per komponent
i wersja. Pisane dla czytelnika, który nie widział kodu: co zmieniło się w **zachowaniu** i dlaczego.
Kategorie: Dodano / Zmieniono / Naprawiono / Usunięto. Każdy punkt z ticketem.

## Niewydane — 2026-12-18 (AGP-238, Core 0.42.0, pulse-api 1.53.0)

### Zmieniono
- Kartę Zarządcy AgentPulse rozpoznaje wyłącznie po etykiecie `supervisor` (`supervisor_tab_id`, `resolve_tab_id("supervisor")` w `src/herdr_client.py`): bez takiej karty wynik to `None` także w sesji Herdr z jedną przestrzenią — pierwsza karta bez worktree ani `tabs[0]` nie stają się już Zarządcą, więc budzik i odpowiedzi Zarządcy nie trafią do przypadkowej karty. `list_terminals` nazywa kartę tylko jej etykietą (pusta etykieta ⇒ `tab_id`) i nie zamienia karty o indeksie 0 ani etykiety `"1"` na `supervisor`. Testy `tests/test_herdr_spaces.py` (AGP-238).
- Elementy pytań w `GET /api/herdr/questions` (`pending_human`, `pending_supervisor`, `resolved_by_planner`, `resolved_by_supervisor`) nie mają już pola `raw_output` (`QuestionItem.to_dict()`): odpowiedź odpytywana przez GUI co 3 s nie przenosi surowego ekranu workera, którego nie czyta ani GUI, ani Zarządca (pomiar 2026-12-18: 20 627 z 45 514 B). Surowy ekran zostaje w kolumnie `questions.raw_output` w SQLite, a jego zapis i odczyt w `QuestionStore` są bez zmian. Test `tests/test_questions_api_raw_output.py` (AGP-238).
- Kontrakt `contracts/pulse-api.json` `1.52.0` → `1.53.0` (opis `GET /api/herdr/questions` bez `raw_output`); Core `0.41.0` → `0.42.0` (AGP-238).

## Niewydane — 2026-12-18 (AGP-239, Core 0.41.0, pulse-api 1.52.0)

### Dodano
- Endpoint `GET /api/merge-gate/{repo_id}/mode` zwraca tryb bramki scalenia repozytorium `{"status": "ok", "repo", "mode"}` (`$defs/merge_gate_mode_response`) z pliku `.apcfg/merge_gate.json` tego samego korzenia, którego używa serwis bramki: brak pliku albo wpisu ⇒ `off`, plik nieczytelny ⇒ `block`, nieznane repozytorium ⇒ 404 `not_found`. To tylko odczyt, więc działa z sesją przeglądarki i z `Bearer`; trasa jest sprawdzana przed `GET /api/merge-gate/{repo_id}/{ticket}`, który wcześniej brał `mode` za numer zadania i odpowiadał 404. Test `tests/test_merge_gate_mode_read.py` (AGP-239).
- Panel bramki scalenia w oknie odbioru (`#merge-gate-panel` przed formularzem odbioru, `web/app_merge_gate.js`): dla zadania `READY_FOR_REVIEW` pokazuje tryb, werdykt po polsku, krótkie SHA `head` i `main_sha`, czas oraz bramki w kolejności odpowiedzi — każda rozwijana z `log_tail`, a `summary` bramki `tests` (np. liczba czerwonych testów) widać bez rozwijania. Przy `queued` / `running` pokazuje postęp `n z 4` i odpytuje co 5 s do końca przebiegu, zamknięcia okna albo otwarcia innego zadania. „Uruchom ponownie” zleca `POST …/run`, „Potwierdź” wysyła `POST …/confirm` z `head` (przy `fail` powód ≥ 10 znaków, przy `needs_confirmation` także pusty, z widocznym `fence_diff`), `confirmed` pokazuje czas i powód potwierdzenia, a tryb `off` — jedną linię bez przycisków. Błędy API (np. 403 `human_session_required`) pojawiają się w panelu; tekst z serwera trafia do strony wyłącznie jako tekst. Testy `tests/browser/test_browser_merge_gate.py` (AGP-239).
- Czysty moduł reguł panelu `web/merge_gate_view.js` (`window.MergeGateView`): etykiety 10 werdyktów, postęp, zasady powodu potwierdzenia i komunikaty 9 powodów `merge_gate_error_response`; test `tests/test_merge_gate_view_js.py` w `node` (AGP-239).
- Przełącznik „Bramka scalenia” (`off` / `warn` / `block`) w każdym wierszu repozytorium w Ustawieniach demona: wartość z `GET …/mode`, wybór zapisuje się od razu przez `POST …/mode` (toast), a błąd przywraca poprzednią wartość z komunikatem; „Zapisz konfigurację demona” nie wysyła trybu bramki (AGP-239).

### Zmieniono
- Kontrakt `contracts/pulse-api.json` `1.51.0` → `1.52.0`: nowy wpis `additional_endpoints` dla `GET /api/merge-gate/{repo_id}/mode` (schemat `contracts/pulse-api.schema.json` bez zmian); Core `0.40.0` → `0.41.0` (AGP-239).
- Odmowa odbioru z powodem `merge_gate_*` (`POST …/signoff`, blokada w trybie `block`) odświeża panel bramki w oknie odbioru; komunikat odmowy zostaje w `#signoff-feedback`, a przycisk „Zapisz odbiór” nie jest blokowany w GUI — rozstrzyga serwer (AGP-239).

## Niewydane — 2026-12-18 (AGP-246, pulpit Zarządcy bez poleceń powłoki z monitu `Herder>`; Core bez zmiany wersji, kontrakt bez zmian)

### Usunięto
- Pulpit Zarządcy (`src/herder_tui.py`, `run_herder_tui`) nie przekazuje już nieznanego wpisu z monitu `Herder>` do powłoki (`subprocess.run(cmd, shell=True)`): wpis spoza skrótów niczego nie uruchamia, pokazuje podpowiedź `Nieznane polecenie: '…'. Polecenia powłoki: [4/bash].` i czeka na Enter; polecenia powłoki nadal działają w podpowłoce z opcji `[4]` / `bash`, a w `src/` nie zostaje żadne `shell=True`. Test `tests/test_herder_tui_commands.py`, opis w `README.md` (AGP-246).

## Niewydane — 2026-12-18 (AGP-245, standard `v1.9.3` → `v1.11.0`: ochrona rejestrów `REGISTRY_GUARD=block` i bramka konstrukcji niebezpiecznych `SECURITY_GATE=block` z profilem `web`; bez zmiany Core i kontraktów)

### Dodano
- Bramka `REGISTRY_GUARD=block` w `scripts/hooks/gates.conf` z rejestrami `backlog` (`docs/plans/backlog.md`) i `decyzje` (`docs/decisions.md`): commit, po którym z rejestru znika identyfikator wpisu (`AGP-NNN`, `D-NN`), jest odrzucany z listą znikających identyfikatorów, chyba że ma stopkę `Usuniecie-wpisu: <ID>[, <ID>…] — <powód>` zwalniającą wyłącznie wymienione wpisy (AGP-245).
- Bramka `SECURITY_GATE=block` z profilem `SECURITY_PROFILES=web` i katalogiem wzorców `scripts/hooks/security-catalog.txt`: commit (i zakres CI w `check-range.sh`) dodający w kodzie poza testami niebezpieczną konstrukcję (np. `shell=True`) jest odrzucany z bezpiecznym zamiennikiem, chyba że linia ma `bezpieczne(AGP-NNN): <powód>`; bramka sprawdza tylko dodawane linie, więc istniejący kod nie jest blokowany (AGP-245).

### Zmieniono
- Pliki generyczne standardu (`scripts/hooks/pre-commit`, `commit-msg`, `selftest.sh`, nowy `security-catalog.txt`) z tagu `v1.11.0` przez `update-standard.sh`, `scripts/hooks/STANDARD_VERSION` = `v1.11.0`; dokumenty standardu (`docs/Guide_Senior_Standard/DLA_AI.md`, `STANDARD_README.md`, `docs/standard-prowadzenia-projektu.md`) zgodne z `v1.11.0` (AGP-245).
- Reguły `.claude/rules/git-github.md` `1.3.0` (stopka `Usuniecie-wpisu:`) i `.claude/rules/security-baseline.md` `1.2.0` (punkt „Konstrukcje niebezpieczne (`SECURITY_GATE`)”); test `test_standard_hooks_and_selftest_dockerfile` pilnuje wersji `v1.11.0`, trzech nowych dyrektyw pod `# bramka: <NAZWA>` i dwóch dyrektyw `REGISTRY@@` (AGP-245).

## Niewydane — 2026-12-16 (AGP-188, higiena kanału pytań: wycofywanie nieaktualnych pytań `STALE`, jedna odpowiedź Właściciela z 404/409, odzyskiwanie po restarcie i pomijanie ekranu edycji; Core `0.39.0` → `0.40.0`, `pulse-api` `1.50.0` → `1.51.0`)

### Dodano
- Nowy stan końcowy `STALE` w `src/question_store.py` (poza `STATE_ACTIVE_STATES`, usuwany po okresie retencji w `purge_resolved_questions` jak pytania rozwiązane) oraz wewnętrzny stan aktywny `HUMAN_ANSWERING` (poza zestawieniem GUI) (AGP-188).
- Czysta reguła domenowa `evaluate_stale_questions` (`src/domain/question_lifecycle.py`, próg `STALE_AFTER_S = 60.0`, odstęp `MAX_CHECK_GAP_S = 120.0`) oraz krok demona `StaleQuestionCycle` (`src/api/questions/stale_cycle.py`) wywoływany z `build_question_cycle`: pytanie `PENDING_HUMAN`, na które karta nie czeka nieprzerwanie przez 60 s i co najmniej dwa kolejne sprawdzenia (brak karty, stan inny niż `blocked`, inne pytanie albo starszy duplikat), przechodzi do `STALE` i znika z „Czeka na człowieka”; pusta lista z `list_terminals()` zeruje pamięć bez wycofania, a ponowne pojawienie się pytania tworzy nowy wpis także po restarcie (AGP-188).
- Pakiet `src/api/questions/` (`routes.py`, `stale_cycle.py`) z wydzielonymi trasami pytań workerów z `src/api/server/terminal_routes.py` (348 linii ≤ 360, DZ-48) (AGP-188).
- Surowy ekran testowy `tests/fixtures/question_screens/claude_ask_user_question_editing_raw.txt` z pomiaru `AGP-223` (`q-TST-011-e894c2`) oraz kontrakt `pulse-api` `1.51.0` (`POST /api/herdr/questions/answer`: `request.optional_fields: ["question_id"]`, błędy `404 question_not_found` i `409 question_not_pending`; opis stanu `STALE` w `GET /api/herdr/questions`) (AGP-188).

### Naprawiono
- `POST /api/herdr/questions/answer` z `question_id` atomowo przejmuje pytanie wyłącznie ze stanu `PENDING_HUMAN` albo `PENDING_SUPERVISOR` do `HUMAN_ANSWERING`: nieznany `question_id` zwraca 404 `question_not_found`, każdy inny stan (w tym drugie równoległe żądanie) zwraca 409 `question_not_pending` bez żadnego wywołania Herdr; `mark_resolved_by_human` i log „rozwiązane przez człowieka” zapisują się dopiero po dostarczeniu, a niedostarczenie lub wyjątek kanału Herdr cofają pytanie do `PENDING_HUMAN` z zachowaniem `human_answer` (AGP-188).
- `_recover_interrupted_answers` przy starcie serwera przenosi do `PENDING_HUMAN` z powodem także pytania przerwane restartem w stanach `CONSULTING` i `HUMAN_ANSWERING` (obok `SUPERVISOR_ANSWERING`) (AGP-188).
- Detektor `detect_question` (`src/question_detector.py`) zwraca `None` bez przechodzenia do reguł zapasowych, gdy aktywna stopka okna narzędzia pytania zawiera `ctrl+g to edit in` (tryb edycji tekstu własnego `claude`), eliminując pytania-widma; ekran testowy `agy_text_question_done.txt` zastąpiono zrzutem z pomiaru `DZ-46` (4) (`None` dla `None`, `claude` i `agy`) (AGP-188).

## Niewydane — 2026-12-16 (AGP-132, endpointy procesów: lista procesów kontenera w grupach i zakończenie porzuconych procesów zadania albo nieprzypisanego PID; Core `0.38.0` → `0.39.0`, `pulse-api` `1.49.0` → `1.50.0`)

### Dodano
- Endpoint `GET /api/processes` zwraca wszystkie procesy użytkownika `agent` w tych samych czterech grupach co `runtime_health` (`tasks`, `orphaned`, `unassigned`, `system`) wraz z ticketem, etykietą karty Herdr (`tab_label` — m.in. `supervisor`, `Terminal Gita`, karta zadania i `<T>-qa`), RSS, wiekiem (`ProcessClock` / `ProcClock` z `/proc/uptime` i `SC_CLK_TCK`, `null` przy błędzie odczytu) oraz flagą `terminable` według reguły D2 (AGP-132).
- Endpoint `POST /api/processes/terminate` pozwala zakończyć (`SIGTERM` → po okresie łaski `SIGKILL` przez istniejący `ProcessSignaller`) albo porzucone procesy wskazanego zadania (`{"ticket": "<T>"}` — wiersze `terminable` z grup `tasks` i `orphaned`), albo pojedynczy proces nieprzypisany (`{"pid": <int>, "start_time": <int>}` — wyłącznie grupa `unassigned` o zgodnym `start_time`), odświeżając `runtime_health` i zapisując jedną linię `INFO`/`WARNING` w dzienniku `agentpulse.security` bez `cwd`, argumentów, środowiska i danych sesji. Procesy systemowe, procesy otwartych kart Herdr (także odłączone z odziedziczonym `HERDR_PANE_ID`) oraz linia nadzorująca serwer (`serve.sh`, `tee`, `sleep`, `serve_support`) są chronione i nie dają się zakończyć (409 `protected_target` / `no_targets`, 404 `not_found`, 400 `invalid_request`) (AGP-132).
- Kontrakt `contracts/pulse-api.json` `1.50.0` i schemat `contracts/pulse-api.schema.json` (cztery nowe `$defs`: `process_row`, `process_groups_summary`, `processes_list_response`, `processes_terminate_response`, dwa wpisy w `additional_endpoints`) oraz test parzystości `test_agp132_processes_contract_parity` (AGP-132).

### Zmieniono
- `RuntimeGuardService.attribution_inputs()` składa wejścia klasyfikacji procesów (wraz z mapą etykiet `pane_labels` z jednej migawki Herdr) w jednym miejscu i jest współdzielone przez `refresh_fast()` (bez zmiany liczb `runtime_health`) oraz `src/api/processes_api.py` (AGP-132).

## Niewydane — 2026-12-15 (AGP-111, bramka scalenia: odbiór scala wyłącznie drzewo sprawdzone testami i bramkami z `main`; Core `0.37.0` → `0.38.0`, `pulse-api` `1.48.0` → `1.49.0`)

### Dodano
- Silnik bramki scalenia (Gate Runner, D-20): kontrakty i porty `src/ports/merge_gate.py` (`GateSpec`, `GateResult`, `GateListSource`, `GateExecutor`), czyste reguły domenowe `src/domain/merge_gate.py` (domyślna lista bramek `refs`, `main-drift`, `range`, `tests`, filtrowanie ścieżek Planisty D3, ważność `stale`, diff płotu `needs_confirmation`, walidacja potwierdzenia i parser podsumowania `pytest`), magazyn SQLite `src/adapters/merge_gate_store.py` (`merge_gate_runs`, `merge_gate_results`, `merge_gate_anchors` z retencją 30 dni oraz atomowy plik trybów `.apcfg/merge_gate.json`) i wykonawca `src/adapters/gate_runner.py` (klon `--no-hardlinks`, `rebase_onto_base`, podmiana `scripts/hooks/` z `main` dla `range`, biała lista zmiennych środowiskowych bez `PYTHONPATH`/`SECOND_BRAIN_DIR`, `nice -n 10`, własna grupa procesów ubijana po timeout i zatrzymaniu serwera) (AGP-111).
- Orkiestracja w tle i blokada odbioru: `src/api/merge_gate/` (`service.py`, `executor.py`, `git_state.py`, `routes.py`) z jedną bramką naraz, automatycznym startem z cyklu demona dla zadań `READY_FOR_REVIEW` z recenzentem w trybach `warn`/`block`, przerywaniem po zmianie SHA lub restarcie serwera (z czyszczeniem przerwanych katalogów przy starcie) oraz strażnikiem odbioru `src/api/signoff/gate_guard.py` w obu ścieżkach odbioru (`worktree_flow.py`, `main_tree_flow.py`): w trybie `block` blokuje odbiór powodami 409 (`merge_gate_missing`, `merge_gate_running`, `merge_gate_failed`, `merge_gate_fence_changed`, `merge_gate_unavailable`), przepuszcza `rebase_conflict` do okna konfliktu, sprawdza skrót drzewa po rebase i przepisuje wynik wraz z potwierdzeniem na nowe SHA (AGP-111).
- REST API `/api/merge-gate/{repo_id}/{ticket}` (`GET`, `POST .../run`, `POST .../confirm`) i `POST /api/merge-gate/{repo_id}/mode` oraz kontrakt `pulse-api` `1.49.0` (pięć `$defs` i pięć powodów 409 odbioru z etykietami w `SIGNOFF_REASON_LABELS` w `web/app.js`, D8); `confirm` i `mode` wymagają zalogowanej sesji przeglądarki `ap_session` (`Bearer` ⇒ 403 `human_session_required`, D5) (AGP-111).
- Dodano przypięte pakiety `pytest-xdist==3.6.1` i `execnet==2.1.1` do `docker/appliance.Dockerfile` i `docker/test.Dockerfile` (DZ-61, D6) (AGP-111).

## Niewydane — 2026-12-15 (AGP-112, sekcja bezpieczeństwa w zleceniu recenzenta QA dla ścieżek ryzyka; Core bez zmiany wersji, kontrakt bez zmian)

### Dodano
- Zlecenie recenzenta QA (`build_reviewer_prompt`, wspólne dla `claude` i `agy`) zawiera teraz piąte kryterium „Bezpieczeństwo” z powodami włączenia, siedmiopunktową listą kontrolną (wywołania procesów, ścieżki plików z wejścia, uwierzytelnienie i `Origin` D-19, sekrety, deserializacja, prawa i atomowość zapisu, obejście bramek gita) oraz zasadą, że każde ustalenie bezpieczeństwa P0 albo P1 oznacza werdykt `FAIL`, gdy zmiana spełnia choć jeden z warunków: płot ma `> **Ryzyko:** wysokie` przed pierwszym `## `, diff dotyka ścieżki ryzyka (obie strony `diff --git`, także zmiany nazwy i ścieżki w cudzysłowie gita) albo w dodanej linii diffu pojawia się wywołanie procesu (`subprocess`, `os.system`, `os.popen`, `os.exec*`, `pty.spawn`) (AGP-112).
- Dodano czysty moduł domenowy `src/domain/qa_security.py` (`RISK_PATH_PATTERNS`, `RISK_CONTENT_RE`, `fence_risk_level`, `security_triggers`, `render_security_section`); powody włączenia liczone są przed obcięciem diffu i przed `_defang`, a złożona sekcja przechodzi przez `_defang`, więc nazwy plików nie mogą wstrzyknąć linii werdyktu ani znacznika końca zlecenia. Zlecenie dla zmian bez powodów bezpieczeństwa pozostaje bajt w bajt takie jak wcześniej („każdego z 4 kryteriów”) (AGP-112).

## Niewydane — 2026-12-15 (AGP-191, odczyt „Dozwolonych ścieżek” zgodny z bramką `commit-msg`; Core bez zmiany wersji, kontrakt bez zmian)

### Naprawiono
- Odczyt sekcji `## Dozwolone ścieżki` w `extract_allowed_paths` (`src/domain/fences/paths.py`) działa teraz tak samo jak bramka `scripts/hooks/commit-msg` (`fence_allowed_re`): dla linii zaczynających się bez wcięcia od ``- ` `` bierze wyłącznie tekst do pierwszego następnego backticka (lub do końca linii przy braku zamykającego backticka) i pomija linie z wcięciem, bez backticka oraz puste wpisy (``- `` ``, ``- ` ``). Dopiski po ścieżce (np. ``- `plik` — wyłącznie …`` w `AGP-167` i `AGP-174`) nie zniekształcają już listy ścieżek w prompcie workera ani wykrywania kolizji ścieżek demona (AGP-191).

## Niewydane — 2026-12-11 (AGP-180, skrzynka Zarządcy: zdarzenie `READY_FOR_REVIEW` i szkic odbioru Zarządcy `ap-answer review`; Core bez zmiany wersji, `pulse-api` `1.46.0` → `1.47.0`)

### Dodano
- Po `QA PASS` zadanie trafia do skrzynki Zarządcy jako zdarzenie `READY_FOR_REVIEW` (repozytorium, ticket, SHA commitu werdyktu QA), zapisywane w nowej tabeli `supervisor_reviews` w `.apcfg/agentpulse.db` na każdym poziomie Zarządcy; kolejny `QA PASS` z nowym commitem zastępuje zdarzenie nowym identyfikatorem, a odbiór zadania je zamyka (wiersz znika po 30 dniach) (AGP-180).
- `GET /api/supervisor/inbox` i `ap-read inbox` pokazują pytania workerów i zdarzenia `READY_FOR_REVIEW` jedną listą od najstarszych, z instrukcją dla Zarządcy: przeczytać nowy odczyt `ap-read draft <repo> <TICKET>` (szkic z faktów) i płot, napisać Właścicielowi podsumowanie w 3 zdaniach i wysłać szkic poleceniem `ap-answer review` (AGP-180).
- `ap-answer review <id> '<zmieniono>' '<zmierzono>' '<nie uruchomiono>' '<co by to obaliło>'` i nowy `POST /api/supervisor/reviews` (tylko `Z2`): cztery pola Markdown po najwyżej 4000 znaków, nowa linia zapisana jako `\n`; serwer zapisuje jeden aktualny szkic ticketu, odmawia przy `Z1` (403), złym kształcie (400), nieznanym albo zastąpionym zdarzeniu (404) i zadaniu już odebranym (409) (AGP-180).
- Okno odbioru GUI: „Wstaw szkic” wstawia szkic Zarządcy z etykietą „Szkic — Zarządca (przegląd po QA PASS), przejrzyj”; gdy szkic dotyczy starszego commitu niż bieżący HEAD gałęzi zadania, okno pokazuje ostrzeżenie i przycisk „Wstaw szkic z faktów” (szkic AgentPulse z faktów gałęzi, z „Cofnij” przy nadpisaniu). Plik i commit odbioru nadal powstają wyłącznie z kliknięcia Właściciela (AGP-180).

### Zmieniono
- Budzik „📥 N nowych zdarzeń” w karcie Zarządcy (`Z2`) liczy pytania workerów i zdarzenia `READY_FOR_REVIEW` jedną linią (AGP-180).
- `GET /api/tasks/{repo_id}/{ticket}/signoff-draft` zwraca szkic Zarządcy (`source: "supervisor"`, `draft_stale`, `facts_draft`), gdy Zarządca go zapisał; `?source=agentpulse` wymusza szkic z faktów. Odpowiedź ma zawsze pola `draft_stale` i `facts_draft` (kontrakt `pulse-api` `1.47.0`) (AGP-180).
- Bramka poleceń Zarządcy na `agy` (`scripts/ap-gate`) dopasowuje całe polecenie do gramatyki argumentów zamiast odrzucać każdy znak powłoki: `` ` `` i `$` przechodzą wyłącznie w apostrofach (Markdown pól `ap-answer review` dociera dosłownie), `; | & < >` w apostrofach albo cudzysłowie podwójnym; globy, tyldy, nawiasy, komentarze, tabulator i nowa linia poza cytowaniem dają `deny`, tak jak cytat z nagłówkiem spoza klasy gołego słowa bez cudzysłowu (AGP-180).

## Niewydane — 2026-12-11 (AGP-228, start Zarządcy na `agy` z promptem po fladze `-i`; Core bez zmiany wersji, kontrakt bez zmian)

### Naprawiono
- Zarządca ustawiony na `agy` (`supervisor_tool = agy`) startuje w karcie `supervisor` i wykonuje prompt startowy: linia startowa ma postać `agy [--model <m>] --settings <plik> -i '<prompt>'` zamiast promptu pozycyjnego, który `agy` 1.5.9 odrzucał błędem `unexpected argument`, zostawiając w karcie gołą powłokę; pozostałe flagi, walidacja ścieżek i modelu oraz polecenie `claude` bez zmian (AGP-228).

## Niewydane — 2026-12-11 (AGP-226, wybór narzędzia AI `claude` / `agy` i modelu Zarządcy z egzekwowanymi poziomami Z1/Z2 także na `agy`; Core bez zmiany wersji, `pulse-api` `1.45.0` → `1.46.0`)

### Dodano
- W Ustawieniach AgentPulse („Agenci i Narzędzia”) obok poziomu Zarządcy można wybrać narzędzie CLI Zarządcy (`claude` albo `agy`) i opcjonalny model; lista modeli zawiera wyłącznie modele wybranego narzędzia, pusta opcja oznacza model domyślny (bez `--model`), a zmiana narzędzia albo modelu restartuje sesję Zarządcy (AGP-226).
- Zarządca na `agy` startuje z plikiem `<ws>/.apcfg/supervisor/agy-settings.json` (`--settings`, bez `--add-dir`): `ap-read` i w Z2 `ap-answer` bez okna zgody, zakaz zapisu, sieci, MCP, odczytu `.apcfg`, `/proc`, `.worktrees`, wpisów `/workspace` spoza repozytoriów oraz `.env` i `.git/config` repozytoriów; profil roli czyta z pliku (AGP-226).
- Hook `PreToolUse` karty `agy` (`<ws>/.apcfg/supervisor/.agents/hooks.json`) z bramką `scripts/ap-gate` odrzuca bez okna zgody każde inne polecenie powłoki, łańcuchy, potoki, przekierowania i podstawienia; błąd albo pusty wynik bramki daje odmowę (AGP-226).

### Zmieniono
- Karta Zarządcy na `agy` wznowiona przez Herdr bez `--settings` (np. po restarcie serwera) jest zastępowana świeżą kartą z poleceniem startowym; brak profilu roli albo błąd przygotowania plików `agy` uruchamia Herder TUI zamiast niechronionej sesji (AGP-226).
- Skrzynka Zarządcy (Z2) przyjmuje kartę Zarządcy na `claude` albo `agy`, więc pytania workerów i budzik „📥 …” trafiają także do Zarządcy na `agy` (AGP-226).
- `GET /api/config` i `POST /api/config` oraz kontrakt `pulse-api` `1.45.0` → `1.46.0` i schemat `config_object` rozszerzono o pola `supervisor_tool` (domyślnie `claude`) i `supervisor_model` (domyślnie `""`); niepoprawna wartość daje `400` bez zapisu, a pole `supervisor_restart` pojawia się także przy zmianie narzędzia albo modelu (AGP-226).

## Niewydane — 2026-12-11 (AGP-227, przełączanie produktu w tablicy „Produkty & Scrum” po odpowiedzi `304 Not Modified`; Core bez zmiany wersji, kontrakt bez zmian)

### Naprawiono
- Powrót w zakładce „Produkty & Scrum” na produkt już odwiedzony (A → B → A) pokazuje tablicę, banner i sprinty wybranego produktu zamiast szczegółów poprzedniego: `web/scrum_board.js` pamięta ostatnie szczegóły każdego produktu z odpowiedzi `200` i przy `304 Not Modified` stosuje je, przywracając zapisany sprint (`scrum_sprint_<id>`), inaczej aktywny, inaczej pierwszy; `If-None-Match` idzie tylko, gdy dla produktu są zapamiętane i ETag, i szczegóły (AGP-227).
- Spóźniona odpowiedź szczegółów produktu, który przestał być wybrany (szybkie przełączenie B → C), nie nadpisuje już tablicy bieżącego produktu (AGP-227).

## Niewydane — 2026-12-06 (AGP-225, wybór narzędzia AI `claude` / `agy` i modelu recenzenta QA z egzekwowanym trybem tylko-do-odczytu; Core bez zmiany wersji, `pulse-api` `1.44.3` → `1.45.0`)

### Dodano
- W Ustawieniach AgentPulse („Agenci i Narzędzia”) dodano sekcję „Recenzent QA (tylko do odczytu)” umożliwiającą wybór narzędzia CLI (`claude` albo `agy`) oraz opcjonalnego modelu recenzenta QA bez restartu Agenta Zarządcy i bez blokowania kart workerów (AGP-225).
- Dodano moduł domenowy `src/domain/qa_reviewer.py` (`QAConfig`, normalizacja i walidacja `qa_reviewer_tool` / `qa_reviewer_model`, `strip_profile_frontmatter`) oraz osobny plik sesji tylko-do-odczytu `<repo>-<TICKET>-qa.json` (`src/agy_trust.py`, `src/agent_trust.py::trust_qa_dir`) egzekwujący 5 reguł `permissions.deny` (`write_file(*)`, `command(*)`, `read_url(*)`, `execute_url(*)`, `mcp(*)`) bez nadpisywania pliku sesji wykonawcy i bez modyfikacji trwałego `settings.json` (AGP-225, aneks D-16).

### Zmieniono
- `ReviewRun` (`src/qa_handoff.py`) obsługuje recenzenta `claude` i `agy`, przekazuje `--model` dla obu narzędzi, dla `agy` wymusza plik sesji `--settings <plik-qa>` (twarda blokada `missing_qa_settings` przy jego braku, bez `--agent` i `--mode`) oraz osadza treść profilu roli `.claude/agents/<rola>.md` (bez frontmattera YAML) w prompcie recenzji (`src/prompts.py`) z rozwiązaniem aliasów ról (AGP-225).
- `GET /api/config` i `POST /api/config` (`src/api/server/config_routes.py`) oraz kontrakt `pulse-api` `1.44.3` → `1.45.0` i schemat `config_object` rozszerzono o pola `qa_reviewer_tool` (domyślnie `claude`) i `qa_reviewer_model` (domyślnie `""`) z walidacją 400 i normalizacją zapisu (AGP-225).

## Niewydane — 2026-12-06 (AGP-221, przyciski numerów opcji z listy serwera, przyciski y/n tylko dla pytań tak/nie, licznik skrzynki w `ap-read questions` i poziom w banerze Zarządcy; Core bez zmiany wersji, `pulse-api` `1.44.2` → `1.44.3`)

### Dodano
- Każdy element pytania w odpowiedzi `GET /api/herdr/questions` zawiera wyliczane przy odczycie pola `choices` (lista `{"number", "label"}` numerowanych opcji w kolejności numerów wg reguły `question_option_numbers`, bez opcji tekstu własnego `Write-in...`, `Type something.`, `Chat about this`) oraz `yes_no` (czy tekst pytania zawiera monit tak/nie typu `[y/n]`, `(tak/nie)`, `(t/n)`, `(yes/no)`), bez nowych kolumn w SQLite (AGP-221).
- Karty pytań w GUI centrum decyzji pokazują przyciski numerowanych opcji (`<numer>. <etykieta>`) na podstawie listy `choices` z serwera; kliknięcie wysyła sam numer opcji do workera bez wstrzykiwania treści do atrybutów HTML (AGP-221).

### Zmieniono
- Przyciski „✓ Tak (y)” i „✕ Nie (n)” na kartach pytań w GUI pojawiają się wyłącznie wtedy, gdy serwer oznaczy pytanie jako `yes_no: true`, zamiast na każdej karcie pytania (AGP-221).
- Jedno źródło reguł `YES_NO_RE`, `question_choices` i `is_yes_no_question` znajduje się w `src/domain/question_windows.py` (`src/question_detector.py` importuje `YES_NO_RE` bez własnej kopii) (AGP-221).
- Widok `ap-read questions` został przeniesiony do osobnego modułu `src/domain/supervisor_question_views.py` i w wierszu podsumowania pokazuje liczbę pytań czekających w skrzynce Zarządcy: `rozwiązane przez Planistę: N · czeka na Zarządcę: M · herdr: …` (AGP-221).
- Baner powitalny karty Zarządcy oraz ostrzeżenie o zignorowanej zmiennej `AGENTPULSE_SUPERVISOR_AGENT` wyświetlają bieżący poziom z konfiguracji (`Z1` albo `Z2`) zamiast wpisanego na sztywno `Z1` (AGP-221).
- Kontrakt `pulse-api` `1.44.2` → `1.44.3`: doprecyzowano opis `GET /api/herdr/questions` o wyliczane pola `choices` i `yes_no` oraz zachowanie przycisków w GUI (AGP-221).

## Niewydane — 2026-12-06 (AGP-223, odpowiedź Zarządcy będąca numerem spoza listy opcji pytania nie trafia do karty; Core bez zmiany wersji, `pulse-api` `1.44.1` → `1.44.2`)

### Zmieniono
- Kontrakt `pulse-api` `1.44.1` → `1.44.2`: doprecyzowano opis `POST /api/supervisor/answers` o niedostarczenie bez zapisu do karty dla odpowiedzi będącej samą cyfrą `1–9` spoza listy numerowanych opcji pytania, bez nowych pól ani kodów odmowy (AGP-223).

### Naprawiono
- Odpowiedź Agenta Zarządcy będąca samą cyfrą `1–9` spoza listy numerowanych opcji pytania (gdy pytanie ma taką listę, bez opcji tekstu własnego `Write-in...`, `Type something.`, `Chat about this`) nie jest już wysyłana do karty workera jako tekst ze źródłem — przed wywołaniem kanału zwraca status `warning` (`delivered: false`) z powodem „numer opcji N jest spoza listy opcji pytania (…)”, a pytanie wraca do Właściciela (`PENDING_HUMAN`) z propozycją Zarządcy. Koryguje to zachowanie opisane we wpisie `AGP-217` („albo dla numeru spoza niej”); pojedyncza cyfra na pytanie bez listy opcji nadal trafia do karty jako tekst ze źródłem, podobnie jak odpowiedź dłuższa niż jedna cyfra (AGP-223).

## Niewydane — 2026-12-06 (AGP-217, odpowiedź Zarządcy tylko do karty `blocked`, numer opcji sprawdzany z ekranem i przedrostki `#`/`@`; Core bez zmiany wersji, `pulse-api` `1.44.0` → `1.44.1`)

### Zmieniono
- Odpowiedź Agenta Zarządcy trafia wyłącznie do karty workera w stanie `blocked` także tuż przed zapisem (`reply(..., require_blocked=True)`): gdy między sprawdzeniem listy kart a zapisem karta przejdzie w `idle` albo `done`, nic nie jest wpisywane (`status="not_blocked"`), a pytanie wraca do Właściciela z powodem „karta nie czeka”. Błąd gniazda `not_ready` nadal raportuje „błąd kanału (not_ready)”. Planista i odpowiedzi Właściciela z GUI zachowują dotychczasowe działanie (AGP-217).
- Pojedyncza cyfra opcji `1–9` w stanie `blocked` jest porównywana z listą opcji widoczną na ekranie karty (`max_option_number`); numer spoza listy (albo brak opcji na ekranie) zwraca `needs_human` z powodem „spoza listy” bez naciskania klawiszy. Logika planowania kroków odpowiedzi w stanie `blocked` została wydzielona z `src/herdr_agents.py` do czystego modułu domenowego `src/domain/blocked_reply.py` (AGP-217).
- Sama cyfra w odpowiedzi Zarządcy trafia jako sam numer opcji wyłącznie wtedy, gdy pochodzi z listy numerowanych opcji pytania (bez opcji tekstu własnego `Write-in...`, `Type something.`, `Chat about this`); na pytanie bez listy opcji (albo dla numeru spoza niej) karta dostaje pełny tekst ze źródłem `<odpowiedź> (Źródło: <cytat>)` (AGP-217).
- Odpowiedzi Zarządcy zaczynające się od `#` albo `@` są przyjmowane (w oknach pytań oba znaki są zwykłym tekstem — pomiar `DZ-59`); nadal odrzucane są odpowiedzi od `/` i `!` oraz opcje eskalacji od `/`, `!`, `#` i `@` (`invalid_answer`) (AGP-217).
- Kontrakt `pulse-api` `1.44.0` → `1.44.1`: zaktualizowano opis `POST /api/supervisor/answers` o warunek stanu `blocked` tuż przed zapisem, walidację numeru opcji na ekranie i z listy opcji pytania oraz dopuszczenie `#` i `@` w polu `answer`, bez nowych pól ani kodów odmowy (AGP-217).

## Niewydane — 2026-12-05 (AGP-212, szkic odbioru w oknie odbioru GUI — wyłącznie `web/`; Core bez zmiany wersji `0.37.0`, `pulse-api` bez zmian)

### Dodano
- W oknie zadania w stanie „Gotowe do odbioru” przycisk „📝 Wstaw szkic”. Przy otwarciu okna GUI raz pyta `GET /api/tasks/{repo}/{ticket}/signoff-draft` (z `AGP-195`); do odpowiedzi przycisk jest nieaktywny z napisem „Sprawdzam szkic odbioru…”, potem aktywny albo nieaktywny z powodem („Brak szkicu: …” albo „Nie udało się pobrać szkicu: …”). Szkic trafia do czterech pól odbioru wyłącznie po kliknięciu Właściciela — pola puste (także z samymi spacjami) są uzupełniane, pola z innym tekstem nadpisywane bez pytania (AGP-212).
- Przy każdym polu wstawionym ze szkicu etykieta „Szkic — AgentPulse (fakty gałęzi), przejrzyj” poza polem tekstu, więc nie trafia do zapisu odbioru; ręczna zmiana pola zdejmuje etykietę tego pola. Gdy szkic nadpisał pola, nad polami pojawia się ostrzeżenie z ich nazwami i przycisk „↶ Cofnij”, który przywraca poprzedni tekst wyłącznie nadpisanych pól (pola uzupełnione z pustych zostają ze szkicem). Gdy werdykt QA w szkicu jest nieaktualny (`verdict_stale`), nad polami widać notę o tym (AGP-212).
- Przełącznik „Edycja / Podgląd” nad polami odbioru (także przy zamkniętym zadaniu): „Podgląd” pokazuje każde pole jako sformatowany Markdown (listy zagnieżdżone, kod, tabele z wyrównaniem, pola listy zadań). Treść podglądu przechodzi przez listę dozwolonych znaczników i atrybutów — nie może podmienić pól okna, przekazać kliknięcia do przycisku zapisu, przykryć okna ani załadować obrazka z sieci (obrazek staje się tekstem `alt`, linki otwierają się w nowej karcie, `javascript:` jest odrzucane). Zapis odbioru działa w obu trybach i wysyła tekst pól bez zmian (AGP-212).

### Zmieniono
- Okno z sekcją odbioru jest szersze (do 1100 px, nie więcej niż 96% szerokości przeglądarki; inne stany okna zostają przy 760 px), a pola odbioru mają min. 160 px wysokości, czcionkę o stałej szerokości i rosną z treścią do 60% wysokości okna przeglądarki. Zapis odbioru i commit odbioru bez zmian — bez znacznika ani stopki o szkicu (AGP-212).

## Niewydane — 2026-12-05 (AGP-201, pomiar `/tmp` Strażnika w wolnym rytmie i izolacja domyślnego katalogu w testach — Core `0.36.0` → `0.37.0`, `pulse-api` `1.43.0` → `1.44.0`)

### Zmieniono
- `runtime_health.disk.tmp` ma nowe pole `measured_at` (czas wolnego skanu, ten sam co `disk.apcfg.measured_at`), a `bytes` jest `null` do pierwszego skanu; poziom wtedy `ok`, a zalecenie `cleanup_disk` nie bierze `/tmp` pod uwagę. Wolny skan (`guard_disk_interval_sec`, domyślnie 1800 s) mierzy teraz `/tmp` i `.apcfg`. Po retencji (start i co 6 h) `disk.tmp` pokazuje pomiar sprzed retencji do następnego skanu; `cleanup_orphans()` też nie mierzy `/tmp` (AGP-201).
- Kontrakt `pulse-api` `1.43.0` → `1.44.0`: schemat `disk.tmp` wymaga `measured_at`, `bytes` dopuszcza `null`; GUI bez zmian (`fmtBytes(null)` pokazuje „pomiar w toku…”) (AGP-201).
- Domyślny katalog tymczasowy Strażnika to `tempfile.gettempdir()` zamiast sztywnego `/tmp`, więc respektuje `TMPDIR`; w kontenerze bez `TMPDIR` nadal `/tmp`. Jawne `RuntimeGuardDeps.tmp_dir` wygrywa (AGP-177, scalone z AGP-201).
- Port `DiskUsageReader`: `read_fast` zastąpione przez `read_db` (szybki rytm) i `read_tmp` (wolny rytm); `DiskSnapshot.tmp_bytes` może być `None`, nowe pole `tmp_measured_at` (AGP-201).

### Naprawiono
- Pierwsze `GET /api/pulse` serwera (produkcyjnego po restarcie i testowego z `create_server`) nie czeka już na przejście całego `/tmp`: szybki pomiar Strażnika mierzy tylko bazę, a `/tmp` wraca z wolnego skanu dyskowego. Przy 120 401 wpisach w `/tmp` pierwsze żądanie spadło z 2,84 s do 0,06 s (AGP-201).
- Testy nie skanują ani nie sprzątają żywego `/tmp` kontenera: domyślny katalog Strażnika wskazuje w nich katalog izolacji sesji `pytest`. Dzięki temu `tests/test_server.py` (`test_j`, `test_k`, `test_l`, `test_agp137_…`) i `tests/test_cross_repo_deps.py::test_f` nie czerwienieją pod obciążeniem (AGP-201).

## Niewydane — 2026-12-05 (AGP-213, mniejszy kontekst startowy workera, standard `v1.9.3`, profil kanonu `python-web` i bramka `TEST@@skills` — Core bez zmiany wersji `0.36.0`, `pulse-api` bez zmian)

### Dodano
- `docs/PROJECT_PROFILE.md` — sekcja J z `Profil kanonu: python-web`; `sync_canon.py` synchronizuje tylko skille i role tego profilu (AGP-213).
- Bramka `TEST@@skills` w `scripts/hooks/gates.conf`: zmiana w `.claude/skills/` uruchamia `validate_skill.py` na każdym istniejącym katalogu skilla w eksporcie indeksu; usunięcie katalogów skilli w commicie nie blokuje (AGP-213).

### Zmieniono
- Zlecenie startowe workera (`build_agent_prompt`) jest krótsze o 32–38 % (np. z recenzentem z 2 921 do 1 979 znaków): zostały te same kroki `0`–`6`, pre-flight płotu z przypadkami (a)–(d), stopki commita, dwuwierszowa stopka `Etap: implementacja-gotowa` bez zmian treści, nakaz pytań narzędziem z opcjami (`AskUserQuestion`) i 4 zakazy; usunięte są powtórzenia reguł, które worker i tak dostaje z `CLAUDE.md`/`GEMINI.md` i profilu roli. Gdy płot nie ma listy ścieżek, krok 2 odsyła do płotu (AGP-213).
- Płot z rolą `studio-ui-developer` uruchamia workera z profilem `.claude/agents/ui-developer.md` (rola efektywna `ui-developer`) przez alias, bo zduplikowany profil `studio-ui-developer.md` został usunięty (AGP-213).
- Standard Prowadzenia Projektu `v1.9.1` → `v1.9.3`: walidator skilli `scripts/hooks/validate_skill.py` z pakietem `skill_validator/`, poprawki bezpieczeństwa `import-skill.sh`, samotest sprawdza każdy skill walidatorem; kopie `DLA_AI.md` i `STANDARD_README.md` z tagu, przewodnik dla człowieka uzupełniony o akapit walidatora (AGP-213).
- Reguły `.claude/rules/` (`code-quality`, `cross-cutting`, `docs`, `git-github`, `security-baseline`) w wersji z `v1.9.3` z parametrami AgentPulse; `docs.md` nie ładuje się przy czytaniu płotów `docs/tasks/` (AGP-213).
- `CLAUDE.md` ↔ `GEMINI.md`: jedna lista ról (8 ról profilu `python-web` w bloku kanonu), wersja standardu wskazana przez `scripts/hooks/STANDARD_VERSION`, ścieżki do standardów Second Brain względne (`../secound-brain/...`) z normą jakości kodu `02_Areas/Code_Quality/`, a zamiast pełnego indeksu pamięci asystentów — lekki widok `00_System/Pamiec_Asystentow/widoki/AgentPulse.md` (AGP-213).

### Usunięto
- Skille spoza stosu Python/Web z `.claude/skills/` i `.agents/skills/`: `bsp-driver-rules`, `firmware-review`, `hil-testing-rules`, `hw-pinout-rules`, `review-firmware`, `stm32cube-cli`; zostają `kb-note-authoring` i `three-layers-planning` (AGP-213).
- Profile agentów `firmware-reviewer`, `fw-bsp-developer`, `hw-kicad-engineer`, `studio-ui-developer` z `.claude/agents/` — zostaje 8 profili (AGP-213).

## Niewydane — 2026-12-04 (AGP-185, odpowiedź Zarządcy na pytanie workera z cytatem albo eskalacja do Właściciela przez `ap-answer` — Core `0.35.0` → `0.36.0`, `pulse-api` `1.42.0` → `1.43.0`)

### Dodano
- Przy poziomie Z2 Zarządca sam odpowiada workerowi na pytanie ze skrzynki, gdy odpowiedź jest w pliku monitorowanego repozytorium. Robi to nową nakładką `ap-answer answer <id> <ścieżka#Nagłówek H2> "<odpowiedź>"`. Przed dostarczeniem AgentPulse sprawdza cytat: plik `.md` o ścieżce względnej wobec przestrzeni roboczej, bez `..` i `~`, po rozwiązaniu dowiązań wewnątrz monitorowanego repozytorium, do 2 MB i z linią `## <Nagłówek>`. Worker dostaje jedną linię „<odpowiedź> (Źródło: <cytat>)”, a przy pytaniu z numerowanymi opcjami sam numer opcji. Pytanie przechodzi do nowej sekcji „Rozwiązane przez Zarządcę” w centrum decyzji, z odpowiedzią i źródłem (AGP-185).
- Gdy odpowiedzi nie ma w faktach, Zarządca przekazuje pytanie Właścicielowi poleceniem `ap-answer escalate <id> <A|B|C> "A) …" "B) …" ["C) …"]`. Karta pytania w „Czeka na człowieka” ma wtedy przyciski opcji (zalecana oznaczona „⭐”), a klik wysyła workerowi tekst opcji bez litery (AGP-185).
- Nowy endpoint `POST /api/supervisor/answers`, z którego korzysta `ap-answer`. Odmawia bez zmiany stanu pytania i bez wpisywania czegokolwiek do karty workera, gdy: poziom to Z1, ciało ma zły kształt, pytania nie ma albo nie czeka już na Zarządcę, cytat jest niepoprawny, odpowiedź lub opcja jest pusta, ma ponad 4000 znaków, zawiera znak sterujący (nowa linia, tabulator, sekwencja ESC) albo zaczyna się od `/`, `!`, `#` lub `@` (polecenie, tryb powłoki, skrót pamięci, dołączenie pliku w karcie agenta). Odpowiedź trafia do workera tylko wtedy, gdy jego karta czeka na wejście i nie zadał w międzyczasie nowszego pytania. Inaczej pytanie idzie do Właściciela z powodem i propozycją Zarządcy (AGP-185).

### Zmieniono
- Przy Z2 Zarządca dostaje w prompcie instrukcję odpowiadania przez `ap-answer` i uprawnienie do uruchamiania wyłącznie tej nakładki (obok `ap-read`). Przy Z1 prompt i uprawnienia są jak dotąd. Widok `ap-read inbox` kończy się wskazówką `ap-answer answer` / `escalate` (AGP-185).
- Baza pytań ma kolumnę wyniku Zarządcy (cytat, opcje, zalecana, dostarczona odpowiedź). Istniejąca baza dostaje ją automatycznie przy starcie serwera, bez utraty pytań. `GET /api/herdr/questions` podaje w każdym pytaniu pola `citation`, `options`, `recommended`, `supervisor_answer` oraz listę `resolved_by_supervisor` z licznikiem `total_resolved_by_supervisor_count`. Retencja usuwa także stare pytania rozwiązane przez Zarządcę (AGP-185).
- Odpowiedź Właściciela z GUI udzielona w trakcie dostarczania odpowiedzi Zarządcy nie jest nadpisywana. Pytanie, którego dostarczenie przerwał restart serwera, po starcie wraca do Właściciela z powodem „dostarczenie odpowiedzi Zarządcy przerwane restartem serwera” (AGP-185).

## Niewydane — 2026-12-04 (AGP-195, szkic pól odbioru z faktów gałęzi zadania i pola odbioru z wcięciem kontynuacji — Core `0.34.0` → `0.35.0`, `pulse-api` `1.41.0` → `1.42.0`)

### Dodano
- AgentPulse składa szkic czterech pól odbioru wyłącznie z faktów gałęzi zadania — bez modelu AI i bez zapisu do pliku płotu. Nowy endpoint `GET /api/tasks/{repo_id}/{ticket}/signoff-draft` zwraca: w „zmieniono” tematy commitów implementacji z krótkimi SHA i listę zmienionych plików z sumą dodanych i usuniętych linii; w „zmierzono” stopki `Wyrocznia:` i `Mutacja:` commitów oraz ostatni werdykt QA z informacją, czy dotyczy ostatniego commitu implementacji (`aktualny` / `nieaktualny`); w „nie uruchomiono” punkty wyroczni płotu wykonywane na żywo albo po odbiorze; w „co by to obaliło” oczekiwane wyniki (`Then:`) pozostałych punktów wyroczni i mutacje ze stopek. Płot czytany jest z gałęzi zadania. Gdy gałęzi nie ma, nie ma na niej commitów implementacji albo identyfikator zadania nie pasuje do wzorca `KLUCZ-NNN`, odpowiedź ma `available: false` z przyczyną. Szkic Właściciel czyta, poprawia i zatwierdza w GUI — przycisk „Wstaw szkic” powstanie w `AGP-212` (AGP-195).

### Zmieniono
- Zapisana sekcja Odbiór zachowuje listy i zagnieżdżenia: kolejne wiersze pola są wcięte o 2 spacje, a wartość zaczynająca się od punktu listy (`-`, `*`, `+`, `1.`, `1)`) zaczyna się od nowej linii pod `- <pole>:` i w Markdown staje się listą zagnieżdżoną. Puste pole zapisuje się jako `- <pole>:` bez spacji, a wiersze nie mają białych znaków na końcach. Przy odczycie wiersz kontynuacji traci najwyżej 2 spacje wcięcia, więc pole zapisane i odczytane wraca bez zmian. Istniejące płoty czytane są jak dotąd: stan wypełnienia i zamknięcia zadań bez zmian, okno odbioru pokazuje jedynie zachowane wcięcia list zamiast spłaszczonych (AGP-195).

## Niewydane — 2026-12-03 (AGP-206, adekwatne zalecenia Strażnika długiej pracy bez fałszywego restartu kontenera — Core `0.33.0` → `0.34.0`, `pulse-api` `1.40.0` → `1.41.0`)

### Zmieniono
- Strażnik długiej pracy zgłasza dwie nowe wskazówki dopasowane do przyczyny alarmu: „Dostosuj limity współbieżności lub pamięć kontenera” (`adjust_concurrency`, gdy skonfigurowany limit równoległych zadań przekracza pojemność kontenera — z informacją o bezpiecznej liczbie zadań, limitach w Ustawieniach Demona, liście monitorowanych repozytoriów i `AGENTPULSE_MEM_LIMIT` w `docker/.env`) oraz „Zwolnij miejsce na dysku” (`cleanup_disk`, wymieniająca wyłącznie przekroczone obszary `/tmp`, `.apcfg`, `DB` wraz z rozmiarem i wskazówką `--force-recreate` dla `/tmp` albo przeglądu logów, migawek i retencji w `.apcfg`). Kontrakt `GET /api/pulse` (`1.41.0`) dopuszcza pełną listę 5 identyfikatorów zaleceń (AGP-206).

### Naprawiono
- Baner „Strażnik długiej pracy” proponuje „Restart kontenera na hoście” wyłącznie wtedy, gdy problem dotyczy samego kontenera: pamięć robocza przekracza próg i sprzątanie porzuconych procesów po zadaniach nie sprowadzi jej poniżej progu ostrzeżenia, liczba procesów (PID) osiągnęła próg krytyczny albo w kontenerze są procesy zombie. Dotąd sam przekroczony szacunek kalkulatora współbieżności albo przekroczony rozmiar dysku (`/tmp`, `.apcfg`, baza danych), a także pamięć krytyczna naprawialna sprzątaniem porzuconych procesów, wyświetlały komendę restartu kontenera, mimo że restart nie zmienia limitów Demona ani zawartości `/tmp` i `.apcfg` (AGP-206).
- Wskazówki naprawcze bez polecenia terminala nie wyświetlają już w banerze pustego pola kodu ani przycisku „Kopiuj polecenie” (AGP-206).

## Niewydane — 2026-11-29 (AGP-199, czat centrum decyzji po AGP-196: cytat w dowolnej linii, cel na kartę workera, karta bez agenta, szablony pod polem czatu — Core `0.32.0` → `0.33.0`, `pulse-api` `1.39.0` → `1.40.0`)

### Zmieniono
- „Odpowiedz w czacie” (i kliknięcie karty oczekującego pytania) przełącza cel czatu i podgląd na kartę workera, który zadał pytanie, gdy ta karta jest na liście celów; po wysłaniu cel zostaje na tej karcie. Gdy karty nie ma, cel się nie zmienia, a baner dostaje dopisek „(karta workera niedostępna — cel czatu bez zmian)”. Szablony nie zmieniają celu (AGP-199).
- `GET /api/terminal/agents` w trybie Herdr podaje w każdym wpisie karty pole `agent`: nazwę agenta CLI w głównym panelu karty (`claude`, `agy`) albo `null` dla karty z samą powłoką (także zastępczy wpis `supervisor`, gdy karty Zarządcy nie ma); tryb `tmux` bez zmian. Pole jest podpowiedzią dla GUI — o odmowie cytatu nadal decyduje serwer (AGP-199).
- Na liście celów czatu karta bez agenta ma ikonę 🐚, dopisek „bez agenta” i dymek „Karta bez agenta CLI — czat wyśle tylko Twój tekst, cytat pytania może zostać odrzucony”. Przyciski celów nie mają już nazwy karty w `onclick` — nazwa z apostrofem lub cudzysłowem ustawia dokładnie ten cel bez błędu strony (AGP-199).
- Szybkie szablony („📋 Do odbioru”, „📐 Decyzja”, „🟣 Git”) są jednym wierszem małych przycisków pod polem czatu, z pełną treścią w dymku; lewa kolumna centrum decyzji zawiera już tylko pytania i historię odpowiedzi. Treść szablonów i to, co wklejają do pola, bez zmian (AGP-199).

### Naprawiono
- Czat centrum decyzji rozpoznaje cytat pytania workera w **każdej** linii pola (dotąd tylko w pierwszej), także gdy przed cytatem jest pusta linia, linia ze spacjami, tabulatorem albo spacją twardą lub tekst Właściciela. Taki tekst, a także każdy tekst wysłany przy zaznaczonym pytaniu z karty lub szablonu (nawet gdy Właściciel usunął z pola linię `>`), idzie z `quoted_question: true` — do karty z samą powłoką nic nie trafia, a pole i zaznaczenie wracają jak przy odmowie z AGP-196. Dotąd tekst z pustą pierwszą linią omijał tę ochronę i powłoka wykonywała treść pytania z Enterem. Odpowiedź po cytacie i tekst przed nim trafiają do odpowiedzi; tekst bez `>` i bez zaznaczonego pytania idzie jak dotąd (AGP-199).
- Nieudana wysyłka z czatu (zerwane połączenie z serwerem albo błąd serwera, np. 502) nie gubi już tekstu: pole, zaznaczone pytanie i baner wracają, a Właściciel widzi komunikat „Nie udało się wysłać — błąd połączenia z serwerem. Tekst wrócił do pola.”. Dotyczy także przycisku 👑 Do Zarządcy przy pytaniu oczekującym (AGP-199).
- Linia `❯ <tekst>` pojawia się w podglądzie terminala dopiero po udanej wysyłce; po odmowie (karta bez agenta) i po nieudanej wysyłce podgląd nie pokazuje tekstu, który nie poszedł (AGP-199).

## Niewydane — 2026-11-29 (AGP-187, okno narzędzia pytania `claude` i `agy` w skrzynce; Core bez zmiany wersji)

### Dodano
- Pytanie, które worker `claude` zadaje narzędziem `AskUserQuestion`, i pytanie z narzędzia pytania `agy` (okno `Question 1/1` z opcjami i `Write-in...`) trafiają do centrum decyzji, do konsultacji Planisty albo do skrzynki Zarządcy jako treść pytania i lista opcji `1.`, `2.`, … bez kursora i bez linii opisu. Dotąd takie pytanie zostawiało kartę w stanie `blocked` bez śladu w AgentPulse. Okno, pod którym worker napisał już dalszą treść, nie jest uznawane za pytanie (AGP-187).
- Odpowiedź do okna pytania `agy`: numer opcji wybiera tę opcję (także odpowiedź Planisty, bo to pytanie, nie zgoda na narzędzie); odpowiedź tekstem w jednej linii trafia przez opcję `Write-in...` — AgentPulse wybiera tę opcję, wpisuje tekst i zatwierdza go Enterem. Sam numer opcji `Write-in...`, pusty tekst i tekst w kilku liniach nie są wysyłane do karty — pytanie czeka na Właściciela z powodem w treści (AGP-187).

### Zmieniono
- Planista odpowiadający na pytanie z numerowanymi opcjami podaje w pierwszej linii sam numer opcji, a źródło w następnej; do workera trafia wtedy tylko ten numer, a w centrum decyzji zostaje pełna odpowiedź ze źródłem. Numer opcji tekstu własnego (`Write-in...`, `Type something.`, `Chat about this`) i każda inna odpowiedź idą do workera w całości jak dotąd (AGP-187).
- Pytanie eskalowane do Właściciela po nieudanym dostarczeniu odpowiedzi Planisty pokazuje prawdziwy powód (np. „okno pytania agy — odpowiedź: numer opcji albo jedna linia tekstu”) zamiast zawsze „okno zgody na narzędzie”; bez powodu z kanału zostaje dotychczasowy napis (AGP-187).
- Prompt workera ma nowy punkt 6: pytania do Właściciela (także z pre-flightu) zadaje się wyłącznie narzędziem pytania z opcjami (`AskUserQuestion` w `claude`, narzędzie pytania w `agy`), nigdy zwykłym tekstem na końcu odpowiedzi, bo AgentPulse odczytuje tylko okno pytania (AGP-187).

## Niewydane — 2026-11-28 (AGP-196, czat centrum decyzji nie wpisuje cytatu pytania workera do karty bez agenta — Core `0.31.0` → `0.32.0`, `pulse-api` `1.38.0` → `1.39.0`)

### Zmieniono
- `POST /api/terminal/pane/action` z `send_keys` przyjmuje pole `quoted_question`. Przy wartości JSON `true` serwer sprawdza na żywej migawce Herdr panel, do którego rozwiązuje się `target`: z agentem — klawisze idą na ten sprawdzony panel (także gdy fokus w karcie zmieni się przed wysyłką), odpowiedź 200 jak dotąd; bez agenta — 409 z powodem `target_not_agent` i komunikatem. Bez pola, z `false` albo inną wartością (np. napisem `"true"`) `send_keys` działa jak dotąd, więc szybkie akcje i polecenia Właściciela do powłoki bez cytatu się nie zmieniają. Odpowiedź na oczekujące pytanie workera (`POST /api/herdr/questions/answer`) bez zmian (AGP-196).
- Czat centrum decyzji czyta odpowiedź serwera po wysyłce do terminala (dotąd ignorowaną) i dołącza `quoted_question: true` tylko do tekstu z cytatem (AGP-196).

### Naprawiono
- Tekst z cytatem pytania workera (pierwsza linia pola czatu zaczyna się od `>`) wysłany z czatu centrum decyzji trafia wyłącznie do karty, w której działa agent CLI (`claude`, `agy`). Do karty z samą powłoką (np. `git·…`, karta workera po zakończeniu `claude`), do karty nieznanej albo bez Herdr czat odmawia: nic nie jest wpisywane ani zatwierdzane Enterem, Właściciel widzi komunikat, a pole czatu, wybrane pytanie i baner zaznaczenia wracają do stanu sprzed wysyłki. Dotąd powłoka wykonywała treść pytania napisaną przez agenta AI jako polecenie. Odmowa dotyczy każdego tekstu z `>` w pierwszej linii, także szybkich szablonów i wklejek Właściciela (AGP-196).

## Niewydane — 2026-11-28 (AGP-189, karty pytań w centrum decyzji bez wstrzyknięcia HTML i JS z treści pytania workera — wyłącznie `web/terminal_questions.js`; Core bez zmiany wersji)

### Naprawiono
- Treść pytania workera w centrum decyzji Web Terminala („Czeka na człowieka”, „Czeka na Zarządcę”, „Rozwiązane przez Planistę”) jest zawsze wyświetlana jako zwykły tekst i nie może już wykonać kodu w przeglądarce Właściciela — także gdy zawiera cudzysłów, apostrof, encję HTML (np. `&#39;`) albo znacznik (np. `<img onerror=…>`). Karty i przyciski nie mają już kodu z danymi w atrybutach `onclick`; kliknięcia obsługuje jeden nasłuch okna centrum decyzji, a treść pytania do akcji pochodzi z ostatniej odpowiedzi serwera (AGP-189).
- „Odpowiedz w czacie” i kliknięcie karty wklejają do pola czatu pełną treść pytania, również z cudzysłowem i apostrofem (dotąd pole zostawało puste albo bez treści pytania). Nowe linie w treści są jak dotąd zamieniane na spację. Przyciski „Tak (y)”, „Nie (n)” i „Terminal Workera” działają bez zmian i nie zaznaczają karty (AGP-189).
- `escapeHtml` na stronie terminala koduje także `"` i `'`, więc jego wynik jest bezpieczny również w wartości atrybutu (np. nazwa workera w `data-worker`); dla tekstu bez tych znaków wynik jest taki jak dotąd (AGP-189).

## Niewydane — 2026-11-28 (AGP-048, skrzynka zdarzeń Zarządcy Z2, część 1 z 2 — Core `0.30.0` → `0.31.0`, `pulse-api` `1.37.0` → `1.38.0`)

### Dodano
- Ustawienie `supervisor_level` (`Z1` albo `Z2`) w `POST /api/config`; brak klucza oznacza `Z1`, inna wartość daje 400 z komunikatem bez zapisu. Zmiana poziomu restartuje sesję Zarządcy jeden raz (także przy jednoczesnej zmianie AI), a odpowiedź niesie pole `supervisor_restart` (`ok`, `message`); zapis bez zmiany poziomu nie restartuje sesji (AGP-048).
- Na poziomie `Z2` sesja Zarządcy dostaje pierwszą linię `POZIOM: Z2`, odczyt `ap-read inbox` i trzy zdania o skrzynce; uprawnienia karty (`allow`, `deny`) są takie same jak na `Z1`. Na `Z1` prompt i ustawienia są bit w bit jak dotąd (AGP-048).
- Przy `Z2` i obecnej karcie Zarządcy nowe pytanie workera trafia najpierw do skrzynki (stan `PENDING_SUPERVISOR`), bez konsultacji Planisty. Budzik demona wpisuje do karty Zarządcy w stanie `idle` albo `done` jedną linię „📥 N nowych zdarzeń — sprawdź: …/ap-read inbox” i Enter dopiero po ponownym sprawdzeniu stanu karty, nie częściej niż co 30 s i bez powtórek dla tych samych zdarzeń; nigdy nie wysyła samego Enter ani nie pisze przy `working` / `blocked` (AGP-048).
- Zapas: pytanie ze skrzynki starsze niż 5 minut, bez karty Zarządcy albo po powrocie do `Z1` idzie do konsultacji Planisty jak dotąd, ale tylko gdy karta workera jest wtedy w `blocked`; inaczej trafia do Właściciela z powodem „worker już nie czeka na to pytanie” (AGP-048).
- `GET /api/supervisor/inbox` (pytania `PENDING_SUPERVISOR`, najstarsze pierwsze, treść do 2000 znaków) i pola `pending_supervisor` oraz `total_pending_supervisor_count` w `GET /api/herdr/questions`. Odpowiedź Właściciela przez `POST /api/herdr/questions/answer` działa także dla pytania w skrzynce (AGP-048).
- Ustawienia → „Agenci i Narzędzia”: przełącznik „Poziom Zarządcy: Z1 (tylko odczyt) / Z2 (skrzynka pytań workerów)” z podpowiedzią, że zmiana restartuje sesję Zarządcy; po zapisie komunikat z pola `supervisor_restart` zostaje widoczny w oknie (AGP-048).
- Centrum decyzji Web Terminala: pytania z `pending_supervisor` w osobnej grupie „Czeka na Zarządcę (zapas Planisty po 5 min)” z licznikiem z `total_pending_supervisor_count` i tymi samymi akcjami co pytania do Właściciela (wklej do czatu, odpowiedź `y` / `n`, fokus terminala workera). Odpowiedź serwera bez tego pola nie pokazuje grupy (AGP-048).

### Zmieniono
- Panel w katalogu worktree zadania nigdy nie jest uznawany za kartę Zarządcy, także gdy reguła pozycyjna `supervisor_tab_id` wskazuje kartę workera w sesji z jedną przestrzenią — budzik nie pisze do workera (AGP-048).

## Niewydane — 2026-11-28 (AGP-182, werdykt QA związany z ocenionym HEAD i odbiór bez brudnego worktree — Core `0.29.0` → `0.30.0`, `pulse-api` `1.36.0` → `1.37.0`)

### Dodano
- Recenzja QA zapamiętuje pełny SHA ocenianego commita (`qa_dispatch.reviewed_head` w `GET /api/pulse`, pole obecne tylko przy znanym SHA). Werdykt trafia do commita wyłącznie wtedy, gdy HEAD worktree jest nadal tym commitem, a commit werdyktu dostaje stopkę `Recenzja-HEAD: <sha>` przed `Refs:`. Inny HEAD daje błąd `head_changed`: bez commita werdyktu, karta recenzenta zamknięta, a w najbliższym cyklu demona startuje nowa recenzja. Dzięki temu „Wznów weryfikację QA” nie zapisuje już starego PASS z ekranu na nowszym, nieocenionym HEAD (przypadek AGP-167) (AGP-182).
- Odbiór zadania w worktree odmawia z powodem `dirty_task_worktree` (409), gdy worktree zadania ma zmienione albo nieśledzone pliki. Pomija przy tym `docs/tasks/<T>.md` i `docs/plans/backlog.md`, które zapisuje sam odbiór. Odmowa pada przed rebase, commitem, scaleniem, zamknięciem karty i usunięciem worktree, a komunikat podaje nazwę worktree i do 10 zmienionych ścieżek. Niezacommitowana praca workera nie jest już usuwana przez `git worktree remove --force` (AGP-182).
- Czysty moduł domenowy `src/domain/qa_head.py` (`is_stale_error`, `stale_record_fields`, `with_reviewed_head`) i zestaw testów `tests/test_qa_head_binding.py` (AGP-182).

### Zmieniono
- Commit z kodem po werdykcie PASS (bez `Etap: implementacja-gotowa`) przenosi zadanie z `READY_FOR_REVIEW` z powrotem do `IN_VERIFICATION` w kolejnej rundzie, więc „Odbierz” nie jest dostępne dla nieocenionego kodu (przypadek AGP-174). Commit samego płotu albo backlogu i pusty commit werdyktu niczego nie zmieniają, a zadania bez PASS mają status jak dotąd (AGP-182).
- Recenzja nie startuje przy brudnym worktree zadania (`worktree_dirty`, bez otwierania karty). Błędy `worktree_dirty` i `head_changed` nie liczą się do `qa_max_attempts`: zadanie przechodzi w `cooldown`, nigdy w `exhausted` (AGP-182).
- Prompt workera zadania z recenzentem mówi, że stopkę `Etap: implementacja-gotowa` daje się wyłącznie na ostatnim commicie i po niej nie zmienia się plików w worktree (AGP-182).
- Notatka okna zadania w `IN_VERIFICATION` przy stanie nadzoru `exhausted`, `config_error` albo `cooldown` podaje „Ostatni błąd: …”. Etykieta GUI dla nowego powodu odbioru `dirty_task_worktree` (AGP-182).
- Odbiór z nieśledzonym plikiem w worktree, który wcześniej kończył się `rebase_failed`, kończy się teraz `dirty_task_worktree` przed rebase (AGP-182).

## Niewydane — 2026-11-28 (AGP-098, nowy dług jakości testów do zera i `tests/README.md` bez placeholderów — wyłącznie `tests/`; Core bez zmiany wersji)

### Dodano
- Test parzystości `tests/test_tests_readme.py` (16 przypadków): każdy moduł z `GUARDED_MODULES`, każdy podkatalog `tests/*/` i brak `<!-- WYPEŁNIJ` w `tests/README.md` (AGP-098).

### Zmieniono
- Testy AgentPulse nie mają już ostrzeżeń jakości spoza listy startowej (`scripts/hooks/quality-baseline.txt` bez zmian): 19 ostrzeżeń → 0, w `tests/` zostaje 82 pozycji ze starego długu (AGP-098).
- Pliki testów dłuższe niż 400 linii (`test_install_host`, `test_qa_supervisor`, `test_server_control`, `test_runtime_guard`, `test_herdr_agents`, `test_serve_loop`) podzielone tematycznie na `tests/test_<moduł>_<temat>.py`; atrapy, pomocniki i fixture'y zostają w pliku oryginalnym i są importowane po nazwie. Wyjątek od reguły 1 `.claude/rules/tests.md` — decyzja Właściciela 2026-11-27 (AGP-098).
- Skrócone, uproszczone albo z mniejszą liczbą parametrów funkcje w 10 testach i 3 pomocnikach (`test_browser_index_page`, `test_e4_restarts_banner_xss_safe_and_ack_hides_banner`, `test_agp135_server_reload_restarts_and_common_errors_contract_parity`, `test_e_fallback_serves_503_html_and_json_with_headers_and_escaped_error`, `test_c3_summarize_restarts_banner_serve_sh_series_fallback_reload_and_empty` i inne) bez zmiany sprawdzanych asercji; żaden test nie zniknął (241 nazw przed i po, razem 2590 zbieranych testów) (AGP-098).
- `tests/README.md` opisuje prawdziwy układ katalogu (`contract/`, `browser/`, `fixtures/`, `snapshots/`, brak `external/`), polecenia uruchamiania i wszystkie 11 modułów strażnika terminala (AGP-098).

## Niewydane — 2026-11-27 (AGP-184, pomijanie katalogów bez uprawnień przy wykrywaniu repozytoriów — poprawka regresji AGP-174; Core bez zmiany wersji)

### Naprawiono
- Wykrywanie repozytoriów (`discover_repositories` w `src/adapters/scan/files.py`) bezpiecznie pomija nieczytelne podkatalogi oraz katalog startowy przy `OSError`/`PermissionError` podczas sprawdzania typu katalogu i obecności `.git`, zamiast przerywać start serwera AgentPulse albo gubić sąsiednie repozytoria w tym samym katalogu; dodano pomocniki `_is_dir_safe` i `_has_git_dir` oraz ograniczono blok `try/except OSError` w `_iter_visible_dirs` wyłącznie do `iterdir()`, bez zmiany publicznych sygnatur, re-eksportów i logowania (`AGP-184`).
- Dodano zestaw testów `tests/test_scan_discovery.py` sprawdzający pomijanie katalogu bez uprawnień przy sprawdzeniu `.git`, zachowanie sąsiedniego repozytorium przy `PermissionError` z `is_dir`, pusty wynik dla nieczytelnego katalogu startowego oraz ścieżkę startu serwera (`discover_repositories` i `monitored_repos`) z prawdziwym katalogiem `chmod 000` (`AGP-184`).

## Niewydane — 2026-11-27 (AGP-174, dekompozycja `src/scanner.py` i `src/fence_parser.py` do pakietów warstw z cienkimi fasadami i oczyszczenie `scripts/hooks/quality-baseline.txt`; Core bez zmiany wersji)

### Dodano
- Podpakiet domenowy `src/domain/fences/` (4 czyste moduły `≤ 200` linii, bez I/O i bez importów spoza stdlib/`src.domain.*`/`src.ports.*`/`src.task_dependencies`): `roles.py` (`TaskRoles`, parser ról i frontmattera), `status.py` (`StatusSignals`, `task_status`, zdarzenia weryfikacji QA), `receipt.py` (`TaskReceipt`, sekcja Odbiór oraz czyste przekształcenia tekstu dla zapisów odbioru i backlogu), `paths.py` (`parse_fence_header`, `extract_allowed_paths`) oraz `__init__.py` (`AGP-174`).
- Podpakiet domenowy `src/domain/scan/` (3 czyste moduły `≤ 160` linii): `paths.py` (klasyfikacja ścieżek płotu i `paths_overlap`), `graph.py` (`detect_task_cycles`), `backlog.py` (`parse_backlog_tasks`) oraz `__init__.py` (`AGP-174`).
- Podpakiet adapterów `src/adapters/scan/` (2 acykliczne moduły `≤ 320` linii, bez importów `src.domain.*`/`src.api.*` i bez `subprocess`): `git_reads.py` (jedyny moduł importujący `run_git_read`: odczyty stanu git, worktree, gałęzi, stopek i surowych wpisów `git log`) oraz `files.py` (`scan_contracts`, `discover_repositories`) oraz `__init__.py` (`AGP-174`).
- Podpakiet API `src/api/scan/` (6 acyklicznych modułów `≤ 380` linii, bez importów fasad i `src.api.server.*`): `commit_map.py`, `verifier.py`, `fence_writes.py` (zapisy atomowe z propagacją `PermissionError`), `tasks.py` (pamięć skanu, współdzielony stan `_scan_warnings`, graf DAG i kolizje ścieżek), `fence_file.py` (`parse_task_file` bez leniwego importu `src.scanner`) i `repository.py` oraz `__init__.py` (`AGP-174`).
- Zestaw testów `tests/test_scan_fence_facade.py` (250 linii) weryfikujący stałą mapę 39 re-eksportów `src.scanner` i 39 re-eksportów `src.fence_parser` (tożsamość obiektów), zachowanie sygnatury i parzystości `compute_task_status` z `task_status(StatusSignals(...))`, reguły importów warstw AST, acykliczność, zakaz `subprocess`, limity 8 modułów / 400 linii oraz oczyszczenie `quality-baseline.txt` (`AGP-174`).

### Zmieniono
- `src/scanner.py` (768 → 71 linii) i `src/fence_parser.py` (521 → 87 linii): zamieniono monolity na cienkie fasady zachowujące pełną kompatybilność wsteczną importów, współdzielonych słowników ostrzeżeń skanu (`_scan_warnings`), sygnatury `compute_task_status`, nazw loggerów (`agentpulse.scanner`, `agentpulse.fence_parser`), statusów zadań, ostrzeżeń i kontraktu `pulse-api.json` (`AGP-174`).
- `scripts/hooks/quality-baseline.txt` (227 → 213 pozycji): usunięto 10 zlikwidowanych pozycji `src/scanner.py*` oraz 4 pozycje `src/fence_parser.py*`; pozostała wyłącznie zachowana 6-parametrowa sygnatura `src/fence_parser.py::compute_task_status` (`AGP-174`).
- `tests/test_scanner.py`, `tests/test_scan_cache.py`, `tests/contract/test_pulse_contract.py`: przekierowano podmiany testowe `run_git_read`, `uncommitted_fences` i szpiega `_scan_tasks_uncached` na moduły docelowe (`src.adapters.scan.git_reads`, `src.api.scan.tasks`) oraz rozszerzono odczyt źródeł producenta w teście kontraktowym na nowe podpakiety bez osłabiania asercji (`AGP-174`).

## Niewydane — 2026-11-27 (AGP-173, dekompozycja `src/git_ops.py` i `src/task_manager.py` do pakietów warstw z cienkimi fasadami i oczyszczenie `scripts/hooks/quality-baseline.txt`; Core bez zmiany wersji)

### Dodano
- Porty warstwy `ports/` (bez importów `src.*`): `src/ports/git.py` (`GitOpsPort`) oraz `src/ports/terminal.py` (`TerminalPort`) (`AGP-173`).
- Podpakiet adapterów `src/adapters/git/` (4 acykliczne moduły `≤ 320` linii, bez importu fasad i bez `subprocess.Popen`): `repo_state.py`, `worktree_registry.py`, `worktrees.py`, `integration.py` oraz `__init__.py` (`AGP-173`).
- Podpakiet domenowy `src/domain/signoff/` (2 czyste moduły `≤ 160` linii, bez I/O i bez importów spoza stdlib/`src.ports`): `request.py` (`SignoffRequest`) i `messages.py` (komunikaty błędów, podpowiedzi `--privileged`, składanie słowników wyników z `"terminal_closed": terminal_closed`) oraz `__init__.py` (`AGP-173`).
- Podpakiet API `src/api/signoff/` (4 acykliczne moduły `≤ 380` linii, bez importu fasad, `src.api.server.*` ani `src.terminal_bridge`): `steps.py`, `worktree_flow.py`, `main_tree_flow.py`, `pipeline.py` oraz `__init__.py` (`AGP-173`).
- Zestaw testów `tests/test_git_signoff_facade.py` weryfikujący stałą mapę 44 re-eksportów `src.git_ops` i 35 symboli `src.task_manager`, zachowanie sygnatury `signoff_task`, czysty import każdego nowego modułu w świeżym podprocesie, reguły importów warstw, acykliczność, limity rozmiaru/liczby modułów i oczyszczenie `quality-baseline.txt` (`AGP-173`).

### Zmieniono
- `src/git_ops.py` (852 → 99 linii) i `src/task_manager.py` (681 → 131 linii): zamieniono monolity na cienkie fasady zachowujące pełną kompatybilność importów, `__all__`, sygnatur (`signoff_task`, `cleanup_task_worktree`), kolejności kroków trackera, komunikatów, kodów `reason` i kontraktu `pulse-api.json` (`AGP-173`).
- `scripts/hooks/quality-baseline.txt` (238 → 227 pozycji): usunięto 10 zlikwidowanych pozycji `src/git_ops.py*` oraz `src/task_manager.py`; pozostała wyłącznie zachowana 10-parametrowa sygnatura `src/task_manager.py::signoff_task` (`AGP-173`).
- `tests/test_facade_imports.py`, `tests/test_git_ops.py`, `tests/test_server.py`, `tests/contract/test_pulse_contract.py`, `tests/test_permission_hint.py`: rozszerzono `SOURCE_MODULES` na `src/**/*.py`, przekierowano szpiega `_spy_writes` na `src.adapters.git.worktrees` oraz zaktualizowano listy ścieżek sprawdzanych tekstowo bez osłabiania asercji (`AGP-173`).

## Niewydane — 2026-11-27 (AGP-054, dekompozycja `src/server.py` na cienką fasadę + podpakiet `src/api/server/` i oczyszczenie `scripts/hooks/quality-baseline.txt`; Core bez zmiany wersji)

### Dodano
- Podpakiet warstwy `api/` `src/api/server/` (8 acyklicznych modułów `≤ 380` linii, bez importu fasady `src.server` i bez `subprocess.Popen`): `config_routes.py`, `daemon_ai_routes.py`, `background_scanner.py`, `pulse_routes.py`, `terminal_routes.py` (z jawnym `import subprocess` dla `tmux resize-window`), `task_routes.py`, `launch_routes.py`, `ideas_repos_routes.py` oraz `__init__.py` (`AGP-054`).
- Zestaw testów `tests/test_server_facade.py` weryfikujący re-eksporty i tożsamość obiektów fasady `src.server`, przechwytywanie `PulseRequestHandler._handle_terminal` w `do_GET`/`do_POST`, czysty import każdego modułu w podprocesie, acykliczność AST, limity rozmiaru/liczby modułów i usunięcie 19 wpisów z `quality-baseline.txt` (`AGP-054`).

### Zmieniono
- `src/server.py` (2194 → 377 linii): zamieniono monolit na cienką fasadę i kompozytor z zachowaniem pełnej kompatybilności API HTTP/REST, kontraktu `pulse-api.json`, sygnatur publicznych (`PulseRequestHandler.__init__`, `create_server`, `run_server`, `BackgroundScanner.__init__`) oraz `monkeypatch`/`patch` w istniejących testach (`AGP-054`).
- `scripts/hooks/quality-baseline.txt` (257 → 238 pozycji): usunięto 13 zlikwidowanych pozycji `src/server.py*` (pozostały wyłącznie 3 zachowane sygnatury `parametry`) oraz 6 nieaktualnych (`[usuń z listy]`) wpisów z innych modułów (`AGP-054`).
- `tests/contract/test_pulse_contract.py`, `tests/test_server.py`, `tests/test_permission_hint.py`: dodano pomocnik `producer_source()` składający źródło fasady i `src/api/server/*.py` oraz zaktualizowano ścieżki plików sprawdzanych tekstowo bez osłabiania asercji (`AGP-054`).

## Niewydane — 2026-11-26 (AGP-120, izolacja testów od żywego `HOME`, `.apcfg` i gniazda Herdr, czyszczenie `workspace_repos._cache` oraz stabilny pełny `pytest`; Core bez zmiany wersji)

### Dodano
- Automatyczne fixture `autouse` w `tests/conftest.py`: `_isolate_runtime_env` (izoluje `HOME`, `AGENTPULSE_WORKSPACE_ROOT` i `HERDR_SOCKET_PATH` na osobne, puste katalogi `home-iso` i `ws-iso` poza `tmp_path` testu) oraz `_clear_workspace_repos_cache` (czyści pamięć `src.workspace_repos._cache` przed i po każdym teście) (`AGP-120`).
- Zestaw testów `tests/test_env_isolation.py` weryfikujący izolację ścieżek (`Path.home()`, `agy_trust`, `claude_trust`, `herdr_ops.get_workspace_root()`, `resolve_apcfg_path`, `herdr_client.get_default_socket_path()`), odporność `launch_agent_cli` na zanieczyszczone `HOME`/`.apcfg`/cykl zależności w podprocesie bez modyfikacji pierwotnych katalogów oraz czyszczenie `workspace_repos._cache` między testami (`AGP-120`).
- Sekcja „Izolacja środowiska testów (`tests/conftest.py`, AGP-120)” w `tests/README.md` (`AGP-120`).

### Naprawiono
- `tests/test_server.py` (`test_h_run_server_serves_pulse_while_initial_scan_blocked`): odizolowano `RuntimeGuardService._tmp_dir` na katalog testu (`tmp_path / "tmp-iso"`), dzięki czemu skanowanie i retencja `/tmp` w trakcie pełnego przebiegu `pytest` nie powodują `TimeoutError` na `GET /api/pulse` (`AGP-120`).
- `tests/test_daemon.py` (`test_agp092_a_manual_mode_dispatches_reviewer_without_blocking_tick`): zastąpiono kruchy próg `< 1.0 s` weryfikacją semantyki asynchroniczności (powrót `tick()` przed bramką `release.wait(10.0)` oraz aktywne zadanie recenzenta przed `release.set()`) (`AGP-120`).
- `tests/test_launch_outcome.py` (`test_n_parallel_launch_of_different_tickets_is_not_blocked`): dodano lokalny `.apcfg/daemon_control.json` (`worktree`, `max_concurrent_agents: 3`) z `AGENTPULSE_WORKSPACE_ROOT` w katalogu testu, usuwając ukrytą zależność od żywego `/workspace/.apcfg/daemon_control.json` (`AGP-120`).

## Niewydane — 2026-11-26 (AGP-161, przycisk „Przeładuj serwer”, podpowiedź zmian w `src/` i trwały baner restartów w GUI; Core `0.26.0` → `0.27.0`, kontrakt `pulse-api` `1.33.0` → `1.34.0`)

### Dodano
- Trwałe potwierdzenie banera restartów w backendzie: stałe `SERVER_RESTARTS_ACK_PATH` i `REASON_INVALID_ACK_TS` oraz funkcje `normalize_ack_ts` i `build_invalid_ack_payload` w `src/domain/server_reload.py`; atomowy zapis/odczyt `.apcfg/server_restarts_ack.json` (`RESTARTS_ACK_FILENAME`, `read_restarts_ack`, `write_restarts_ack`) w `src/adapters/server_restarts.py`; obsługa `POST /api/server/restarts/ack` (`handle_server_restarts_ack`, `MAX_ACK_BODY_BYTES = 4096`) oraz wspólny dyspozytor `handle_server_control_post` w `src/api/server_control.py` (z ochroną D-19 `401`/`403`/`415` i blokadą `409 reload_pending`) (`AGP-161`).
- Moduł GUI `web/server_reload.js` (`window.ServerReload`, IIFE ładowane przed `qa_pipeline.js`, bez `innerHTML` i bez `setInterval`): czyste funkcje `filterUnacknowledgedRestarts`, `summarizeRestartsBanner` (agregacja serii z `docker/serve.sh` bez dublowania wiersza `fallback`), `formatBusyError` (`signoff`/`launch`/`qa`/`scan` i `reload_pending`), `formatServerDownBanner` oraz akcje `refreshRestarts` (z ochroną in-flight i cichą obsługą `401`), `requestReload` (potwierdzenie, obsługa `409`/`202`/polling powrotu przez `setTimeout` do 30 s), `acknowledgeRestarts` i `showServerDown` (`AGP-161`).
- Elementy paska i banerów w `web/index.html` (`#btn-header-reload`, `#server-restarts-banner`, `#server-src-changed-banner`, `#server-reload-feedback`) oraz style w `web/styles_shell.css` (`.btn-reload-needed`, `.server-restarts-banner` z wariantami `info`/`warning`/`critical`, `.server-src-changed-banner`, `.server-reload-feedback`, `.server-restarts-details`) (`AGP-161`).
- Testy jednostkowe backendu (`tests/test_server_control.py`), czystej logiki JS w `node` (`tests/test_server_reload_js.py`), niezmienników statycznych GUI (`tests/test_web_static.py`), parzystości kontraktu (`tests/contract/test_pulse_contract.py`) oraz testy przeglądarkowe Playwright (`tests/browser/test_browser_server_reload.py`, w tym ochrona XSS i obsługa `503 server_down`) (`AGP-161`).

### Zmieniono
- `src/api/server_control.py`, `src/server.py`, `src/__version__.py` (`0.26.0` → `0.27.0`): `GET /api/server/restarts` zwraca pole `acknowledged_ts` z `.apcfg/server_restarts_ack.json` (`null` przy braku lub uszkodzeniu pliku), a `PulseRequestHandler.do_POST` kieruje `SERVER_RELOAD_PATH` i `SERVER_RESTARTS_ACK_PATH` do `handle_server_control_post` bez wzrostu złożoności (`AGP-161`).
- `web/app_init.js`, `web/app_pulse.js`, `web/app_signoff.js`: cykliczne odpytywanie `GET /api/server/restarts` co 15 s przez `startVisiblePoll`, odświeżenie stanu restartów po ręcznym pulsie i po odbiorze zadania oraz bezbłędna obsługa `503 server_down` w `/api/pulse` bez nadpisywania `#system-status` komunikatem „Błąd połączenia” (`AGP-161`).
- Kontrakt `contracts/pulse-api.json` (`1.33.0` → `1.34.0`, `updated: 2026-11-26`): dopisano pole `acknowledged_ts` w `GET /api/server/restarts` oraz nowy endpoint `POST /api/server/restarts/ack` z błędem `400 invalid_ack_ts` (`AGP-161`).

## Niewydane — 2026-11-26 (AGP-134, strażnik długiej pracy: pomiar cgroup/dysku/procesów, szacunek współbieżności, limit logów Dockera i bezpieczna retencja logów narzędzi; Core `0.25.0` → `0.26.0`, kontrakt `pulse-api` `1.32.0` → `1.33.0`)

### Dodano
- Porty metryk i retencji `src/ports/runtime_metrics.py` (`CgroupSnapshot`, `ApcfgBreakdown`, `DiskSnapshot`, `RetentionReport`, protokoły `CgroupReader`, `DiskUsageReader`, `RetentionCleaner`) oraz pole `rss_bytes: int = 0` w `ProcessRecord` (`src/ports/processes.py`) z odczytem pola 24 `/proc/<pid>/stat` (`fields[21] * os.sysconf("SC_PAGE_SIZE")`) w `ProcTable` (`src/adapters/proc_table.py`) (`AGP-134`).
- Adapter `src/adapters/cgroup_reader.py` (`CgroupReader`): odczyt cgroup v2 (`current - file` / `anon`) i cgroup v1 (`total_rss` / `usage - total_cache`) z wyłączeniem odzyskiwalnego page cache z pamięci roboczej, obsługą braku limitów (`max` / `>= 1 << 60` ⇒ `None`) i bezpiecznym `available=False` bez cgroup (`AGP-134`).
- Adapter dysku i bezpiecznej retencji `src/adapters/runtime_retention.py` (`read_fast_disk`, `read_apcfg_disk`, `cleanup_tmp_artifacts`, `cleanup_tool_logs`, `rotate_herdr_server_log`): pomiar `/tmp`, bazy SQLite (`+ -wal`, `-shm`) i jednoprzebiegowe rozbicie `.apcfg` z `follow_symlinks=False`; czyszczenie starych `pytest-of-*/pytest-*` i artefaktów Playwright/Chromium (pomijane przy pracujących workerach), logów `agy` (`cli-*.log`) i migawek Herdr (`session-*.json`) z obowiązkowym marginesem 24 h bez ruszania `conversations/`, `brain/`, `conversation_summaries.db`, `session.json` ani otwartego `herdr-server.log`; rotacja `herdr-server.log` przez `os.replace` wywoływana wyłącznie przed startem `herdr server` w `_spawn_herdr_server` (`src/herdr_supervisor.py`) ze ścieżki wywiedzionej z argumentu `ws` (`AGP-134`).
- Metoda `QuestionStore.purge_resolved_questions(retention_days=60, now=None)` w `src/question_store.py`, usuwająca wyłącznie stare rozwiązane pytania (`RESOLVED_BY_HUMAN`, `RESOLVED_BY_PLANNER`) z marginesem ≥ 24 h przy zachowaniu wszystkich otwartych stanów `STATE_ACTIVE_STATES` (`AGP-134`).
- Czysty moduł domenowy `src/domain/runtime_guard.py` (0 I/O): konfiguracja i walidacja 15 parametrów strażnika i retencji (`RuntimeGuardConfig`, `normalize_guard_config`, `validate_guard_config`), podział procesów na grupy (`tasks`, `system` z `server_rss_bytes`, `orphaned`, `unassigned`) oraz zliczanie zombie (`group_processes`), kalkulator współbieżności skalibrowany pomiarami `DZ-12`/`DZ-40` (`estimate_concurrency_usage`: `0,35 + N × 1,40 GiB` szczytowo, `safe_max_tasks`) i ocena stanu oraz zalecanych akcji (`evaluate_runtime_health`: `cleanup_orphans`, `reload_server`, `restart_container` z warunkami dostępności i `blocked_reason`) (`AGP-134`).
- Warstwa składania i API `src/api/runtime_guard.py` (`RuntimeGuardService`, `handle_cleanup_orphans`, `GUARD_RETENTION_INTERVAL_SEC = 21600`): lekki wątek w tle z trzema bramkami czasowymi (`guard_interval_sec = 180 s`, `guard_disk_interval_sec = 1800 s`, retencja co 6 h + przy starcie z logiem `INFO` tylko przy `>= 1` usunięciu), odczyt `snapshot()` w `O(1)` z odświeżaniem na żywo dostępności `reload_server` z `collect_busy_items(server)` oraz obsługa `POST /api/guard/cleanup-orphans` logowana w `agentpulse.security` (`AGP-134`).
- Moduł GUI `web/runtime_guard.js` (`window.RuntimeGuard`), elementy `#runtime-health-pill`, `#runtime-health-banner` i `#daemon-concurrency-estimate` w `web/index.html` oraz style w `web/styles_shell.css` i `web/styles_settings.css`: pigułka zasobów w nagłówku, baner szczegółów widoczny na obu głównych zakładkach z potwierdzanymi akcjami (`Zakończ porzucone procesy`, `Przeładuj serwer`, kopiowalne polecenie restartu kontenera na hoście) oraz kalkulator szczytowego zużycia pamięci na żywo w zakładce Demona (`AGP-134`).
- Zestaw testów `tests/test_runtime_guard.py` oraz nowe przypadki w `tests/test_proxy_config.py`, `tests/test_question_store.py`, `tests/contract/test_pulse_contract.py` i `tests/test_web_static.py` (`AGP-134`).

### Zmieniono
- `docker/docker-compose.yml`: dodano ograniczenie logów `logging: driver: "json-file"` (`max-size: "20m"`, `max-file: "5"`) w usługach `agentpulse` i `proxy` bez zmiany pozostałych parametrów (`AGP-134`).
- `src/server.py`, `src/__version__.py` (`0.25.0` → `0.26.0`), `web/app_pulse.js`, `web/app_settings_daemon.js`: dopisano 15 kluczy strażnika i retencji do `DEFAULT_CONFIG` i `CONFIG_WRITABLE_KEYS` z walidacją `validate_guard_config`, podpięto `RuntimeGuardService` defensywnie w `create_server`/`run_server`/`_handle_pulse` (pole `runtime_health` ze stabilnym `ETag`), dodano trasę `POST /api/guard/cleanup-orphans` po ochronie D-19 i `reject_if_reload_pending` oraz połączono dashboard i formularz Demona z `RuntimeGuard` (`AGP-134`).
- Kontrakt `contracts/pulse-api.json` (`1.32.0` → `1.33.0`, `updated: 2026-11-25`) i schemat `contracts/pulse-api.schema.json`: dodano opcjonalne pole `runtime_health` w `pulse_response` (`#/$defs/runtime_health`), 15 opcjonalnych pól w `config_object` i `POST /api/config` oraz endpoint `POST /api/guard/cleanup-orphans` (`#/$defs/guard_cleanup_orphans_response`) (`AGP-134`).

## Niewydane — 2026-11-25 (AGP-110, aktualizacja AgentPulse do standardu `v1.9.1`, `PROD_PATHS=^(src/|web/)`, `FENCE_LOCK=1` i tryb `100755` w indeksie; Core bez zmiany wersji)

### Dodano
- Dyrektywy `SET@@PROD_PATHS@@^(src/|web/)` (zamyka ryzyko R5: bramki `Wyrocznia:`, `Bez-testu:`, `Baza:` i `FENCE_REQUIRED` aktywne dla zmian w `src/` i `web/` bez wymogu podbicia wersji ani wpisu w `CHANGELOG`) oraz `SET@@FENCE_LOCK@@1` (zamyka lokalną część ryzyka R6: na gałęzi zadania „Dozwolone ścieżki” czytane z `main`, a zmiana własnego płotu dozwolona wyłącznie w sekcji `## Odbiór`) pod nagłówkami `# bramka:` w `scripts/hooks/gates.conf` (`AGP-110`).
- Test `test_standard_1_9_1_hooks_and_selftest_dockerfile` w `tests/test_tool_pins.py`, weryfikujący `STANDARD_VERSION == v1.9.1`, pojedyncze dyrektywy `PROD_PATHS` i `FENCE_LOCK` pod `# bramka:`, zgodność `docker/selftest.Dockerfile` z konwencją `dockerfile_findings` oraz doprecyzowanie kolumny znacznika zamknięcia w nagłówku `docs/plans/backlog.md` (`AGP-110`).
- Doprecyzowanie w nagłówku `docs/plans/backlog.md` (DZ-15) o znaczniku `**ZAMKNIĘTY RRRR-MM-DD**` / `**ZAMKNIĘTE RRRR-MM-DD**` na początku czwartej kolumny „Kryterium zamknięcia” (`AGP-110`).

### Zmieniono
- Zaktualizowano pliki generyczne standardu do tagu `v1.9.1` przez `scripts/hooks/update-standard.sh v1.9.1 --apply` (`scripts/hooks/pre-commit`, `scripts/hooks/commit-msg`, `scripts/hooks/pre-push`, `scripts/hooks/selftest.sh`, `docker/selftest.Dockerfile`, `scripts/hooks/STANDARD_VERSION`) oraz nadano w indeksie gita tryb `100755` dla `scripts/hooks/check_quality.py`, `scripts/git/archive-branches.sh` i `scripts/git/inventory.sh` (wszystkie 12 plików z `#!` z `MANIFEST.generic` ma `100755`) (`AGP-110`).
- Zaktualizowano dokumenty i reguły standardu do `v1.9.1`: `docs/Guide_Senior_Standard/DLA_AI.md`, `docs/Guide_Senior_Standard/STANDARD_README.md`, wiersz tabeli w `docs/standard-prowadzenia-projektu.md`, `.claude/rules/cross-cutting.md` (`1.1.0` → `1.2.0`) oraz `.claude/rules/git-github.md` (`1.1.0` → `1.1.1`) (`AGP-110`).

## Niewydane — 2026-11-25 (AGP-164, odsyłacze do listy migracji na Linux z pełną ścieżką `secound-brain/info/MIGRACJA_LINUX.md` w `docker/install-host.sh` i `docker/README.md`; Core bez zmiany wersji)

### Dodano
- Test `test_d_manual_steps_and_readme_include_migration_checklist_path` oraz asercja wyjścia pełnej instalacji w `test_b_install_mode_routes_all_mutations_through_sudo` (`tests/test_install_host.py`), weryfikujące obecność pełnej ścieżki `secound-brain/info/MIGRACJA_LINUX.md` w wyjściu kroków ręcznych `docker/install-host.sh` i w `docker/README.md` (`AGP-164`).

### Zmieniono
- Komunikat kroków poza zakresem skryptu w `docker/install-host.sh` (`print_manual_steps`): wskazuje pełną ścieżkę `secound-brain/info/MIGRACJA_LINUX.md` dla listy migracji `SB-030` (`AGP-164`).
- Rozdział „Przygotowanie hosta Linux (`install-host.sh`)” w `docker/README.md`: punkt „Kolejność z listy migracji” zawiera literał ścieżki `` `secound-brain/info/MIGRACJA_LINUX.md` `` obok identyfikatora `SB-030` (`AGP-164`).

## AgentPulse Core 0.24.2 — 2026-11-15 (AGP-097)

### Zmieniono
- Standard prowadzenia projektu podniesiony z `v1.8.5` do `v1.9.0` (`scripts/hooks/STANDARD_VERSION` = `v1.9.0`): pobrane z tagu `v1.9.0` pliki generyczne `MANIFEST.generic` (32 pozycje, w tym narzędzie `scripts/hooks/check_quality.py` i pakiet `scripts/hooks/quality/`), przeniesiony diff `v1.8.5 → v1.9.0` szablonów `.claude/rules/{code-quality,tests,git-github,cross-cutting}.md` oraz dokumentów `docs/Guide_Senior_Standard/{DLA_AI,STANDARD_README}.md` i `docs/standard-prowadzenia-projektu.md` (`AGP-097`).
- Włączona bramka jakości kodu w trybie ostrzegawczym (`QUALITY_GATE` = `warn`, `QUALITY_BASELINE` = `scripts/hooks/quality-baseline.txt`, `QUALITY_EXCLUDE` = `(^|/)(vendor|third_party|generated)/` w `scripts/hooks/gates.conf`) wraz z wygenerowaną listą startową `scripts/hooks/quality-baseline.txt` (302 pozycje: `src/` 161, `tests/` 82, `web/` 59; `BLOCK 0`) (`AGP-097`).
- Odwołania do „Standard 1.8.5” w `src/prompts.py`, `src/product_prompts.py`, `src/fence_parser.py`, `src/git_ops.py` oraz w 13 migawkach `tests/snapshots/prompts/*.txt` zastąpione nazwą bez numeru wersji („Standard Prowadzenia Projektu” / „STANDARD PROWADZENIA PROJEKTU”), a stopka commita planisty w `src/prompts.py:150` zmieniona na `Wyrocznia: standard-prowadzenia-projektu` (`AGP-097`).

### Naprawiono
- `SET@@STANDARD_REPO@@../secound-brain/standard-library/standard.git` w `scripts/hooks/gates.conf` zastępuje nieistniejącą ścieżkę Windows `C:/.Code/0_AI_Workspace/secound-brain/standard-prowadzenia-projektu-1.8.5`, dzięki czemu `update-standard.sh` działa na hoście i w kontenerze (`AGP-097`).
- Katalog standardu w promptach konsultacji Planisty (`src/prompts.py:232`, `src/planner_consultant.py:5`) wskazuje istniejący katalog `standard-prowadzenia-projektu/` zamiast usuniętego w SB-019 `standard-prowadzenia-projektu-1.8.5/` (`AGP-097`).

## Niewydane — 2026-11-24 (AGP-135, restart serwera AgentPulse bez restartu kontenera: pętla `serve.sh`, strona awaryjna 503, zapis restartów i REST `/api/server/reload` + `/api/server/restarts`; Core bez zmiany wersji, kontrakt `pulse-api` 1.31.0)

### Dodano
- Pętla nadzorująca `docker/serve.sh` (tryb `100755`) i narzędzie pomocnicze `docker/serve_support.py` (wyłącznie stdlib, bez importu `src/`) w obrazie `docker/appliance.Dockerfile` (`CMD ["/app/docker/serve.sh", "python", "/app/src/server.py", ...]`, `ENTRYPOINT` bez zmian): przekazywanie `SIGTERM`/`SIGINT` do bieżącego potomka (serwer, przerwa, strona awaryjna) z wyjściem kodem `0`, przechwytywanie `stderr` przez `tee` z oczekiwaniem na jego zakończenie przed zapisem, pomiar przebiegu w ms (`EPOCHREALTIME`), obsługa kodu `3` (`reload`), wyjścia po oknie `AP_SERVE_FAIL_WINDOW_S` (`exit`), szybkich porażek z przerwą `AP_SERVE_BACKOFF_STEP_S × licznik + 1` s (`failed_start`) oraz trybu awaryjnego **503** po `AP_SERVE_MAX_FAILS` porażkach (`fallback`, `Retry-After: 60`, `Cache-Control: no-store`, HTML bez skryptów/formularzy i JSON `server_down` dla `/api/*`, celowo bez straży D-19) z atomowym zapisem ostatnich 200 zdarzeń w `.apcfg/server_restarts.jsonl` (typ wyjątku i miejsce `w <ścieżka>:<linia>`, bez treści komunikatu) (`AGP-135`).
- Czysta warstwa domenowa `src/domain/server_reload.py` (`RELOAD_EXIT_CODE = 3`, `RELOAD_DRAIN_S = 30`, budowa listy `busy` w kolejności `signoff`, `launch`, `qa`, `scan`, blokada `reload_pending`, `compute_src_changed`), adapter `src/adapters/server_restarts.py` (odczyt do 20 najnowszych poprawnych wpisów JSONL i skrótu drzewa `git rev-parse HEAD:src` z limitem 5 s) oraz warstwa API `src/api/server_control.py` obsługująca `POST /api/server/reload` (`202 scheduled` / `409 server_busy`, pojedyncze `server.shutdown()`, drenaż do `RELOAD_DRAIN_S` z ostrzeżeniem `WARNING` po przekroczeniu limitu) i `GET /api/server/restarts` (`AGP-135`).
- Nowe zestawy testów `tests/test_serve_loop.py` (Wyrocznia a), `tests/test_serve_support.py` (Wyrocznia b) i `tests/test_server_control.py` (Wyrocznia c i d) oraz rozdział „Restart serwera bez restartu kontenera (`serve.sh`)” w `docker/README.md` (`AGP-135`).

### Zmieniono
- `src/signoff_progress.py` (`SignoffProgressTrackerPort.running()` / `SignoffProgressTracker.running()`), `src/launcher.py` (`LaunchGuard.active()`), `src/daemon.py` (opcjonalny `reload_pending` wstrzymujący `_try_dispatch` i przekazujący `allow_auto=False` do `qa_supervisor.poll`) oraz `src/server.py` (trasy `POST /api/server/reload` i `GET /api/server/restarts`, odmowa `409 reload_pending` dla pozostałych `POST`/`DELETE` poza `POST /api/session`, flaga `BackgroundScanner.is_scanning`, przypięcie wątków skanu i `started_at`/`src_tree_at_start` do serwera, drenaż po `serve_forever()`, kod wyjścia `3`/`0` z `run_server` i `sys.exit` w `__main__`) (`AGP-135`).
- Kontrakt `contracts/pulse-api.json` (`1.30.1` → `1.31.0`) i schemat `contracts/pulse-api.schema.json`: dodano `POST /api/server/reload`, `GET /api/server/restarts` oraz wpisy `common_error_responses."409"` (`reload_pending`) i `common_error_responses."503"` (`server_down` strony awaryjnej `docker/serve_support.py`), a także testy parzystości i konfiguracji obrazu (`AGP-135`).

## Niewydane — 2026-11-24 (AGP-158, zwięzłe widoki odczytu Zarządcy w `ap-read` z limitem wyjścia 8000 znaków; Core bez zmiany wersji)

### Dodano
- Czysty moduł widoków domenowych `src/domain/supervisor_views.py` (bez I/O, importy wyłącznie z `src/domain/`): renderowanie zwięzłych widoków tekstowych bez JSON i ANSI (`render_overview`, `render_tasks`, `render_task`, `render_questions`, `render_sprint`), skracanie pól z normalizacją białych znaków (identyfikatory 20, `timestamp` 24, tytuł 50, cel Sprintu 80, pytanie 300), formatowanie `blocked_by` i `created_at` (UTC do pełnej minuty), limity wierszy z wierszem `… +<reszta>`, zamknięta stała statusów `TASK_STATUSES` zgodna z `STATUS_TO_COLUMN`, błąd braku elementu `ViewLookupError` z listą do 20 dostępnych wartości oraz wspólny limit wyjścia `truncate_output` (`MAX_OUTPUT_CHARS = 8000`) obcinający za ostatnim mieszczącym się `\n` albo na znaku (`AGP-158`).
- Nowy zestaw testów `tests/test_supervisor_views.py` (wyrocznie a–c: wzorce wszystkich widoków, pomijanie `allowed_paths`/`worktree_path`/`raw_output`, limity wierszy `… +1`, błędy braku elementu, syntetyczny test rozmiaru ≤ 8000 znaków bez obcięcia, obcięcie wieloliniowe i jednoliniowe, czystość warstw i parzystość `TASK_STATUSES` z `STATUS_TO_COLUMN`) (`AGP-158`).

### Zmieniono
- Zamknięta tabela odczytów i prompt Zarządcy (`src/domain/supervisor_session.py`, `tests/test_supervisor_session.py`): zastąpiono surowe `pulse` i `product <id>` dziewięcioma odczytami (`overview`, `tasks <repo> [STATUS]`, `task <repo> <TICKET>`, `questions`, `sprint <id> [SPRINT]`, `daemon`, `agents`, `ai-switch`, `signoff <repo> <TICKET>`) z walidacją `SPRINT_RE` (`^S-[0-9]{1,3}$`), `STATUS_RE` i opcjonalnym ostatnim argumentem; `overview` pobiera kolejno `/api/pulse`, `/api/terminal/agents`, `/api/daemon/status` bez wywoływania `/api/herdr/questions` (brak skutku ubocznego konsultacji Planisty); dodano przed ostatnią linią promptu dwa zdania kierujące na `<ap_read> overview` i zabraniające potoków/przekierowań bez zmiany uprawnień karty ani asercji AGP-123 (`AGP-158`).
- Nakładka CLI `src/api/ap_read.py` i testy `tests/test_ap_read.py`: sekwencyjne żądania GET jednym `_fetch_get` z przerwaniem bez częściowego wyniku przy błędzie któregokolwiek żądania, renderowanie widoków z `supervisor_views`, obsługa `ViewLookupError` (kod 1 z listą dostępnych wartości i pustym `stdout`) oraz stosowanie `truncate_output` (`MAX_OUTPUT_CHARS = 8000`) dla każdego odczytu w tym surowych (`AGP-158`).

## Niewydane — 2026-11-24 (AGP-154, skrypt przygotowania hosta Linux `docker/install-host.sh` z przypiętymi wersjami narzędzi; Core bez zmiany wersji)

### Dodano
- Skrypt przygotowania hosta Ubuntu 24.04 LTS `docker/install-host.sh` (tryb `100755`) z wydzieloną biblioteką `docker/install-host-lib.sh` i plikiem pinów wyłącznie hostowych `docker/host-versions.env` (`AGP-154`):
  - sprawdzenia wstępne (`ID=ubuntu`, `VERSION_ID=24.04`, architektura `amd64`/`arm64`, profil `planner` wyłącznie na `amd64`, `id -u` = `1000` i `id -g` = `1000`, `sudo -v` tylko gdy są kroki do wykonania), parsowanie i ścisła walidacja pinów z `docker/host-versions.env` oraz z jednego źródła `docker/appliance.Dockerfile` (`CLAUDE_CODE_*`, `AGY_*`) bez `source` i `eval`;
  - tryb `--check` z tabelą statusów (`OK`, `NOWSZA`, `NIESPRAWDZONO`, `BRAK`, `STARSZA`, `GRUPA`, `KOLIZJA`, `ROOTLESS`) bez wywołań `sudo` oraz tryby instalacji i `--dry-run` z profilami `--with planner` i `--with lab`, idempotencją, pojedynczą funkcją zmian `run_privileged`, weryfikacją odcisku głównego klucza GPG Dockera (`gpg --show-keys --with-colons`), sum `integrity` (`claude`), SHA-512 (`agy`) i SHA-256 (`sysbox-ce`), blokadą wersji `apt-mark hold`, instalacją Dockera z `--no-install-recommends` i kontrolą źródeł APT (`docker.list` / `docker.sources`) oraz działających kontenerów przed instalacją `sysbox-ce`.
- Zestaw testów bez Dockera, `sudo` i sieci `tests/test_install_host.py` uruchamiający prawdziwy `bash` na `docker/install-host.sh` z atrapami narzędzi na `PATH` (sprawdzenia wstępne, `--check`, pełna kolejność `--dry-run`, idempotencja, odrzucanie niezgodnych sum/odcisków/źródeł, jedno źródło pinów z `appliance.Dockerfile` i routing mutacji przez `sudo`) (`AGP-154`).
- Dokumentacja przygotowania hosta Linux w `docker/README.md` (rozdział „Przygotowanie hosta Linux (`install-host.sh`)”): kolejność z listy SB-030, profile, kody wyjścia, statusy, `apt-mark hold` i podnoszenie wersji, ponowny przebieg po błędzie między `unhold` a `hold`, `--check` przy zatrzymanym demonie oraz pominięte rekomendacje `docker-ce` (`AGP-154`).

## Niewydane — 2026-11-23 (AGP-123, Zarządca z rolą `supervisor`, tylko do odczytu (etap Z1): karta Zarządcy na `claude` w `.apcfg/supervisor/` z ustawieniami uprawnień trwającymi przez wznowienie i nakładką `ap-read`; Core bez zmiany wersji)

### Dodano
- Moduł domenowy sesji Zarządcy (`src/domain/supervisor_session.py`): zamknięta tabela 7 odczytów GET zgodnych z kontraktem `pulse-api` 1.30.0 (`pulse`, `questions`, `daemon`, `agents`, `ai-switch`, `product <id>`, `signoff <repo> <TICKET>`) z walidacją argumentów (`SAFE_ID_RE`, `TICKET_RE`), budowa słownika uprawnień `<ws>/.apcfg/supervisor/.claude/settings.json` (`defaultMode: dontAsk`, `allow` wyłącznie `Bash(<ws>/AgentPulse/scripts/ap-read:*)`, `deny` dla `curl`, `wget`, `Read(//<ws>/.apcfg/**)` i plików sekretów w zapisie bezwzględnym, `additionalDirectories` z monitorowanych repozytoriów) oraz prompt sesji `POZIOM: Z1` bez URL i sekretów (`AGP-123`, D-26).
- Adapter przygotowania katalogu karty Zarządcy (`src/adapters/supervisor_workspace.py`, `src/claude_trust.py` `trust_supervisor_dir`): atomowy zapis `.claude/settings.json` i kopii bajt w bajt `.claude/agents/supervisor.md` w `<ws>/.apcfg/supervisor/`, wpis zaufania `hasTrustDialogAccepted: true` w `.claude.json` (z utworzeniem klucza `projects` gdy go brak, odporny na `sweep_orphan_trust`) oraz ostrzeżenie w logu przy obecności `permissions.allow` w `$HOME/.claude/settings.json`; brak profilu, błąd zapisu lub brak zaufania cofa start do Herder TUI zamiast niechronionej sesji `claude` (`AGP-123`, D-26).
- Nakładka CLI tylko do odczytu (`src/api/ap_read.py`, `scripts/ap-read` w trybie `100755`): wykonuje wyłącznie żądania `GET` z zamkniętej tabeli na `http://127.0.0.1:8765` przez własne `http.client.HTTPConnection` (bez globalnego openera `urllib`) z nagłówkiem `Authorization: Bearer` czytanym z `<ws>/.apcfg/instance_token` bez wypisywania sekretu na `stdout`/`stderr`/logi; argumenty spoza listy lub wzorców kończą się kodem `2` bez żądania HTTP (`AGP-123`, D-26).
- Nowe zestawy testów `tests/test_supervisor_session.py`, `tests/test_supervisor_workspace.py`, `tests/test_ap_read.py`, przypadki `trust_supervisor_dir` w `tests/test_claude_trust.py`, przypadki katalogu karty Zarządcy w `tests/test_herdr_tab_lifecycle.py` oraz autouse fixture `_no_real_supervisor_workspace_prepare` w `tests/conftest.py` chroniąca `$HOME/.claude.json` i `<ws>/.apcfg/supervisor/` podczas testów (`AGP-123`).

### Zmieniono
- Start i nadzór karty Zarządcy (`src/herdr_supervisor.py`): `_resolve_supervisor_agent_cmd` i `_expected_supervisor_tool` wymuszają zawsze narzędzie `claude` (ignorując `default_ai_tool`, przełączenie AI oraz inną wartość `AGENTPULSE_SUPERVISOR_AGENT` z jednym ostrzeżeniem w logu) i uruchamiają `cd '<ws>/.apcfg/supervisor' && clear && printf '…' && claude --agent supervisor '<prompt>'` bez flag trybu, modelu, effort ani `--allowedTools`; `ensure_herdr_supervisor` zastępuje także kartę `claude` działającą w katalogu innym niż `<ws>/.apcfg/supervisor` (po `foreground_cwd`, a gdy pusty `cwd`, ze `strip_deleted_suffix`), zaktualizowano asercje w `tests/test_cli_tool.py`, `tests/test_herdr_server.py`, `tests/test_ai_switch.py` i `tests/test_herdr_tab_lifecycle.py` (`AGP-123`, D-26).

## Niewydane — 2026-11-20 (AGP-045, Planista w karcie Herdr `planner`: „Planuj” otwiera rozmowę z Planistą `claude` w Web Terminalu; Core bez zmiany wersji, kontrakt `pulse-api` 1.30.0)

### Dodano
- Uruchamianie Planisty Second Brain w karcie Herdr `planner` w przestrzeni `Supervisor` (`src/planner_launch.py`): `launch_planner_cli` (z wstrzykiwalnym portem `PlannerHerdrClient` / `_live_client()` ze strażnikiem `PYTEST_CURRENT_TEST`, zamkiem `_PLANNER_LOCK` i 30-sekundowym oknem startu `PLANNER_STARTING_S`) otwiera nową kartę `planner` w katalogu `/workspace/secound-brain` z nagłówkiem Planisty i zwykłym `claude` bez `--agent` lub ponownie używa istniejącej wolnej karty; zajęta karta (działający agent, pusta lista procesów, `panes[].agent`, brak `process_info`, drugi kafel z procesem, inny proces niż `bash`/`sh`/`zsh` lub okno 30 s) dostaje `tab.focus` i zgłasza `PlannerBusyError` (`planner_busy`, z `saved_to`) bez wpisywania do panelu, a brak gniazda Herdr lub przestrzeni `Supervisor` zgłasza `PlannerTerminalUnavailableError` (`terminal_unavailable`) (`AGP-045`).
- Nowy zestaw testów `tests/test_planner_launch.py` (22 przypadki: tworzenie i ponowne użycie karty, wszystkie warunki zajętości i okno 30 s, równoległość pod `_PLANNER_LOCK`, brak `Supervisor` / błędy Herdr, strażnik `_live_client` przy `PYTEST_CURRENT_TEST`, `dry_run`, zachowanie `launchPlannerForTask` w `web/app_launch.js`) oraz testy serwera i kontraktu (`AGP-045`).

### Zmieniono
- Endpoint `POST /api/tasks/{repo_id}/launch-planner` (`src/server.py`, `contracts/pulse-api.json` `1.30.0`): zawsze uruchamia `claude` w trybie interaktywnym (`ai_tool`, `model`, `effort` i `interactive` z ciała oraz nakładka przełącznika AI pomijane; `agent_mode` z konfiguracji używane tylko gdy należy do listy trybów `claude`), zwraca `409 planner_busy` (z `saved_to`) przy zajętej karcie i `503 terminal_unavailable` przy braku Herdr / przestrzeni `Supervisor` przed dotychczasowym `400` (`AGP-045`).
- Akcja „Planuj” w GUI (`web/app_launch.js` `launchPlannerForTask`): wysyła wyłącznie `{"ticket": …}` i wyświetla odpowiedź `409 planner_busy` bez prefiksu błędu (`AGP-045`).

## Niewydane — 2026-11-20 (AGP-141, Herdr startuje razem z serwerem AgentPulse, Zarządca wstaje na wybranym AI, zmiana AI nie utyka w „failed” bez gniazda; Core bez zmiany wersji, kontrakt `pulse-api` 1.29.1)

### Dodano
- Automatyczny start serwera Herdr i Agenta Zarządcy w tle razem z serwerem AgentPulse (`src/herdr_supervisor.py`, `src/server.py`): `run_server` wywołuje `start_herdr_runtime_in_background()`, który w wątku `HerdrStartup` (`daemon=True`) uruchamia `ensure_herdr_supervisor()` (wyjątki logowane przez `logger.exception` bez przerywania serwera), dzięki czemu serwer Herdr, przestrzeń `Supervisor`, Zarządca na wybranym AI i karty aktywnych worktree są gotowe od razu po restarcie kontenera bez otwierania Web Terminala (`AGP-141`).
- Wspólna funkcja `ensure_herdr_server` z pomocnikiem `_spawn_herdr_server` (`src/herdr_supervisor.py`): uruchamia `herdr server`, czeka do 5 s (`HERDR_SERVER_START_TIMEOUT_S = 5.0`) na otwarcie gniazda, czyści znaczniki `_SUPERVISOR_BOOTSTRAPPED_PANES` po starcie nowego serwera i stosuje 30-sekundowe okno przerwy po nieudanej próbie (`HERDR_SERVER_RETRY_S = 30.0`, zamek `_HERDR_SERVER_LOCK`, stan przerwy `_HERDR_SERVER_FAILED_AT`) oraz zamek `_SUPERVISOR_LOCK` chroniący przed równoległym rozruchem Zarządcy (`AGP-141`).
- Nowy zestaw testów `tests/test_herdr_server.py` (przypadki s1–s18), przypadki t1–t5 w `tests/test_ai_switch.py`, test startu wątku w `tests/test_server.py` oraz fixture `_reset_herdr_server_backoff` w `tests/conftest.py` izolująca okno przerwy między testami (`AGP-141`).

### Zmieniono
- Port `SupervisorPort.ensure_ready` i automat przełączenia AI (`src/ai_switch.py`, `src/herdr_workers.py`, `contracts/pulse-api.json` `1.29.1`): `AiSwitchService.try_switch` przed `list_workers()` sprawdza `port.ensure_ready()`; gdy gniazdo Herdr jest niedostępne, zmiana pozostaje w stanie `pending` z `waiting_for = []` i `last_error = HERDR_NOT_READY` („gniazdo Herdr Socket API jest niedostępne, ponowię w kolejnym cyklu Demona.”), `block_message` zwraca „Trwa zmiana AI na {target} — {last_error}”, a Demon ponawia próbę w kolejnym cyklu; po powrocie gniazda `last_error` jest czyszczone. Zaktualizowano opisy endpointów `GET /api/ai-switch` i `POST /api/herdr/supervisor/reset` w kontrakcie `pulse-api.json` (`1.29.1`, `updated: 2026-11-20`) (`AGP-141`).

### Naprawiono
- Zmiana AI (`POST /api/config`) i ręczny reset Zarządcy (`POST /api/herdr/supervisor/reset`) bez działającego serwera Herdr (`src/ai_switch.py`, `src/herdr_workers.py`, `src/herdr_supervisor.py`): zamiast natychmiastowej porażki `failed` i trwałej blokady `409 ai_switch_pending` przy „Realizuj zadanie” system najpierw uruchamia `herdr server` przez `ensure_herdr_server`, a przy chwilowym braku gniazda czeka w `pending` (zmiana AI) albo zwraca czytelny błąd `503` („Gniazdo Herdr Socket API jest niedostępne — serwer Herdr nie wystartował.”) przy resecie (`AGP-141`).
- Wyścig przy zimnym starcie Zarządcy, w którym wznowienie sesji innego narzędzia CLI przez Herdr (np. `agy` przy ustawieniu `claude`) nie było wykrywane przed pojawieniem się procesu na pierwszym planie (`src/herdr_supervisor.py`): przy pierwszym rozruchu panelu w procesie `ensure_herdr_supervisor` używa `_settled_supervisor_foreground` i pola `panes[].agent` z `session.snapshot` (do `SUPERVISOR_SETTLE_TIMEOUT_S = 5.0` s), czekając na wznowienie `agy`/`claude` albo jego niepowodzenie zanim zastąpi kartę lub uruchomi nową sesję (`AGP-141`).

## Niewydane — 2026-11-20 (AGP-131, sprzątanie procesów zakończonego zadania po udanym odbiorze i w zamiataniu demona; Core bez zmiany wersji)

### Dodano
- Automatyczne sprzątanie ocalałych procesów zadania po udanym odbiorze oraz w cyklicznym zamiataniu demona (`src/ports/processes.py`, `src/domain/process_attribution.py`, `src/adapters/proc_table.py`, `src/adapters/process_signals.py`, `src/api/process_cleanup.py`): procesy, które przeżyły zamknięcie karty (np. uruchomione z `setsid`), są przypisywane do zadania po zapamiętanym przed zamknięciem `HERDR_PANE_ID`, katalogu roboczym w `.worktrees/` (także z dopiskiem ` (deleted)`) lub łańcuchu przodków `ppid` i kończone wyłącznie dla zadań zamkniętych albo bez istniejącego katalogu drzewa (`SIGTERM`, a po 10 s `SIGKILL` po weryfikacji niezmienionego `start_time` i stanu ≠ `Z`). Nigdy nie są kończone PID 1, serwer i jego potomkowie spoza Herdr, procesy `herdr`, polecenia z `docker exec`, procesy żywych paneli (w tym `supervisor`, `planner`, Terminale Gita, kafel przeniesiony `pane.move`, recenzenci QA i ich potomkowie), procesy `unknown_pane`, zadania otwarte z istniejącym drzewem oraz procesy nieprzypisane. Odczyt `/proc` nie przechowuje ani nie loguje środowiska poza `HERDR_PANE_ID` ani argumentów poza nazwą programu i znacznikiem `herdr server` (R15) (`AGP-131`).
- Nowe zestawy testów jednostkowych `tests/test_process_attribution.py`, `tests/test_proc_table.py`, `tests/test_process_signals.py`, `tests/test_process_cleanup.py` oraz testy kolejności i odporności na błędy w `tests/test_daemon.py` (`AGP-131`).

### Zmieniono
- Odbiór i czyszczenie worktree (`src/server.py`, `tests/test_server.py`): port terminala wstrzykiwany do `signoff_task` i `cleanup_task_worktree` opakowany w `ProcessCleaningTerminalPort(HerdrTaskTerminalPort())`, który zapamiętuje panele workerów przed zamknięciem karty, a po nim sprząta ocalałe procesy zadania bez przerywania odbioru przy błędzie (`AGP-131`).
- Zamiatanie sierot w demonie (`src/daemon.py`): `sweep_orphans` wywołuje `remember_worker_panes()` przed zamknięciem kart oraz `sweep_task_processes()` po ich zamknięciu, zwracając nowy klucz `processes_terminated` w słowniku wyniku zamiatania; wyjątek sprzątania loguje `ERROR` i nie przerywa dalszych kroków zamiatania (`AGP-131`).

## Niewydane — 2026-11-19 (AGP-140, okno zadania według stanu ze szczegółami z serwera; Core bez zmiany wersji)

### Zmieniono
- Okno szczegółów zadania według stanu (`web/task_modal_view.js`, `web/app_task_modal.js`, `web/index.html`, `web/styles_modal.css`): nowy czysty moduł `TaskModalView` z tabelą widoków jest jedynym źródłem reguły, które sekcje i akcje okno pokazuje w danym stanie. Sekcja odbioru jest widoczna tylko w „Do odbioru” (pola edytowalne) i w „Zamknięte” (pola tylko do odczytu, puste pole jako „—”, nagłówek „Odbiór Techniczny Właściciela (zapisany)”, bez przycisku zapisu i bez paska akcji). W pozostałych stanach jest ukryta w całości. Noty stanu (powód blokady „Realizuj”, nota realizacji, nota etapu QA, nota planowania, nota odbioru) trafiają do nowego `#modal-state-note` nad paskiem akcji, a `#signoff-feedback` niesie już tylko wynik zapisu odbioru. Nowe noty: szkic płotu `DRAFT` (bez przycisku „Realizuj”), nieznany stan („tylko podgląd”) oraz ostrzeżenie, gdy `fence_committed: false` poza `DRAFT` i `CLOSED`. Przycisk „📄 Pokaż płot” w nagłówku ścieżek otwiera podgląd pliku płotu bez zamykania okna (`AGP-140`).
- Ponowny start wykonawcy z okna (`web/app_launch.js`): „🔁 Uruchom agenta ponownie” pojawia się w „W realizacji” i w „Odrzucone przez QA”, gdy karta nie ma działającego agenta. W `QA_FAILED` okno prosi o potwierdzenie z informacją o zleceniu poprawki od nadzoru QA. Odpowiedź `already_running: true` daje komunikat „✓ Agent <T> już działa — przełączono na jego kartę” bez etykiety uruchomienia i bez czekania na zmianę stanu (`AGP-140`).
- Filtr listy infra „⏳ Brak płotu / szkic” (`web/app_pulse.js`, `web/index.html`) obejmuje także zadania w stanie `DRAFT` (`AGP-140`).

### Naprawiono
- Puste ścieżki płotu w oknie zadania otwartym z tablicy Scrum (`web/app_task_modal.js`): okno pokazuje się od razu z napisem „Wczytywanie szczegółów…”, a po `GET /api/tasks/{repo_id}/{ticket}` przepisuje tytuł, `allowed_paths`, `fence_committed`, rundę weryfikacji i role. Dopiero potem rysuje ścieżki i widok. Błąd odpowiedzi albo sieci daje komunikat „Nie udało się wczytać szczegółów zadania (…) — zamknij okno i spróbuj ponownie.” bez akcji i bez sekcji odbioru. Odpowiedź spóźniona po przełączeniu albo zamknięciu okna jest pomijana (`AGP-140`).
- Formularz odbioru widoczny poza „Do odbioru”: w „Do zaplanowania”, „Gotowe” i stanach QA okno nie pokazuje już pustych, edytowalnych pól odbioru ani samego nagłówka sekcji (`AGP-140`).
- Nowe zestawy testów `tests/test_task_modal_view_js.py` (`node`, cała tabela widoków i każdy stan z kontraktu) i `tests/browser/test_browser_task_modal.py` (Chromium: karty w każdej kolumnie i „Poza Sprintem”, widoki stanów, błąd szczegółów, podgląd płotu, `already_running`, szybkie przełączenie i zamknięcie okna, lista infra) (`AGP-140`).

## Niewydane — 2026-11-18 (AGP-137, nadzór QA czeka na reset limitu konta narzędzia w tej samej karcie; Core bez zmiany wersji)

### Dodano
- Czekanie nadzoru QA na reset limitu konta narzędzia (`src/domain/usage_limit.py`, `src/adapters/claude_transcript.py`, `src/qa_handoff.py`, `src/qa_supervisor.py`): odpowiedź recenzenta „You've hit your … limit · resets …” zamiast werdyktu nie kończy już próby. Nadzór odczytuje czas resetu z transkryptu sesji `claude` (`~/.claude/projects/*/<agent_session>.jsonl`, ostatnie 256 KiB, bez dowiązań symbolicznych), a bez pliku — z ekranu karty, zapisuje stan `limit_wait` bez liczenia próby i bez zamykania karty, po resecie daje Claude Code 180 s na samodzielną kontynuację (sprawdzenie co 30 s), a gdy werdyktu nadal brak — raz wznawia zlecenie recenzji w tej samej karcie krótkim zleceniem; dopiero brak werdyktu po wznowieniu jest zwykłą nieudaną próbą (`AGP-137`).
- Stan `limit_wait` nadzoru (`src/qa_dispatch_state.py`, `contracts/pulse-api.schema.json`, `contracts/pulse-api.json` `1.29.0`, `web/qa_pipeline.js`): nowy stan na końcu enumu `$defs/qa_dispatch.state`, chroni drzewo zadania przed `cleanup-worktree` jak `running`; GUI pokazuje „limit konta recenzenta — wznowienie po HH:MM (ta sama karta)” (bez czasu — „wznowienie po resecie limitu”), przycisk weryfikacji w tym stanie jest ukryty; pola `limit_until` i `limit_resends` są tylko w `.apcfg/qa_dispatch.json`, poza `/api/pulse` (`AGP-137`).
- Zlecenie poprawki po FAIL odporne na limit wykonawcy `claude` (`src/domain/qa_report.py`, `src/qa_supervisor.py`): 15 s po dostarczeniu zlecenia nadzór czyta transkrypt sesji wykonawcy; odpowiedź o limicie ⇒ `fix_state=limit_wait` do resetu + 180 s bez liczenia próby, potem kontynuacja wykonawcy ⇒ `delivered`, a jej brak ⇒ jedno ponowne dostarczenie tego samego zlecenia; wykonawca `agy` i karta bez znanej sesji — bez sprawdzania (`AGP-137`).
- `qa_dispatch` w szczegółach zadania `GET /api/tasks/{repo_id}/{ticket}` (`src/server.py`): zadanie z płotem i recenzentem dostaje ten sam obiekt co w pulsie (`null` bez wpisu nadzoru), zadanie bez recenzenta i wiersz backlogu bez płotu — bez pola (`AGP-137`).
- Nowe zestawy testów `tests/test_usage_limit.py` i `tests/test_claude_transcript.py` oraz przypadki AGP-137 w `tests/test_qa_handoff.py`, `tests/test_qa_supervisor.py`, `tests/test_qa_dispatch_state.py`, `tests/test_qa_report.py`, `tests/test_qa_pipeline_js.py`, `tests/test_server.py` (`AGP-137`).

### Naprawiono
- Nakładka zależności między repozytoriami w szczegółach zadania (`src/server.py` `_handle_get_task`): lista repozytoriów pochodzi z bazy (`list_repository_rows`) zamiast nieistniejącej metody `_monitored_repos()`, więc szczegóły zadania z zależnością w innym repozytorium mają te same pola `is_blocked`, `blocked_by`, `blocked_by_repo` co puls, a w logu nie ma już ostrzeżenia „Nie udało się wyznaczyć nakładki cross-repo” (`AGP-137`, AGP-067).

## Niewydane — 2026-11-18 (AGP-139, start agenta wyłącznie z zacommitowanego płotu i w dozwolonym stanie; Core bez zmiany wersji)

### Zmieniono
- Stan gotowości płotu zadania (`src/adapters/fence_commits.py`, `src/fence_parser.py`, `src/scanner.py`, `src/product_api.py`, `src/server.py`, `web/qa_pipeline.js`, `web/styles.css`, `contracts/pulse-api.json` `1.28.0`, `contracts/pulse-api.schema.json`, `docs/decisions.md` D-28): płot zadania otrzymuje status `FENCED` wyłącznie wtedy, gdy blob pliku na dysku (`git hash-object -- <ścieżki>`) jest identyczny z blobem w gałęzi bazowej (`main` lub `master`, `git ls-tree <baza> -- docs/tasks/`); plik nieśledzony, zmieniony po commicie, zacommitowany tylko na innej gałęzi lub w repozytorium bez gałęzi bazowej otrzymuje status `DRAFT` (`fence_committed: false`), prezentowany w GUI jako `✏️ SZKIC — CZEKA NA COMMIT` (`.pill-draft`), mapowany na kolumnę `BACKLOG` oraz liczony w `summary.open_tasks` poza `summary.active_fences` (`AGP-139`, D-28).
- Reguła dopuszczalności startu agenta wykonawczego (`src/domain/launch_policy.py`, `src/launcher.py`): `decide_launch` dopuszcza pierwszy start wyłącznie ze stanu `FENCED` oraz ponowny start wyłącznie ze stanów `IN_PROGRESS` i `QA_FAILED`, odrzucając `DRAFT` z kodem 409 `fence_not_committed` oraz pozostałe stany z kodem 409 `task_not_launchable` przed nakładką zależności, utworzeniem gałęzi/worktree i fokusem karty w Herdr (`AGP-139`, D-28).

### Naprawiono
- Przedwczesny start zadania przez demona w trybie równoległym (`worktree`) dla płotu zapisanego na dysku bez commita w gałęzi bazowej oraz możliwość uruchomienia agenta wykonawczego przez API w stanach weryfikacji (`IN_VERIFICATION`) i oczekiwania na odbiór (`READY_FOR_REVIEW`); dodano zestawy testów `tests/test_fence_commits.py`, `tests/test_launch_policy.py` i `tests/test_launch_readiness.py` (`AGP-139`).

## Niewydane — 2026-11-18 (AGP-100, zlecenie poprawki dla wykonawcy po FAIL i raport w commicie werdyktu; Core bez zmiany wersji)

### Dodano
- Raport recenzenta QA w treści commita werdyktu (`src/domain/qa_report.py`, `src/qa_handoff.py`, `src/qa_supervisor.py`): odczyt ekranu z `finish` jest wycinany po ostatnim `REVIEW_END_MARKER` do ostatniej linii werdyktu z kodem próby włącznie (z obcięciem ponad 20 000 znaków od początku), oczyszczany ze znaków sterujących C0/U+007F po `splitlines()`, neutralizowany przed czytnikami stopek (`refs (cytat):`, `wyrocznia (cytat):`, `generated (cytat) with`, `noreply (at) anthropic.com`, `[robot]`) i cytowany przedrostkiem `> ` pod nagłówkiem `Raport recenzenta (cytat z ekranu karty <T>-qa):` przed czterema stopkami weryfikacji (`AGP-100`, D-09).
- Automatyczne zlecenie poprawki dla wykonawcy po werdykcie FAIL w rundzie 1 (`src/domain/qa_report.py`, `src/adapters/qa_fix_order.py`, `src/qa_supervisor.py`, `src/qa_dispatch_state.py`): dla zadania `QA_FAILED` w stanie `awaiting_fix` nadzór wyszukuje najnowszy commit FAIL z raportem, wybiera kartę wykonawcy o etykiecie równej ticketowi z agentem `claude`/`agy` w drzewie zadania, zapisuje plik `.agentpulse/prompts/<T>-fix-r1.md` i dostarcza jednowierszowe zlecenie przez `channel.delegate(..., until=("working", "done", "blocked"), timeout_s=60)` z obsługą ponowień, cooldownu, stanu `gave_up`, adopcji `sending` po restarcie oraz pól `fix_*` w `.apcfg/qa_dispatch.json` bez zmiany `updated_at` (`AGP-100`, D-15, D-16).
- Nowe zestawy testów jednostkowych i integracyjnych w `tests/test_qa_report.py` oraz `tests/test_qa_fix_order.py` wraz z przypadkami regresyjnymi w `tests/test_qa_handoff.py`, `tests/test_qa_supervisor.py` i `tests/test_qa_dispatch_state.py` (`AGP-100`).

## Niewydane — 2026-11-18 (AGP-136, kopiowanie z Web Terminala tylko po potwierdzonym zapisie; Core bez zmiany wersji)

### Naprawiono
- Kopiowanie z Web Terminala (`web/terminal_xterm.js`, `web/terminal_connection.js`): sekwencje OSC 52 obsługiwane są wyłącznie jedną ścieżką przez parser `xterm.js` (usunięto zdublowany skaner `inspectChunkForOsc52`), numer kolejnej próby gwarantuje przewagę najnowszego zaznaczenia (starsza próba nie zmienia paska stanu ani przycisku i nie wykonuje zapasowego `execCommand('copy')`), kolejność zapisu zależy od źródła (OSC 52 najpierw `navigator.clipboard.writeText`, gest użytkownika najpierw synchronicznie `execCommand('copy')` i przy `false` `writeText`), komunikat sukcesu (`📋 Skopiowano: N zn. «początek»`) pojawia się wyłącznie po potwierdzonym zapisie, a przy porażce widoczny jest komunikat `⚠️ Nie skopiowano — kliknij przycisk` oraz pojedynczy przycisk `📋 Kliknij, aby skopiować (N zn.)` w `.status-left` bez cichego zapisu starego tekstu przez `pendingClipboardFlush` przy kolejnych gestach (`AGP-136`).
- Nowe testy przeglądarkowe obsługi schowka, kolejności źródeł, przycisku ponowienia i wyścigów w `tests/browser/test_browser_terminal_clipboard.py` oraz aktualizacja asercji braku `inspectChunkForOsc52` w `tests/test_terminal_pty.py` (`AGP-136`).

## Niewydane — 2026-11-18 (AGP-130, podpowiedź naprawy praw z `--privileged`; Core bez zmiany wersji)

### Naprawiono
- Podpowiedź naprawy praw zapisu w komunikatach błędów (`src/git_ops.py`: `prepare_worktree`, `check_worktree_permissions`; `src/server.py`: `_handle_task_signoff`, `_handle_launch_agent`; `src/task_manager.py`: `signoff_task`) zmieniona z `docker exec -u 0` na `docker exec --privileged -u 0 agentpulse-appliance chown -R agent:agent <ścieżka>`, dzięki czemu polecenie działa po utwardzeniu kontenera z `cap_drop: ALL` zamiast kończyć się błędem „Operation not permitted” (`AGP-130`).
- Kontrakt `contracts/pulse-api.json` 1.27.0 → 1.27.1: opis i przykład błędu 403 odbioru z `docker exec --privileged -u 0` (`AGP-130`).
- Testy: zaktualizowano treść polecenia w asercjach `tests/test_git_ops.py` i `tests/test_server.py`, asercję wersji kontraktu w `tests/contract/test_pulse_contract.py` oraz dodano `tests/test_permission_hint.py` pilnujący braku polecenia `docker exec -u 0 agentpulse-appliance` bez `--privileged` w `src/**/*.py` i `contracts/pulse-api.json` (`AGP-130`).

## Niewydane — 2026-11-18 (AGP-129, zamknięcie zadania wyłącznie z kolumny statusu backlogu; Core bez zmiany wersji)

### Naprawiono
- Rozpoznawanie zamknięcia wiersza w `docs/plans/backlog.md` przeniesione do wspólnej logiki domenowej (`src/domain/backlog_row.py`: `status_cell`, `is_closed_row`, `is_ticket_closed`) i użyte w skanerze (`src/scanner.py`: `parse_backlog_tasks` i gałąź płotu zadania), parserze płotów (`src/fence_parser.py`: `_is_closed_in_backlog`), ścieżce odczytu zadania z backlogu (`src/server.py`: `_handle_get_task`) oraz scalaniu backlogu (`src/domain/backlog_merge.py`: `_has_closed_marker`) — znacznik `**ZAMKNIĘT` liczy się wyłącznie na początku czwartej kolumny (kolumny statusu) wiersza zaczynającego się od danego ticketu, dzięki czemu opis zakresu lub ścieżek zawierający ten znacznik nie zamyka otwartego zadania jako `CLOSED` i nie rozstrzyga konfliktu scalania (przypadek `AGP-125`) (`AGP-129`).
- Nowe testy jednostkowe w `tests/test_backlog_row.py`, przypadki regresyjne dla przypadku `AGP-125` w `tests/test_scanner.py`, `tests/test_fence_parser.py` i `tests/test_backlog_merge.py` oraz ustawienie znacznika na początku komórki statusu w danych testowych `tests/test_scan_cache.py` (`AGP-129`).

## Niewydane — 2026-11-18 (AGP-107, utwardzenie kontenera aplikacji; Core bez zmiany wersji)

### Zmieniono
- Kontener aplikacji `agentpulse` w `docker/docker-compose.yml` uruchamiany od pierwszego procesu jako użytkownik `agent` (`user: "1000:1000"`), z procesem inicjującym `init: true` (`docker-init` jako PID 1 zbiera osierocone procesy i przekazuje `SIGTERM`), bez uprawnień jądra (`cap_drop: ALL`, `no-new-privileges:true`) oraz z limitami pamięci i procesów (`mem_limit: ${AGENTPULSE_MEM_LIMIT:-12g}`, `pids_limit: ${AGENTPULSE_PIDS_LIMIT:-4096}`) (`AGP-107`).
- Szablon `docker/env.example` uzupełniony o opcjonalne zmienne `AGENTPULSE_MEM_LIMIT=` i `AGENTPULSE_PIDS_LIMIT=` (pusta wartość = domyślne `12g` i `4096` z compose), a `docker/README.md` o rozdział „Utwardzenie i limity (AGP-107)”, opis pracy bez fazy root przy starcie przez compose, wymóg właściciela `1000:1000` dla `WORKSPACE_ROOT` na Linuksie przed pierwszym `up` oraz polecenia naprawy praw (`docker exec --privileged -u 0`) i jednorazowej migracji przez `docker run` (`AGP-107`).
- Testy konfiguracji: nowy test utwardzenia i limitów `agentpulse` w `tests/test_proxy_config.py` oraz zaktualizowana lista oczekiwanych zmiennych `docker/env.example` w `tests/test_appliance_config.py` (`AGP-107`).

## Niewydane — 2026-11-17 (AGP-108, kanał zleceń bez pisania na ślepo i koniec odpowiedzi przy idle; Core bez zmiany wersji)

### Zmieniono
- Długie zlecenie recenzenta QA zapisywane atomowo do pliku `.agentpulse/prompts/<KLUCZ>-NNN-qa.md` w drzewie zadania z wpisem `.agentpulse/` w `info/exclude` wspólnego katalogu gita, a do terminala trafia krótkie zlecenie odczytu zakończone `REVIEW_END_MARKER`; tożsamość recenzenta przy adopcji rozszerzona o `agent_session` (`AGP-108`).

### Naprawiono
- Wykrywanie końca odpowiedzi przy karcie z fokusem: stan `idle` z nowym niepustym `completion_seq` kończy oczekiwanie z wynikiem `done` bez czekania do limitu czasu, a wymiana procesu (`agent_not_found` lub zmiana `agent_session`) zwraca `replaced` (`AGP-108`).
- Zlecenie (`delegate`) i odpowiedź (`reply`) sprawdzają stan agenta przed zapisem i zwracają `busy` zamiast pisać do zajętego panelu; w `blocked` klasyfikator ostatniego bloku opcji odróżnia okno z polem wolnego tekstu (znacznik `Type something.` w bloku albo dokładnie jedna opcja pod liniami samego `─` i znacznikiem) od okna zgody na narzędzie (`AGP-108`).
- Pojedyncza cyfra opcji (`1`–`9`) w `blocked` wysyłana jest wprost klawiszem `pane.send_keys` bez `pane.send_input` ani `Enter` (unikając pominięcia cyfry w trybie bracketed paste i przypadkowego kliknięcia `1. Yes`); Konsultant Planisty (`allow_option=False`) nigdy nie wybiera opcji w oknie zgody i eskaluje pytanie z propozycją do człowieka, a niedoręczona odpowiedź z GUI (`/api/herdr/questions/answer` z `allow_option=True`) wraca w SQLite i buforze do `pending_human` (`AGP-108`).

### Usunięto
- Nieobsługiwane przez Herdr 0.9.5 wywołania `terminals.*` (`terminals.list`, `terminals.get`, `terminals.read`, `terminals.send`) z `src/herdr_client.py` oraz zapasowy wpis `pane.send_input` przy błędzie `agent.prompt` w `delegate` (`AGP-108`).

## Niewydane — 2026-11-17 (AGP-105, dostęp z LAN tylko przez HTTPS z proxy Caddy; Core bez zmiany wersji)

### Dodano
- Reverse proxy Caddy (`caddy:2.11.9-alpine` przypięty digestem SHA-256) w `docker/docker-compose.yml` jako usługa `proxy` z wewnętrznym urzędem certyfikacji (`tls internal`, H1/H2, bez HTTP/3), działająca jako `1000:1000` bez uprawnień (`cap_drop: ALL`, `no-new-privileges:true`) i wystawiająca wyłącznie porty `80` (przekierowanie 308 na HTTPS) oraz `443` (`AGP-105`, D-19).
- Konfiguracja `docker/Caddyfile` (`skip_install_trust`, `default_sni {$AGENTPULSE_PUBLIC_HOST}` dla połączeń po adresie IP bez SNI, `reverse_proxy agentpulse:8765`), szablon `docker/proxy.env.example` dla wymaganego pliku `.apcfg/proxy/proxy.env` (`AGENTPULSE_PUBLIC_HOST`), instrukcja instalacji certyfikatu CA na Windows, Androidzie, iOS/iPadOS i Linuksie w `docker/README.md` oraz testy konfiguracji `tests/test_proxy_config.py` (`AGP-105`).

### Zmieniono
- Aplikacja `agentpulse` w `docker/docker-compose.yml` bez publikacji portu `8765` na hoście (osiągalna wyłącznie przez proxy w sieci compose oraz na `localhost:8765` wewnątrz kontenera dla `herder_tui`), GUI i Web Terminal dostępne pod `https://<adres publiczny>/`, a podkatalog `.apcfg/proxy/` z kluczem prywatnym CA ukryty przed agentami w kontenerze aplikacji pustym montowaniem `tmpfs` (`AGP-105`, D-19).

## Niewydane — 2026-11-17 (AGP-104, logowanie sekretem instancji i ochrona żądań; Core bez zmiany wersji)

### Dodano
- Logowanie sekretem instancji (D-19): serwer przy pierwszym starcie tworzy `.apcfg/instance_token` (`secrets.token_urlsafe(32)`, zapis atomowy, prawa `0600`; kolejne starty czytają ten sam plik). `POST /api/session` z `{"token": "<sekret>"}` (porównanie w stałym czasie) ustawia cookie `ap_session` (`HttpOnly; Secure; SameSite=Strict; Path=/`), zły sekret ⇒ 401 `invalid_token`; `DELETE /api/session` unieważnia sesję (cookie z `Max-Age=0`). Sesje żyją w pamięci procesu — restart serwera wymaga ponownego logowania. Klienci bez przeglądarki wysyłają `Authorization: Bearer <sekret>`; pulpit Zarządcy (`herder_tui`) czyta sekret z `.apcfg/instance_token` przestrzeni roboczej sam, bez pliku pokazuje puste dane jak dotąd. Nowe moduły w pakietach warstw: `src/domain/request_guard.py`, `src/domain/sessions.py`, `src/adapters/instance_token.py`, `src/api/session_api.py` (`AGP-104`).
- Straż każdego żądania (`do_GET`, `do_POST`, `do_DELETE`, `do_OPTIONS`): nagłówek `Host` spoza `localhost:<port>`, `127.0.0.1:<port>`, `[::1]:<port>` (oraz hosta `public_origin` i `trusted_hosts` z `agentpulse.json`, czytanych przy starcie) ⇒ 403 `forbidden_host`; `/api/` i `/ws/` bez ważnego tokenu ani sesji ⇒ 401 `unauthenticated` (strony `web/` i `POST /api/session` publiczne); `POST` / `DELETE` z ciałem innym niż `application/json` ⇒ 415 `unsupported_media_type`; `POST`, `DELETE` i uścisk `/ws/terminal` uwierzytelnione samym cookie wymagają `Origin` z listy (`http://localhost:<port>`, `http://127.0.0.1:<port>`, `public_origin`), inaczej 403 `forbidden_origin` — obca strona otwarta w przeglądarce Właściciela nie otworzy terminala, nie uruchomi agenta i nie zmieni konfiguracji. Do odbioru AGP-105 (HTTPS) AgentPulse działa tylko z tej samej maszyny; wejście z LAN po adresie IP dostaje 403. Odmowy, `invalid_token`, `invalid_mode` i `invalid_config_key` trafiają do logu `agentpulse.security` (`WARNING`: metoda, ścieżka, klient, powód; logowanie i wylogowanie `INFO`) — nigdy wartość sekretu ani cookie (`AGP-104`).
- Strona logowania `web/login.html` + `web/login.js`: pole sekretu, `POST /api/session` (JSON), po zalogowaniu powrót pod parametr `next` wyłącznie dla ścieżki względnej od jednego `/` (adresy `//host`, `/\host`, schematy i znaki sterujące ⇒ `/`), zły sekret ⇒ komunikat w stronie. `web/auth_guard.js` — pierwszy skrypt `web/index.html` i `web/terminal.html` — owija `window.fetch` i po odpowiedzi 401 przechodzi na `/login.html?next=<bieżąca ścieżka>`; wygląd stron bez zmian, bez przycisku wylogowania. Test przeglądarkowy `tests/browser/test_browser_login.py` (wejście na `/` bez cookie ⇒ `/login.html`, sekret ⇒ pulpit z danymi), jedyny wyjątek strażników AGP-119 to `POST /api/session` (`AGP-104`).
- Kontrakt `contracts/pulse-api.json` 1.26.1 → 1.27.0: endpointy `POST` / `DELETE /api/session`, wspólne odpowiedzi błędów `common_error_responses` (401, 403, 415; definicja `common_error_response` w schemacie), `invalid_mode` w `launch-agent` i `launch-planner`, `invalid_config_key` w `POST /api/config`, `invalid_repo_id` w archiwizacji i przywracaniu repozytorium (`AGP-104`).

### Zmieniono
- Start Planisty i workera: `skip_permissions` wyłącznie z konfiguracji (wartość z ciała żądania jest pomijana); `mode` / `agent_mode` z ciała tylko z listy trybów narzędzia tego startu i nigdy `bypassPermissions`, inaczej 400 `invalid_mode` bez startu agenta; brak trybu w ciele ⇒ tryb z konfiguracji (`AGP-104`).
- `POST /api/config` zapisuje wyłącznie klucze wysyłane przez GUI (`default_ai_tool`, `default_model`, `agent_mode`, `effort`, `interactive`, `sandbox`, `skip_permissions`, `scan_interval_seconds`, `git_user_name`, `git_user_email`); inny klucz (np. `host`) ⇒ 400 `invalid_config_key` z nazwami kluczy, plik bez zmian (`AGP-104`).
- `POST /api/terminal/config` z typem innym niż JSON dostaje 415 `unsupported_media_type` straży zamiast 400 `invalid_terminal_config` (`AGP-104`).
- Testy dostają sesję fiksturą `autouse` w `tests/conftest.py` (stały token testowy i `urllib.request.install_opener` z nagłówkiem `Authorization: Bearer` tylko dla `127.0.0.1` / `localhost`), a przeglądarkowe — cookie sesji z `server.session_store` w fiksturze `browser_context` (`AGP-104`).

### Usunięto
- Nagłówki CORS (`Access-Control-Allow-Origin: *` i pokrewne) ze wszystkich odpowiedzi; `OPTIONS` odpowiada 204 bez nagłówków `Access-Control-Allow-*` (`AGP-104`).
- Rozwiązywanie `repo_id` jako dowolnej ścieżki: identyfikator repozytorium musi spełniać `^[A-Za-z0-9][A-Za-z0-9._-]*$` bez `..` — inaczej 404 (`GET /api/tasks/../…`), a w archiwizacji i przywracaniu 404 `invalid_repo_id` przed jakąkolwiek operacją na plikach (`%2Fetc`, `..%2Fx`) (`AGP-104`, R16).

## Niewydane — 2026-11-16 (AGP-118, tylko podział plików frontendu; Core bez zmiany wersji)

### Zmieniono
- `web/styles.css` (3705 → 338 linii) podzielony bez zmian treści selektorów, wartości i kolejności reguł na 13 arkuszy w limitach modułów (`≤ 400` linii każdy): `styles.css`, `styles_pills.css`, `styles_modal.css`, `styles_signoff.css`, `styles_ideas.css`, `styles_settings.css`, `styles_preview.css`, `styles_actions_daemon.css`, `styles_shell.css`, `styles_scrum.css`, `styles_scrum_cards.css`, `styles_conflict.css` oraz `styles_terminal.css` (reguły terminala zostają we wspólnej grupie, z regułą `.btn:disabled` na końcu). Obie strony (`web/index.html` i `web/terminal.html`) ładują tę samą grupę 13 arkuszy w tej samej kolejności kaskady (w `terminal.html` po `vendor/xterm/xterm.css` i przed `terminal_*.css`), zachowując wygląd GUI bez zmian (`AGP-118`).
- Testy statyczne (`tests/test_web_static.py`) i serwera (`tests/test_server.py`) czytają wspólną grupę stylów przez `asset_group_source("index.html", "styles", ".css")` (`tests/web_sources.py`, wzorce `fnmatch` w `DEFAULT_EXCLUDE`); nowy test `test_agp118_styles_group_same_order_in_both_pages` weryfikuje pełną kolejność arkuszy w obu stronach i limit 400 linii na plik. Z listy startowej bramki jakości (`scripts/hooks/quality-baseline.txt`) usunięto nieprzekraczające już progów pozycje `web/styles.css` oraz `tests/test_server.py::test_ui_agp_024_components_and_dom_ids` (`AGP-118`).

## Niewydane — 2026-11-16 (AGP-106, obraz `appliance` i poprawka wywołania Herdr; Core bez zmiany wersji)

### Zmieniono
- Obraz `appliance` instaluje przypięte wersje narzędzi sprawdzone sumą zamiast instalatorów `curl … | sh` bez wersji: Herdr `0.9.5` (`HERDR_SHA256`), `hc` `0.1.18` (`HC_SHA256`), Claude Code `2.1.319` (pakiet główny i natywny `linux-x64`, `*_INTEGRITY` z rejestru npm, instalacja `npm install -g --offline` z dwóch plików), `agy` `1.5.9` (`AGY_URL`, `AGY_SHA512`); obraz bazowy `appliance` i `test` jako `ARG PYTHON_BASE_IMAGE` z digestem. Konwencja pinów (`ARG <ID>_VERSION` + dokładnie jedna suma) opisana w `docker/README.md` („Wersje narzędzi”) i pilnowana przez `tests/test_tool_pins.py`; budowa tylko na `linux-x86_64` (inna architektura przerywa budowę komunikatem). Przebudowa obrazu nie zmienia już narzędzi po cichu (`AGP-106`).
- Samoaktualizacja `agy` w obrazie wyłączona (`ENV AGY_CLI_DISABLE_AUTO_UPDATE=true`; wartość `1` nie działa), obok dotychczasowego `DISABLE_AUTOUPDATER=1` Claude Code; `agy update` jako `agent` kończy się odmową zapisu `/usr/local/bin` (`AGP-106`).
- Nowy test `tests/test_herdr_api_schema.py` z migawką `tests/snapshots/herdr-api-schema-0.9.5.json`: każda metoda API Herdr wołana z `src/` musi istnieć w API przypiętej wersji Herdr (wyjątek: cztery stare ścieżki zapasowe `terminals.*` w `src/herdr_client.py`, do usunięcia osobnym ticketem); w kontenerze `appliance` migawka jest porównywana z żywym Herdr (`AGP-106`).

### Naprawiono
- Archiwizacja repozytorium zamyka jego przestrzeń Herdr: `src/archive_api.py` woła `workspace.close` zamiast nieistniejącej w Herdr 0.9.5 metody `workspace.destroy` (wcześniej Herdr odpowiadał `unknown variant` i przestrzeń zostawała otwarta) (`AGP-106`).
- Start zadania z `agy` w nowym drzewie zadania nie pokazuje okna zaufania folderu (dawny `AGP-116`): okno dawał `agy` 1.5.4, który podmieniał się sam w kontenerze; przypięty `agy` 1.5.9 bez samoaktualizacji honoruje plik sesji `--settings` z AGP-071 (logika AgentPulse bez zmian). Po przebudowie obrazu Właściciel raz usuwa ręcznie wpisy drzew zadań z `trustedWorkspaces` w `.apcfg/home/.gemini/antigravity-cli/settings.json` (`AGP-106`).

## Niewydane — 2026-11-16 (AGP-096, tylko podział plików frontendu; Core bez zmiany wersji)

### Zmieniono
- `web/terminal.html` (3651 → 551 linii) nie zawiera już wklejonego CSS ani JS: style przeniesione bez zmian treści do `web/terminal_drawer.css`, `terminal_decision_hub.css`, `terminal_tabs.css`, `terminal_actions.css` (dołączane bezpośrednio po `styles.css`, kaskada jak dotąd), a skrypt — bez opakowania IIFE, jako klasyczne skrypty `<script src>` bez `defer` / `async` — do 11 plików `web/terminal_*.js` (`xterm`, `connection`, `spaces`, `drawer`, `bottom_config`, `quick_actions`, `agents`, `pane_actions`, `decision_hub`, `questions`, `init`), każdy ≤ 400 linii. Wywołania startowe `loadTerminalUiConfigFromServer()` i `loadCustomQuickActions()` przeniesione do `terminal_init.js`, żeby uruchamiały się po załadowaniu wszystkich plików. Zachowanie Web Terminala bez zmian; po aktualizacji wymagane przeładowanie strony bez pamięci podręcznej (Ctrl+F5). Testy statyczne i kontraktowe czytają stronę razem z lokalnymi plikami (`tests/web_sources.py`), lista startowa bramki jakości straciła 11 pozycji `web/terminal.html::<anon>@1528…` (`AGP-096`).

## Niewydane — 2026-11-16 (AGP-119, tylko testy i obrazy; Core bez zmiany wersji)

### Dodano
- Mechanizm opcjonalnych profili obrazu `appliance` wybieranych przy budowie przez `APPLIANCE_PROFILES` (`docker/appliance.Dockerfile`, `docker/docker-compose.yml`, `docker/env.example`, `docker/README.md`) oraz pierwszy profil `gui-test` (`docker/profiles/gui-test.sh`: `libatomic1`, Playwright `1.65.2`, `greenlet==3.5.6`, Chromium Headless Shell `--only-shell` w `/ms-playwright`; zawsze w `docker/test.Dockerfile`, lista aktywnych profili w `ENV AGENTPULSE_PROFILES` i etykiecie `org.agentpulse.profiles`) (`AGP-119`, D-25).
- Decyzja architektoniczna `D-25` w `docs/decisions.md` dokumentująca składane profile obrazu `appliance`, profil `gui-test` oraz zasady uruchamiania/pomijania testów przeglądarkowych (`AGP-119`).
- Zestaw dymnych testów przeglądarkowych w `tests/browser/` (`test_browser_index.py`, `test_browser_terminal.py`, `conftest.py`, `tests/README.md`): uruchamianie GUI `web/index.html` oraz `web/terminal.html` w Chromium Headless Shell z weryfikacją braku błędów konsoli, obecności elementów kluczowych, danych z `/api/pulse` i przełączania zakładek; bezprofilowe środowiska pomijają zestaw z tokenem `AGP-119` (`AGP-119`).

## Niewydane — 2026-11-16 (AGP-103, tylko konfiguracja bramek; Core bez zmiany wersji)

### Zmieniono
- Bramka jakości kodu w `scripts/hooks/gates.conf` przełączona z trybu `warn` na `block` (`SET@@QUALITY_GATE@@block`, progi z normy `02_Areas/Code_Quality/` Second Brain): `commit-msg`, `pre-push` i `check-range.sh` zatrzymują (`✗`) nowy plik lub nową funkcję ponad próg blokady oraz istniejącą pozycję spoza listy startowej, która w zmianie przekracza próg blokady; pozycje z `scripts/hooks/quality-baseline.txt` nadal dają ostrzeżenie `⚠` bez zatrzymania. W trybie `block` dwa dodatkowe przypadki przechodzą z `⚠` na `✗`: push bez bazy zakresu (gałąź bez `<remote>/main` lub push po adresie URL) oraz brak Pythona ≥ 3.9. Znane ograniczenie hosta Windows (Git Bash): z powodu konwersji wzorca `--exclude` `(^|/)` przez powłokę nowy plik w `web/vendor/` ponad próg blokady jest odrzucany (`✗`) — biblioteki należy dołączać commitem w kontenerze Docker Appliance (naprawa zaplanowana w wydaniu standardu) (`AGP-103`).

## AgentPulse Core 0.24.1 — 2026-11-13 (AGP-052)

### Dodano
- Moduł `web/qa_pipeline.js` (`window.QaPipeline`, całość w IIFE, ładowany przed `app.js`, w `node` przez `module.exports`): jedno źródło etykiet, klas plakietek i akcji dla **każdego** stanu zadania z kontraktu; stan nieznany pulpitowi pokazuje się jako `❔ <STAN>` z „👁 Szczegóły”, nigdy jako „⏳ DO ZAPLANOWANIA” z „🧠 Zaplanuj płot” (ten przycisk tylko dla `NEED_FENCE`/`OPEN`) (`AGP-052`).
- Plakietki potoku ról: „🟣 W WERYFIKACJI QA (runda N/2)” i „🔴 ODRZUCONE PRZEZ QA (runda N/2)”, w rundzie 2 z dopiskiem „— eskalacja do Właściciela”; bez `verification_round` (dymek zmiany stanu) etykieta bez rundy (`AGP-052`).
- Stan nadzoru recenzenta z `qa_dispatch` jednym zdaniem pod plakietką i w oknie szczegółów (np. „recenzent pracuje”, „recenzent czeka na odpowiedź — Centrum Decyzji”, „ponowienie po HH:MM”, „wyczerpano próby (3/3): <błąd>”, „czeka na poprawkę wykonawcy”; brak wpisu ⇒ „recenzent nie został uruchomiony”) (`AGP-052`).
- Przycisk „🔍 Uruchom weryfikację QA” (`qa_dispatch` brak albo `cooldown`) i „🔁 Wznów weryfikację QA” (`exhausted`, `config_error`; `force: true` po potwierdzeniu z ostatnim błędem) na liście i w oknie szczegółów — `POST /api/tasks/{repo}/{ticket}/verify`, działa niezależnie od pauzy globalnej i trybu demona; po `202` przycisk zostaje zablokowany, dopóki puls nie pokaże pracy recenzenta, `409` pokazuje powód i komunikat serwera (`AGP-052`).
- Okno szczegółów dla `IN_VERIFICATION`/`QA_FAILED`: oś `wykonawca ➔ recenzent ➔ Odbiór` z zaznaczonym bieżącym etapem i komunikat etapu (w rundzie 1 po odrzuceniu: wykonawca poprawia i ponownie oznacza `Etap: implementacja-gotowa`); cichy puls odświeża w otwartym oknie tylko przycisk QA i stan nadzoru (`refreshModalQaPanel`), bez przebudowy okna i formularza Odbioru (`AGP-052`).
- Filtr „🟣 Weryfikacja QA” wybierający `IN_VERIFICATION` i `QA_FAILED` (`AGP-052`).

### Zmieniono
- Formularz Odbioru w oknie szczegółów jest dla `IN_VERIFICATION` i `QA_FAILED` ukryty i zablokowany jak dla `IN_PROGRESS` (wcześniej widoczny i edytowalny przy plakietce „DO ZAPLANOWANIA”) (`AGP-052`).
- Synchroniczne odświeżenie repozytorium w SQLite wydzielone do funkcji modułu `rescan_repo_into_db(repo_path, db_path)` w `src/server.py` (własne połączenie zamykane w `finally`, błąd ⇒ ostrzeżenie w logu i `False`); `_rescan_repo_now` korzysta z niej przy `db_path`, zachowanie AGP-064 bez zmian (`AGP-052`).

### Naprawiono
- Po werdykcie QA wiersz zadania nie oferuje już przez do 60 s „🔍 Uruchom weryfikację QA” (klik dawał `409 invalid_state`): `QASupervisor` woła słuchacza werdyktu (`set_verdict_listener`) po PASS/FAIL **przed** zmianą wpisu nadzoru, a `create_server` z `db_path` podpina odświeżenie SQLite, więc kolejny puls widzi `DO ODBIORU` albo `ODRZUCONE PRZEZ QA` bez czekania na `BackgroundScanner`; błąd słuchacza jest logowany i nie zmienia wyniku recenzji (`AGP-052`).
- Kontrakt `pulse-api` 1.26.1: zamknięte oba odstępstwa konsumenta AGP-052 (`repositories[].tasks[].status`, `repositories[].tasks[].qa_dispatch`) — `"deviations": []` (`AGP-052`).

## AgentPulse Core 0.24.0 — 2026-11-13 (AGP-092)

### Dodano
- Nadzór przekazania zadania wielorolowego recenzentowi QA (`QASupervisor`, `src/qa_supervisor.py`): po commicie wykonawcy `Etap: implementacja-gotowa` AgentPulse sam zleca recenzję w wątku roboczym i pilnuje jej do zapisu werdyktu — także w trybie `manual` (tryb blokuje już tylko start nowych ticketów z `FENCED`), bez blokowania cyklu demona, bez duplikatu recenzenta i z limitem 3 prób na rundę (cooldown 300 s, potem stan `exhausted` do ręcznego `force`) (`AGP-092`, D-16).
- Stan nadzoru w `.apcfg/qa_dispatch.json` (`src/qa_dispatch_state.py`, zapis atomowy): po restarcie kontenera żywy recenzent jest adoptowany po `pane_id` + `terminal_id` bez ponownego promptu; zakończony recenzent z werdyktem na ekranie jest domykany commitem (`AGP-092`).
- Pole `qa_dispatch` przy zadaniach z recenzentem w `GET /api/pulse` (stan, runda, próby, ostatni błąd, termin ponowienia); `updated_at` zmienia się tylko przy zmianie stanu, więc ETag nie jest unieważniany bez powodu (`AGP-092`).
- Flaga `auto_qa_handoff` (domyślnie `true`) w `daemon_control.json`, w `GET /api/daemon/status` i `GET/POST /api/daemon/control`; pauza globalna i `false` wstrzymują próby automatyczne, a `POST /verify` działa zawsze (`AGP-092`).
- `AgentChannel.get(pane_id)` i pole `AgentInfo.cwd`; `AgentCommandBuilder.with_agent_profile(rola)` (`claude --agent <rola>`) (`AGP-092`).
- Kontrakt `pulse-api` 1.26.0: `$defs/qa_dispatch`, `task_verify_accepted`, `task_verify_rejected`, `409 qa_in_progress` dla `cleanup-worktree`, nowe odstępstwo konsumenta `qa_dispatch` (zamyka je AGP-052) (`AGP-092`).

### Zmieniono
- `POST /api/tasks/{repo_id}/{ticket}/verify` zwraca `202` po przyjęciu próby do wykonania (zamiast synchronicznego `200` po całej recenzji); `409` z powodem `already_running`, `invalid_state`, `awaiting_fix`, `escalated` albo `exhausted`; opcjonalne `{"force": true}` zastępuje `timeout_s`. `cleanup-worktree` odpowiada `409 qa_in_progress`, gdy recenzja trwa (`AGP-092`).
- Recenzent otwierany jest w nowej karcie `<TICKET>-qa` w przestrzeni repozytorium (nie w karcie wykonawcy), jako `claude --agent <rola>` z profilem z worktree (tylko-do-odczytu, D-09), po `trust_task_dir`; zlecenie i czuwanie adresowane wyłącznie po `pane_id`. Recenzja nie jest przerywana limitem czasu — karta pracującego recenzenta zostaje, a kolejny cykl ją adoptuje (`AGP-092`).
- Werdykt to ostatnia linia `WERDYKT: PASS|FAIL` po ostatnim znaczniku `--- KONIEC ZLECENIA RECENZJI ---`; gdy znacznika nie widać na ekranie (`claude` zwija długi prompt do „[Pasted text …]”), szukana jest ostatnia taka linia w całym odczycie; brak linii daje `no_verdict` bez commita zamiast cichego `FAIL`. Gałąź zadania to `<typ>/<TICKET>[-…]` dla typów z konwencji gałęzi (inaczej `config_error`). Commit werdyktu tylko dla czystego worktree na gałęzi zadania i w tej samej rundzie `IN_VERIFICATION` (inaczej `config_error`) (`AGP-092`).
- Prompt recenzenta zawiera treść commitów gałęzi i statystykę diffu, diff jest obcinany do 40 000 znaków z adnotacją, a kryterium wyroczni ocenia dowody ze stopek zamiast „uruchom testy” (`AGP-092`).
- `QA_FAILED` w rundzie 1 nie uruchamia recenzenta (stan `awaiting_fix`), w rundzie 2 — `escalated` (`AGP-092`).
- Karty `<TICKET>` i `<TICKET>-qa` zajmują jeden slot limitu agentów; naprawa etykiet kart nie zmienia `<TICKET>-qa` na `<TICKET>`, a `find_worker_tab` nie myli karty wykonawcy z kartą recenzenta (`AGP-092`).

### Naprawiono
- Incydent AGP-090: zadanie wielorolowe w trybie `manual` wisiało po pracy wykonawcy bez recenzenta; zlecenie recenzji po etykiecie karty zawsze kończyło się `agent_not_found`, a polecenie recenzenta trafiało do karty wykonawcy (`AGP-092`).

### Usunięto
- `execute_qa_review`, `QAResult` i `$defs/task_verify_response` (zastąpione przez `ReviewRun` i nowe `$defs`) (`AGP-092`).

## Niewydane — 2026-11-13 (AGP-091, tylko testy; Core bez zmiany wersji)

### Dodano
- Strażnik sesji testów (`pytest_sessionstart` / `pytest_sessionfinish` w `tests/conftest.py`, moduł `tests/sb_guard.py`): migawka `git --no-optional-locks status --porcelain --untracked-files=all` prawdziwego Second Brain przed i po sesji; różnica ⇒ lista nowych/zmienionych ścieżek i kod wyjścia 1 z uwagą, że zmiany mogły pochodzić z innego procesu. Wyłącznik `AGENTPULSE_SB_GUARD=0`; brak Second Brain lub gita wyłącza strażnika jedną linią w logu; przy `pytest-xdist` działa tylko proces kontrolny (`AGP-091`).
- Testy `tests/test_sb_guard.py`: izolacja przy ustawionym `SECOND_BRAIN_DIR` i `AGENTPULSE_WORKSPACE_ROOT` (a, b), fixture autouse nie dodaje pozycji do `tmp_path` testu, `snapshot`/`diff` na tymczasowym repozytorium bez `index.lock` (c) oraz pełne sesje pytest w osobnym procesie (wyciek ⇒ kod 1, brak wycieku ⇒ kod 0) (`AGP-091`).

### Naprawiono
- Testy nie zapisują już do prawdziwego Second Brain w Docker Appliance: fixture autouse `_isolate_second_brain` (`tests/conftest.py`) bezwarunkowo kieruje `SECOND_BRAIN_DIR` na **utworzony** katalog `second-brain-isolated` w osobnym `tmp_path_factory.mktemp("sb-iso")`, nie w `tmp_path` testu (logika w `tests/sb_guard.py::isolate_second_brain`), więc resolver nie spada na `AGENTPULSE_WORKSPACE_ROOT/secound-brain` ani `/workspace/secound-brain` (`AGP-091`).
- Fixture `test_env` w `tests/test_archive_api.py` łata `archive_api.resolve_second_brain_dir` i ustawia `SECOND_BRAIN_DIR` na tymczasowy Second Brain; `test_restore_errors` nie dopisuje już `demo_repo` do prawdziwego `04_Archive/` i sprawdza, że wpis trafił do katalogu tymczasowego; lokalne łatki resolvera w czterech testach usunięte jako zbędne (`AGP-091`).

## AgentPulse Core 0.23.0 — 2026-11-11 (AGP-090)

### Dodano
- Współdzielony moduł konfiguracji interfejsu terminala `src/terminal_config.py` zarządzający trwałym plikiem `.apcfg/terminal_ui_config.json` z domyślnymi akcjami dolnego paska (`🌿 Git Graph`, `▶ pytest -q`, `🔍 git status`, `📝 git diff`, `🛑 Przerwij (Ctrl+C)`, `🔄 Restart Sesji`), walidacją typów, częściowymi aktualizacjami i atomowym zapisem (`AGP-090`).
- Nowe endpointy REST API `GET /api/terminal/config` oraz `POST /api/terminal/config` w `src/server.py` umożliwiające odczyt i zapis konfiguracji UI terminala z walidacją JSON i błędów HTTP 400 (`AGP-090`).
- Rozszerzenie maszynowego kontraktu REST API w `contracts/pulse-api.json` (wersja 1.25.0) oraz schematu `contracts/pulse-api.schema.json` o definicje `$defs/terminal_ui_config*` i specyfikację endpointów `/api/terminal/config` (`AGP-090`).
- Nową sekcję „Konfiguracja dodatkowa” w prawym wysuwanym panelu bocznym (`web/terminal.html`) zawierającą checkbox `Ukryj pasek Przestrzenie` (`#chk-hide-spaces-bar`) oraz przycisk `Opcje` (`#btn-open-bottom-buttons-modal`) otwierający modal konfiguracji przycisków stopki (`AGP-090`).
- Modal konfiguracji przycisków dolnego paska (`#bottom-buttons-modal`) w `web/terminal.html` umożliwiający dodawanie nowych przycisków z komendami, edycję etykiet i poleceń, zmianę kolejności (góra/dół), usuwanie oraz reset do wartości domyślnych (`AGP-090`).
- Pamięć podręczną `localStorage` (`agentpulse_terminal_ui_config`) w `web/terminal.html` synchronizowaną z backendem API, zapobiegającą mignięciu (FOUC) paska Przestrzeni podczas inicjalnego ładowania strony (`AGP-090`).
- Pokrycie testami jednostkowymi, integracyjnymi, statycznymi i kontraktowymi w `tests/test_terminal_config.py`, `tests/test_terminal_pty.py`, `tests/test_web_static.py` oraz `tests/contract/test_pulse_contract.py` (`AGP-090`).

### Naprawiono
- Dolne przyciski terminala są budowane przez `createElement` + `dataset` zamiast sklejania HTML, więc polecenie lub etykieta zawierające `"` albo `'` nie psują atrybutów `data-cmd`/`title` ani nie pozwalają wstrzyknąć znaczników; zapis `POST /api/terminal/config` przyjmuje wyłącznie `Content-Type: application/json` (inaczej HTTP 400 `invalid_terminal_config`) (`AGP-090`).
- Przycisk „Restart Sesji” w stopce wywołuje restart sesji PTY dokładnie raz (usunięty podwójny listener); przyciski stopki nie dostają już `id="btn-restart"`, rozpoznawane są po `data-kind` (`AGP-090`).
- Odczyt konfiguracji loguje pominięty niepoprawny przycisk (`logger.warning`), a błędy `localStorage` i restartu PTY w `web/terminal.html` trafiają do `console.warn` zamiast być połykane (`AGP-090`).
- Eliminacja ucinania dolnego wiersza terminala przy otwartym pasku Herdr Spaces lub zwinięciu przycisków do nowego wiersza poprzez elastyczny pasek stanu (`min-height: 40px; height: auto; flex-wrap: wrap`), `min-height: 0` dla kontenera terminala oraz throttlowany `ResizeObserver` z dedykowaną funkcją `refitTerminal()` (`AGP-090`).
- Eliminacja zniekształcania i zgniatania kart w wysuwanym prawym panelu bocznym terminala (`web/styles.css`) dzięki `flex-shrink: 0` na kartach (`details.drawer-collapsible`, `.decision-summary-card`) oraz włączeniu niezależnego przewijania pionowego zawartości panelu (`.drawer-content`) (`AGP-090`).

## AgentPulse Core 0.22.0 — 2026-11-11 (AGP-089)

### Dodano
- Wątkowo bezpieczny serwis rejestru postępu procedury odbioru `SignoffProgressTracker` w nowym module `src/signoff_progress.py` z automatycznym czasem życia TTL (60 s) oraz śledzeniem 6 etapów procedury signoff (`pre_check`, `worktree_commit`, `git_merge`, `herdr_cleanup`, `worktree_remove`, `second_brain_sync`) z dokładnymi pomiarami czasu trwania w milisekundach (`AGP-089`).
- Nowy endpoint REST API `GET /api/tasks/{repo_id}/{ticket}/signoff-progress` w `src/server.py` zwracający aktualny stan kroków, trwający etap, czasy trwania oraz ewentualne komunikaty błędów trwającej lub niedawno zakończonej procedury odbioru (`AGP-089`).
- Rozszerzenie maszynowego kontraktu REST API w `contracts/pulse-api.json` (wersja 1.24.0) oraz schematu `contracts/pulse-api.schema.json` o specyfikację endpointu `/signoff-progress` oraz definicję schematu `$defs/signoff_progress_response` (`AGP-089`).
- Dynamiczny stepper postępu w interfejsie graficznym modala odbioru (`web/index.html`, `web/styles.css`, `web/app.js`): dedykowany kontener `#signoff-progress-box` z nagłówkiem, licznikiem łącznego czasu `#signoff-total-time` oraz listą kroków `#signoff-stepper` prezentujący czytelne statusy (✔ ukończony z czasem trwania, ⏳ w toku z animacją obrotu i licznikiem, ○ oczekujący, ❌ błąd) odpytywany w pętli co ~400 ms (`AGP-089`).
- Dedykowane ostrzeżenie wizualne `#signoff-sb-warning` w oknie modala odbioru informujące człowieka o braku commita w repozytorium Second Brain (np. przy blokadzie `index.lock`) z instrukcją dalszego postępowania (`AGP-089`).
- Zestaw testów jednostkowych, integracyjnych i kontraktowych w `tests/test_signoff_progress.py`, `tests/test_server.py`, `tests/test_task_manager.py`, `tests/test_web_static.py` oraz `tests/contract/test_pulse_contract.py` weryfikujący cykl życia postępu, współbieżność wątkową, TTL cleanup, asynchroniczny skan, parzystość kontraktu i elementy DOM (`AGP-089`).

### Zmieniono
- Integracja w `src/task_manager.py`: procedura `signoff_task` rejestruje początek i zakończenie każdego z 6 kroków w trackerze postępu oraz zwraca `second_brain_committed: bool`, `step_durations_ms` i `steps` w wyniku operacji (`AGP-089`).
- Asynchroniczny ponowny skan repozytorium po odbiorze w `src/server.py`: przeniesienie wywołania `_rescan_repo_now` do asynchronicznego wątku tła (`threading.Thread`) po odesłaniu odpowiedzi HTTP 200, eliminujące zbędne 5–8 sekund oczekiwania przeglądarki na operacje `git log` i SQLite (`AGP-089`).

## AgentPulse Core 0.20.1 — 2026-11-10 (AGP-088)

### Dodano
- Dynamiczne przekazywanie roli recenzenta (`verifier_role`) w generatorze promptu `build_agent_prompt` w `src/prompts.py`: gdy zadanie posiada zadeklarowanego recenzenta (format wielorolowy D-09), w sekcji `5. Commit:` promptu po stopce `Mutacja:` dołączana jest obowiązkowa stopka `Etap: implementacja-gotowa` z instrukcją dla agenta wykonawczego, umożliwiająca maszynie stanów (`fence_parser.py`) automatyczne przejście zadania w stan weryfikacji QA (`AGP-088`).
- Nową migawkę promptu `tests/snapshots/prompts/agent_with_verifier.txt` oraz testy jednostkowe i regresyjne w `tests/test_prompts.py`, weryfikujące obecność stopki dla zadań wielorolowych oraz jej brak i pełną zgodność bajt w bajt dla zadań jednorolowych (`AGP-088`).

### Zmieniono
- Integracja w module `src/launcher.py`: funkcje `_launch_agent_locked()` oraz `_launch_reserved()` odczytują `verifier_role` z metadanych zadania (`task_data`) i przekazują parametr do `build_agent_prompt()` (`AGP-088`).

## AgentPulse Core 0.19.0 — 2026-11-10 (AGP-073)

### Dodano
- Pre-flight uprawnień worktree w `src/git_ops.py`: funkcja `check_worktree_permissions(worktree_path, repo_path)` sprawdzająca prawa zapisu (`os.W_OK`) do katalogu drzewa roboczego oraz skojarzonego katalogu `.git/worktrees/<wt>` w nadrzędnym repozytorium (`AGP-086`).
- Dedykowaną klasę wyjątku `WorktreePermissionError` dziedziczącą po `SignoffError` z kodem `reason="worktree_permission_denied"` oraz komendą naprawczą dla użytkownika kontenera (`docker exec -u 0 agentpulse-appliance chown -R agent:agent <ścieżka>`) (`AGP-086`).
- Idempotentną procedurę leczenia uprawnień `heal_worktrees_ownership` w fazie root `docker/entrypoint.sh`, każdorazowo korygującą pliki z UID 0 w katalogu `.worktrees/` do `1000:1000` niezależnie od wcześniejszej migracji ogólnej (`AGP-086`).
- Rozszerzenie schematu kontraktu `contracts/pulse-api.schema.json` i `contracts/pulse-api.json` o kod błędu `worktree_permission_denied` w schemacie `signoff_error_response` oraz dokumentację odpowiedzi HTTP 403 w endpointach odbioru (`AGP-086`).
- Ustawienia demona w interfejsie WWW (`web/app.js`, `web/styles.css`) pogrupowane według produktów (`.daemon-product-group`): wiersz produktu z przełącznikiem aktywności oraz limitem WIP (`max_concurrent_agents`), repozytoria składowe jako dzieci z przełącznikiem, trybem (`sequential` / `parallel`) oraz opcjonalnym limitem („—” = ograniczenie wyłącznie limitem WIP produktu), a repozytoria standalone w sekcji „Pozostałe repozytoria” zachowane w dotychczasowym formacie (`AGP-073`).
- Dwustopniowy wybór kontekstu w oknie modalnym „Nowy pomysł” (Quick Capture): selektor `Projekt` (`#planner-repo-select`) zasilany produktami z `/api/products` oraz samodzielnymi repozytoriami; selektor `Repozytorium` (`#planner-subrepo-select`) wyświetlany wyłącznie dla projektów wielorepozytoriowych z domyślną opcją „Cały projekt” (`wszystkie`) oraz listą repozytoriów z plakietkami domen; dla projektów jednorepozytoriowych i standalone selektor jest ukrywany (`AGP-073`).
- Zapis pomysłów Quick Capture w Second Brain bez migracji wstecznej: zapis z opcją „Cały projekt” trafia do `work/<produkt>/inbox/`, a dla konkretnego repozytorium do `work/<repo>/inbox/`; nagłówek markdownu zawiera metadane `- **Projekt:**` oraz `- **Repozytorium:**`; listowanie i odczyt łączą skrzynkę produktu i skrzynki komponentów z plakietką repozytorium i filtrowaniem po drugim selektorze (`AGP-073`).
- Odczyt skrzynek bez tworzenia katalogów na dysku (`get_ideas_dir(..., ensure_exists=False)` tworzy katalog `mkdir` wyłącznie przy fizycznym zapisie nowego pomysłu `save_idea`); autouse fixture `_isolate_second_brain` w `tests/conftest.py` chroni bazowy Second Brain przed tworzeniem pustych katalogów podczas testów (`AGP-073`).
- Synchronizacja statusu pomysłów wielorepozytoriowych (`list_ideas`, `mark_linked_ideas_completed`): automatyczne przejście pomysłu w stan `DONE` (`ZREALIZOWANY`) następuje dopiero po zamknięciu wszystkich powiązanych ticketów ze wszystkich repozytoriów składowych produktu (`AGP-073`).
- Generator promptu architekta `build_idea_prompt` w `src/prompts.py`: dla „Cały projekt” wstrzykuje ścieżki parasola Hub-and-Spoke oraz wszystkich repozytoriów komponentów, a dla konkretnego repozytorium wskazuje repozytorium docelowe; migawki promptów dla repozytoriów standalone pozostają identyczne bajt w bajt (`AGP-073`).
- Rozszerzenie kontraktu maszynowego `pulse-api` w `contracts/pulse-api.json`: endpointy `/api/ideas/{repo_id}` przyjmują identyfikator produktu lub repozytorium oraz opcjonalny parametr zapytania/ładunku `target_repo`, zwracając pola `project` i `repo` w odpowiedzi (`AGP-073`).
- Zestawy testów jednostkowych i statycznych w `tests/test_ideas.py`, `tests/test_prompts.py`, `tests/test_web_static.py`, `tests/test_server.py` oraz `tests/contract/` pokrywające kryteria wyroczni (a)–(i) (`AGP-073`).

### Zmieniono
- `ensure_worktree_usable` w `src/git_ops.py` integruje sprawdzenie uprawnień `check_worktree_permissions`, natychmiast zgłaszając `WorktreePermissionError` w przypadku braku praw zapisu (`AGP-086`).
- Defensywna obsługa błędów odbioru i uruchamiania agenta w `src/server.py`: przechwytywanie `WorktreePermissionError` oraz `PermissionError` i mapowanie ich na kontrolowaną odpowiedź HTTP 403 z polem `reason: "worktree_permission_denied"` zamiast nieobsłużonego błędu HTTP 500 (`AGP-086`).
- Niezawodny Recovery Mode w `src/task_manager.py`: weryfikacja obecności stopek commita odbioru na HEAD gałęzi roboczej; w przypadku wznowienia odbioru po błędzie commita w worktree treść płotu zadania `docs/tasks/<ticket>.md` oraz backlogu `docs/plans/backlog.md` jest trwale utrwalana i commitowana na gałęzi bazowej (`main`) przed zakończeniem procedury i usunięciem worktree (`AGP-086`).
- Zestawy testów jednostkowych, kontraktowych i konfiguracyjnych w `tests/test_git_ops.py`, `tests/test_task_manager.py`, `tests/test_server.py`, `tests/test_appliance_config.py` oraz `tests/contract/test_pulse_contract.py` pokrywające kryteria wyroczni (a)–(g) (`AGP-086`).

## AgentPulse Core 0.18.0 — 2026-11-10 (AGP-085)

### Dodano
- Wizualne narzędzie do rozwiązywania konfliktów scalania Git (Merge / Rebase Conflict Resolver) bezpośrednio w interfejsie WWW: nadrzędne okno modalne `#conflict-resolver-modal` uruchamiane nowym przyciskiem `🛠️ Rozwiąż konflikt w przeglądarce` (`#btn-open-conflict-resolver`) w ramce błędu odbioru `#signoff-conflict-box`, bez zamykania okna odbioru (`AGP-085`).
- Interaktywny moduł frontendu `web/conflict_resolver.js` (architektura zero-dependency, Vanilla JS wg D-01): dynamiczne zakładki skonfliktowanych plików ze wskaźnikami statusu `🔴` / `🟢`, wykrywanie w czasie rzeczywistym bloków `<<<<<<< HEAD` / `=======` / `>>>>>>>`, przyciski akcji masowej (`Akceptuj wszystkie HEAD`, `Akceptuj wszystkie przychodzące`), automatyczne przechodzenie do kolejnych nierozwiązanych plików, walidacja obecności markerów oraz skrót klawiszowy `Ctrl+S` / `Cmd+S` do atomowego zapisu (`AGP-085`).
- Stylowanie edytora i okna modalnego w `web/styles.css`: ciemny motyw spójny z AgentPulse, pełnoekranowy układ `96vw × 94vh`, edytor o stałej szerokości znaków (monospace) z paskiem narzędziowym i informacją o stanie zapisu (`AGP-085`).
- Dedykowany moduł backendu `src/conflict_api.py` oraz obsługa tras w `src/server.py` dla endpointów `/api/tasks/{repo_id}/{ticket}/conflicts/*`: inicjalizacja stanu kolizji w worktree (`POST .../prepare`), inspekcja pliku wraz ze strukturą bloków (`GET .../file`), atomowy zapis i automatyczny staging (`POST .../file`), zatwierdzenie i deterministyczna kontynuacja rebase (`POST .../continue`) z obsługą kolejnych fal konfliktów, oraz bezpieczne wycofanie rebase (`POST .../abort`) (`AGP-085`).
- Kontrakt maszynowy `pulse-api` 1.21.0: formalna specyfikacja endpointów `/conflicts/*` w `contracts/pulse-api.json` oraz powiązane schematy odpowiedzi `task_conflict_*` w `contracts/pulse-api.schema.json` (`AGP-085`).
- Płynny powrót do procedury odbioru: po udanym `continue` nakładka zamyka się, box konfliktu w modalu odbioru przekształca się w komunikat sukcesu z odblokowanym przyciskiem `Zatwierdź odbiór zadania` gotowym do bezkonfliktowego scalenia fast-forward (`AGP-085`).
- Zestawy testów jednostkowych i statycznych w `tests/test_conflict_api.py` oraz `tests/test_web_static.py` pokrywające kryteria wyroczni (a)–(j) (`AGP-085`).

## AgentPulse Core 0.17.0 — 2026-11-10 (AGP-072)

### Dodano
- Przestrzeń Herdr per produkt (D-12, AGP-068): `space_label_for_repo(repo)` zwraca identyfikator produktu z rejestru produktów `src/product_registry.py` dla repozytoriów należących do produktu (lub nazwę katalogu dla repozytoriów standalone); funkcja `product_for_label(label)` pobiera definicję produktu dla etykiety przestrzeni; katalog startowy przestrzeni produktu ustawiany na `<workspace>/<root>` dla layoutu `nested` oraz katalog workspace dla layoutu `flat` (`AGP-072`).
- Etykieta Terminala Gita zawiera nazwę repozytorium bazowego (`git·<repo>`), otwierana w przestrzeni produktu i ignorowana przez sprawdzanie workerów, układy i zamiatanie sierot (`AGP-072`).
- Rozpoznawanie repozytorium bazowego karty w przestrzeni produktu (`worker_repo` w `src/agent_limits.py`): analiza kafla worktree (`resolve_base_repo`), a bez kafla przeszukiwanie płotów zadań `docs/tasks/<TICKET>.md` w repozytoriach powiązanego produktu (`AGP-072`).
- Dwupoziomowe limity współbieżności agentów w konfiguracji demona `.apcfg/daemon_control.json`: sekcja `products.<produkt>` z polami `enabled` oraz `max_concurrent_agents` (WIP produktu); sekcja `repositories.<repo>` z opcjonalnym limitem (brak limitu repozytorium oznacza ograniczenie wyłącznie limitem WIP produktu); brak sekcji produktu oznacza zachowanie dotychczasowe (`AGP-072`).
- Jedna uniwersalna funkcja decyzyjna `can_start(repo) -> LimitDecision` w `src/agent_limits.py`, wyznaczająca dopuszczalność startu z podaniem poziomu blokady (`produkt` lub `repozytorium`), współdzielona przez launcher (HTTP 409 `agent_limit`), `_herdr_open_worker_locked`, `sync_active_worktrees_to_herdr` oraz pętlę demona (`TaskDaemon`); in-flight rezerwacje startów (`LAUNCH_SLOTS`, AGP-079) współdzielone na poziomie całego produktu (`AGP-072`).
- Zamiatanie pustych przestrzeni Herdr repozytoriów należących do produktu w cyklu demona (`_sweep_empty_product_repo_spaces`), bez ingerencji w przestrzeń `Supervisor` (`AGP-072`).
- Kontrakt `pulse-api` 1.20.0: obsługa sekcji `products` w `GET /api/daemon/status` oraz `POST /api/daemon/control`, z aktualizacją schematu w `contracts/pulse-api.schema.json` oraz zachowywaniem dotychczasowej konfiguracji `repositories` przy modyfikacji produktów (`AGP-072`).
- Zestawy testów jednostkowych i kontraktowych w `tests/test_herdr_spaces.py`, `tests/test_agent_limits.py`, `tests/test_server.py` oraz `tests/contract/test_pulse_contract.py` pokrywające kryteria wyroczni (a)–(j) (`AGP-072`).

## AgentPulse Core 0.16.0 — 2026-11-10 (AGP-070)

### Dodano
- Moduł `src/product_prompts.py` z funkcją `build_sprint_planning_prompt` generującą ustrukturyzowany prompt planowania kolejnego Sprintu dla Głównego Architekta i Planisty Second Brain (`.claude/agents/architect-planner.md`) w kontekście produktu: ścieżki bezwzględne parasola `01_Projects/<produkt>/` (`README.md`, `product.json`) oraz repozytoriów składowych (`docs/tasks/`, `docs/plans/backlog.md`, `contracts/`), aktualny stan aktywnego Sprintu (Goal, daty, postęp, niezamknięte pozycje), pozycje poza Sprintem, postęp Epików, stan kontraktów na stykach domen, ostrzeżenia rejestru, reguły Scrum (Story w `## Cel`, Given-When-Then w `## Wyrocznia`, płoty Just-in-Time na gałęzi `main`, pole `Wymaga`, zakaz zapisu statusów w manifeście, zakaz Odbioru, obustronny commit po zatwierdzeniu) oraz warunkowe odwołanie do `00_System/Product_Scrum_Procedure.md` (`AGP-070`).
- Funkcję `find_ticket_sprint_context` w `src/product_prompts.py` wyszukującą kontekst aktywnego Sprintu (Sprint, Sprint Goal, Epik) dla zadania na podstawie rejestru produktów (`AGP-070`).
- Sekcję „KONTEKST SPRINTU” (Sprint, Sprint Goal, Epik) w generatorze promptu agenta wykonawczego `build_agent_prompt` w `src/prompts.py` oraz integrację w `src/launcher.py` przy uruchamianiu zadań (`AGP-070`).
- Endpoint REST `GET /api/products/{id}/planning-prompt` w `src/product_api.py` zwracający wygenerowany prompt planowania Sprintu w formacie `{status: "ok", prompt: "..."}` z obsługą nagłówków ETag i 404 dla nieznanego produktu (`AGP-070`).
- Kontrakt maszynowy `pulse-api`: endpoint `GET /api/products/{id}/planning-prompt` w `contracts/pulse-api.json` oraz schemat `product_planning_prompt_response` w `contracts/pulse-api.schema.json` (`AGP-070`).
- Przycisk „📋 Prompt planowania Sprintu” w pasku `scrum-top-bar` tablicy Agile Scrum w `web/scrum_board.js` kopiujący prompt planowania do schowka systemowego (`navigator.clipboard`) z komunikatem zwrotnym (`AGP-070`).
- Nową migawkę promptu wykonawcy ze Sprintem `tests/snapshots/prompts/agent_with_sprint_context.txt` przy zachowaniu dotychczasowych migawek bajt w bajt (`AGP-070`).
- Testy jednostkowe, kontraktowe i statyczne weryfikujące kryteria wyroczni: obecność ścieżek bezwzględnych i manifestu w prompcie planowania, reguły Story/Given-When-Then/Just-in-Time/Wymaga/zakaz statusów i Odbioru, obecność sekcji Sprintu w prompcie wykonawcy tylko dla zadań ze Sprintu, endpoint HTTP 200/404 oraz obecność przycisku w JS (`AGP-070`).

## AgentPulse Core 0.15.0 — 2026-11-10 (AGP-069)

### Dodano
- Pasek zakładek głównych pod nagłówkiem pulpitu `web/index.html` z dwoma widokami: „🎯 Produkty & Scrum” oraz „🔧 Repozytoria & Infrastruktura”, z zapamiętywaniem aktywnego wyboru w `localStorage` (w `try/catch`) oraz domyślnym przełączaniem na widok repozytoriów, gdy lista produktów z `GET /api/products` jest pusta (`AGP-069`).
- Moduł `web/scrum_board.js` realizujący pełną logikę tablicy Agile Scrum: selektor produktu i Sprintu (domyślnie aktywny), baner Sprintu (Sprint Goal, daty trwania, postęp zamkniętych zadań z paskiem procentowym, wskaźniki parzystości kontraktów producent ↔ konsument `CLEAN` / `DRIFT` / `MISSING` oraz ostrzeżenia manifestu), filtry repozytoriów (plakietki domen), Epików, długu technicznego (`kind: maintenance` / `debt`) oraz mapy zależności Mermaid (`AGP-069`).
- Tablica 5 kolumn w widoku Scrum oparta wyłącznie na polu `column` z backendu (`BACKLOG`: Do zaplanowania, `READY`: Gotowe (płot), `IN_PROGRESS`: W realizacji, `REVIEW`: Do odbioru, `DONE`: Zamknięte) bez jakiegokolwiek mapowania statusów w JavaScript (GUI tylko do odczytu wg D-11) (`AGP-069`).
- Karty zadań z plakietkami domeny i repozytorium, identyfikatorem ticketa, tytułem, rolą agenta, Epikiem, znacznikami blokad `🔒`, strzałką `↗ <repo>` dla blokad z innego repozytorium (`blocked_by_repo`) oraz ostrzeżeniami zależności `⚠`, z obsługą otwierania istniejącego modalu zadania `openTaskModal` bez duplikowania logiki (`AGP-069`).
- Pasek postępu Epików (`done/total` z mikro-paskiem) oraz zwijana lista zadań poza Sprintem (`outside_sprint`) z akordeonem (`AGP-069`).
- Lokalny diagram Mermaid offline (`web/vendor/mermaid`) wizualizujący graf zależności zadań Sprintu bez odwołań do CDN (`AGP-069`).
- Grupowanie akordeonów repozytoriów w zakładce „🔧 Repozytoria & Infrastruktura” pod nagłówkami produktów, z repozytoriami spoza produktów zgrupowanymi w sekcji „Pozostałe” (`AGP-069`).
- Zestaw testów statycznych frontendu w `tests/test_web_static.py` pokrywający kryteria (a)–(g) wyroczni: obecność zakładek i brak CDN, odpytywanie tablicy przez `startVisiblePoll` wyłącznie przy aktywnej zakładce, sygnatura danych przed `innerHTML`, kolumny wyłącznie z pola `column` (kontrola mutacyjna), symbol `↗` dla cross-repo, wywołanie `openTaskModal` oraz zabezpieczenie `localStorage` w blokach `try/catch` (`AGP-069`).

## AgentPulse Core 0.14.0 — 2026-11-10 (AGP-068)

### Dodano
- Maszynowy kontrakt manifestu produktu D-11 `contracts/product-manifest.json` wraz ze schematem walidującym `contracts/product-manifest.schema.json` weryfikującym strukturę `01_Projects/<produkt>/product.json` w Second Brain, deklaracje repozytoriów, kontraktów, Epików i pozycji Sprintów z bezwzględnym odrzucaniem nieznanych pól i pól statusu (`additionalProperties: false`) (`AGP-068`).
- Moduł rejestru produktów `src/product_registry.py` wczytujący manifesty z Second Brain, walidujący ich strukturę bez zewnętrznych bibliotek (stdlib), rozwiązujący położenie repozytoriów (`flat` i `nested`) przez `find_repo` oraz generujący ostrzeżenia o brakujących repozytoriach, repozytoriach w katalogu root spoza manifestu, rozjazdach z `gates.conf`, zdublowanych kluczach oraz niespójnościach Sprintów; niepoprawne pliki dają obiekt produktu z `valid: false` bez wyjątku w serwerze (`AGP-068`).
- Moduł parzystości kontraktów maszynowych `src/contract_parity.py` obliczający sumy SHA-256 plików producenta i konsumenta oraz zwracający stany `CLEAN`, `DRIFT` i `MISSING` (`AGP-068`).
- Moduł `src/product_api.py` oraz obsługa tras w `src/server.py` dla endpointów `GET /api/products` i `GET /api/products/{id}`: obliczanie postępu aktywnego Sprintu i Epików z żywych statusów zadań i nakładki cross-repo (AGP-067), mapowanie statusu na kolumnę tablicy (`BACKLOG`, `READY`, `IN_PROGRESS`, `REVIEW`, `DONE`), wyznaczanie listy zadań spoza aktywnego Sprintu (`outside_sprint`), zwracanie kodu 404 dla nieznanego produktu oraz obsługa nagłówków `ETag` i odpowiedzi `304 Not Modified` (`AGP-068`).
- Weryfikacja zakresu aktywnego Sprintu w cyklu demona `src/daemon.py`: dla repozytoriów produktu posiadającego dokładnie jeden aktywny Sprint demon w trybie `auto` startuje wyłącznie pozycje tego Sprintu, a pominięte zadania `FENCED` rejestruje w liście `outside_sprint_skipped` statusu repozytorium demona; produkty bez aktywnego Sprintu oraz repozytoria spoza produktów zachowują dotychczasowe reguły startu (`AGP-068`).
- Kontrakt `pulse-api` 1.19.0: definicje endpointów `GET /api/products` i `GET /api/products/{id}` w `additional_endpoints`, pole `outside_sprint_skipped` w statusie demona oraz schematy odpowiedzi `products_list_response` i `product_detail_response` w `contracts/pulse-api.schema.json` (`AGP-068`).
- Zestawy testów jednostkowych i kontraktowych w `tests/contract/test_product_manifest_contract.py`, `tests/test_product_registry.py`, `tests/test_contract_parity.py`, `tests/test_product_api.py` oraz rozszerzenia w `tests/test_daemon.py`, `tests/test_server.py` i `tests/contract/test_pulse_contract.py` (`AGP-068`).

## AgentPulse Core 0.13.3 — 2026-11-09 (AGP-051)

### Dodano
- Trwały magazyn pytań agentów `QuestionStore` w nowym module `src/question_store.py` (standard Second Brain, SQLite WAL `PRAGMA journal_mode = WAL`, `busy_timeout = 5000`, `synchronous = NORMAL`, D-02, D-15): tabela `questions` przechowująca stan, treść pytania, wyjście `raw_output`, odpowiedzi Planisty i Człowieka oraz znaczniki czasu, wraz z protokołem strukturalnym `QuestionStoreProtocol` (DIP) (`AGP-043`).
- Zestaw testów jednostkowych `tests/test_question_store.py` weryfikujący operacje CRUD, retencję pytań po restarcie bazy na dysku, zachowanie trybu WAL i busy_timeout oraz współbieżność zapisu z wielu wątków (`AGP-043`).
- Moduł orkiestracji hand-offu Dev → QA `src/qa_handoff.py` (standard Second Brain, DIP przez porty `AgentChannel` i `QuestionStorePort`): funkcja `execute_qa_review(repo_path, task_data, agent_channel, timeout_s=180) -> QAResult` zarządzająca weryfikacją zadania przez niezależnego recenzenta w trybie tylko do odczytu (D-09, D-15).
- Funkcja `build_reviewer_prompt(task_fence: str, ticket: str, diff_text: str, role: str) -> str` w `src/prompts.py` generująca ustrukturyzowany prompt dla recenzenta: instrukcja trybu tylko do odczytu (zakaz modyfikacji kodu produkcyjnego), 4 kryteria weryfikacji (płot zadania, wyrocznia, próba mutacyjna, standardy architektoniczne Second Brain) oraz wymóg jednoznacznego werdyktu końcowego `WERDYKT: PASS` lub `WERDYKT: FAIL` z uzasadnieniem (`AGP-051`).
- Endpoint REST `POST /api/tasks/{repo_id}/{ticket}/verify` w `src/server.py` umożliwiający manualne lub zautomatyzowane wywołanie weryfikacji zadania z GUI lub skryptu, z walidacją ról, ochroną limitu rund i schematem odpowiedzi `task_verify_response` w kontrakcie `contracts/pulse-api.json` i `contracts/pulse-api.schema.json` (`AGP-051`).
- Integracja dyspozycji recenzenta QA w pętli `tick()` demona (`src/daemon.py`): automatyczne uruchamianie recenzenta dla zadań w stanie `IN_VERIFICATION` oraz `QA_FAILED` (gdy runda < 2) z poszanowaniem limitu agentów (`max_concurrent_agents`) w trybie sekwencyjnym i równoległym worktree (`AGP-051`).
- Zestaw testów jednostkowych i integracyjnych `tests/test_qa_handoff.py` pokrywających kryteria wyroczni: (a) werdykt PASS ➔ pusty commit ze stopkami `Etap: weryfikacja`, `Weryfikacja: PASS`, `Recenzent:` i przejście w stan `READY_FOR_REVIEW`, (b) werdykt FAIL ➔ commit i stan `QA_FAILED` z rundą 1, (c) podwójny FAIL ➔ runda 2 i blokada kolejnych prób startu QA z eskalacją do człowieka, (d) buforowanie pytań agenta przy stanie `blocked` w buforze pytań, (e) zamykanie karty `<TICKET>-qa` w Herdr, oraz kontrolę mutacyjną obalającą test przy braku commita (`AGP-051`).

### Zmieniono
- Adaptacja bufora `QuestionBuffer` (`src/question_buffer.py`) jako fasady synchronizującej stan w pamięci z trwałym magazynem `QuestionStore`: automatyczna inicjalizacja z bazy SQLite WAL (`.apcfg/agentpulse.db` w środowisku produkcyjnym, `:memory:` w testach jednostkowych), dwustronna trwałość dla operacji `add_or_update`, `claim_for_consultation`, `mark_resolved_by_planner`, `mark_escalated_to_human`, `mark_resolved_by_human` oraz `clear` (`AGP-043`).
- Integracja endpointów REST `GET /api/herdr/questions` i `POST /api/herdr/questions/answer` w `src/server.py` z bazą danych wskazaną w konfiguracji serwera (`self.db_path`), zapewniająca pełną retencję pytań i odpowiedzi po restarcie serwera lub kontenera Appliance (`AGP-043`).
- Testy integracyjne w `tests/test_question_buffer.py` oraz `tests/test_server.py` potwierdzające zachowanie stanu pytań po resecie pamięci bufora i restarcie serwera (`AGP-043`).
- Odcisk stanu repozytorium `RepoFingerprint` w `src/scan_cache.py`: uwzględnienie metadanych (`mtime_ns`, rozmiar) plików definicji agentów w `.claude/agents/*.md`, dzięki czemu modyfikacja lub dotknięcie profilu agenta natychmiast unieważnia pamięć skanu i odświeża `verifier_kind` (`AGP-051`).
- Pulpit TUI Zarządcy (`src/herder_tui.py`): dodano sekcje prezentujące zadania w trakcie weryfikacji (`IN_VERIFICATION`) oraz odrzucone przez QA (`QA_FAILED` z numerem rundy) na ekranie ANSI dashboardu (`AGP-051`).

## AgentPulse Core 0.13.2 — 2026-11-09 (AGP-083)

### Dodano
- Port orkiestracji agentów `AgentChannel` w nowym module `src/herdr_agents.py` (standard Second Brain, DIP przez `typing.Protocol`): metody `delegate(target, text, *, until, timeout_s)`, `await_state(target, *, until, timeout_s)`, `read(target, *, lines, source)`, `answer(target, keys)`, `list_agents() -> list[AgentInfo]` oraz niemutowalny `AgentResult` (`status`, `output`, `error`, `elapsed_s`) zwracający statusy błędów zamiast rzucania wyjątkami do wywołującego (`AGP-083`).
- Implementacja adaptera `HerdrAgentChannel` opartego o Herdr Socket API v22: wstrzykiwane `clock` i `sleep` dla deterministycznych testów bez upływu czasu rzeczywistego, normalizacja klawiszy w `answer` do małych liter (`down`, `enter`), mapowanie błędów gniazda na statusy (`agent_not_found` ⇒ `not_found`, `agent_not_ready` ⇒ `not_ready`, `agent_blocked` ⇒ `blocked`, `timeout` ⇒ `timeout`, pozostałe ⇒ `error`), reguła zakończenia zlecenia `delegate` dopiero po zaobserwowaniu zmiany stanu po zleceniu (przejście przez `working` lub zmiana `state_change_seq`/statusu; agent `idle` przed zleceniem nie kończy oczekiwania przedwcześnie), oraz obsługa planu zapasowego (`pane.read`, `pane.send_keys`, `pane.send_input`) (`AGP-083`).
- Cienkie metody `agent_*` w `HerdrClient` (`src/herdr_client.py`): `agent_list`, `agent_get`, `agent_prompt`, `agent_wait`, `agent_read`, `agent_send_keys`, wywołujące natywne metody gniazda Herdr v22 z parametrami ustalonymi w Kroku 0 (zgodnie ze schematem gniazda v22: `agent.list`, `agent.get` z `target`, `agent.prompt` z `target`, `text` i opcjonalnym obiektem `wait`, `agent.wait` z `target`, opcjonalnymi `until` i `timeout_ms`, `agent.read` z `target`, `source`, `lines`, `format`, `strip_ansi`, oraz `agent.send_keys` z `target` i `keys`) (`AGP-083`).
- Zestawy testów jednostkowych na atrapie gniazda: `tests/test_herdr_agents.py` (kryteria a–g wyroczni: poprawne zlecenie i odczyt wyniku, przejście w `blocked` z treścią pytania, brak wyjątku przy `timeout` i zgodność `elapsed_s`, mapowanie kodów błędów, normalizacja klawiszy, spełnienie protokołu `AgentChannel`, niewychodzenie ze stanu `idle` przed zmianą stanu) oraz `tests/test_herdr_client.py` (budowanie zapytań RPC metod `agent_*`) (`AGP-083`).

## AgentPulse Core 0.13.1 — 2026-11-09 (AGP-084)

### Naprawiono
- Odporność `_apply_launcher_cross_repo_overlay` na katalog główny systemu operacyjnego (`src/launcher.py`): lista kandydackich przestrzeni roboczych wyklucza katalog główny (`ws == ws.parent`), a `base.parent.parent` jest sprawdzane tylko dla struktur zagnieżdżonych (`base.parent != get_workspace_root()`). Zapobiega to przekazywaniu `/` do skanera przestrzeni przy starcie zadań w repozytoriach leżących bezpośrednio w `/workspace` (`AGP-084`).
- Defensywne skanowanie przestrzeni roboczej w `_scan_workspace` (`src/workspace_repos.py`): natychmiastowe pominięcie skanowania, gdy `root == root.parent`, oraz zabezpieczenie sprawdzania podkatalogów blokiem `try ... except OSError`, co zapobiega awarii serwera (`HTTP 500 Permission denied: '/root/.git'`) na katalogach o uprawnieniach administracyjnych (`700` dla roota w kontenerze) (`AGP-084`).

## AgentPulse Core 0.13.0 — 2026-11-09 (AGP-067)

### Dodano
- Czysty moduł `src/cross_repo_deps.py` (bez I/O) implementujący funkcję `resolve_cross_repo(tasks_by_repo)` oraz pomocnik `apply_cross_repo_overlay(tasks_by_repo)`. Wyznacza globalną nakładkę zależności między wszystkimi monitorowanymi repozytoriami: globalną mapę ticketów, blokady `blocked_by`, mapę blokad z obcych repozytoriów `blocked_by_repo` (`{ticket: repo}`), detekcję cykli przez granice repozytoriów `has_dependency_cycle` oraz ostrzeżenia `dependency_warnings` (nieznany ticket w monitorowanych repozytoriach lub niejednoznaczny ticket występujący w wielu repozytoriach) (`AGP-067`).
- Jedno źródło prawdy dla blokad między repozytoriami w trzech konsumentach: w `/api/pulse` (`src/server.py`), w cyklu orkiestracji demona (`src/daemon.py`) oraz przy uruchamianiu agenta przez launcher (`src/launcher.py`). Zmiana statusu na `CLOSED` w jednym repozytorium automatycznie odblokowuje zadania w innych repozytoriach bez unieważniania lokalnej pamięci skanu (`AGP-067`).
- Kontrakt `pulse-api` 1.18.0: pole zadania `blocked_by_repo` (obiekt `{ticket: nazwa_repozytorium}`, `{}` przy braku) w kontrakcie `contracts/pulse-api.json` oraz schemacie `contracts/pulse-api.schema.json` (`AGP-067`).
- Wizualizacja blokad między repozytoriami w GUI (`web/app.js`): odznaka blokady z innego repozytorium prezentowana jako `🔒 Wymaga: TICKET ↗ <repo>` z nazwą repozytorium w dymku na karcie zadania, w modalu szczegółów oraz w komunikatach blokady przycisków (`AGP-067`).
- Komunikat błędu blokady 409 w launcherze (`src/launcher.py`) podaje nazwę repozytorium blokującego (`AGP-067`).

## AgentPulse Core 0.12.0 — 2026-11-09 (AGP-082)

### Dodano
- Krok „0. PRE-FLIGHT PŁOTU (przed pierwszą zmianą pliku)” w sekcji `INSTRUKCJE ROLI I ZASADY:` promptu agenta wykonawczego (`build_agent_prompt` w `src/prompts.py`). Agent wykonawczy porównuje cały płot zadania z kodem gałęzi przed pierwszym diffem i zatrzymuje się bez zmian w plikach z pytaniem do Właściciela w przypadku wykrycia sprzeczności: (a) brak pliku w „Dozwolonych ścieżkach”, (b) zakaz w „Decyzjach…” sprzeczny z celem lub wyrocznią, (c) „Stan obecny” rozbieżny z kodem, (d) nieotwarte zadanie z „Wymaga”. Brak rozbieżności kwitowany jednym zdaniem „Pre-flight: płot spójny”. Zaktualizowano zdjęcia migawkowe `agent_with_paths` oraz `agent_without_paths` (`AGP-081`).
- Ostrzeżenia repozytorium `scan_warnings` wyliczane podczas skanu zadań (`src/scanner.py`) i zwracane w `GET /api/pulse`
  (`src/server.py`): wykrywanie braku pliku `docs/plans/backlog.md` przy obecnych płotach, płotów bez wpisu w backlogu oraz
  ticketów, które zniknęły z backlogu w trakcie działania procesu (ostrzeżenie trwa do przywrócenia wierszy lub restartu).
  Każde ostrzeżenie trafia do logu jako `WARNING` raz na zmianę treści (`AGP-082`).
- Wskaźnik ostrzeżenia ⚠ przy nazwie monitorowanego repozytorium w tabeli GUI z dymkiem zawierającym treść `scan_warnings`;
  pole włączone do sygnatury `renderRepositories` w `web/app.js` (`AGP-082`).
- Kontrakt `pulse-api` 1.17.0: pole `repositories[].scan_warnings` (typ `array` of `string`) w kontrakcie `contracts/pulse-api.json`
  oraz schemacie `contracts/pulse-api.schema.json` w sekcji `required` (`AGP-082`).

### Naprawiono
- Pełny odczyt i zapis wielowierszowej sekcji `## Odbiór` w płotach zadań (`src/fence_parser.py`): jeden kanoniczny parser
  używany przez skaner (`src/scanner.py`), `parse_task_file` i `write_task_signoff`. Sekcja zaczyna się nagłówkiem `^## Odbiór`
  i kończy przed kolejnym `^## ` lub na końcu pliku (komentarze HTML są usuwane przed analizą). Nowe pole to linia zaczynająca
  się od `- ` i jednego z czterech kluczy, a kolejne linie (w tym zagnieżdżone listy) są dołączane jako kontynuacja bez wiodącego
  wcięcia. Zadania z wielowierszowym odbiorem (np. SB-001, SB-016) są poprawnie rozpoznawane jako zamknięte także przy pustym
  lub uszkodzonym backlogu, a ich ponowny odbiór w worktree przechodzi ścieżką Recovery Mode (`AGP-082`).
- `write_task_signoff` zastępuje sekcję Odbiór w granicach wyznaczonych przez parser (od `^## Odbiór` do kolejnego `^## `
  lub EOF), eliminując pozostawianie osieroconych lub powielonych linii przy wielokrotnym zapisie (`AGP-082`).

## AgentPulse Core 0.11.0 — 2026-11-09 (AGP-055)

### Dodano
- Przycisk „♻️ Resetuj sesję Zarządcy” w Ustawieniach obok stanu przełączenia AI, z potwierdzeniem „Historia rozmowy
  z Zarządcą zostanie utracona”. Wywołuje `POST /api/herdr/supervisor/reset`: nowa karta `supervisor` w przestrzeni
  `Supervisor` z bieżącym CLI powstaje przed zamknięciem starej; karty workerów pracują dalej, więc reset nie czeka na
  ich zakończenie. Błąd Herdr ⇒ 503 z treścią w komunikacie (`AGP-055`).

### Zmieniono
- Zmiana effort lub trybu agenta w Ustawieniach restartuje Agenta Zarządcę tą samą bezpieczną ścieżką co zmiana
  narzędzia lub modelu (AGP-035): przy 0 kartach workerów od razu, inaczej `pending` (nowe starty dostają 409
  `ai_switch_pending`) i restart po zakończeniu workerów. Wcześniej nowe flagi zapisywały się w `agentpulse.json`, ale
  działający Zarządca zostawał na starych. Karty workerów nie są resetowane, a zmiana samego effort / trybu nie przełącza
  narzędzia. Zapis innych pól konfiguracji nie restartuje Zarządcy (`AGP-055`).
- `active` / `requested` w `GET /api/ai-switch` niosą też `effort` i `mode`; plik `.apcfg/ai_runtime.json` sprzed tej
  wersji (tylko narzędzie i model) uzupełnia brakujące pola z bieżącej konfiguracji, bez zbędnego restartu.
  Kontrakt `pulse-api` 1.17.0 (`AGP-055`).

### Naprawiono
- Karta `supervisor` nie zostaje gołą powłoką po nieudanym wznowieniu sesji przez Herdr (np. `claude --resume <id>` →
  „No conversation found”): bezczynna powłoka bez `agy` / `claude` dostaje polecenie startowe bieżącego CLI niezależnie
  od liczby linii na ekranie, raz na kafel w procesie, z logiem `INFO` „wznowienie sesji nie powiodło się — nowa sesja”.
  Kafel z działającym agentem nie dostaje polecenia (`AGP-055`).
- Sprzątanie osieroconych kafli (`cwd` w katalogu pytest / „(deleted)”) chroni kafle karty `supervisor` w przestrzeni
  `Supervisor` po etykiecie i przestaje chronić przypadkowy pierwszy kafel (`idx == 0` / `w1:p1`), który przy wielu
  przestrzeniach (AGP-061) mógł być dowolną kartą (`AGP-055`).

## AgentPulse Core 0.10.0 — 2026-11-09 (AGP-080)

### Dodano
- Okno szczegółów zadania „W realizacji”, którego karty nie ma wśród agentów `/api/terminal/agents`, ma przycisk
  „🔁 Uruchom agenta ponownie” z potwierdzeniem; start idzie tym samym `POST …/launch-agent` i z tymi samymi ustawieniami
  co „Realizuj zadanie”. Zadanie z działającym agentem (albo przy nieudanym odczycie listy agentów) przycisku nie ma (`AGP-080`).

### Zmieniono
- `/api/terminal/agents` nie zwraca kart zadań z samą bezczynną powłoką — to nie są agenci; kontrakt bez zmian (`AGP-080`).

### Naprawiono
- „Realizuj zadanie” jako pierwszy start po uruchomieniu kontenera (bez wcześniej otwartego terminala w przeglądarce)
  kończy się kartą z działającym agentem. Wcześniej pierwsza w procesie synchronizacja kart otwierała dla świeżego
  worktree startowanego zadania kartę „🟣 TERMINAL GITA — WORKER TASKA”, a start robił na niej tylko fokus — API zwracało
  200, zadanie było „W realizacji”, a w karcie nie działał agent (przypadek SB-016). Teraz synchronizacja pomija worktree
  zadania, które właśnie startuje (`sync_active_worktrees_to_herdr(skip_paths=…)` i oznaczenie startu w `herdr_open_worker`);
  karty innych worktree bez karty wracają po restarcie jak dotąd (AGP-066) (`AGP-080`).
- Karta zadania, w której na pierwszym planie jest tylko bezczynna powłoka (agent zakończony albo nieuruchomiony), nie
  uchodzi już za działającego agenta: ponowny start wysyła polecenie agenta do tej karty (bez drugiej karty) zamiast
  zwracać `already_running`. Karta z działającym `claude` / `agy`, z innym programem na pierwszym planie albo z nieznanym
  stanem procesów — tylko fokus i `already_running: true` jak dotąd. Worktree nie jest ruszany (`AGP-080`).

## AgentPulse Core 0.9.0 — 2026-11-09 (AGP-076)

### Dodano
- Rezerwacja miejsca w limicie „Max agentów” przy „Realizuj zadanie” i starcie z demona: start od razu zajmuje miejsce
  w limicie repozytorium bazowego (karty Herdr bez tego zadania + starty innych zadań w toku), zanim powstanie gałąź
  i worktree. Brak miejsca ⇒ natychmiast 409 `agent_limit` z treścią „limit 2/2, w tym 1 uruchamiane: …” zamiast
  mylącego 503 „Herdr nie utworzył karty” po zbędnej pracy gita. Rezerwacja jest zwalniana przy każdym wyniku (sukces,
  409, 503, wyjątek), a starsza niż 120 s przestaje się liczyć z `WARNING` (`AGP-079`).
- Pole `repositories[].agent_slots` w `/api/pulse` (`limit`, `used` — karty, `starting` — starty w toku; jedno zdjęcie
  Herdr na żądanie, Herdr niedostępny ⇒ `null`); kontrakt `pulse-api` 1.16.0 (`AGP-079`).
- GUI wyłącza przyciski „Realizuj zadanie” (lista i okno szczegółów) tylko w repozytorium z `used + starting >= limit`,
  z dymkiem tej samej treści co 409; inne repozytoria bez zmian, `null` niczego nie wyłącza (`AGP-079`).
- Baza SQLite jest pamięcią skanu, nie źródłem prawdy (D-14): po każdym cyklu skanera w tle i po wstępnym skanie
  wiersz repozytorium znika z `.apcfg/agentpulse.db` razem z zadaniami, stopkami i kontraktami (kaskada), gdy repozytorium
  nie jest monitorowane **i** jego ścieżka nie jest już repozytorium Git (brak katalogu albo brak `.git`, np. pozostałość
  `workspace` → `/workspace`). Każde usunięcie trafia do logu `INFO` z nazwą, ścieżką i `last_sync` (`AGP-076`).
- Bezpieczniki czyszczenia: pusta lista monitorowanych nic nie usuwa (`WARNING` „Pusta lista repozytoriów — pomijam
  czyszczenie bazy.”); wiersz spoza listy, którego ścieżka nadal jest repozytorium Git, zostaje (`WARNING` raz na proces);
  wiersz pasujący nazwą katalogu, „⛔ Nazwa projektu” albo ścieżką do monitorowanego repozytorium zostaje; nieustalony
  stan ścieżki (błąd dostępu) — wiersz zostaje. Repozytorium przywrócone na dysk wraca w następnym cyklu (`AGP-076`).

### Zmieniono
- Gałąź i worktree zadania (`prepare_worktree`, `prepare_branch`) powstają przez kolejkę git (`run_git_write`, odczyty
  `run_git_read`). Stała blokada `*.lock` innego procesu po wyczerpaniu ponowień ⇒ 409 `git_locked` przy starcie, bez
  częściowej gałęzi i worktree; blokada nigdy nie jest usuwana. Kontrakt: `git_locked` dopisany do powodów 409
  `launch-agent` (`AGP-079`).
- Demon nie tworzy już worktree przed launcherem (wcześniej powstawał przed jakimkolwiek sprawdzeniem limitu);
  `agent_limit` z launchera jest logowany jako `INFO`, a zadanie czeka do następnego cyklu (`AGP-079`).
- `GET /api/pulse` ukrywa od razu także repozytoria, których katalog istnieje, ale nie ma `.git` — jeszcze przed cyklem
  czyszczenia bazy; `summary` i `status` przeliczane jak w AGP-066 (`AGP-076`).

## AgentPulse Core 0.8.0 — 2026-11-09 (AGP-066)

### Dodano
- Moduł `src/workspace_repos.py` — jedno źródło listy monitorowanych repozytoriów, płaskich `<workspace>/<repo>`
  i zagnieżdżonych `<workspace>/<produkt>/<repo>` (np. `stacja/stacja_fw`), bez katalogów `.worktrees`. Lista jest liczona
  od nowa po wygaśnięciu krótkiej pamięci (5 s), więc żądania HTTP nie przeglądają dysku za każdym razem (`AGP-066`).
- Ostrzeżenia o tożsamości repozytorium (`workspace_warnings`, w logu `WARNING` raz na proces): dwa repozytoria o tej samej
  nazwie katalogu w różnych produktach oraz „⛔ Nazwa projektu” z `docs/PROJECT_PROFILE.md` różna od nazwy katalogu.
  Repozytoria o zdublowanej nazwie są nadal monitorowane; AgentPulse nie wybiera „właściwego” (`AGP-066`).

### Zmieniono
- Repozytorium dodane w trakcie pracy (np. `stacja/stacja_ui` dołożone w środku projektu) jest skanowane i widoczne
  w `/api/pulse` w następnym cyklu skanera w tle, a demon zadań przetwarza je w następnym cyklu — bez restartu serwera.
  Repozytorium usunięte z dysku przestaje być skanowane i znika z listy demona (`AGP-066`).
- Przestrzeń Herdr nazwana jak repozytorium zagnieżdżone (np. `stacja_fw`) wskazuje to repozytorium: karty zadań trafiają
  do właściwej przestrzeni, a limit „Max agentów” liczy je do tego repozytorium (`AGP-066`).
- Karta bez kafla w worktree jest przypisywana do repozytorium zagnieżdżonego po płocie
  `<produkt>/<repo>/docs/tasks/<TICKET>.md` (`AGP-066`).
- Po restarcie kontenera wracają także karty zadań z `<produkt>/.worktrees/<repo>-<TICKET>`, z dotychczasowym limitem
  per repozytorium (`AGP-066`).
- `resolve_target_repositories` deleguje do `workspace_repos.monitored_repos`; reguły i kolejność źródeł bez zmian
  (`--repos`, `repositories` tylko z `.git`, `--discover`, `discover_directories`, fallback — AGP-036) (`AGP-066`).

### Naprawiono
- Repozytorium usunięte z dysku znika z `GET /api/pulse` w następnym żądaniu: odpowiedź pomija repozytoria, których
  `path` nie jest już katalogiem, a `summary` (`total_repositories`, `clean_repositories`, `missing_oracles`,
  `open_deviations`) i `status` są przeliczane z pozostałych. Wiersz w SQLite zostaje (klucz `repositories.name`
  i kontrakt `pulse-api` bez zmian); po przywróceniu katalogu repozytorium wraca (`AGP-066`).

## AgentPulse Core 0.7.2 — 2026-11-09 (AGP-056)

### Naprawiono
- Wyłączony przycisk `.btn` wygląda na wyłączony: szare tło i tekst, bez cienia, kursor `not-allowed`, bez zmiany tła
  przy najechaniu (jedna reguła `.btn:disabled` w `web/styles.css`, także dla `.btn-success`). Dotąd „Zapisz odbiór
  i zamknij zadanie” zablokowany brakiem tożsamości gita wyglądał na aktywny (zielony, z cieniem). Przyciski w trakcie
  startu („Uruchamianie…”, `aria-busy`) zachowują dotychczasowy wygląd i kursor `progress` (`AGP-056`).
- Po odpowiedzi serwera (konflikt, błąd, koniec wysyłania) „Zapisz odbiór” wraca do stanu z blokady tożsamości zamiast
  zawsze aktywnego; odpowiedź `git_identity_missing` zostawia przycisk wyłączony z treścią serwera w dymku do ponownego
  otwarcia okna (`AGP-056`).

## AgentPulse Core 0.7.1 — 2026-11-09 (AGP-056)

### Zmieniono
- Wskazówka przy braku tożsamości gita (komunikat `rebase_failed`, błąd odbioru w GUI, blokada „Zapisz odbiór”)
  brzmi teraz „Ustaw nazwę i e-mail do commitów w Ustawieniach → Git / Tożsamość.” — zgodnie z etykietą
  „Nazwa do commitów” i nazwą zakładki (`AGP-056`).

## AgentPulse Core 0.7.0 / pulse-api 1.15.0 — 2026-11-09 (AGP-056, poprawka po pomiarze Właściciela)

### Dodano
- Zakładka „🪪 Git / Tożsamość” w Ustawieniach: pola „Nazwa do commitów” (przykład „Jan Kowalski”) i „E-mail do
  commitów” („jan.kowalski@example.com”), ostrzeżenie o braku tożsamości oraz osobno tożsamość działająca teraz
  w gicie (`git config --global`) i zapisana w `agentpulse.json`. Przy polach: „Puste pole = bez zmian” (`AGP-056`).
- `POST /api/config` po poprawnym zapisie od razu ustawia `git config --global user.name` / `user.email` — bez
  restartu kontenera. Reguła jak w `docker/entrypoint.sh`: tylko niepusta wartość i tylko przy różnicy; pusta
  wartość nie usuwa tożsamości. Odpowiedź niesie `git_identity`, `git_identity_applied` i `git_identity_warning`;
  błąd `git config` nie cofa zapisu pliku, tylko zwraca ostrzeżenie z treścią gita (kontrakt `pulse-api` 1.15.0) (`AGP-056`).
- Powód `git_identity_missing` w `signoff_error_response`: odbiór sprawdza tożsamość w repozytorium zadania
  (`git var GIT_AUTHOR_IDENT` / `GIT_COMMITTER_IDENT`, ta sama reguła co `commit` i `rebase`) przed pierwszą operacją
  git i bez tożsamości kończy się bez żadnej zmiany w repozytorium i worktree. `rebase_failed` zostaje dla innych
  przyczyn, np. nieśledzonego pliku w worktree, który nadpisałby rebase (`AGP-056`).
- Okno odbioru bez `user.name` / `user.email`: ostrzeżenie z przyciskiem „Otwórz Ustawienia → Git / Tożsamość”
  i wyłączony „Zapisz odbiór” z powodem w dymku (`AGP-056`).

### Zmieniono
- Pola tożsamości przeniesione z zakładki „⚙️ Agenci i Narzędzia”; zapis „Agentów i Narzędzi” nie wysyła już
  `git_user_name` / `git_user_email`. Etykieta „Imię do commitów” → „Nazwa do commitów”, bez zdania o restarcie (`AGP-056`).

### Naprawiono
- „Zapisz odbiór” z pustym polem odbioru nie dawał żadnej informacji, a `POST …/signoff` nie wychodził z przeglądarki:
  natywna walidacja `required` na polach blokowała zdarzenie `submit`, więc handler z komunikatem „Wszystkie 4 pola
  odbioru są wymagane” nigdy się nie uruchamiał. Formularz ma teraz `novalidate`, a handler pokazuje widoczny
  komunikat z listą pustych pól i ustawia kursor na pierwszym z nich (`AGP-056`).

## AgentPulse Core 0.6.0 / pulse-api 1.14.0 — 2026-11-09 (AGP-056)

### Dodano
- Moduł `src/git_runner.py` — jedno miejsce uruchamiania gita dla skanera i odbioru. Odczyty (`run_git_read`) mają
  `GIT_OPTIONAL_LOCKS=0`, więc `git status` skanera nie odświeża indeksu i nie bierze `.git/index.lock`. Zapisy
  (`run_git_write`) idą jedną kolejką na repozytorium w procesie AgentPulse (worktree dzielą kolejkę z repozytorium
  głównym) i przy blokadzie innego procesu (`Unable to create '….lock'`) są ponawiane: 5 prób, odstępy 0,25 / 0,5 / 1 / 2 s
  (łącznie 3,75 s). AgentPulse nigdy nie usuwa `index.lock` (`AGP-056`).
- Powody `rebase_failed` i `git_locked` w `signoff_error_response` (kontrakt `pulse-api` 1.14.0) (`AGP-056`).
- Pola „Imię do commitów” i „E-mail do commitów” w Ustawieniach (klucze `git_user_name` / `git_user_email`
  w `agentpulse.json`, zapis przez `POST /api/config`, walidacja: tekst ≤ 200 znaków bez znaków sterujących, e-mail
  z `@`). Dymek: wartości ustawia kontener przy starcie (`docker/entrypoint.sh`, AGP-038), więc zmiana działa po
  restarcie kontenera (`AGP-056`).
- `GET /api/config` zwraca pole `git_identity` (tylko do odczytu, poza `config`) z bieżącym
  `git config --global user.name/user.email` procesu; gdy którejś wartości brak, Ustawienia pokazują ostrzeżenie
  „Brak tożsamości gita (…) — odbiór zadania nie utworzy commita” (`AGP-056`).

### Zmieniono
- Odbiór (`signoff_task`: checkout, rebase, `merge --ff-only`, commit odbioru, sprzątanie worktree i gałęzi),
  `rebase_onto_base` oraz commit synchronizacji Second Brain idą przez `run_git_write`; odbiór przy chwilowym
  `index.lock` (skaner, demon, VS Code na hoście) kończy się sukcesem po ponowieniu. Po wyczerpaniu prób błąd
  `git_locked` z treścią gita, a GUI: „Repozytorium zajęte przez inny proces git — spróbuj ponownie za chwilę” (`AGP-056`).
- Wszystkie czytające wywołania gita w `src/scanner.py` i `src/scan_cache.py` idą przez `run_git_read` (`AGP-056`).
- Pozostałe wywołania gita (start zadania, worktree przy starcie, wycofanie startu) bez zmian — przechodzą w AGP-054 (`AGP-056`).

### Naprawiono
- Rebase zatrzymany bez skonfliktowanych plików (np. brak `user.name` / `user.email` — `Committer identity unknown`)
  nie jest już zgłaszany jako „konflikt w plikach (plikach kodu)”: `rebase --abort` i `SignoffError` z powodem
  `rebase_failed` i treścią gita, przy braku tożsamości z dopiskiem „Ustaw imię i e-mail do commitów w Ustawieniach.”.
  Rebase, który nie wystartował (błąd gita bez trwającego rebase), też daje `rebase_failed` zamiast cichego sukcesu.
  Prawdziwy konflikt w pliku kodu nadal daje `RebaseConflictError` z listą plików (`AGP-056`).
- GUI pokazuje ramkę „konflikt Git” wyłącznie przy `is_conflict` i niepustej liście `conflicted_files`; zastępcza
  pozycja „docs/CHANGELOG.md (lub pliki kodu)” usunięta (`AGP-056`).

## AgentPulse Core 0.5.0 / pulse-api 1.13.0 — 2026-11-08 (AGP-074)

### Dodano
- Pole `execution_mode` (`worktree` | `sequential`) każdego repozytorium w `GET /api/pulse` (kontrakt `pulse-api` 1.13.0).
  Wartość pochodzi z tej samej reguły co limit „Max agentów” (`effective_repo_config`, brak wpisu w
  `.apcfg/daemon_control.json` ⇒ `sequential`); ETag liczy się z treści, więc zmiana trybu odświeża GUI (`AGP-074`).
- Powód 409 `path_conflict` w odpowiedzi `POST …/launch-agent` i etykieta „kolizja ścieżek” w komunikacie GUI (`AGP-074`).

### Zmieniono
- Repozytorium w trybie `sequential`: „Realizuj zadanie” dla zadania, które zmienia te same pliki co zadanie w trakcie,
  jest odrzucane (`TaskBlockedError(reason="path_conflict")`, HTTP 409) przed utworzeniem gałęzi, worktree i karty Herdr.
  Komunikat wymienia kolidujące zadania. W GUI przycisk jest wyłączony na liście i w oknie szczegółów, a dymek brzmi
  „Tryb sekwencyjny: zadanie zmienia te same pliki co <T> (w trakcie). Start po zakończeniu <T>.” (`AGP-074`).
- Repozytorium w trybie `worktree`: serwer bez zmian (ostrzeżenie w logu i start, reguła AGP-025), ale kliknięcie
  „Realizuj zadanie” przy kolizji najpierw pyta: „<TICKET> zmienia te same pliki co <T> (w trakcie). Konflikt wyjdzie
  przy scalaniu. Uruchomić mimo to?”. „Anuluj” nie wysyła żądania ani nie przełącza przycisku w stan „busy”. Zadanie bez
  kolizji startuje bez pytania (`AGP-074`).
- Pigułka „⚠️ Kolizja” na liście i w oknie szczegółów powstaje jedną funkcją, z dymkiem zależnym od trybu:
  `worktree` — „Te same pliki co zadanie w trakcie — start możliwy w osobnym worktree, konflikt przy scalaniu.”,
  `sequential` — „Te same pliki co zadanie w trakcie — start zablokowany do jego zakończenia.” (`AGP-074`).
- Demon bez zmian: nadal pomija zadania z kolizją (`AGP-074`).

## AgentPulse Core 0.4.0 / pulse-api 1.12.0 — 2026-11-08 (AGP-071)

### Dodano
- „Realizuj zadanie” i demon w trybie `auto` uruchamiają `agy` w nowym worktree zadania bez pytania „Do you trust
  the contents of this project?”. Przy starcie powstaje plik ustawień sesji
  `.apcfg/agent_trust/agy/<repo>-<TICKET>.json` = `{"trustedWorkspaces": ["<worktree>"]}` (zapis atomowy), a polecenie
  dostaje `agy --settings <plik>` (bez JSON-a w linii poleceń, ścieżka ze spacją lub cudzysłowem jest odrzucana).
  Plik powstaje tylko dla worktree zadania w `.worktrees/`, zwróconego przez `resolve_task_worktree`, gdy korzeń
  repozytorium jest zaufany w zapisanych ustawieniach `agy` (`src/agy_trust.py`) (`AGP-071`).
- Fasada `src/agent_trust.py` (`trust_task_dir`, `release_task_dir`, `sweep_orphans`) dla `claude` i `agy`; `launcher`,
  `task_manager` i `daemon` wołają tylko ją. Plik sesji `agy` jest usuwany przy odbiorze, sprzątaniu worktree
  i wycofaniu startu (AGP-034), a cykl sierot demona zamiata pliki sesji bez istniejącego worktree (D-10) (`AGP-071`).
- Pole `trust_warning` (string | null) w odpowiedzi `POST …/launch-agent` (kontrakt `pulse-api` 1.12.0): gdy korzeń
  repozytorium nie jest zaufany w `agy` albo `claude` (także w trybie `sequential` na korzeniu) lub katalog nie jest
  worktree zadania, start nie jest blokowany, log ma poziom `WARNING`, a GUI pokazuje dymek ostrzeżenia, np.
  „Korzeń /workspace/stacja/stacja_fw nie jest zaufany w agy — agent zapyta o zaufanie folderu. Zaufaj repozytorium raz,
  uruchamiając agy w jego katalogu.” (`AGP-071`).

### Zmieniono
- `claude`: niezaufany korzeń przy starcie zadania loguje `WARNING` zamiast `INFO` i daje `trust_warning`; mechanizm
  `hasTrustDialogAccepted` z AGP-039 bez zmian (`AGP-071`).
- AgentPulse nigdy nie zapisuje trwałego `$HOME/.gemini/antigravity-cli/settings.json` (`AGP-071`).

### Pomiar (krok 0, Docker Appliance, 2026-11-08)
- Wersja: `agy` 1.5.2.
- `agy` bez `--settings` w nowym `/workspace/.worktrees/<katalog>` pyta o zaufanie; z `--settings <plik>`
  `{"trustedWorkspaces": ["<nowy katalog>"]}` startuje od razu bez pytania.
- `settings.json` po wszystkich sesjach pomiarowych niezmieniony (ta sama suma SHA-256).
- Lista z sesji **zastępuje** zapisaną: `/workspace/AgentPulse` (zaufany w `settings.json`) pyta o zaufanie, gdy sesja
  podaje tylko inną ścieżkę. Pozostałe klucze `settings.json` (np. `agentMode`) działają dalej.
- Semantyka wpisów: wyłącznie dokładna ścieżka. `/workspace/*` nie obejmuje `/workspace/<katalog>` ani
  `/workspace/.<katalog>`, `/workspace/x/*` nie obejmuje `/workspace/x/sub`, a zaufany `/workspace/AgentPulse` nie obejmuje
  `/workspace/AgentPulse/src`. Zaufanie korzenia sprawdzane jest więc dokładnym porównaniem ścieżki.
- Polecenie z `build_worker_cli_command` (`agy --mode accept-edits --settings <plik>`) uruchomione w kafelku tmux
  w nowym katalogu startuje bez pytania. Nie uruchomiono w prawdziwej karcie Herdr ani pełnego „Realizuj zadanie” /
  demona `auto` z GUI — to zostaje do pomiaru Właściciela.

## Niewydane — 2026-11-08 (AGP-065)

### Dodano
- Renderowanie Markdownu w pełnoekranowym oknie podglądu zadania `#task-preview-modal` i w Skrzynce Pomysłów: obsługa GitHub Flavored Markdown (GFM), tabel, bloków kodu, alertów GFM (`[!NOTE]`, `[!TIP]`, `[!IMPORTANT]`, `[!WARNING]`, `[!CAUTION]`) oraz diagramów Mermaid (`web/markdown_preview.js`) bez zewnętrznych zależności sieciowych (D-01) z użyciem lokalnych bibliotek w `web/vendor/` (`marked.min.js`, `purify.min.js`, `mermaid.min.js`) i obowiązkową sanityzacją `DOMPurify.sanitize` (`AGP-065`).
- Bezpieczny endpoint obrazów i zasobów zadań `GET /api/tasks/{repo_id}/assets?path=...` (`src/task_assets.py`, `src/server.py`) serwujący wyłącznie bezpieczne formaty graficzne (`.png`, `.jpg`, `.jpeg`, `.gif`, `.webp`, `.svg`) z katalogu repozytorium oraz ze skrzynki Second Brain (`secound-brain`/`second-brain`/`sb`), z ochroną przed path traversal (`403`), wymuszeniem nagłówków `Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'` oraz `X-Content-Type-Options: nosniff` (`AGP-065`).
- Domyślny tryb sformatowanego Markdownu w pełnoekranowym oknie podglądu zadania `#task-preview-modal` z natychmiastowym przełącznikiem do widoku surowego `.md` (`btn-task-preview-rendered` / `btn-task-preview-raw`) (`AGP-065`).
- Pełnoszerokościowy układ okna Skrzynki Pomysłów Quick Capture `#planner-modal` (`96vw × 92vh`) z dominującym polem opisu `#planner-feature-desc` (`flex: 1`), przełącznikiem edycji i podglądu na żywo (`setIdeaDescMode`), dedykowanym widokiem szczegółów pomysłu `#idea-view-container` oraz niezależnymi suwakami bez ucinania treści (`AGP-065`).
- Kanoniczne parsowanie statusów pomysłów (`src/ideas.py`) z priorytetem `DONE > PLANNED > NEW`, izolacją metadanych nagłówka przed pierwszym `## ` od treści opisu i sekcji `## Analiza Planisty`, automatyczną synchronizacją ze statusem zadań w `list_ideas` oraz natychmiastowym zamykaniem zrealizowanych pomysłów po `signoff_task` (`src/task_manager.py`) (`AGP-065`).
- Endpoint aktualizacji statusu pomysłu `POST /api/ideas/{repo_id}/{idea_id}/status` oraz szybkie akcje `✓ Zrealizuj` (dla nowych i zaplanowanych) i `↩️ Przywróć` (dla zrealizowanych) na liście pomysłów w GUI wraz z dynamicznymi licznikami kategorii na pasku filtrów (`AGP-065`).

## Niewydane — 2026-11-08 (AGP-064)

### Dodano
- Cykliczne, „ciche” odświeżanie listy zadań co 3 s (`PULSE_POLL_MS`) przez `startVisiblePoll` — tylko przy
  widocznej karcie, bez znaczka „Pobieranie...”, bez blokady przycisku „Odśwież” i bez dymków przy błędzie sieci
  (stan „Błąd połączenia” jak wcześniej). Pierwszy puls po załadowaniu strony idzie tą samą drogą — strona wysyła
  przy starcie jedno żądanie `/api/pulse` zamiast dwóch (`AGP-064`).
- `GET /api/pulse` zwraca nagłówki `ETag` (SHA-256 treści bez pola `timestamp`, które zmienia się co sekundę)
  i `Cache-Control: no-cache` oraz obsługuje `If-None-Match`: przy niezmienionych danych odpowiada `304` bez treści,
  a pulpit niczego nie przebudowuje. Treść odpowiedzi 200 i kontrakt `contracts/pulse-api.json` bez zmian.
  Uwaga: `last_sync` repozytorium zmienia się przy każdym skanie demona, więc `200` przychodzi co najmniej raz
  na cykl demona (`AGP-064`).
- Dymek „<TICKET>: gotowe do odbioru”, gdy zadanie przejdzie w `READY_FOR_REVIEW` — jeden na przejście, bez
  powtórzeń w kolejnych cyklach i bez dymków przy pierwszym załadowaniu strony (`AGP-064`).
- Otwarte okno szczegółów zadania nie jest przebudowywane przez automatyczne odświeżenie: pola formularza Odbioru,
  fokus i przewinięcie zostają. Gdy status zadania z otwartym oknem się zmieni, okno pokazuje tylko informację
  „Status zmienił się na …” (`AGP-064`).

### Naprawiono
- Pulpit sam pokazuje aktualne stany zadań bez klikania „Odśwież”: po „Realizuj zadanie” karta przechodzi
  w „🔵 W REALIZACJI”, po zakończeniu pracy agenta w „🟡 DO ODBIORU”, po odbiorze w „✓ ZAMKNIĘTE”, a nowy płot
  pojawia się na liście. Zmiany wykryte przez demona docierają w ≤ interwał demona (5 s) + 3 s (`AGP-064`).
- `POST .../launch-agent` (także `already_running`), `POST .../signoff` i `POST .../cleanup-worktree` odświeżają
  stan repozytorium w SQLite synchronicznie, zanim odpowiedzą 200, więc pierwszy `GET /api/pulse` po akcji nie zwraca
  już starego statusu. Błąd tego skanu nie cofa akcji: jest logowany, a odpowiedź ma pole `rescan_ok: false`
  (przy sukcesie `true`). Ścieżki 409/503 startu agenta skanu nie wykonują. Odbiór nie zleca już skanu w wątku tła
  (zastępuje zachowanie z `AGP-057`) (`AGP-064`).
- Po udanym „Realizuj zadanie” przycisk nie wraca do „🚀 Realizuj zadanie”, tylko pokazuje wyłączony
  „✓ Uruchomiono — odświeżam status…” do pierwszego pulsu ze statusem innym niż `FENCED`. Gdy status nie zmieni się
  w ciągu 15 s, przycisk wraca do stanu z ostatniego pulsu i pojawia się dymek ostrzeżenia „Agent uruchomiony,
  ale status karty się nie odświeżył — kliknij Odśwież”. Błąd startu przywraca przycisk od razu, jak wcześniej (`AGP-064`).

## Niewydane — 2026-11-08 (AGP-063)

### Dodano
- Moduł `src/task_dependencies.py` (`parse_dependencies(text, own_ticket=None) -> DependencyParse` z polami
  `tickets` i `warnings`); `scanner.extract_task_dependencies()` jest nakładką zwracającą `tickets` (`AGP-063`).
- Ostrzeżenia pola „Wymaga” w nowym polu zadania `dependency_warnings` (kontrakt `pulse-api` 1.10.0, schemat
  i przykład): „pominięto identyfikatory w objaśnieniu: …”, „pole Wymaga wskazuje samo zadanie”, „nie znaleziono
  KLUCZ-NNN w tym repozytorium”. Zależność spoza zadań repozytorium (płoty + backlog) nadal blokuje zadanie —
  ostrzeżenie pokazuje powód. Pole zwracają skan zadań, szczegóły zadania (`GET /api/tasks/{repo_id}/{ticket}`)
  oraz `GET /api/pulse` (dokładane z pamięci skanu przez `PIPELINE_TASK_FIELDS` w `src/server.py`) (`AGP-063`).
- Znaczek `⚠` z podpowiedzią listującą ostrzeżenia przy „Wymaga” na karcie zadania i w oknie szczegółów
  (`web/app.js`, klasa `.dep-warning` w `web/styles.css`) (`AGP-063`).

### Zmieniono
- Prompt planera (Warstwa 3) podaje regułę kanonu dla pola „Wymaga”: wyłącznie identyfikatory oddzielone
  przecinkami albo `brak`, objaśnienia w osobnym akapicie pod nagłówkiem płotu (`AGP-063`).

### Naprawiono
- Pole „Wymaga” w płocie daje tylko rzeczywiste zależności: treść w nawiasach `(...)` i `[...]`, komentarz po
  pierwszym `;`, ` — ` lub ` – ` oraz komentarze `<!-- -->` nie tworzą blokad; `brak`, `none`, `-`, `n/a` na początku
  wartości (także `brak (…)`) dają pustą listę. Przed zmianą linia z płotu MR-031 dawała „🔒 Wymaga: MR-029, MR-030,
  MR-031”, czyli zadanie czekało na samo siebie; teraz `MR-029, MR-030` (`AGP-063`).
- Numer własnego zadania w polu „Wymaga” (z tytułu `# KLUCZ-NNN — …`) jest pomijany — zadanie nie blokuje się samo
  (`AGP-063`).

## Niewydane — 2026-11-07 (AGP-060)

### Dodano
- Podpowiedź odznaki demona pokazuje czas ostatniego cyklu i interwał z `GET /api/daemon/status`
  (`last_cycle_duration_ms`, `poll_interval_sec`, AGP-057), np. „Ostatni cykl: 1,2 s (interwał 5 s)”; przed pierwszym
  cyklem „brak cyklu”; cykl dłuższy niż interwał ⇒ klasa `daemon-badge-slow`, znak ⚠️ i tekst „cykl dłuższy niż
  interwał” (`AGP-060`).
- `tests/test_web_static.py`: testy statyczne (a)–(e) z płotu AGP-060 oraz (f) podgląd Zarządcy bez nadpisywania
  niezmienionego tekstu i bez bezwarunkowego przewinięcia, (g) brak białych znaków na końcach wierszy, (h) wymuszone
  przewinięcie podglądu przy otwarciu okna i zmianie celu, bez wymuszenia w cyklu 3 s (`setInterval` tylko w pomocniku, strażnik
  `document.hidden` / flaga „w toku”, sygnatura przed `innerHTML`, `@keyframes` bez `box-shadow`/`filter`,
  `.modal-backdrop`, `prefers-reduced-motion`, czas cyklu demona) (`AGP-060`).

### Zmieniono
- Pulpit i Web Terminal odpytują serwer tylko przy widocznej karcie: wspólny pomocnik `startVisiblePoll`
  (w `web/app.js` i `web/terminal.html`) pomija wywołanie, gdy `document.hidden`, zatrzymuje rytm po ukryciu karty,
  po powrocie odświeża raz od razu i wznawia rytm; kolejne żądanie nie startuje, dopóki poprzednie trwa (flaga
  „w toku”). Przez pomocnik idą: lista agentów (`GET /api/terminal/agents`, 2 s), pytania Herdr z podglądem
  Zarządcy (`GET /api/herdr/questions`, 3 s), stan zmiany AI (`GET /api/ai-switch`, 5 s) i status demona
  (`GET /api/daemon/status`, 5 s — wcześniej tylko przy starcie i po „Odśwież”). Interwały i endpointy bez zmian;
  `/api/pulse` dalej odświeżany ręcznie (`AGP-060`).
- Odświeżenie bez zmiany danych nie przebudowuje DOM: karty agentów, panel agentów, lista pytań i odpowiedzi
  Planisty oraz tabele pulpitu (repozytoria, akordeon zadań, tabela zadań i kontraktów) porównują sygnaturę danych
  (`JSON.stringify` istotnych pól i stanu widoku: filtr, rozwinięte repozytoria, starty w toku, wybrane pytanie)
  przed `innerHTML` (`renderIfChanged`). Przy rzeczywistej zmianie zachowane są przewinięcie kontenerów i fokus
  klawiatury (`AGP-060`).
- Tańsze efekty CSS: poświata „W realizacji” (`pulse-soft`) to stały cień na `::after`, animowana jest wyłącznie
  `opacity`; `.modal-backdrop` bez `backdrop-filter` (tło `rgba(10, 14, 20, 0.85)` zamiast rozmycia);
  `prefers-reduced-motion: reduce` wyłącza animacje (`AGP-060`).

### Naprawiono
- Podgląd Zarządcy w oknie decyzji nie ściąga już użytkownika na dół co 3 s: odpowiedź taka sama jak bieżący
  tekst nie zmienia ani tekstu, ani przewinięcia; nowy tekst przewija na dół tylko, gdy użytkownik był przy dole
  (mniej niż 24 px). Osłona zamkniętego okna, interwał, endpoint i dopisywanie wiadomości z czatu bez zmian;
  błąd żądania jest logowany zamiast połykany (`AGP-060`).
- Podgląd Zarządcy po otwarciu okna decyzji i po zmianie celu czatu (`switchModalChatTarget`) zawsze ląduje na dole,
  także gdy treść jest taka sama: `refreshSupervisorPreview({ forceBottom: true })` pokazuje inny lub zaległy
  terminal od końca. Odświeżenie co 3 s (`pollDecisionHub`) nie wymusza przewinięcia (`AGP-060`).
- Higiena białych znaków po b5c124f: usunięte spacje z pustej linii i wyrównane wcięcie w `buildContractsHtml`
  (`web/app.js`); test (g) pilnuje braku białych znaków na końcach wierszy w `web/*` (`AGP-060`).

### Pomiar
- Przed: brak pomiaru DevTools wykonanego przez asystenta (płot podaje ~50 żądań w 60 s dla `terminal.html` w tle).
- Po: pomiar w przeglądarce (Network w tle 60 s, liczba węzłów DOM 30 s, nagranie Performance przy przewijaniu,
  zgodność odznaki z `GET /api/daemon/status`) **nie wykonany** — brak przeglądarki w środowisku asystenta; do
  wykonania przy odbiorze. Wykonano: symulację pomocnika w Node 18 na atrapie `document` (bez nakładania żądań,
  0 wywołań w tle, 1 wywołanie od razu po powrocie, wznowiony rytm) i formatowanie czasu cyklu
  (1234 ms ⇒ „1,2 s”, 7200 ms przy 5 s ⇒ ostrzeżenie, `null` ⇒ „brak cyklu”) (`AGP-060`).

## Niewydane — 2026-11-07 (AGP-040)

### Dodano
- Testy: `tests/test_facade_imports.py` (migawka nazw fasad `tests/snapshots/facade_names.json`, ten sam obiekt
  w module docelowym, import każdego `src/*.py` w świeżym procesie, brak importu fasad i cykli w nowych modułach),
  `tests/test_prompts.py` (migawki `tests/snapshots/prompts/*.txt` zapisane na kodzie sprzed zmiany) i test statyczny
  strażnika w `tests/test_terminal_guard.py`; `GUARDED_MODULES` obejmuje każdy nowy moduł z `subprocess` (`AGP-040`).

### Zmieniono
- `src/terminal_bridge.py` (2120 → 121 l.) i `src/launcher.py` (651 → 321 l.) to fasady: kod żyje w modułach
  o jednej odpowiedzialności, każdy ≤ 400 l. — `src/herdr_ops.py` (dostępność i konfiguracja Herdr, profil Terminala
  Gita, `get_workspace_root`, `build_herdr_start_command`), `src/herdr_layout.py` (kryterium karty workera z AGP-039,
  etykiety kart, `herdr_arrange_layout`, `herdr_list_terminals`), `src/tmux_ops.py` (siatka tmux),
  `src/herdr_supervisor.py` (Agent Zarządca, `sync_active_worktrees_to_herdr`, `ensure_herdr_supervisor`),
  `src/herdr_workers.py` (karty workerów, `HerdrTaskTerminalPort`, `HerdrSupervisorPort`, karty Terminala Gita,
  `get_active_agents_list`), `src/herder_tui.py` (pulpit Herder i Szybkie Akcje), `src/pty_ws.py` (WebSocket PTY),
  `src/agent_command.py` (`AgentCommandBuilder`), `src/model_catalog.py` (katalog modeli), `src/planner_launch.py`
  (`launch_planner_cli`). W `launcher.py` zostaje start agenta wykonawczego (`AGP-040`).
- Wszystkie buildery promptów są w `src/prompts.py`: `build_agent_prompt`, `build_idea_prompt`,
  `build_planner_consultation_prompt` oraz nowe `planner_prompt_context` i `build_planner_*_prompt` wydzielone
  z trzech wariantów promptu w `launch_planner_cli`. Treść promptów bajt w bajt ta sama (`AGP-040`).
- Koniec cyklu importów `launcher` ↔ `terminal_bridge`: `herdr_supervisor` importuje `AgentCommandBuilder` z
  `src.agent_command`, nowe moduły nie importują fasad i tworzą graf bez cykli (`AGP-040`).
- Zachowanie, prompty, komunikaty, logi (te same nazwy loggerów `agentpulse.terminal_bridge` / `agentpulse.launcher`)
  i polecenie `python -m src.terminal_bridge --herder` bez zmian; dotychczasowe importy z `src.terminal_bridge`,
  `src.launcher`, `src.ideas` i `src.planner_consultant` działają (`AGP-040`).
- Odstępstwa od orientacyjnej mapy modułów z płotu (wymuszone grafem bez cykli przy limicie 400 l.): kryterium karty
  workera i `herdr_list_terminals` w `herdr_layout` (naprawa etykiet z nich korzysta), `HerdrSupervisorPort`,
  karty Terminala Gita i `get_active_agents_list` w `herdr_workers`, Szybkie Akcje i `herdr_pane_extra_action`
  w `herder_tui`, `is_pty_available` / `PTY_AVAILABLE` w `pty_ws` (`AGP-040`).

## Niewydane — 2026-11-07 (AGP-058)

### Dodano
- Detektor pytań workera (`src/question_detector.py`, `detect_question(screen, cli_tool=None)`): przed szukaniem
  pytania usuwa z ekranu karty kody ANSI, nakładkę Herdr „Jump to bottom (ctrl+End) ↓”, ramki pola wejścia, linię
  wejścia `❯ <tekst>`, stopki i linie statusu `claude` (`⏵⏵ auto mode on`, `shift+tab to cycle`, `esc to interrupt`,
  `install gh for PR status`, `? for shortcuts`, wskaźnik pracy, podpowiedzi `Tip:`) oraz `agy` (stopka modelu
  `Gemini 4 Argon · medium`, pole `Type your message`, linia ścieżki z gałęzią). Pytaniem jest tylko dół pozostałej
  treści: linia zakończona „?”, monit `[y/n]`-podobny albo lista ≥ 2 opcji numerowanych (także z kursorem `❯`)
  wraz z nagłówkiem (`AGP-058`).
- Licznik konsultacji Planisty w logu: każda konsultacja zapisuje wpis `INFO` „Konsultacja Planisty #N” z id
  pytania, ticketem, czasem trwania i wynikiem; odrzucone karty i ekrany logowane są na poziomie `DEBUG` (`AGP-058`).

### Zmieniono
- Do bufora pytań trafiają wyłącznie pytania z kart workerów (etykieta ticketu wg `WORKER_LABEL_RE` z AGP-039)
  w stanie Herdr `blocked`; karty `supervisor`, `planner`, `git-NNNN` i inne są pomijane (`AGP-058`).
- Każde pytanie konsultowane jest z Planistą (`claude -p`) najwyżej raz: pytanie jest atomowo przejmowane
  (`QuestionBuffer.claim_for_consultation`, wewnętrzny stan `CONSULTING`, niewidoczny w `GET /api/herdr/questions`),
  a konsultacja biegnie w wątku tła, więc odpytywanie GUI nie czeka do 30 s na odpowiedź modelu. Odpowiedź
  endpointu bez zmian (`AGP-058`).
- Ten sam tekst pytania z tej samej karty nie rejestruje się ponownie po odpowiedzi, dopóki karta nie wyjdzie ze
  stanu `blocked` albo nie pokaże innego pytania (`AGP-058`).

### Naprawiono
- `HerdrClient.extract_question_prompt` nie zwraca już ostatniej linii ekranu, gdy nie znalazł pytania. Wcześniej
  bezczynna karta `claude` zgłaszała jako pytanie stopkę `⏵⏵ auto mode on …`, a karta `agy` stopkę modelu,
  a odpowiedź „y” od Właściciela trafiała do wejścia workera. Metoda deleguje teraz do `detect_question` (`AGP-058`).

## Niewydane — 2026-11-07 (AGP-057)

### Dodano
- Wątkowo-bezpieczna pamięć wyników skanu zadań (`src/scan_cache.py`): wynik `scan_tasks` jest zapamiętywany pod lekkim
  odciskiem stanu repozytorium (`git for-each-ref`, `HEAD`, `git worktree list --porcelain` oraz nazwa, `mtime_ns`
  i rozmiar każdego `docs/tasks/*.md` i `docs/plans/backlog.md`). Przy niezmienionym odcisku powtórne skanowanie nie
  uruchamia `git log`, a równoczesne żądania na zimnej pamięci czekają na pojedynczy skan pod blokadą per repozytorium;
  odbiór zadania, start agenta i `cleanup-worktree` jawnie unieważniają wpis repozytorium (`AGP-057`).
- Status Demona (`GET /api/daemon/status`, kontrakt `pulse-api` `1.8.0`): dodano opcjonalne pola
  `last_cycle_started_at` (znacznik ISO 8601 UTC startu cyklu) oraz `last_cycle_duration_ms` (czas trwania cyklu w ms;
  oba `null` przed pierwszym cyklem) (`AGP-057`).
- Diagnostyka czasów kroków w logach: wpisy `DEBUG` dla każdego etapu skanu (`[odcisk]`, `[worktree]`, `[git log]`,
  `[parsowanie płotów]`, `[DAG]`) i odbioru zadania (`[rebase]`, `[merge]`, `[zamknięcie karty]`, `[worktree remove]`,
  `[Second Brain]`) oraz podsumowanie `INFO`, gdy pełny skan lub odbiór przekracza 1 s (`AGP-057`).

### Zmieniono
- Jedno przejście historii Git na repozytorium (`scan_commit_ticket_map` w `src/scanner.py`): pojedyncze wywołanie
  `git log --all --name-only` wyznacza mapę ticketów ze stopką `Refs:` i commitem implementacyjnym, eliminując osobne
  wywołania `has_implementation_commits` per ticket i w drzewach worktree przy zachowaniu identycznych statusów zadań
  (`AGP-057`).
- Otwieranie okna zadania i odbioru (`parse_task_file` w `src/fence_parser.py` oraz `GET /api/tasks/<repo>/<ticket>`):
  pola blokad DAG, cykli, kolizji ścieżek i `worktree_path` są pobierane z pamięci skanu (jeden skan przy zimnej pamięci,
  zero `git log` przy ciepłej) (`AGP-057`).
- Rytm pracy Demona (`TaskDaemon` w `src/daemon.py`): interwał odpytywania liczony jest od startu do startu cyklu
  (`wait(max(0, interval - czas_cyklu))`); przekroczenie interwału loguje ostrzeżenie z czasem cyklu i natychmiast
  rozpoczyna kolejny obieg. `get_status()` przed pierwszym cyklem zwraca lekki stan bez uruchamiania `tick()` i bez
  skanowania repozytoriów w wątku HTTP (`AGP-057`).
- Natychmiastowy nasłuch serwera HTTP (`run_server` w `src/server.py`): gniazdo HTTP jest otwierane przed wstępnym
  skanem repozytoriów (realizowanym w wątku tła), a do jego zakończenia `GET /api/pulse` zwraca ostatni utrwalony stan
  z bazy SQLite (`.apcfg/agentpulse.db`) (`AGP-057`).
- Szybki odbiór i sprzątanie worktree (`src/task_manager.py`, `src/server.py`) oraz lekki `/api/pulse`: `signoff_task`
  sprawdza status zamknięcia przez pamięć skanu repozytorium głównego (z zachowaniem kolejności kroków z AGP-039),
  endpointy `signoff` i `cleanup-worktree` odpowiadają od razu po operacjach Git i Second Brain zlecając ponowny zapis
  do SQLite w tle, a `GET /api/pulse` pobiera role zadań z pamięci skanu zamiast czytać pliki `docs/tasks/*.md` z dysku
  (`AGP-057`).

## Niewydane — 2026-11-07 (AGP-059)

### Zmieniono
- Komunikat 409 `agent_limit` wymienia karty, które zajmują miejsca: „Osiągnięto limit równoległych agentów (n/limit)
  dla <repo>: <etykiety> — zamknij kartę agenta tego repozytorium w Herdr albo zwiększ „Max agentów” (tryb worktree)
  w ustawieniach Demona.” Struktura odpowiedzi i kontrakt `pulse-api` bez zmian. Globalny licznik kart dla zmiany AI
  (AGP-035) bez zmian (`AGP-059`).

### Naprawiono
- Limit „Max agentów” liczony per repozytorium: „Realizuj zadanie” w repozytorium X porównuje limit X wyłącznie
  z kartami workerów Herdr tego samego repozytorium — otwarta karta AgentPulse nie blokuje już startu zadania
  monthly_report (zmierzone 2026-11-07: 409 „(1/1) dla monthly_report” przy jedynej karcie AGP-039). Repozytorium
  karty: z kafla w `.worktrees/` (także „ (deleted)”), a bez kafla — po płocie `docs/tasks/<TICKET>.md`; kartę, której
  repozytorium nie da się ustalić, liczymy zachowawczo do każdego repozytorium (z ostrzeżeniem w logu). Ta sama reguła
  w trzech miejscach: przed utworzeniem gałęzi i worktree, przy otwieraniu karty (`herdr_open_worker`) i przy
  synchronizacji kart worktree, która otwiera teraz karty per repozytorium zamiast przerywać po limicie globalnym
  (`AGP-059`, nowy moduł `src/agent_limits.py`).
- Limit czytany wyłącznie z `<przestrzeń robocza>/.apcfg/daemon_control.json` — tego samego pliku, który zapisuje
  GUI i czyta Demon — regułą Demona (wpis repozytorium → `default` → tryb `sequential`, limit 1). Stary
  `<repo>/daemon_control.json` jest ignorowany, a brak wpisu repozytorium nie bierze już ustawień AgentPulse ani
  pierwszego wpisu z brzegu; zmiana „Max agentów” w GUI działa od następnego startu bez restartu serwera (`AGP-059`).

## Niewydane — 2026-11-07 (AGP-039)

### Dodano
- „Realizuj zadanie” z `claude` w worktree nie zatrzymuje się na dialogu zaufania folderu: przed startem AgentPulse
  dopisuje `projects["<worktree>"].hasTrustDialogAccepted` w `$HOME/.claude.json` — wyłącznie dla katalogu worktree
  zadania (`resolve_task_worktree`) monitorowanego repozytorium, którego korzeń Właściciel już zaufał. Zapis pod
  blokadą pliku, z walidacją JSON, atomowo (`.tmp` + `os.replace`), z kopią `.claude.json.bak` raz na start serwera;
  uszkodzony plik nie jest nigdy nadpisywany. `agy` bez zmian (`AGP-039`, `src/claude_trust.py`).
- Natychmiastowa informacja o starcie: po kliknięciu „Realizuj zadanie” przycisk (w wierszu i w podglądzie) przechodzi
  w „⏳ Uruchamiam…” i jest zablokowany, a nieblokujące powiadomienie pokazuje „<TICKET>: przygotowuję worktree
  i terminal agenta…”. Sukces znika sam po ~5 s, błąd zostaje do zamknięcia z przyczyną. Powiadomienia zastępują
  `alert()` w „Realizuj zadanie”, „Posprzątaj worktree” i odbiorze (`AGP-039`).
- Serwer i Demon: blokada startu per (repozytorium, ticket) obejmuje worktree, limit „Max agentów” i otwarcie karty —
  drugie żądanie w trakcie dostaje od razu HTTP 409 `reason: launch_in_progress` bez żadnych zmian; działająca karta
  zadania ⇒ fokus i `already_running: true` zamiast drugiego startu (`AGP-039`).
- Demon co 6 cykli (nie częściej niż raz na minutę) zamyka karty workerów zadań `CLOSED` albo bez katalogu worktree,
  usuwa wpisy zaufania spod `.worktrees/` bez katalogu i katalogi sesji `claude` worktree po
  `agent_sessions_retention_days` dni (klucz `agentpulse.json`, domyślnie 7, `0` = od razu). Karty `supervisor`,
  `planner`, `git-NNNN` nigdy nie są zamykane (`AGP-039`).

### Zmieniono
- „Odbierz” zamyka kartę zadania w Herdr (kończy proces agenta) **dopiero po udanym** `git merge --ff-only`, przed
  `git worktree remove` — koniec z kartą `…-MR-010 (deleted)` po odbiorze i z blokadą katalogu przez otwarty terminal.
  Na końcu usuwany jest wpis zaufania worktree. Błąd scalenia ⇒ karta i zaufanie zostają; błąd zamknięcia karty ⇒
  ostrzeżenie, odbiór nadal `ok` z `terminal_closed: false` (GUI: „Karta terminala nie została zamknięta”). To samo
  dla „Posprzątaj worktree” (karta zamykana tylko, gdy gałąź jest scalona) i wycofania pustego worktree (`AGP-039`).
- Workerem jest wyłącznie karta z kaflem w `/.worktrees/` (także z sufiksem „ (deleted)”) albo etykietą ticketu —
  „Terminal Gita” (`git-NNNN`), `supervisor` i `planner` nie blokują już zmiany AI ani limitu „Max agentów” (`AGP-039`).
- Domyślne gniazdo i konfiguracja Herdr liczone z `HERDR_SOCKET_PATH` / `Path.home()` zamiast stałego `/root`
  (po AGP-038 kontener działa jako `agent`); `/root/.bashrc` modyfikowany tylko, gdy `HOME` to `/root` (`AGP-039`).
- Kontrakt `pulse-api`: `terminal_closed` w odpowiedzi `signoff` i `cleanup-worktree`, `already_running` w `launch-agent`,
  powód `launch_in_progress` (`AGP-039`).

### Naprawiono
- Sufiks „ (deleted)” w `cwd` kafla nie trafia już do etykiety karty — karta zachowuje nazwę ticketu i jest znajdowana
  przez `find_worker_tab` (najpierw po katalogu worktree, potem po etykiecie) (`AGP-039`).

## Niewydane — 2026-11-07 (AGP-038)

### Dodano
- `scripts/migrate_host_profile.py`: jednorazowa migracja (na hoście, domyślnie podgląd, `--apply` zapisuje) zaufanych
  folderów `claude` repozytoriów workspace do `.apcfg/home/.claude.json` z przemapowaniem `C:/…` → `/workspace/…`,
  bez tokenów, konta, sesji i historii; profil hosta bez zmian (`AGP-038`).
- `docker/README.md`: zasada `.apcfg`, instrukcja przekazania AgentPulse innej osobie, logowanie `claude` / `agy`
  w karcie Herdr i lista plików, których nigdy nie przekazywać (`AGP-038`).

### Zmieniono
- Docker Appliance: cały stan aplikacji **i agentów** (`claude`, `agy`, Herdr, git) leży w `<WORKSPACE_ROOT>/.apcfg/`,
  a kontener jest jednorazowy — `docker compose down`, przebudowa obrazu albo usunięcie kontenera niczego nie gubią.
  Jedyne montowanie danych to `${WORKSPACE_ROOT}:/workspace`; profil użytkownika hosta (`~/.claude.json`, `~/.claude`,
  `~/.gemini`, `~/.config`, `~/.gitconfig`) nie jest już montowany, nie ma nazwanych wolumenów (`AGP-038`, D-10).
- Kontener działa jako użytkownik `agent` (uid/gid 1000) z `HOME=/workspace/.apcfg/home` — `claude` może działać
  z `--dangerously-skip-permissions`. Obraz startuje jako root wyłącznie po to, by jednorazowo (znacznik
  `.apcfg/.ownership_migrated`) przejąć dla `agent` pliki workspace zapisane przez dawny kontener root — bez tego
  na Docker Desktop / Windows kontener wpadał w pętlę restartu „/workspace/.apcfg nie jest zapisywalny dla uid 1000”;
  potem `setpriv` przechodzi na `agent` z zachowaniem środowiska. Zmieniane są tylko metadane Linuksa (`AGP-038`). Cache w `/tmp` (`XDG_CACHE_HOME`, `npm_config_cache`), gniazdo Herdr
  w `.apcfg/home/.config/herdr/herdr.sock`, tmux z `/etc/tmux.conf`, automatyczna aktualizacja `claude` wyłączona (`AGP-038`).
- Pierwszy start (`docker/entrypoint.sh`) tworzy w `.apcfg/` tylko brakujące pliki z wartości domyślnych obrazu
  (konfiguracja Herdr, szablon `secrets.env`, `mcp/`), jednorazowo instaluje integracje Herdr `claude` / `antigravity-cli`
  i ustawia `git config --global user.name/email` z `git_user_name` / `git_user_email` w `agentpulse.json`.
  Istniejący plik nigdy nie jest nadpisywany (`AGP-038`).
- Klucze API wyłącznie z opcjonalnego `.apcfg/secrets.env` (brak pliku nie blokuje startu), a nie ze środowiska hosta.
  `WORKSPACE_ROOT` (wzór `docker/env.example` → `docker/.env`) bez wartości domyślnej Windows — brak zmiennej daje
  czytelny błąd `docker compose config` (`AGP-038`).
- Hooki `scripts/hooks/commit-msg`, `pre-commit`, `pre-push` i `scripts/hooks/*.sh` zapisane w gicie jako wykonywalne
  (100755): w checkoutcie na Linuksie (worktree w kontenerze) bramki działają bez ręcznego `chmod` — wcześniej git
  po cichu je pomijał. Treść hooków bez zmian (`AGP-038`).

### Usunięto
- Zapis konfiguracji Herdr do `/root/.config/herdr` i `herdr integration install` w czasie budowy obrazu — były
  w runtime przykryte montowaniem z hosta (`AGP-038`).

## Niewydane — 2026-11-06 (AGP-037)

### Zmieniono
- Tryby w Ustawieniach i Planerze zależą od narzędzia: `claude` — acceptEdits, auto, plan, manual, dontAsk,
  bypassPermissions (`--permission-mode`); `agy` — accept-edits, auto, plan (`--mode`). Wartości wg `claude --help` 2.1.318
  i `agy --help` 1.5.1, jedno źródło `TOOL_CAPABILITIES` w `src/cli_tool.py` (`AGP-037`).
- „Izolacja piaskownicy” jest nieaktywna dla `claude` (brak `--sandbox`, wyjaśnienie w dymku), a etykieta trybu interaktywnego
  opisuje składnię wybranego narzędzia (`agy -i`, `claude` prompt pozycyjny) (`AGP-037`).
- `POST /api/config` z trybem lub effort nieobsługiwanym przez wybrane narzędzie zwraca 400 z komunikatem i nie zapisuje
  pliku (np. `agy` + `dontAsk`) (`AGP-037`).
- `agy` z trybem spoza swojej listy (np. `dontAsk`) nie dostaje `--mode` — flaga jest pomijana z ostrzeżeniem w logu (`AGP-037`).
- Kontrakt `pulse-api` 1.7.0: `$defs/tool_capabilities`, wymagane pole `capabilities` w `available_models_response`,
  rozszerzony enum `config_object.agent_mode`, odpowiedź 400 w `POST /api/config` (`AGP-037`).

### Naprawiono
- `agy` z modelem, który ma poziom w nazwie (`gemini-3.8-flash-low`, `claude-opus-5-5-high`…), nie dostaje już
  sprzecznego `--effort`: obowiązuje poziom z modelu. W Ustawieniach i w Planerze pole „Poziom wysiłku” jest wtedy
  nieaktywne z opisem „Poziom zawarty w modelu: <poziom>”. Model bez sufiksu i `claude` — `--effort` jak dotąd (`AGP-037`).
- Zmiana „Głównego narzędzia CLI” od razu czyści i blokuje listę modeli („Wczytywanie modeli dla <narzędzie>…”), a przycisk
  zapisu czeka na wczytanie. Na liście `agy` nie pojawia się już model `claude` jako „(zapisany, niezweryfikowany)” i odwrotnie;
  odpowiedź starszego zapytania przy szybkim przełączaniu jest ignorowana (`AGP-037`).

## Niewydane — 2026-11-06 (AGP-036)

### Zmieniono
- Kontrakt `pulse-api` 1.6.0: `$defs/signoff_error_response` (`is_conflict: false`, enum `reason`: `worktree_path_mismatch`,
  `dirty_main_tree`, `already_closed`, `branch_checkout_failed`, `merge_failed`, `signoff_failed`) i opis odpowiedzi
  błędu w endpointcie `signoff` (`AGP-036`).

### Naprawiono
- Odbiór zadania, którego worktree założono na Windows, działa w kontenerze Docker Appliance (i odwrotnie). Wcześniej
  git w kontenerze widział ścieżkę `C:/...`, odbiór uznawał, że worktree nie istnieje, i kończył się
  `fatal: '<gałąź>' is already checked out at ...`. Teraz worktree jest szukany w jednym miejscu (wpis gita albo katalog
  `.worktrees/<repo>-<TICKET>`), a metadane z innego środowiska są naprawiane `git worktree repair` po bieżącej stronie (`AGP-036`).
- Odbiór nigdy nie robi `git checkout` gałęzi wybranej w innym worktree — zamiast błędu gita dostaje się komunikat,
  gdzie jest worktree i jak go naprawić (`AGP-036`).
- `git worktree prune` (odbiór, sprzątanie, wycofanie po AGP-034) nie wyrejestrowuje już żywych worktree z innego
  środowiska, a „Realizuj zadanie” nie usuwa istniejącego worktree z niezacommitowaną pracą agenta (`AGP-036`).
- Ramka „⚠️ Wykryto konflikt Git” pojawia się wyłącznie przy prawdziwym konflikcie rebase. Inne błędy odbioru są
  pokazywane na czerwono z przyczyną (np. „worktree z innego środowiska”, „niezatwierdzone zmiany w głównym repozytorium”) (`AGP-036`).
- Aplikacja w kontenerze jest osiągalna z hosta po zapisie Ustawień i restarcie: `--host` / `--port` z wiersza poleceń
  wygrywają z `agentpulse.json`, a log startu podaje źródło adresu (`cli` / `config` / `default`) (`AGP-036`).
- Zapis Ustawień zapisuje do `agentpulse.json` wyłącznie wysłane lub już obecne klucze — bez wartości domyślnych
  (`host`, `port`, `repositories`, `discover_directories`) (`AGP-036`).
- „Monitorowane Repozytoria” nie pokazują już fałszywego wpisu „workspace”: jawne `repositories` (i fallback na katalog
  bieżący) są przyjmowane tylko z `.git`; inne są pomijane z ostrzeżeniem w logu (`AGP-036`).
- `repair_worktree_gitdir_paths` używa `git worktree repair` zamiast ścieżek względnych, których git < 2.48 nie rozumie
  (worktree zostawał `prunable`) (`AGP-036`).

## Niewydane — 2026-11-06 (AGP-035)

### Dodano
- Stan przełączenia AI w `.apcfg/ai_runtime.json` (`src/ai_switch.py`): `active` (co działa), `requested`
  (z ustawień), `state` (`idle` / `pending` / `switching` / `failed`), lista kart workerów, na które czekamy,
  i ostatni błąd. Zmiana samego `effort` / `agent_mode` nie wymusza przełączenia (`AGP-035`).
- Gdy w Herdr pracują karty workerów, zmiana AI czeka, aż się zamkną (sprawdzane w każdym cyklu Demona, także w trybie
  manual). W tym czasie „Realizuj zadanie” i Demon nie startują nowych agentów — HTTP 409 `reason: ai_switch_pending`
  z komunikatem „Trwa zmiana AI na <narzędzie>/<model> — czekam na zakończenie: <karty>”. Planer i Konsultant
  pracują do końca oczekiwania na dotychczasowym AI. Powrót do starej wartości przed przełączeniem anuluje zmianę (`AGP-035`).
- Przełączenie restartuje kartę `supervisor`: nowa karta powstaje przed zamknięciem starego panelu, polecenie startowe
  ma narzędzie, model, effort i tryb z ustawień. Historia rozmowy Zarządcy świadomie przepada. Porażka ⇒ stan `failed`,
  blokada startów zostaje do ponowienia (`AGP-035`).
- `GET /api/ai-switch` i `POST /api/ai-switch/retry`; plakietka „AI: claude · opus” / „⏳ Zmiana AI na … — czekam na: …” /
  „❌ Zmiana AI nieudana: …” w nagłówku i w Panelu Ustawień z przyciskiem „Ponów zmianę AI” (`AGP-035`).

### Zmieniono
- Kontrakt `pulse-api` 1.5.0: `$defs/ai_switch_status_response` i `$defs/ai_selection`, endpointy `/api/ai-switch`,
  nowa wartość `reason: ai_switch_pending` w `launch_agent_error_response`; odpowiedź `POST /api/config` niesie pole
  `ai_switch` (`AGP-035`).

### Naprawiono
- Zmiana „Głównego narzędzia CLI” lub „Domyślnego Modelu AI” w Ustawieniach przełącza teraz cały system:
  Agenta Zarządcę, „Realizuj zadanie”, Demona, Planera i Konsultanta. Wcześniej karta `supervisor` dalej działała
  na `agy`, bo polecenie startowe trafiało tylko do pustej powłoki i tylko raz na proces serwera (`AGP-035`).
- Gdy Herdr po restarcie sam wznowi poprzedniego agenta (np. `agy --conversation <id>`), a ustawienie wskazuje inne
  narzędzie, karta `supervisor` jest zastępowana nową na właściwym CLI — ustawienie wygrywa ze wznowieniem sesji (`AGP-035`).

## Niewydane — 2026-11-06 (AGP-034)

### Zmieniono
- Kontrakt `pulse-api` 1.4.0: `launch-agent` dokumentuje odpowiedzi 409/503, a w schemacie jest
  `$defs/launch_agent_error_response` z enum `reason` (`agent_limit`, `dependency_blocked`, `dependency_cycle`,
  `terminal_unavailable`). Wartość `reason` dostaje też dotychczasowa odpowiedź 409 dla zależności DAG (`AGP-034`).

### Naprawiono
- „Realizuj zadanie” zgłasza sukces tylko wtedy, gdy terminal agenta naprawdę powstał (karta Herdr, kafelek tmux
  albo okno terminala). Wcześniej przy porażce Herdr API zwracało HTTP 200 „zlecone”, a terminal nie istniał (`AGP-034`).
- Osiągnięty limit równoległych agentów daje HTTP 409 (`reason: agent_limit`) z komunikatem
  „Osiągnięto limit równoległych agentów (N/M) dla <repo> …”. Limit jest sprawdzany raz, **przed** utworzeniem
  gałęzi i worktree, więc nic po nim nie zostaje (`AGP-034`).
- Inna porażka otwarcia terminala (Herdr bez karty, wyjątek `Popen`) daje HTTP 503 (`reason: terminal_unavailable`).
  Gałąź i worktree utworzone przez to wywołanie są wycofywane, a zadanie zostaje „Ogrodzone” zamiast fałszywego
  „W realizacji”. Gałęzi i worktree istniejących wcześniej oraz gałęzi z commitem ponad bazą nie rusza się nigdy (`AGP-034`).
- Limit `max_concurrent_agents` jest liczony dla repozytorium bazowego także wtedy, gdy podana jest ścieżka worktree
  (`.worktrees/<repo>-<TICKET>`). Wcześniej `herdr_open_worker` trafiał na pusty `/workspace/.apcfg/daemon_control.json`
  i liczył limit 1 zamiast 3 (`AGP-034`).
- GUI pokazuje błąd uruchomienia na czerwono w modalu zadania (z przyczyną), zamiast okna „zlecone” (`AGP-034`).

## Niewydane — 2026-11-06

### Naprawiono
- Pełny `pytest tests/` nie otwiera już okien Windows Terminal ani procesów `agy` / `claude` / `herdr`.
  Globalny strażnik w `tests/conftest.py` przechwytuje takie uruchomienia w `src.launcher` i `src.terminal_bridge`
  we wszystkich plikach testów, także w `test_terminal_pty.py`, `test_daemon.py` i nowych. Git i sesje PTY zwykłej
  powłoki działają naprawdę, własne mocki `Popen` w testach mają pierwszeństwo, a wyłącznikiem jest
  `AGENTPULSE_ALLOW_REAL_TERMINAL=1` (`AGP-033`).

### Usunięto
- Lokalny strażnik `_no_real_terminal_spawn` z `tests/test_server.py` i jego import w `tests/test_task_manager.py`.
  Zastępuje go fixture z `tests/conftest.py` (`AGP-033`).

## AgentPulse Core 0.2.8 — 2026-11-06

### Dodano
- Lista modeli dla `claude` w Globalnym Panelu Ustawień zaczyna się od aliasów Claude Code (`default`, `opus`,
  `sonnet`, `haiku`, `opusplan`, `sonnet[1m]`, `opus[1m]`). CLI zamienia je na najnowszy model dostępny
  w subskrypcji, więc lista się nie starzeje (`AGP-031`).
- Opcjonalne wykrywanie modeli przez Anthropic Models API (`GET /v1/models`, tylko biblioteka standardowa,
  timeout 5 s), gdy w środowisku jest `ANTHROPIC_API_KEY`. Wynik jest scalany z listą wbudowaną bez duplikatów.
  Przy braku klucza, błędzie sieci albo HTTP ≠ 200 zostaje lista wbudowana, a w logu pojawia się ostrzeżenie
  bez treści klucza (`AGP-031`).
- Klucz `extra_models` (`{"claude": [...], "agy": [...]}`) w `agentpulse.json`: Właściciel może dopisać model
  bez zmiany kodu. Pozycje trafiają na koniec listy (`AGP-031`).
- Pole `source` w odpowiedzi `GET/POST /api/models/available` (`cli` / `api` / `static`, z sufiksem `+config`)
  i rozszerzenie kontraktu `available_models_response` oraz `config_object` (`AGP-031`).

### Zmieniono
- Wbudowana lista modeli Claude: rodzina 5.x (`claude-fable-5-1`, `claude-opus-5-5`, `claude-sonnet-5-5`,
  `claude-haiku-5-5`) zamiast wycofanych `claude-3-*` (`AGP-031`).
- Status w GUI mówi uczciwie, skąd pochodzi lista modeli, np. „✓ Pobrano N modeli z Anthropic API” albo
  „Lista wbudowana (aliasy + rodzina 5.x) — N modeli”. Wcześniej zawsze wyglądało to na pobranie dynamiczne (`AGP-031`).
- Zapisany `default_model`, którego nie ma na liście, jest pokazywany jako „(zapisany, niezweryfikowany)”.
  Wcześniej był po cichu podmieniany na pierwszy element listy (`AGP-031`).

### Naprawiono
- Testy serwera i task managera nie otwierają już prawdziwych okien terminala (`wt.exe` / `agy`) w katalogach
  `pytest-of-*`. Strażnik `autouse` podmienia `Popen` w `src.launcher`, a mocki testów nadal działają (`AGP-031`).

## AgentPulse Core 0.2.7 — 2026-11-06

### Dodano
- Centralny resolver ścieżki Second Brain `resolve_second_brain_dir()` w `src/second_brain_sync.py` (`AGP-030`):
  priorytety jawny argument → `SECOND_BRAIN_DIR` → `${AGENTPULSE_WORKSPACE_ROOT}/secound-brain` →
  `/workspace/secound-brain` → katalogi względne → fallback zależny od platformy (`/workspace/secound-brain`
  na Linuksie, `C:\.Code\0_AI_Workspace\secound-brain` wyłącznie na Windows). Na Linuksie ścieżki w składni
  DOS/Windows (`C:\...`, `C:/...`, ukośniki wsteczne) są odrzucane z ostrzeżeniem w logu na każdym szczeblu.
- Zmienna `SECOND_BRAIN_DIR=/workspace/secound-brain` w `docker/docker-compose.yml` (`AGP-030`).

### Naprawiono
- Skrzynka Pomysłów (Quick Capture) w kontenerze Docker Appliance nie tworzy już katalogu o nazwie
  `C:\.Code\...` w katalogu roboczym — zapis trafia do `/workspace/secound-brain/work/<repo>/inbox/` (`AGP-030`).
- Odbiór techniczny (sign-off) w kontenerze odhacza zadanie w `01_Projects/<repo>/README.md` właściwego
  Second Brain i commituje tam synchronizację (`AGP-030`).
- Launcher agenta i Planera wyszukuje profile `.claude/agents/*.md` w Second Brain wyznaczonym przez resolver,
  a na Linuksie (bez `wt.exe`) uruchamia terminal przez `$SHELL -c` zamiast nieistniejącego `powershell.exe` (`AGP-030`).
- Konsultant Planisty (`planner_consultant`) korzysta z tego samego resolvera zamiast własnej, zaszytej ścieżki Windows (`AGP-030`).
- Test `test_server_ideas_crud_lifecycle` nie zapisuje już pomysłów do prawdziwego Second Brain Właściciela —
  izolacja przez `SECOND_BRAIN_DIR` (`AGP-030`).

## AgentPulse Core 0.2.6 — 2026-11-05

### Dodano
- Herdr Multi-Agent Grid, Socket API & Intelligent Question Escalator (`AGP-029`):
  - Deterministyczne montowanie profilu hosta Windows (`${USERPROFILE}`) dla Claude Code i Antigravity w `docker/docker-compose.yml`:
    - Montowanie `${USERPROFILE:-C:/Users/Jan}/.claude.json` do `/root/.claude.json` rozwiązujące błędy autoryzacji Claude Code wewnątrz kontenera Appliance.
    - Montowanie katalogów `${USERPROFILE}/.claude`, `${USERPROFILE}/.gemini`, `${USERPROFILE}/.config` oraz przekazywanie zmiennych `GEMINI_API_KEY`, `ANTHROPIC_API_KEY` i `HERDR_SOCKET_PATH=/root/.config/herdr/herdr.sock`.
  - Klient Herdr Socket API (`src/herdr_client.py`):
    - Komunikacja JSON-RPC v22 przez gniazdo uniksowe (`~/.config/herdr/herdr.sock`): pełna obsługa metod `session.snapshot`, `workspace.create`, `tab.create`, `tab.focus`, `tab.close`, `tab.rename`, `pane.split`, `pane.zoom`, `pane.focus`, `pane.read` (`recent_unwrapped`), `pane.send_input`, `pane.send_keys`, `server.reload_config` oraz `popup.close`.
    - Automatyczna weryfikacja i naprawa `~/.config/herdr/config.toml` (`onboarding = false`, wyłączenie popupu `settings -> integrations` oraz inkrementalne dekodowanie strumienia UTF-8 w pętli `pty_reader_loop` zapobiegające rozłączaniu ramek WebSocket RFC 6455 przy znakach ramki TUI).
    - Automatyczny bootstrap czatu Agenta Zarządcy (`agy` / `claude`) w oknie `supervisor` przy pierwszym uruchomieniu oraz automatyczne otwieranie kart dla aktywnych katalogów zadań w `.worktrees/*` (`sync_active_worktrees_to_herdr()`).
    - Algorytm aranżacji układów okien w Herdr Socket API v22 (`herdr_arrange_layout()`): proporcjonalny podział $1/N$ względem aktualnie otwartych okien (`rebalance` / `even-horizontal`) z przełącznikiem powrotnym **`⚖️ Podziel Otwarte` $\leftrightarrow$ `↩️ Przywróć`** (`disperse-tabs` przywracające osobne karty wraz z ich oryginalnymi nazwami `_PANE_TAB_LABELS`), Auto-Siatka 2D (`tiled`), układ Master-Detail (`main-vertical`: Zarządca 45% po lewej, workerzy równo w kolumnie po prawej), Równe Pasy (`even-vertical`) oraz bezbłędny restart sesji PTY (`start_pty_reader` + `term.reset()` + `connectWebSocket()`).
    - Rozszerzone akcje Herdr (`herdr_pane_extra_action()`): `supervisor_output`, `swap_panes`, `resize_pane`, `clear_pane`, `reload_config`, `sync_worktrees`, `start_agent`.
    - Metody `get_snapshot()`, `resolve_tab_id()`, `resolve_pane_id()`, `list_terminals()`, `read_terminal_output()`, `send_terminal_input()` oraz monitorowanie stanu workerów (`working`, `idle`, `blocked`, `done`).
    - Automatyczne wykrywanie zablokowanych terminali (`get_blocked_terminals()`) i wyodrębnianie treści zapytań/monitów CLI (`extract_question_prompt()`).
  - Asynchroniczny, bezblokujący bufor pytań (`src/question_buffer.py`):
    - Wątkowo-bezpieczna klasa `QuestionBuffer` ze stanami `PENDING_PLANNER`, `RESOLVED_BY_PLANNER`, `PENDING_HUMAN`, `RESOLVED_BY_HUMAN`.
    - Grupowanie pytań według identyfikatora zadania / workera (`to_dict()`) zapobiegające blokowaniu obsługi wielu workerów naraz podczas oczekiwania na decyzję człowieka.
  - Moduł integracji z Planistą Second Brain (`src/planner_consultant.py`):
    - Generator systemowego promptu anty-konfabulacyjnego (`build_planner_system_prompt()`) z bezwzględnym zakazem zgadywania i tokenem `[BRAK_WIEDZY_W_SECOND_BRAIN]`.
    - Parser odpowiedzi Planisty (`parse_planner_response()`) deterministycznie kwalifikujący czy wiedza istnieje w Second Brain.
    - Automatyczna pętla cyklu eskalacji pytań (`process_pending_questions_cycle()`): natychmiastowe odblokowanie workera przez socket Herdr przy znanej odpowiedzi lub eskalacja do człowieka przy braku wiedzy.
  - Rozszerzenie REST API (`src/server.py`, `contracts/pulse-api.json`):
    - `GET /api/herdr/questions` — odczyt bufora pytań w podziale na rozwiązane przez Planistę oraz oczekujące na Człowieka.
    - `POST /api/herdr/questions/answer` — zatwierdzenie i przekazanie odpowiedzi człowieka do bufora i docelowego workera w Herdr.
  - Centrum Decyzji Herdr i Czat Agenta Zarządcy w Popupie (`web/terminal.html`):
    - Powiększone okno Centrum Decyzji (`96vw x 92vh`, układ 2-kolumnowy: lista pytań po lewej stronie, duży Terminal-Czat w stylu `agy` po prawej stronie) z automatycznym wklejaniem klikniętego pytania wraz ze znakiem nowej linii (`\n`) do wieloliniowego pola odpowiedzi (`<textarea id="supervisor-chat-input">`), przełączaniem docelowego terminala (`supervisor` / aktywni workerzy) oraz szybką wysyłką klawiszem `Enter`.
    - Przebudowa wysuwanego panelu narzędzi (`#terminal-drawer`): brak duplikatów przycisków w głównym oknie, rozwijane sekcje (`<details>`), osobna sekcja „Układanie Otwartych Okien”, wyłączenie rozmycia terminala (`backdrop-filter: none`), automatyczne chowanie panelu po kliknięciu akcji oraz brak poziomego paska przewijania.
    - Synchronizacja schowka OSC 52 (`registerOscHandler(52)` + skaner WebSocket) z Herdr TUI („copied to clipboard”), automatyczne sklejanie zawiniętych wieloliniowych adresów URL (np. Google OAuth w `agy`), obsługa skrótów klawiaturowych Kopiuj (`Ctrl+C`, `Ctrl+Shift+C`, `Ctrl+Insert`) i Wklej (`Ctrl+V`, `Ctrl+Shift+V`, `Shift+Insert` przez `term.paste`) oraz wyłączenie natywnego menu kontekstowego przeglądarki (`contextmenu`) w polu terminala, aby nie zasłaniało menu kontekstowego Herdr.
  - Natywny Terminal Gita (`git-bash`) jako domyślny shell w Herdr oraz pakiet narzędzi Git w kontenerze (`docker/appliance.Dockerfile`, `src/terminal_bridge.py`, `src/server.py`, `web/terminal.html`):
    - Rozszerzenie obrazu kontenera i żywej instancji `agentpulse-appliance` o pełny zestaw narzędzi Git: `git`, `git-lfs`, `tig` (interaktywny klient TUI Git rysujący graf gałęzi jak VS Code Git Graph), `less`, `nano`, `jq`, `diffutils`, `patch` oraz `bash-completion` z systemową konfiguracją `safe.directory = *`, `core.pager = less -FRX` i aliasami (`git st`, `git lg`, `git wt`, `git br`).
    - Wdrożenie wrappera `/usr/local/bin/git-bash` i profilu `/etc/git-bash.bashrc` jako `default_shell = "/usr/local/bin/git-bash"` w `config.toml` Herdr (kolorowy prompt `GIT-BASH` z aktywną gałęzią i statusem repozytorium, czytelna kolorystyka `LS_COLORS` z `di=01;36:ow=01;36:tw=01;36` eliminująca zielone prostokąty po `ls` na wolumenach Windows `0777`, automatyczna naprawa względnych ścieżek `.git` w `.worktrees/*` pomiędzy hostem Windows a kontenerem Linuksowym, skróty `gs`, `gl`, `gd`, `gds`, `gb`, `gw`, `tig`, `gg` / `git-graph`).
    - Konfigurowalny pasek Szybkich Akcji (`+` przy napisie „Szybkie akcje” z popupem `#quick-action-modal` do definiowania własnych przycisków zapisywanych w `/workspace/.apcfg/quick_actions.json`), wstrzykujący komendy bezpośrednio do ostatnio aktywnego kafelka (`focused_pane_id`) przy podziale okien w Herdr, oraz przeniesienie stałych przycisków (`▶ pytest -q`, `🔍 git status`, `📝 git diff`, `🌿 Git Graph`, `🛑 Przerwij (Ctrl+C)`) na dolny pasek obok `🔄 Restart Sesji`.
    - Przeniesienie plików konfiguracyjnych i stanu kontenera (`agentpulse.db`, `daemon_control.json`, `agentpulse.json`, `quick_actions.json`) z głównego katalogu `/workspace` do ukrytego katalogu `/workspace/.apcfg` (`resolve_apcfg_path()`).
  - Strażnik izolacji `pytest` oraz twarde egzekwowanie limitu `max_concurrent_agents` w Herdr (`src/herdr_client.py`, `src/terminal_bridge.py`, `src/launcher.py`):
    - Blokada dostępu do produkcyjnego gniazda Herdr (`/root/.config/herdr/herdr.sock`) oraz wykrywania `is_herdr_available()` / `is_tmux_available()` podczas wykonywania testów jednostkowych (`PYTEST_CURRENT_TEST` w środowisku), eliminująca wyciek fikcyjnych zadań testowych (`AGP-103`, `AGP-104`, `AGP-106`) do żywej sesji Herdr TUI w kontenerze.
    - Automatyczne czyszczenie osieroconych paneli testowych (`cleanup_orphaned_herdr_panes()` dla ścieżek `/tmp/pytest-of-*` i `(deleted)`), deduplikacja kart workerów (`tab.focus` zamiast tworzenia duplikatów) oraz globalne egzekwowanie limitu `max_concurrent_agents` i `execution_mode` z `daemon_control.json` we wszystkich punktach uruchamiania agentów (`launch_agent_cli`, `herdr_open_worker`, `sync_active_worktrees_to_herdr`).
  - Wieloagentowy Pasek Zakładek, Układy Siatki i Szybkie Akcje w Web Terminalu (`web/terminal.html`, `src/terminal_bridge.py`, `src/server.py`):
    - Górny pasek zakładek (Agent Tabs Bar): dynamiczne zakładki dla Nadzorcy i wszystkich aktywnych workerów ze wskaźnikami statusu (🟢 pracujący, 🟡 oczekujący na decyzję, ⚪ bezczynny), przyciskiem dodawania nowego taba `[+]` oraz przyciskami zamknięcia `✕` na każdej karcie workera, z przełączaniem fokusów jednym kliknięciem myszy.
    - Układ Master-Detail (`main-vertical`): Nadzorca w lewym oknie (30-40% szerokości) ze stałym podglądem logów orkiestracji, po prawej zbalansowana siatka pracujących workerów (`Alt+4`).
    - Pasek szybkich poleceń (Quick Action Pills): bezpośrednie wstrzykiwanie komend do aktywnego terminala (`pytest -q`, `git status`, `git diff`, `Ctrl+C`).
    - Zarządzanie workerami w drawerze: sekcja „Aktywni Agenci & Okna” z przyciskami przełączania fokusu, powiększania na pełny ekran (Zoom) oraz bezpiecznego zatrzymywania workera (Emergency Stop).
    - Endpoint REST `GET /api/terminal/agents` oraz obsługa akcji `focus`, `send_keys`, `kill_worker` w `POST /api/terminal/pane/action`.
    - Dynamiczne powiadomienia w tytule karty przeglądarki (`(X) ⚠️ Pytanie od workera — AgentPulse`) informujące o oczekującej decyzji.
  - Integracja oficjalnego Herdr TUI (`herdr.dev` v0.9.5) oraz Herdr Core (`hc`) w Appliance (`AGP-029`):
    - Wbudowanie pełnej aplikacji `herdr` (Herdr TUI ze skryptu `https://herdr.dev/install.sh`) oraz `herdr-core` (`hc` z `releases.herdr.dev/core/install.sh`) do `docker/appliance.Dockerfile`.
    - Podmontowanie kodu źródłowego `../src:/app/src:ro`, `../web:/app/web:ro` oraz `../contracts:/app/contracts:ro` w `docker/docker-compose.yml` zapewniające natychmiastową synchronizację zmian bez konieczności przebudowy obrazu.
    - Instalacja Claude Code (`@anthropic-ai/claude-code`) poprzez Node.js i npm oraz Google Antigravity CLI (`agy`) wewnątrz kontenera Linuksowego.
    - Propagacja sesji i tokenów uwierzytelnienia z Windows do kontenera w `docker/docker-compose.yml`: montowanie `~/.gemini`, `~/.claude`, `~/.config` oraz przekazywanie zmiennych `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`.
    - Dedykowany skrypt startowy `/usr/local/bin/herder` w kontenerze automatycznie tworzący lub dołączający się do sesji `supervisor` w `hc`.
    - Wsparcie dla Herdr w `src/terminal_bridge.py` (`is_herdr_available`, `herdr_open_worker`, `herdr_close_worker`, `herdr_list_terminals`, `build_herdr_start_command`) oraz `src/launcher.py` przy powoływaniu workerów.
  - Konfiguracja i integracja `tmux` w kontenerze Linuksowym (`docker/appliance.Dockerfile`, `docker/docker-compose.yml`, `docker/.tmux.conf`):
    - Dedykowany plik konfiguracyjny `docker/.tmux.conf` zoptymalizowany pod xterm.js i ciemny motyw AgentPulse (`#121721`, akcenty `#38bdf8`, `#4ade80`).
    - Pełna obsługa myszy (`set -g mouse on`): aktywacja kafelków kliknięciem, płynna zmiana rozmiaru paneli przeciąganiem ramek, zaznaczanie tekstu.
    - Dynamiczne dopasowanie geometrii tmux do 100% szerokości okna przeglądarki (`window-size latest`, `aggressive-resize on`, przekazywanie `cols`/`rows` w URL WebSocket `/ws/terminal` oraz wywołania `resize-window` i `refresh-client`).
    - Ergonomiczna nawigacja bez prefiksu: `Alt + Strzałki` (`M-Left`, `M-Right`, `M-Up`, `M-Down`) oraz powiększanie aktywnego panelu `Alt + Z` (`M-z`).
    - Kopiowanie i montowanie `docker/.tmux.conf` do `/root/.tmux.conf` w kontenerze Appliance (`docker/appliance.Dockerfile`, `docker/docker-compose.yml`).
  - Silnik Orkiestracji Kafelków Herdera (`src/terminal_bridge.py`, `src/launcher.py`, `src/server.py`):
    - Automatyczne uruchamianie wieloagentowej sesji tmux `herder-grid` z panelem głównym Agenta Zarządcy (Herder Supervisor TUI) w `/workspace`.
    - Dynamiczne powoływanie paneli workerów (`tmux split-window -t herder-grid -c ...`) dla zadań w trakcie realizacji (`IN_PROGRESS`), startujących bezpośrednio w dedykowanych katalogach git worktree `.worktrees/<REPO>-<TICKET>`.
    - Automatyczna synchronizacja cyklu życia (Lifecycle Sync): dynamiczne otwarcie kafelka z numerem ticketa przy starcie zadania, reorganizacja siatki (`tmux select-layout tiled`) oraz automatyczne zamykanie kafelka workera po odbiorze zadania (`signoff`).
    - Bezpieczny fallback do pojedynczego terminala, jeśli tmux nie jest dostępny w środowisku uruchomieniowym.
  - Interakcja i Sterowanie w Herderze oraz Web Terminalu (`web/terminal.html`, `web/app.js`):
    - Nowa opcja w menu pulpitu Herdera: `[5/grid]` (oraz klawisz skrótu `g`) wymuszająca wyrównanie/odświeżenie siatki kafelków.
    - Przyciski szybkiego przełączania układów w pasku narzędziowym Web Terminala: `[🪟 Siatka 2x2]`, `[═ Układ Poziomy]`, `[║ Układ Pionowy]`, `[🔍 Powiększ Kafelek (Alt+Z)]`.
    - Wysuwany boczny panel narzędzi Herder Grid z prawej strony ekranu (Right Drawer): pogrupowane sekcje (Układy siatki, Zarządzanie kafelkami, Akcje Herdera, Bufor i narzędzia), boczny uchwyt krawędziowy, skróty klawiszowe F2 / Alt+M / Esc, obsługa akcji kafelków (`split_h`, `split_v`, `kill`, `next`, `copy_mode`) oraz pobieranie logów (.txt) i tryb pełnoekranowy F11.
    - Obsługa zdarzeń klawiatury dla nawigacji `Alt + Strzałki` i powiększania `Alt + Z` bez przechwytywania przez przeglądarkę.
    - Endpointy REST `POST /api/terminal/layout`, `POST /api/terminal/grid/sync` oraz `GET /api/terminal/grid`.
  - Zestaw testów jednostkowych w `tests/test_terminal_pty.py`:
    - Testy poprawności pliku `docker/.tmux.conf` (`mouse on`, `Alt+Strzałki`, kolory paska).
    - Testy generowania poleceń tmux (`new-session`, `split-window`, `select-layout`).
    - Testy cyklu życia paneli workerów (otwieranie, nadanie tytułu, zamykanie po signoff).
    - Testy endpointów REST zmiany layoutu i odczytu kafelków.

## AgentPulse Core 0.2.5 — 2026-11-04

### Dodano
- Konteneryzacja Docker Appliance (Linux) oraz Wbudowany Web Terminal w Przeglądarce (xterm.js + WebSocket PTY) dla Agenta Zarządcy (`AGP-027`):
  - Izolowany kontener Linuksowy Docker Appliance (`docker/appliance.Dockerfile`, `docker/docker-compose.yml`):
    - Multi-stage Dockerfile bazujący na `python:3.12-slim-bookworm` z przypiętym statycznym digestem SHA256 (`@sha256:34386ef...`), wyposażony w Git, Make, Bash, Tmux (wraz z preinstalowaną konfiguracją `mouse on` w `/root/.tmux.conf`), narzędzia kompilacji oraz biblioteki pseudo-terminala (`pty`, `termios`, `fcntl`).
    - Konfiguracja `docker/docker-compose.yml` montująca przestrzeń roboczą `${WORKSPACE_ROOT:-C:/.Code/0_AI_Workspace}:/workspace` oraz `~/.gitconfig:/root/.gitconfig:ro` w trybie bezpiecznym bez montowania całego dysku gospodarza.
    - Zmienna środowiskowa `AGENTPULSE_WORKSPACE_ROOT=/workspace` sterująca ścieżkami bazowymi wewnątrz kontenera.
  - Backendowy Mostek WebSocket PTY w czystym Pythonie (`src/terminal_bridge.py`, `src/server.py`):
    - Natywna implementacja ramkowania protokołu WebSocket (RFC 6455) w Pythonie bez zewnętrznych zależności (D-01) z bezpiecznym handshake `Sec-WebSocket-Accept`.
    - Obsługa endpointu WebSocket `/ws/terminal` z asynchronicznym dwukierunkowym transferem stdin/stdout pomiędzy deskryptorem PTY a klientem w przeglądarce.
    - Obsługa komunikatów sterujących JSON: zmiana geometrii okna terminala `{"type": "resize", "cols": N, "rows": M}` przez wywołanie `fcntl.ioctl(fd, termios.TIOCSWINSZ, ...)` oraz restart sesji `{"type": "restart"}`.
    - REST endpoint `GET /api/terminal/status` raportujący stan dostępności pseudo-terminala PTY, platformę oraz liczbę aktywnych sesji.
    - Zarządca sesji `TerminalBridgeManager` z bezpiecznym sprzątaniem procesów potomnych i deskryptorów PTY po rozłączeniu gniazda.
    - Zastosowanie wielowątkowego serwera `ThreadingHTTPServer` w `src/server.py` zapewniającego pełną responsywność REST API podczas otwartej sesji WebSocket terminala.
    - Wbudowany interaktywny pulpit Agenta Zarządcy (Herder Supervisor TUI) w `src/terminal_bridge.py`:
      - Domyślne uruchamianie interaktywnego pulpitu Zarządcy (`python -m src.terminal_bridge --herder`) przy otwarciu sesji terminala lub wywołaniu komendy `herder` w kontenerze.
      - Wizualizacja w czasie rzeczywistym stanu demona DAG (tryb AUTO/MANUAL, pauza, interwał próbkowania), aktywnych workerów w worktrees (`IN_PROGRESS`), kolejki zadań do odbioru technicznego przez człowieka (`READY_FOR_REVIEW`) oraz odblokowanych zadań w DAG (`FENCED`).
      - Interaktywne menu sterowania: odświeżanie `[1/r]`, dynamiczne przełączanie trybu demona `[2]` przez `POST /api/daemon/control`, pauzowanie/wznawianie `[3]`, natychmiastowe uruchomienie podpowłoki Bash `[4/bash]` z bezpiecznym powrotem do pulpitu Herdera po wpisaniu `exit`, oraz bezpośrednie wykonywanie dowolnych komend powłoki (np. `git status`, `ls`, `docker`).
      - Wbudowany skrypt wykonywalny `/usr/local/bin/herder` w obrazie Docker Appliance (`docker/appliance.Dockerfile`).
  - Frontend Web Terminal w Przeglądarce (`web/terminal.html`, `web/vendor/xterm/`, `web/index.html`, `web/app.js`, `web/styles.css`):
    - Dedykowany pełnoekranowy widok Web Terminala pod adresem `/terminal` oraz przycisk w nagłówku dashboardu: *„💬 Terminal Zarządcy”*.
    - Statycznie osadzone lokalne biblioteki `xterm.js`, `xterm.css` oraz `xterm-addon-fit.js` w `web/vendor/xterm/` (zgodnie ze Standardem 1.8.5 zero zależności od zewnętrznych CDN i pełna praca offline).
    - Dolny pasek stanu terminala ze wskaźnikami połączenia (🟢 Połączono / 🔴 Rozłączono / 🟡 Łączenie), aktualną geometrią terminala, przyciskiem [🔄 Restart Sesji], przyciskiem [📋 Wklej] oraz powrotem do głównego pulpitu.
  - Kontrakt Maszynowy i Testy Parzystości:
    - Rozszerzenie schematu `contracts/pulse-api.schema.json` o definicję `$defs/terminal_status_response` oraz instancji `contracts/pulse-api.json` (wersja 1.3.0) o endpoint `GET /api/terminal/status`.
    - Test parzystości maszynowego kontraktu `test_terminal_status_contract_parity` w `tests/contract/test_pulse_contract.py`.
    - Zestaw testów jednostkowych i integracyjnych w `tests/test_terminal_pty.py` (mockowanie PTY w Linuksie, handshake RFC 6455, kodowanie/dekodowanie ramek, zachowanie kodów ANSI, zamykanie sesji).
  - Główna dokumentacja projektu w `README.md` opisująca architekturę, zależności D-01, stany cyklu życia zadań, Demona DAG, konfigurację, REST/WS API oraz obsługę Docker Appliance i Web Terminala.

## AgentPulse Core 0.2.4 — 2026-11-04

### Dodano
- Automatyczny Demon Nadzorujący (DAG Auto-Dispatcher), `daemon_control.json` i Zakładka Ustawień (`AGP-016`):
  - Autonomiczny demon dysponujący `src/daemon.py` (`TaskDaemon`) monitorujący w tle stan zadań we wszystkich skonfigurowanych repozytoriach za pośrednictwem `src/scanner.py`.
  - Obsługa pliku kontrolnego `daemon_control.json` (wraz z wzorcowym `daemon_control.example.json`) z atomowym zapisem i odczytem (`atomic_read_json`, `atomic_write_json` w `src/io_utils.py`) oraz dynamicznym hot-reloadem w locie:
    - Tryby pracy `mode: "manual" | "auto"` — w trybie `manual` dyspozytor jest wstrzymany (start z poziomu GUI), w trybie `auto` demon samodzielnie uruchamia wolne zadania z grafu DAG.
    - Szybki wyłącznik bezpieczeństwa `global_pause: bool` wstrzymujący pracę dyspozytora niezależnie od trybu.
    - Konfigurowalny interwał próbkowania `poll_interval_sec: int` (domyślnie 5 s).
    - Elastyczna konfiguracja per repozytorium: `enabled`, `execution_mode: "sequential" | "worktree"`, `max_concurrent_agents`.
  - Dyspozytor w trybie sekwencyjnym (`execution_mode: "sequential"` / `max_concurrent_agents: 1`):
    - Weryfikacja czystości repozytorium przez `src/git_ops.py` (`is_repo_clean`) oraz oczekiwanie na zakończenie i odebranie wszystkich zadań w toku (`active_tasks == 0`).
    - Automatyczne uruchomienie procedury `launch_agent_cli` dla pierwszego odblokowanego zadania `FENCED` (`is_blocked is False`).
  - Dyspozytor w trybie równoległym (`execution_mode: "worktree"` / `max_concurrent_agents > 1`):
    - Identyfikacja odblokowanych zadań `FENCED` (`is_blocked is False`) bez kolizji ścieżek (`path_conflicts_with == []`).
    - Wyprowadzanie odrębnych drzew roboczych przez `create_worktree_for_task` w `src/git_ops.py` i start agentów do osiągnięcia limitu `max_concurrent_agents`, z zapobieganiem konfliktom wewnątrz jednego cyklu próbkowania.
  - Endpointy REST w `src/server.py` i parzystość kontraktu maszynowego:
    - `GET /api/daemon/status` — odczyt bieżącego stanu demona, trybu i statystyk współbieżności.
    - `POST /api/daemon/control` — dynamiczna aktualizacja parametrów w `daemon_control.json`.
    - Aktualizacja maszynowego kontraktu `contracts/pulse-api.json` (wersja 1.2.0) oraz schematu `contracts/pulse-api.schema.json` (`$defs/daemon_status_response`, `$defs/daemon_control_request`).
  - Dedykowana zakładka „Demon” w Globalnym Panelu Ustawień (`web/index.html`, `web/styles.css`, `web/app.js`):
    - Pasek zakładek w modalu ustawień (`#settings-modal`): domyślnie aktywna zakładka `⚡ Demon` oraz `⚙️ Agenci i Narzędzia`.
    - Przełącznik trybu dyspozytora (`Ręczny (Manual)` vs `Automatyczny (Auto)`), przełącznik szybkiej pauzy (`global_pause`), suwak z polem numerycznym interwału próbkowania (`poll_interval_sec`).
    - Dynamiczna lista konfiguracji współbieżności i trybów per monitorowane repozytorium.
    - Dynamiczny wskaźnik stanu demona w nagłówku głównym aplikacji (`#daemon-status-badge`, np. `🟢 DEMON: AUTO (1/2)`, `⏸️ DEMON: MANUAL`, `⏸️ DEMON: PAUSED`).
  - Komplet testów jednostkowych i kontraktowych w `tests/test_daemon.py`, `tests/test_server.py` i `tests/contract/test_pulse_contract.py`.

## AgentPulse Core 0.2.3 — 2026-11-04

### Dodano
- Precyzyjne rozróżnienie stanów cyklu życia IN_PROGRESS vs READY_FOR_REVIEW oraz Idempotentny Sign-off Recovery Mode (`AGP-026`):
  - Rozszerzenie schematu kontraktu maszynowego `contracts/pulse-api.schema.json` o dopuszczalną wartość statusu `"READY_FOR_REVIEW"` w enumie oraz aktualizacja instancji kontraktu `contracts/pulse-api.json` (wersja podbita do 1.1.0) i testów parzystości `tests/contract/test_pulse_contract.py`.
  - Rozdzielenie dotychczas zlanego warunku `IN_PROGRESS` w `src/scanner.py` na dwa rozłączne stany:
    - `READY_FOR_REVIEW`: zadanie nie jest zamknięte, lecz posiada commity implementacyjne ze stopką `Refs: <TICKET>` w historii Git oczekujące na weryfikację i podpis człowieka.
    - `IN_PROGRESS`: zadanie znajduje się w trakcie aktywnej pracy w odizolowanym worktree lub lokalnej gałęzi zadaniowej, lecz nie posiada jeszcze commitów implementacyjnych (`has_implementation_commits is False`).
    - `FENCED`: płot zadania istnieje w `docs/tasks/`, brak aktywnego worktree i brak commitów.
    - `NEED_FENCE`: zadanie w backlogu bez pliku płotu.
    - `CLOSED`: zadanie odebrane technicznie i zmerge'owane do gałęzi bazowej.
  - Idempotencja i Recovery Mode w `src/task_manager.py`: obsługa sytuacji przerwanej procedury odbioru — jeśli zadanie w worktree posiada wypełnioną sekcję odbioru (`status: CLOSED`), lecz gałąź nie została scalona do bazy, backend wznawia procedurę (Recovery Mode) bez rzucania błędu CLOSED, wykonując rebase, scalenie `git merge --ff-only` do bazy, sprzątanie worktree i synchronizację Second Brain.
  - Automatyczne semantyczne scalanie konfliktów w `docs/plans/backlog.md` (`merge_backlog_contents` i `resolve_backlog_conflict` w `src/git_ops.py`) podczas procedury `rebase_onto_base`, analogicznie do łączenia `CHANGELOG.md`.
  - Wizualizacja w GUI (`web/index.html`, `web/styles.css`, `web/app.js`):
    - Nowa pulsująca pigułka `.pill-in-progress` (🔵 W REALIZACJI) oraz brak fałszywego przycisku „Odbierz zadanie” i brak fałszywego komunikatu o commitach dla zadań w stanie `IN_PROGRESS`.
    - Zablokowanie formularza odbioru w modalu zadania w stanie `IN_PROGRESS` z informacją o oczekiwaniu na commit agenta.
    - Dedykowane filtry `🔵 W realizacji (IN_PROGRESS)` oraz `🟡 Do odbioru (READY_FOR_REVIEW)` w pasku filtrów statusów zadań.

## AgentPulse Core 0.2.2 — 2026-11-04

### Dodano
- Automatyczny Rebase, Semantyczne Scalanie CHANGELOG.md i Obsługa Konfliktów w Sign-off (`AGP-017`):
  - Automatyczna weryfikacja relacji gałęzi zadaniowej względem bazy (`is_ancestor` przez `git merge-base --is-ancestor main <branch>`) oraz auto-rebase przed procedurą odbioru (`rebase_onto_base` w `src/git_ops.py`).
  - Deterministyczne i bezstratne semantyczne scalanie konfliktów w `docs/CHANGELOG.md` (`merge_changelog_contents` w `src/io_utils.py` oraz `resolve_changelog_conflict` w `src/git_ops.py`): odczyt wersji z indeksu Git (`:2` i `:3`), zachowanie unikalnych wpisów pod nagłówkami komponentów i sekcjami (`Dodano`, `Zmieniono`, `Naprawiono`, `Usunięto`) oraz atomowy zapis i kontynuacja rebase (`git rebase --continue`).
  - Bezpieczny fallback przy konfliktach w kodzie produkcyjnym (`RebaseConflictError`): natychmiastowe wycofanie rebase (`git rebase --abort`), wstrzymanie scalenia i zwrot kodu HTTP 409 w `src/server.py` z listą skonfliktowanych plików.
  - Rozszerzenie schematu kontraktu maszynowego `contracts/pulse-api.schema.json` (`$defs/signoff_conflict_response`) oraz instancji `contracts/pulse-api.json` o obsługę statusu konfliktu w odpowiedzi sign-off.
  - Prezentacja ostrzeżenia o konflikcie w GUI: kontener `#signoff-conflict-box` w modalu odbioru (`web/index.html`, `web/styles.css`, `web/app.js`) z listą plików do weryfikacji i instrukcją dla człowieka.

### Zmieniono
- Modułowa dekompozycja architektury Core i odblokowanie równoległości Git Worktree (`AGP-025`):
  - Dekompozycja monolitycznego modułu `src/task_manager.py` (~1980 linii) na wyspecjalizowane moduły domenowe spełniające standard granulacji (150–350 linii, twardy limit <= 400 linii):
    - `src/io_utils.py` (57 linii) — atomowy zapis tekstu i JSON (`atomic_write_text`, `atomic_write_json`) z bezpieczną podmianą pliku `.tmp` przez `os.replace`.
    - `src/git_ops.py` (391 linii) — definicja kontraktu `GitOpsPort` (runtime-checkable Protocol), adapter `SubprocessGitAdapter`, przygotowanie gałęzi i drzew roboczych (`prepare_worktree`, `prepare_branch`), obsługa `slugify`, `is_tree_clean`, hooków i sprzątania worktree.
    - `src/ideas.py` (189 linii) — operacje skrzynki Quick Capture (`get_ideas_dir`, `build_idea_prompt`, `list_ideas`, `save_idea`, `delete_idea`) z niemutowalną klasą danych `IdeaItem`.
    - `src/fence_parser.py` (263 linii) — parsowanie płotów zadań Markdown (`parse_task_file`, `format_odbiór_section`, `write_task_signoff`, `ensure_backlog_in_task_fence`, `update_backlog`).
    - `src/second_brain_sync.py` (128 linii) — synchronizacja i zatwierdzanie notatek projektu w Second Brain (`update_second_brain`, `commit_second_brain_sync`).
    - `src/launcher.py` (398 linii) — budowanie komend CLI agenta (`AgentCommandBuilder`), rozwiązywanie ról i promptów (`build_agent_prompt`, `resolve_agent_file`), dynamiczne pobieranie modeli AI oraz uruchamianie agenta i planera (`launch_agent_cli`, `launch_planner_cli`).
    - `src/task_manager.py` (360 linii) — kompatybilna wstecznie fasada re-eksportująca symbole oraz koordynator procedury odbioru i scalenia `signoff_task`.
  - Dekompozycja serwera HTTP `src/server.py` poprzez wydzielenie domenowych metod dispatchingu (`_handle_tasks`, `_handle_ideas`, `_handle_launch`, `_handle_config`, `_handle_models`) oraz atomowy zapis konfiguracji `save_config`.
  - Odblokowanie równoległości agentów wykonawczych: usunięcie blokującego `TaskBlockedError` / HTTP 409 w `launch_agent_cli` dla kolizji ścieżek `path_conflicts_with` — w trybie worktree kolizja ścieżek traktowana jest jako ostrzeżenie w logach, a w GUI jako ostrzegawcza pigułka informacyjna bez blokowania przycisku uruchomienia.
  - Naprawa algorytmu kolizji w `src/scanner.py`: wykluczenie zadań w stanie `CLOSED` z badania kolizji ścieżek (`path_conflicts_with = []`) oraz traktowanie plików płotów zadań `docs/tasks/*.md` jako metadanych wykluczonych z konfliktów (`is_metadata_path`).

## AgentPulse Core 0.2.1 — 2026-11-03

### Dodano
- Ergonomia Płotów Zadań i Skrzynki Pomysłów (`AGP-024`):
  - Podział sekcji „Płoty Zadań” na projekty ze strukturą akordeonową (`accordion`), licznikami zadań (np. `4 zadania (1 aktywne)`) oraz domyślnym stanem zwiniętym (*collapsed*).
  - Domyślne ukrywanie zadań w stanie `CLOSED` w rozwiniętych listach projektów w celu ekspozycji zadań aktywnych.
  - Globalny pasek filtrów statusów zadań (`Wszystkie`, `Gotowe (FENCED)`, `W realizacji (IN_PROGRESS)`, `Do odbioru (READY_FOR_SIGNOFF)`, `Odebrane (CLOSED)`, `Brak płotu (NEED_FENCE)`) filtrujący w czasie rzeczywistym we wszystkich projektach.
  - Klikalny identyfikator ticketa w kolumnie „Ticket” (`.ticket-badge-btn`) otwierający pełnoekranowy modal podglądu pliku zadania (`#task-preview-modal`, gabaryty ~92vw x ~88vh) w trybie tylko do odczytu ze scrollowaniem treści i zamknięciem klawiszem `Escape`.
  - Pasek filtrów statusowych (`Wszystkie aktywne`, `Nowe`, `Zaplanowane`, `Zrealizowane`) oraz pigułki statusu pomysłu (`.idea-status-badge`) w Skrzynce Pomysłów Quick Capture (`#planner-modal`), z automatycznym domyślnym ukrywaniem szkiców zrealizowanych.
  - Zabezpieczenie zachowania dotychczasowego statusu pomysłu podczas edycji w `save_idea` (`src/task_manager.py`) oraz obsługa przekazywania statusu w API serwera (`src/server.py`).
- Globalny Panel Ustawień (Koło Zębate), Dynamiczne Modele CLI (`agy models`), Konfigurator Trybów Agenta (`mode`, `effort`) i Dymki Pomocy (`AGP-018`):
  - Globalny przycisk ustawień (⚙️) w głównym nagłówku Dashboardu (`web/index.html`) obok numeru wersji i przycisku Planera Second Brain.
  - Modal Ustawień Globalnych (`#settings-modal`) z obsługą parametrów z pliku `agentpulse.json` przez endpointy REST `GET /api/config` oraz `POST /api/config`.
  - Mechanizm dynamicznego pobierania modeli AI (`GET /api/models/available` / `POST /api/models/available`): deterministyczne wywołanie `agy models`, parsowanie modeli Gemini i Claude oraz zasilanie rozwijanych list `<select id="global-model-select">` i `<select id="planner-model-select">`.
  - Konfiguracja trybów pracy agenta (`agentMode` / `--mode`: `accept-edits`, `auto`, `plan`), poziomu myślenia / wnioskowania CoT (`effort` / `--effort`: `low`, `medium`, `high`, `xhigh`, `max`) oraz flag CLI (`--prompt-interactive` / `-i`, `--sandbox`, `--dangerously-skip-permissions`).
  - System estetycznych dymków z wyjaśnieniami (Tooltips / Popovers) w CSS (`web/styles.css`) dla każdej opcji, etykiety i ikony pomocy `ℹ️`.
  - Automatyczne przekazywanie wybranych globalnie parametrów (`model`, `mode`, `effort`, `interactive`, `sandbox`, `skip_permissions`) w `launchAgentForTask` i obsługa flag w `launch_agent_cli` (`src/task_manager.py`).
  - Niezależny wybór modelu, trybu i poziomu wysiłku w modalu Planera Second Brain (`web/index.html`, `web/app.js`) przekazywany do `launch_planner_cli`.
  - Parzystość maszynowego kontraktu `contracts/pulse-api.json` i schematu `contracts/pulse-api.schema.json` wraz z kompletem testów jednostkowych i parzystości DOM IDs w `tests/`.
- Domyślna izolacja zadań w `git worktree`, bezpieczny sign-off do `main` i odporność na blokady Windows (`AGP-023`):
  - Domyślne tworzenie i konfiguracja odizolowanego drzewa roboczego `.worktrees/<repo>-<TICKET>` w `launch_agent_cli` (`src/task_manager.py`) przy każdym uruchomieniu agenta (`use_worktree=True`), chroniące główne drzewo robocze repozytorium przed modyfikacjami i blokadami.
  - Automatyczny fallback na `git worktree`, gdy główne repozytorium posiada niezatwierdzone zmiany (`is_main_dirty = True`) lub znajduje się na innej gałęzi zadaniowej, eliminujący błędy walidacji 400 przy brudnym repozytorium.
  - Bezpieczny i atomowy sign-off do `main` w `signoff_task` (`src/task_manager.py`): weryfikacja czystości głównego drzewa przed próbą scalenia (błąd HTTP 409 z zachowaniem wpisanych danych w formularzu odbioru w GUI) oraz odwrócenie kolejności operacji — usunięcie worktree następuje wyłącznie po udanym i zweryfikowanym `git merge --ff-only` do gałęzi bazowej `main`.
  - Odporność na blokady plików Windows i endpoint sprzątania `POST /api/tasks/{repo_id}/{ticket}/cleanup-worktree` w `src/server.py`: obsługa sytuacji, gdy otwarty terminal blokuje usunięcie katalogu worktree, z dedykowanym przyciskiem dokończenia sprzątania w GUI (`web/index.html`, `web/app.js`).
  - Rozszerzenie kontraktu maszynowego `contracts/pulse-api.json`, testu parzystości `tests/contract/test_pulse_contract.py` oraz zestawu testów w `tests/test_task_manager.py` i `tests/test_server.py`.

## AgentPulse Core 0.2.0 — 2026-11-03

### Dodano
- Izolacja równoległych agentów przez Git Worktree i automatyczne sprzątanie podczas odbioru (`AGP-015`):
  - Automatyczne tworzenie i zarządzanie odizolowanymi drzewami roboczymi w `<repo_parent>/.worktrees/<repo_name>-<TICKET>` w `launch_agent_cli` (`src/task_manager.py`), gdy główne drzewo robocze repozytorium realizuje inne zadanie w stanie `IN_PROGRESS` lub przekazano parametr `use_worktree=True`.
  - Wyprowadzanie odizolowanego drzewa roboczego z gałęzi bazowej `main` za pomocą `git worktree add -b feat/{ticket}-{slug} <worktree_path> <base_branch>`.
  - Konfiguracja hooków Git Standardu 1.8.5 (`core.hooksPath` oraz `pull.rebase`) w nowo utworzonym drzewie roboczym (`configure_worktree_hooks`).
  - Uruchamianie terminala CLI agenta wykonawczego z katalogiem roboczym ustawionym na `cwd=<worktree_path>`.
  - Detekcja aktywnych drzew roboczych (`scan_worktrees` w `src/scanner.py`) na podstawie odczytu `git worktree list --porcelain` i kojarzenie ścieżki `worktree_path` z odpowiednim ticketem zadania.
  - Deterministyczny branch-aware sign-off z auto-cleanupem w `signoff_task` (`src/task_manager.py`): zapis sekcji `## Odbiór`, aktualizacja `docs/plans/backlog.md` i commit `commit_task_signoff` wewnątrz `<worktree_path>`, usunięcie drzewa roboczego (`git worktree remove`), przełączenie głównego repozytorium na gałąź bazową `main`, scalenie `git merge --ff-only <task_branch>` oraz usunięcie gałęzi lokalnej `git branch -d <task_branch>`.
  - Rozszerzenie schematu kontraktu `contracts/pulse-api.schema.json`, kontraktu `contracts/pulse-api.json` oraz schematu bazy danych SQLite `src/db.py` (tabela `tasks`, migracja kolumny `worktree_path`).
  - Blokada uruchomienia agenta (`TaskBlockedError` / HTTP 409) przy próbie startu zadania posiadającego kolizje dozwolonych ścieżek (`path_conflicts_with`) z aktywnym zadaniem `IN_PROGRESS`.
- Deterministyczny graf zależności zadań (DAG) i blokady wykonawcze (`AGP-014`):
  - Ekstrakcja listy ticketów zależności z nagłówka `> **Wymaga:** <TICKET-1, TICKET-2>` w plikach płotów zadań `docs/tasks/*.md` (`extract_task_dependencies` w `src/scanner.py`).
  - Dynamiczne wyznaczanie flagi `is_blocked: True` oraz listy ticketów `blocked_by: [...]` w `src/scanner.py` (`scan_tasks`) dla każdego zadania, którego jakiekolwiek zadanie nadrzędne nie ma statusu `CLOSED`.
  - Wykrywanie cykli w grafie zależności za pomocą przeszukiwania w głąb DFS (`detect_task_cycles`, flaga `has_dependency_cycle: True`).
  - Detekcja nakładania się dozwolonych ścieżek płotu (`path_conflicts_with: [...]`) względem zadań będących w stanie `IN_PROGRESS` z pominięciem wspólnych plików metadanych `docs/plans/backlog.md` oraz `docs/CHANGELOG.md`.
  - Twarda blokada uruchomienia agenta w `src/task_manager.py` (`launch_agent_cli`) rzucająca wyjątek `TaskBlockedError` (będący `RuntimeError`) przy próbie startu zadania zablokowanego lub z cyklem zależności.
  - Obsługa kodu błędu HTTP 409 (Conflict) w endpoincie `POST /api/tasks/{repo_id}/{ticket}/launch-agent` w `src/server.py` z czytelnym komunikatem o wymaganych poprzednikach.
  - Rozszerzenie schematu `contracts/pulse-api.schema.json` oraz instancji kontraktu `contracts/pulse-api.json` o atrybuty `depends_on`, `is_blocked`, `blocked_by`, `path_conflicts_with`.
  - Aktualizacja schematu i zapytań bazy SQLite w `src/db.py` (kolumny `depends_on`, `is_blocked`, `blocked_by`, `path_conflicts_with` w tabeli `tasks` z automatyczną migracją).
  - Prezentacja stanu blokad w interfejsie GUI: wizualizacja badge'y zależności (`🔒 Wymaga: ...`), kolizji ścieżek oraz automatyczna blokada (`disabled`) przycisku realizacji zadania w widoku listy oraz modalu szczegółów (`web/index.html`, `web/styles.css`, `web/app.js`).
- Automatyczny Git Commit w Second Brain (`commit_second_brain_sync` w `src/task_manager.py`): deterministyczne wykonanie `git add` oraz `git commit` dla zaktualizowanego profilu projektu `01_Projects/<repo>/README.md` w repozytorium Second Brain po zatwierdzeniu odbioru zadania w AgentPulse ze stopką `Refs: <TICKET>`. (`AGP-022`)
- Skrzynka Pomysłów Quick Capture (AGP-021): zastąpiono launcher terminala Planera modułem szybkiej rejestracji, edycji i usuwania pomysłów w Second Brain (`work/<repo>/inbox/*.md`). Dodano endpointy REST API `GET /api/ideas/{repo_id}`, `POST /api/ideas/{repo_id}` oraz `DELETE /api/ideas/{repo_id}/{idea_id}`, przycisk w nagłówku `💡 Nowy Pomysł`, interaktywny modal z listą szkiców oraz funkcję kopiowania ustrukturyzowanego promptu do czatu Architekta (`[📋 Kopiuj prompt do czatu]`). (`AGP-021`)
- Ochrona szkicu i kopia zapasowa prompta Planera: automatyczny zapis wprowadzanego opisu pomysłu w `localStorage` przeglądarki (`agentpulse_planner_draft`) ze zdarzeniem `input`, zapamiętanie ostatniego prompta (`agentpulse_planner_last_prompt`), przycisk czyszczenia szkicu w modalu (`btn-clear-draft`) oraz deterministyczny zapis oryginalnego opisu i pełnego wygenerowanego promptu na dysku w `docs/plans/.last_planner_prompt.md` przed uruchomieniem procesu CLI. (`AGP-020`)
- Pre-flight check i health-check procesu Planera w `src/task_manager.py`: weryfikacja obecności narzędzia CLI w `PATH` (`shutil.which`, zwracająca HTTP 400 w API), weryfikacja istnienia katalogu Second Brain oraz natychmiastowe wykrywanie błędu procesu potomnego (`proc.wait(timeout=0.2)`). (`AGP-020`)
- Wzorzec Hub-and-Spoke w launcherze Planera Second Brain (`launch_planner_cli` i `_handle_launch_planner`): przekazywanie bezwzględnej ścieżki repozytorium docelowego (`target_repo_path`), wstrzykiwanie pełnych ścieżek do Centrali (Second Brain) i Spoke (Repozytorium projektu), narzucenie ustrukturyzowanego wywiadu 3 Warstw z polami wyboru i adnotacją `(Zalecane)`, twarde kryteria wpisów `docs/decisions.md` (ADR) oraz nakaz fizycznego zapisu plików na dysku narzędziami zapisu po zatwierdzeniu. (`AGP-019`)
- Deterministyczna straż gałęzi Git w `launch_agent_cli`: blokada uruchomienia agenta (`RuntimeError` / HTTP 400 w API) w przypadku braku płotu zadania (stan `NEED_FENCE`) lub gdy zadanie posiada już status `CLOSED`, weryfikacja czystości drzewa roboczego oraz twarde wyprowadzanie nowych gałęzi zadań bezpośrednio z gałęzi bazowej (`detect_base_branch`: `main` lub `master`), zapobiegające dziedziczeniu zmian z niescalonych gałęzi. (`AGP-013`)
- Pancerny sign-off branch-aware w `signoff_task`: walidacja stanu zadania przed odbiorem (odrzucenie dla `CLOSED`), automatyczne odnalezienie lokalnej gałęzi zadaniowej (`find_task_branch`), weryfikacja czystości aktywnej gałęzi i blokada odbioru (`RuntimeError` / HTTP 409 w API) przy niescommitowanych zmianach, bezpieczne przełączenie na gałąź zadania, commit odbioru na gałęzi zadaniowej oraz scalenie do wykrytej gałęzi bazowej z usunięciem gałęzi zadania (`merge_to_main_if_needed`). (`AGP-013`)
- Zależności zadań w szablonie płotów: dodano pole `> **Wymaga:** <!-- WYPEŁNIJ: TICKET-1, TICKET-2 lub brak -->` oraz na stałe ścieżkę `- docs/CHANGELOG\.md` w sekcji `## Dozwolone ścieżki` szablonu `docs/tasks/TEMPLATE.md`. (`AGP-012`)
- Wymóg aktualizacji dokumentacji: generator promptu agenta wykonawczego nakazuje bezwzględną aktualizację `docs/CHANGELOG.md` przed commitem z identyfikatorem ticketu w nawiasie, a launcher planera CLI wymaga uwzględnienia zależności (`> **Wymaga:**`) oraz pliku changeloga przy dekompozycji w Warstwie 3 (JAK). (`AGP-012`)
- Pancerny prompt startowy agenta wykonawczego w `src/task_manager.py`: mechanizm `resolve_agent_file` lokalizuje profil agenta w `.claude/agents/`, wykrywa kanon (`GEMINI.md` / `CLAUDE.md`) i generuje twarde reguły ochronne (HARD GUARDRAILS) zabraniające wypełniania sekcji odbioru i zamykania ticketu w backlogu przez asystenta AI. (`AGP-011`)
- Formularz planowania nowej funkcjonalności w GUI: interaktywny modal `#planner-modal` z wyborem repozytorium, powiększonym polem opisu pomysłu (min. 6 linii) oraz wyborem narzędzia CLI (`agy` / `claude`) budujący prompt wywiadu 3 Warstw (DLACZEGO -> CO -> JAK) dla Second Brain. (`AGP-010`)
- Launcher Agenta Wykonawczego CLI: endpoint `POST /api/tasks/{repo_id}/{ticket}/launch-agent` weryfikuje czystość drzewa roboczego, automatycznie tworzy i przełącza na gałąź zadaniową `feat/<TICKET>-<slug>` od `main` oraz otwiera terminal z dedykowanym agentem. (`AGP-009`)
- Czteroetapowy cykl życia zadań: rozróżnienie stanów `NEED_FENCE` (brak pliku płotu), `FENCED` (zapłotowane, brak kodu), `IN_PROGRESS` (commity implementacyjne w historii) oraz `CLOSED` (odebrane) wraz z detekcją ról wykonawczych (`extract_task_role`). (`AGP-009`)
- Deterministyczny sign-off w GUI: interaktywny formularz 4 pytań odbioru Standardu 1.8.5, endpoint `POST /api/tasks/{repo_id}/{ticket}/signoff` zapisujący sekcję odbioru, wykonujący commit na gałęzi roboczej, fast-forward merge do `main`, aktualizację `docs/plans/backlog.md` i profilu w Second Brain bez modeli LLM. (`AGP-007`)
- Launcher Planera Second Brain CLI: endpoint `POST /api/tasks/{repo_id}/launch-planner` uruchamiający okno terminala (`wt.exe` / `powershell.exe`) z agentem planującym w katalogu Second Brain. (`AGP-007`)

### Zmieniono
- Generator promptu agenta (`build_agent_prompt`): usunięto mylące polecenie przełączania gałęzi (ponieważ repozytorium jest już zacheckoutowane na gałąź zadania przez launcher przed otwarciem CLI). (`AGP-012`)
- Weryfikacja commitów implementacyjnych (`is_fence_or_backlog_path` w `src/scanner.py`): rozszerzono ignorowanie commitów dotykających wyłącznie płotów, backlogu, changeloga (`docs/CHANGELOG.md`) i decyzji (`docs/decisions.md`), zapobiegając fałszywemu przejściu zadania w stan `IN_PROGRESS`. (`AGP-012`)
- Refaktoryzacja UX panelu odbioru: przeniesiono przycisk launchera Planera do nagłówka głównego dashboardu obok wersji aplikacji, powiększono pola formularza odbioru do `rows="4"` (`min-height: 105px`), poszerzono modal do 760px i zaimplementowano automatyczne zamykanie okna po udanym odbiorze potwierdzonym commitem. (`AGP-008`)
- Podbicie wersji bazowej komponentu do `0.2.0`. (`AGP-007`)

### Naprawiono
- Automatyczny rebase gałęzi zadaniowej i bezpieczny powrót przy błędzie merge w procedurze odbioru (`signoff_task` oraz `merge_to_main_if_needed` w `src/task_manager.py`): dodano automatyczny rebase gałęzi zadaniowej na bazową (`main`/`master`), gdy gałąź bazowa otrzymała commity w międzyczasie, zapobiegając błędom `Diverging branches can't be fast-forwarded`, oraz wprowadzono natychmiastowe przywrócenie gałęzi zadaniowej przy jakimkolwiek niepowodzeniu scalenia, co zabezpiecza repozytorium przed pozostaniem w stanie rozbieżnym na gałęzi bazowej. (`AGP-014`)
- Obsługa znaków ucieczki w sekcji odbioru zadania (`write_task_signoff` w `src/task_manager.py`): zastosowano funkcję lambda (`lambda _: new_section`) jako zamiennik w `re.sub`, co eliminuje błąd `re.PatternError: bad escape \d` przy wprowadzaniu w formularzu odbioru sekwencji regex (np. `\d`, `\s`) oraz ścieżek z ukośnikami odwrotnymi. (`AGP-014`)
- Obsługa kodowania UTF-8 i eliminacja błędu NoneType w procedurze odbioru zadań: dodano parametry `encoding="utf-8"` i `errors="replace"` oraz asekurację przed `None` do wszystkich wywołań `subprocess.run` w `src/task_manager.py` i `src/scanner.py`, zabezpieczono automatyczne dopisywanie `docs/plans/backlog.md` do płotu zadania (`ensure_backlog_in_task_fence`) oraz poprawiono formatowanie komunikatów odrzucenia commita przez bramki Gita w panelu GUI AgentPulse. (`AGP-021`)
- Sanitizacja cytatów CLI w launcherze Planera: automatyczna konwersja podwójnych cudzysłowów `"` na pojedyncze `'` w generowanym prompcie planisty (`sanitized_prompt = prompt_text.replace('"', "'")`), eliminująca błąd podziału parametrów przez `CommandLineToArgvW` w Windows Terminal skutkujący awarią `Error: unexpected argument "definicja"` w `agy.exe`. (`AGP-020`)

## AgentPulse Core 0.1.0 — 2026-10-29

### Dodano
- Monitorowanie wielu repozytoriów: parametry CLI `--repos` oraz `--discover` do auto-discovery podkatalogów `.git`, plik konfiguracyjny `agentpulse.json` (wzorzec `agentpulse.example.json`) oraz wątek `BackgroundScanner` do cyklicznego odświeżania bazy SQLite WAL w tle. (`AGP-006`)
- Dashboard WWW w architekturze zero-dependency: bezciężki interfejs użytkownika w `web/index.html`, `web/styles.css` i `web/app.js` (czysty HTML5, CSS3, Vanilla JS) konsumujący `GET /api/pulse` i prezentujący metryki, repozytoria, płoty zadań oraz kontrakty. (`AGP-005`)
- Serwer HTTP REST w `src/server.py`: lekki serwer HTTP udostępniający endpoint `GET /api/pulse`, obsługę CORS dla żądań przeglądarkowych oraz serwowanie statycznych zasobów interfejsu WWW. (`AGP-004`)
- Moduł bazy danych SQLite WAL (`src/db.py`): obsługa zapisu stanu workspace'u z wymuszonym trybem współbieżności WAL, `busy_timeout=5000` i `synchronous=NORMAL` (decyzja `D-02`). (`AGP-003`)
- Skaner repozytoriów Git (`src/scanner.py`): automatyczna ekstrakcja płotów zadań `docs/tasks/*.md`, odchyleń w kontraktach maszynowych `contracts/*.json` oraz stopek nawyków seniora (`Wyrocznia:`, `Mutacja:`, `Na-stanowisku:`, `Nie-na-urządzeniu:`). (`AGP-003`)
- Maszynowy kontrakt Pulse REST API: definicja kontraktu granicy `contracts/pulse-api.json`, schemat `contracts/pulse-api.schema.json` oraz testy parzystości producent-konsument w `tests/contract/test_pulse_contract.py`. (`AGP-002`)
- Inicjalizacja repozytorium: struktura projektu w rygorze Standardu 1.8.5, bramki lokalne Git hooks (`scripts/hooks/pre-commit`, `commit-msg`), konfiguracja `gates.conf`, Orkiestra Agentów oraz przykładowy kontrakt `contracts/example-fields.json`. (`AGP-001`)

### Naprawiono
- Zamknięto zarejestrowane odstępstwa konsumenta w `contracts/pulse-api.json`, osiągając docelowy zerowy stan odchyleń (`"deviations": []`). (`AGP-005`)
- Zamknięto odstępstwo producenta w `contracts/pulse-api.json` po implementacji endpointu `GET /api/pulse`. (`AGP-004`)
- Wyrównano skalę pola 84 (0.1) w przykładowym konsumencie i usunięto startowe odstępstwo w `contracts/example-fields.json`. (`AGP-001`)

## Niewydane — 2026-11-07 (AGP-028)

### Dodano
- Płoty wielorolowe: linia `> **Rola:** <wykonawca> ➔ <recenzent>` (także `->` i `→`) oraz para
  `> **Rola implementacji:** <a>` + `> **Rola weryfikacji:** <b>` są rozpoznawane; zadanie zwraca `primary_role`,
  `verifier_role` (`null` dla płotu jednorolowego), `verifier_kind` (`writer`, gdy profil `.claude/agents/<b>.md`
  ma w `tools:` `Write` lub `Edit`; inaczej i przy braku profilu `readonly`) oraz `verification_round` (`AGP-028`).
- Stany `IN_VERIFICATION` i `QA_FAILED` dla płotów z recenzentem (D-09), wyznaczane ze stopek commitów z `Refs:`:
  `Etap: implementacja-gotowa` ⇒ `IN_VERIFICATION`, `Weryfikacja: PASS` + `Recenzent: <rola>` ⇒ `READY_FOR_REVIEW`,
  `Weryfikacja: FAIL` ⇒ `QA_FAILED`, kolejny `Etap:` ⇒ nowa runda `IN_VERIFICATION`. Werdykt może być pustym
  commitem (`--allow-empty`); `PASS` bez `Recenzent:` i werdykt poza trwającą rundą są pomijane. Stopki są czytane
  w tym samym, jedynym przejściu `git log` skanu (`AGP-028`).
- Kontrakt `pulse-api` 1.9.0: enum statusu rozszerzony o `IN_VERIFICATION` i `QA_FAILED`, nowe opcjonalne pola
  zadania `primary_role`, `verifier_role`, `verifier_kind`, `verification_round` (`AGP-028`).
- `docs/tasks/TEMPLATE.md`: komentarz linii roli opisuje format wielorolowy z przykładem
  `> **Rola:** python-backend-developer ➔ contract-fence-reviewer` (`AGP-028`).

### Zmieniono
- Status zadania liczy jedna funkcja `compute_task_status` (`src/fence_parser.py`), używana przez skaner (płoty
  i wiersze backlogu), `parse_task_file` (także ścieżka zapasowa bez wpisu w pamięci skanu) i `GET /api/tasks`
  dla ticketu tylko z backlogu; płoty jednorolowe zachowują dotychczasowe przejścia
  `FENCED` → `IN_PROGRESS` → `READY_FOR_REVIEW` → `CLOSED` (`AGP-028`).
- Zadanie z recenzentem nie trafia do odbioru po pierwszym commicie implementacji — bez stopki `Etap:` pozostaje
  `IN_PROGRESS` niezależnie od liczby commitów; commit z `Refs:` zmieniający tylko płot, backlog lub CHANGELOG
  zostawia je w `FENCED`, jak płot jednorolowy (`AGP-028`).
- `GET /api/pulse` dokłada do zadań z pamięci skanu pola `primary_role`, `verifier_role`, `verifier_kind`,
  `verification_round`; kontrakt rejestruje odstępstwo konsumenta (`web/app.js` nie zna jeszcze nowych stanów
  i pól — AGP-052) (`AGP-028`).
- Stała `ACTIVE_STATUSES` (`IN_PROGRESS`, `IN_VERIFICATION`, `QA_FAILED`, `READY_FOR_REVIEW`) wspólna dla demona
  (liczba aktywnych zadań), skanera (kolizje ścieżek) i serwera (liczniki `active_fences` / `open_tasks` w
  `/api/pulse` liczą także `IN_VERIFICATION` i `QA_FAILED`) (`AGP-028`).
- Parser roli przeniesiony ze `src/scanner.py` do `src/fence_parser.py`; `src.scanner.extract_task_role` pozostaje
  jako re-eksport, a dla formatu wielorolowego zwraca rolę wykonawcy zamiast zgadywać ją ze ścieżek (`AGP-028`).

## Niewydane — 2026-11-07 (AGP-061)

### Dodano
- `src/herdr_spaces.py` — jedno źródło mapowania karta ↔ przestrzeń ↔ repozytorium: `SUPERVISOR_SPACE = "Supervisor"`,
  `space_label_for_repo` (nazwa katalogu repozytorium bazowego), `ensure_space` (istniejąca przestrzeń albo
  `workspace.create`, bez duplikatów), `ensure_supervisor_space` (migracja sesji), `open_tab_in_space`,
  `space_of_tab`, `repo_for_space`, `panes_in_space`. Karta główna nowej przestrzeni przejmuje etykietę karty
  (bez pustej karty „1” obok) (`AGP-061`).
- Testy: `tests/test_herdr_spaces.py` (atrapa gniazda odtwarzająca zmierzone odpowiedzi Herdr 0.9.5, scenariusze a–h
  z płotu) oraz w `tests/test_agent_limits.py` repozytorium po przestrzeni (i) i łatka na modułach docelowych (j)
  (`AGP-061`).

### Zmieniono
- Każda karta Herdr powstaje w przestrzeni: karta zadania (`_herdr_open_worker_locked`), karty istniejących worktree
  (`sync_active_worktrees_to_herdr`) i Terminal Gita (`create_terminal_tab`) — w przestrzeni repozytorium bazowego
  (`AgentPulse`, `monthly_report`, …); nowa karta Zarządcy po zmianie AI (`_replace_supervisor_pane`) i start
  Zarządcy na pustej sesji — w przestrzeni `Supervisor`. Koniec `workspace.create` z etykietą „AgentPulse” (`AGP-061`).
- Migracja istniejącej sesji przy `ensure_herdr_supervisor`: przestrzeń z kartą `supervisor`, w której poza kartami
  systemowymi (`supervisor`, `planner`) nic nie ma, jest przemianowywana na `Supervisor`; w przeciwnym razie (albo gdy
  zmiana nazwy się nie uda) kafel Zarządcy jest przenoszony `pane.move` do nowej przestrzeni `Supervisor` (`AGP-061`).
- Zarządca rozpoznawany po etykiecie `supervisor` (najpierw w przestrzeni `Supervisor`): koniec fallbacku
  `tabs[0]` / `w1:t1` / `w1:p1` w `ensure_herdr_supervisor`; reguła pozycyjna w `HerdrClient.resolve_tab_id` i „indeks
  0 ⇒ supervisor” w `HerdrClient.list_terminals` zostają wyłącznie dla sesji z jedną przestrzenią. `list_terminals`
  zwraca `workspace_id` karty; `worker_tabs_from_snapshot` — `workspace_id` i `space` (`AGP-061`).
- Układy (`gather-all`, `main-vertical`, `tiled`, `disperse-tabs` i pozostałe) działają wyłącznie na kaflach przestrzeni
  z fokusem; kaflem głównym jest Zarządca w przestrzeni `Supervisor`, a w przestrzeni repozytorium — pierwszy kafel
  tej przestrzeni. `repair_herdr_tab_labels` nadaje etykietę `supervisor` tylko karcie przestrzeni `Supervisor` (gdy
  ta istnieje) (`AGP-061`).
- `src/agent_limits.py`: `worker_repo` ustala repozytorium najpierw po przestrzeni karty, potem — jak dotąd — po
  ścieżce worktree i po płocie; kafel w `.worktrees/` innego repozytorium wygrywa z przestrzenią (karty z płaskiej
  sesji sprzed zmiany, `WARNING`). Importy z modułów docelowych (`herdr_ops`, `herdr_layout`, `herdr_workers`,
  `herdr_spaces`) zamiast leniwych importów z fasady `terminal_bridge`; poprawiony docstring. Fasada i migawka
  `tests/snapshots/facade_names.json` bez zmian (`SYSTEM_TABS` mieszka w `herdr_spaces`, `herdr_layout` go
  reeksportuje) (`AGP-061`).
- Poprawki przed odbiorem: `ensure_herdr_supervisor` bierze katalog Zarządcy zawsze z
  `herdr_ops.get_workspace_root()`, a nie z argumentu `workspace` (launcher podawał ścieżkę worktree ⇒ przestrzeń
  `Supervisor` z `cwd` w `.worktrees/`, a `repair_herdr_tab_labels` przemianowywał kartę Zarządcy na ticket).
  Sprawdzenie i utworzenie przestrzeni (`ensure_space`, `open_tab_in_space`, `ensure_supervisor_space`) to jedna sekcja
  krytyczna `threading.Lock`: dwa równoległe starty dają jedno `workspace.create`. Pusta przestrzeń domyślna (jedna
  karta „1”, nazwa spoza monitorowanych repozytoriów, np. `~` z TUI) jest przemianowywana na `Supervisor`,
  a jej karta na `supervisor`, zamiast tworzenia drugiej przestrzeni obok (`AGP-061`).
- Degradacja: błąd `workspace.create` albo `tab.create` z `workspace_id` ⇒ `WARNING` (`agentpulse.herdr_spaces`) i karta
  w przestrzeni z fokusem; sesja, której karty nie mają `workspace_id` (Herdr sprzed przestrzeni), dostaje karty jak
  dotąd, bez `workspace.create`. 409 `agent_limit` i 503 `terminal_unavailable` bez zmian (`AGP-061`).

### Pomiar API (krok 0, przed pierwszym diffem kodu)
- Herdr 0.9.5, protocol 22: `herdr api schema --json` oraz izolowany `herdr server` (osobny `HOME`, sesja
  Właściciela nietknięta), 2026-11-07 (`AGP-061`):
  (i) `tab.create` przyjmuje `workspace_id` (ta sama nazwa co w `pane.move` → `new_tab`); nieznany identyfikator ⇒
  błąd `workspace_not_found`; (ii) zmiana nazwy przestrzeni istnieje: `workspace.rename` (`workspace_id`, `label`)
  ⇒ `workspace_info`; (iii) `session.snapshot` podaje `tabs[].workspace_id`, `panes[].workspace_id` i
  `workspaces[].label`.
- Dodatkowo zmierzone: `workspace.create` tworzy przestrzeń razem z kartą główną o etykiecie „1” (wynik
  `workspace_created`: `workspace`, `tab`, `root_pane`) i **nie** deduplikuje etykiet (dwa wywołania ⇒ dwie przestrzenie
  „Supervisor”); `pane.move` z `destination: {"type": "new_workspace", "label", "tab_label"}` tworzy przestrzeń
  z przeniesionym kaflem, który dostaje nowy `pane_id` (`w4:p1` → `w5:p1`); zamknięcie ostatniej karty zamyka
  przestrzeń (`AGP-061`).
- Przestrzeń domyślna (pomiar przed odbiorem, izolowany `herdr server`): świeży serwer **nie ma** żadnej przestrzeni
  (`workspaces: []`); pierwsze podłączenie klienta TUI (`herdr`) tworzy przestrzeń `~` z jedną kartą „1” w katalogu
  klienta i ta przestrzeń zostaje po odłączeniu. Tak powstała przestrzeń `w3` „~” w sesji appliance (`AGP-061`).

## Niewydane — 2026-11-16 (AGP-117, tylko podział plików frontendu; Core bez zmiany wersji)

### Zmieniono
- `web/app.js` (3717 → 393 linie) podzielony bez zmiany treści kodu na 13 klasycznych skryptów `<script src>` (bez `type="module"`, `defer`, `async`), ładowanych w `web/index.html` bezpośrednio po `qa_pipeline.js` w kolejności: `app.js` (stan wspólny, `API_ENDPOINT = '/api/pulse'`, odpytywanie widocznej karty, zakładki, odznaka demona, przełącznik AI), `app_pulse.js`, `app_tasks.js`, `app_task_preview.js`, `app_task_modal.js`, `app_signoff.js`, `app_settings_general.js`, `app_settings_daemon.js`, `app_models.js`, `app_planner_ideas.js`, `app_ideas_list.js`, `app_launch.js`, `app_init.js` (start `DOMContentLoaded`), każdy ≤ 400 linii. Przypisania `window.*` zostały w plikach swoich funkcji. Zachowanie dashboardu bez zmian; po aktualizacji wymagane przeładowanie strony bez pamięci podręcznej (Ctrl+F5). Kontrakt `pulse-api` bez zmian (`consumer` = `web/app.js`): konsumentem jest grupa skryptów `app.js` + `app_*.js`, którą testy statyczne, kontraktowe i serwera czytają przez `script_group_source` (`tests/web_sources.py`); lista startowa bramki jakości straciła 32 pozycje `web/app.js` (plik i 31 funkcji przeniesionych do nowych plików) (`AGP-117`).

## Niewydane — 2026-11-17 (AGP-116, start agenta w drzewie zadania; Core bez zmiany wersji)

### Naprawiono
- Agent zadania (worker i recenzent QA) uruchomiony w panelu Herdr startuje w drzewie swojego zadania także wtedy, gdy start otwiera nową przestrzeń Herdr. Dotąd karta główna nowej przestrzeni miała katalog przestrzeni (dla produktu w układzie `flat` — `/workspace`), powłoka panelu przechodziła do `/workspace/AgentPulse`, a `agy` / `claude` startował w głównym repozytorium (`main`): `agy` pokazywał okno zaufania folderu w trakcie pracy i po kliknięciu dopisywał drzewo do globalnego `settings.json`, a względna ścieżka albo `git commit` agenta mogły trafić do `main`. Polecenie wpisywane do powłoki panelu zaczyna się teraz od `cd <drzewo zadania> &&` (nowa funkcja `in_task_dir` w `src/agent_command.py`; ścieżka cytowana `shlex.quote`); dotyczy nowej lub przejętej karty i bezczynnej powłoki istniejącej karty (`src/herdr_workers.py`) oraz karty recenzenta `<TICKET>-qa` (`src/qa_handoff.py`). Ścieżka zapasowa `hc run --cwd`, tmux i logika przestrzeni Herdr bez zmian (`AGP-116`).

## Niewydane — 2026-11-18 (AGP-128, polecenie z API w nowej karcie Herdr; Core bez zmiany wersji)

### Naprawiono
- Polecenie z `POST /api/terminal/pane/action` (`new_tab` / `create_tab` z polem `command`) jest wykonywane w nowej karcie Herdr, a nie tylko wpisywane: `create_terminal_tab` (`src/herdr_workers.py`) w obu ścieżkach Herdr (`workspace_id` i `open_tab_in_space`) wysyła `pane.send_input` bez nieobsługiwanego w Herdr 0.9.5 parametru `submit` oraz `pane.send_keys` z `["enter"]` (`AGP-128`).

## Niewydane — 2026-11-18 (AGP-125, scalanie trójstronne backlogu przy odbiorze; Core bez zmiany wersji)

### Naprawiono
- Odbiór z konfliktem w `docs/plans/backlog.md` nie cofa już wierszy zmienionych na gałęzi bazowej: `resolve_backlog_conflict` w `src/git_ops.py` odczytuje etap `:1` wspólnego przodka obok `:2` i `:3` i deleguje scalanie trójstronne do `src/domain/backlog_merge.py` (`merge_backlog_three_way`), zachowując zmiany wyłączne dla bazy albo zadania, usunięcia względem przodka, porządek wierszy oraz dotychczasową regułę `**ZAMKNIĘT` (`AGP-125`).
- Rozbieżna zmiana tego samego wiersza (bez wyłącznego `**ZAMKNIĘT`), zmiana przeciw usunięciu oraz rozbieżna zmiana bloku nagłówka lub stopki zgłaszają konflikt (`BacklogMergeConflict` / `RebaseConflictError` z `docs/plans/backlog.md` po przerwaniu rebase) do rozstrzygnięcia przez człowieka zamiast nadpisywania zmian gałęzią zadania; w przypadku pliku dodanego po obu stronach bez etapu `:1` pozostaje fallback dwustronny z wpisem w logu (`AGP-125`).

## Niewydane — 2026-11-18 (AGP-109, werdykt recenzenta QA z kodem próby; Core bez zmiany wersji)

### Zmieniono
- Werdykt recenzenta QA wymaga losowego 8-znakowego kodu próby (`WERDYKT-<nonce>: PASS|FAIL` z opcjonalnymi punktorami, pogrubieniem i znakami `` ` `` wokół linii): `ReviewRun.start()` generuje nowy kod przez `new_verdict_nonce()` (`secrets.token_hex(4)`), zapisuje go w pierwszym raporcie `starting` przed `pane_id` oraz przekazuje w opisie słownym do pełnego promptu i krótkiego zlecenia w panelu (`AGP-109`, R8).
- `parse_verdict(screen, nonce)` przyjmuje wyłącznie ostatnią linię z bieżącym kodem próby po ostatnim znaczniku końca zlecenia, pomijając echo zlecenia, linie bez kodu oraz linie z obcym kodem; `_defang` neutralizuje w cytowanych fragmentach również linie w formacie `WERDYKT-<kod>:` (`AGP-109`).
- Trwały rekord nadzoru w `.apcfg/qa_dispatch.json` (`_RECORD_FIELDS` w `src/qa_dispatch_state.py`) przechowuje pole `nonce` bez zmiany `updated_at` i bez publikacji w `/api/pulse` (`snapshot` oraz `last_error` przy `no_verdict` nie ujawniają wartości kodu); przy adopcji po restarcie (`watch` / `finish`) `QASupervisor` używa zapisanego kodu, przy `nonce=None` (rekord sprzed zmiany) czyta dawny format z ostrzeżeniem w logu, a przy czyszczeniu pól panelu zeruje `nonce=None` (`AGP-109`).

## Niewydane — 2026-11-24 (AGP-075, Usunięcie trybu Windows z kodu AgentPulse (D-13): bez gałęzi `win32`, `wt.exe`, `powershell` i `cmd.exe`; Core bez zmiany wersji, kontrakt `pulse-api` 1.30.1)

### Zmieniono
- Komunikaty, etykiety i komentarze mechanizmu przenośności worktree (`src/git_ops.py`, `src/task_manager.py`, `src/scanner.py`, `web/app.js`): zastąpiono odwołania do systemu Windows ogólnym opisem relacji host / kontener bez zmiany zachowania `ensure_worktree_usable`, `WorktreePathMismatchError`, powodu `worktree_path_mismatch` ani endpointu `cleanup-worktree` (`AGP-075`, D-13).
- Kontrakt `contracts/pulse-api.json` (`1.30.0` → `1.30.1`, `updated: 2026-11-24`): zastąpiono przykładowe ścieżki `C:/.Code/0_AI_Workspace/...` ścieżkami `/workspace/...` oraz uogólniono opis `POST /api/tasks/{repo_id}/{ticket}/cleanup-worktree` bez zmian w schemacie, polach, powodach i kodach odpowiedzi; zaktualizowano asercję wersji w `tests/contract/test_pulse_contract.py` (`>= (1, 30, 0)`) (`AGP-075`).
- Testy i strażnik terminala (`tests/conftest.py`, `tests/README.md`, `tests/test_task_manager.py`, `tests/test_terminal_guard.py`, `tests/test_terminal_pty.py`, `tests/test_second_brain_sync.py`, `tests/test_cli_tool.py`, `tests/test_worktree_portability.py`): usunięto `powershell`/`pwsh`/`cmd` z `SHELL_PROGRAMS`, przepisano testy uruchomień CLI i strażnika na wariant POSIX (`$SHELL -c`) oraz usunięto przypadki `win32`/`wt.exe`/`powershell`/`cmd.exe` (`AGP-075`).

### Naprawiono
- Strażnik testów gniazda Herdr (`src/herdr_client.py`): usunięto zakodowany na stałe literał `/root/.config/herdr/herdr.sock` na rzecz porównania wyłącznie z `home_socket_path()` i `get_default_socket_path()`, naprawiając test `tests/test_herdr_tab_lifecycle.py::test_no_hardcoded_root_paths_outside_home_branch` i aktualizując test strażnika w `tests/test_terminal_pty.py` (`AGP-075`).

### Usunięto
- Martwe gałęzie uruchamiania serwera bezpośrednio na Windows (`src/agent_command.py`, `src/herdr_ops.py`, `src/herder_tui.py`, `src/claude_trust.py`, `src/pty_ws.py`, `src/herdr_supervisor.py`, `src/herdr_workers.py`, `src/second_brain_sync.py`): usunięto wykrywanie `wt.exe`/`wt`, `powershell.exe`, `cmd.exe`, gałęzie `sys.platform == "win32"`, blok naprawy `gitdir: [A-Za-z]:/` w `_GIT_BASH_RC_CONTENT`, obejście braku `fcntl` w `src/claude_trust.py`, stałą `WINDOWS_SECOND_BRAIN_DIR` oraz parametr `platform` w `src/second_brain_sync.py` (z zachowaniem odrzucania ścieżek DOS w `is_dos_path` / `_sanitize`) (`AGP-075`, D-13).
- Jednorazowy skrypt migracji profilu hosta `scripts/migrate_host_profile.py`, jego zestaw testów `tests/test_migrate_host_profile.py` oraz odpowiadający rozdział i wywołanie testu w `docker/README.md` (`AGP-075`, D-13).

## Niewydane — 2026-11-27 (AGP-124, laboratorium sond `lab` w `sysbox-runc` (`D-27`), klient `docker`/`docker compose` w obrazie `appliance` i usunięcie `safe.directory "*"` zamykające resztę `R4`; Core bez zmiany wersji)

### Dodano
- Usługa `lab` (`container_name: agentpulse-lab`, `hostname: lab`, przypięty digestem `docker:29-dind`, `runtime: sysbox-runc` bez `privileged`, bez `ports:`, bez montowań `/workspace`, plików hosta ani `/var/run/docker.sock`) w `docker/docker-compose.yml`: 100 % ulotny stan w RAM (`tmpfs` `/var/lib/docker` z `size=${LAB_DISK_LIMIT:-2g}` oraz jedyny wolumen top-level `lab-certs` na `tmpfs` `16m`), limity `LAB_MEM_LIMIT:-4g` / `LAB_CPUS:-2` / `LAB_PIDS_LIMIT:-1024`, ograniczenie logów `json-file` `20m` × `5` i wydzielona sieć `lab_net` odcięta od `proxy` (`D-27`, `AGP-124`).
- Przypięty klient `docker` (`DOCKER_CLI_VERSION=29.10.1`, wyłącznie binarka `docker/docker` w `/usr/local/bin/docker`, bez `dockerd`) oraz wtyczka `docker compose` (`DOCKER_COMPOSE_PLUGIN_VERSION=5.8.0` w `/usr/local/lib/docker/cli-plugins/docker-compose`) z weryfikacją SHA-256 w `docker/appliance.Dockerfile` (`AGP-124`).
- Opcjonalne puste zmienne limitów laboratorium (`LAB_MEM_LIMIT=`, `LAB_CPUS=`, `LAB_PIDS_LIMIT=`, `LAB_DISK_LIMIT=`) w `docker/env.example` oraz rozdział `## Laboratorium sond (D-27, AGP-124)`, wpisy pinów i wpis testów w `docker/README.md` (`AGP-124`).
- Zestaw statycznych testów konfiguracji laboratorium `tests/test_lab_config.py` oraz aktualizacje `tests/test_appliance_config.py` (dopuszczenie wyłącznie ulotnego wolumenu `tmpfs` `lab-certs` przy dalszym blokowaniu trwałych wolumenów D-10 oraz 4 zmiennych `LAB_*`) i `tests/test_proxy_config.py` (kolejność usług `["agentpulse", "proxy", "lab"]` i limity `logging:` na wszystkich 3 usługach) (`AGP-124`).

### Zmieniono
- `docker/docker-compose.yml`: dodano zmienne TLS (`DOCKER_HOST=tcp://lab:2376`, `DOCKER_TLS_VERIFY=1`, `DOCKER_CERT_PATH=/run/lab-certs`), montowanie tylko do odczytu `lab-certs:/run/lab-certs:ro` oraz sieci `default` i `lab_net` w usłudze `agentpulse` (bez `depends_on: lab`) (`AGP-124`).

### Usunięto
- `docker/appliance.Dockerfile`: usunięto `git config --system --add safe.directory "*"` (zamyka resztę ryzyka `R4` po migracji na natywny Linux `uid/gid 1000`, pomiar `DZ-11`) oraz usunięto nieaktualny zapis z `docker/README.md` (`AGP-124`).

## Niewydane — 2026-11-27 (AGP-163, wykrywanie pytań workerów w cyklu demona, `GET /api/herdr/questions` wyłącznie czyta bufor; Core `0.27.0` → `0.28.0`, kontrakt `pulse-api` `1.34.0` → `1.35.0`)

### Dodano
- Krok `_step_questions(global_pause)` oraz parametr nazwany `question_cycle` w `TaskDaemon` (`src/daemon.py`): demon zbiera pytania workerów w każdym cyklu w trybie `manual` i `auto`, pomijając krok przy `global_pause: true`, a wyjątek kroku loguje ostrzeżeniem bez przerywania cyklu (`AGP-163`).
- Funkcja `build_question_cycle(db_path)` w `src/api/server/background_scanner.py` przekazująca wspólną ścieżkę bazy SQLite do `get_question_buffer(db_path=...)` i zwracająca `0` bez uruchamiania `hc ls`, gdy gniazdo Herdr jest niedostępne (`AGP-163`).
- Zestaw testów `tests/test_daemon_questions.py` weryfikujący krok `_step_questions` (`manual`/`auto`/`global_pause`/wyjątek/brak `question_cycle`), `build_question_cycle` (z gniazdem i bez), brak wywołań Herdr w `GET /api/herdr/questions` oraz parzystość kontraktu `pulse-api.json` (`AGP-163`).

### Zmieniono
- `src/api/server/terminal_routes.py` (`_handle_herdr_questions_get`): usunięto tworzenie `HerdrClient` i wywołanie `process_pending_questions_cycle` — `GET /api/herdr/questions` jest teraz czystym odczytem bufora o niezmienionej strukturze odpowiedzi (`AGP-163`).
- `src/api/server/background_scanner.py` (`create_daemon`) i `src/server.py` (`run_server`): przekazano `db_path=actual_db_path`, dzięki czemu cykl demona i odczyt HTTP korzystają z tego samego magazynu SQLite (`AGP-163`).
- `src/planner_consultant.py`: zaktualizowano docstring `spawn_daemon_thread` (wątek tła dla cyklu demona zamiast `GET /api/herdr/questions`) (`AGP-163`).
- `src/__version__.py` (`0.27.0` → `0.28.0`) oraz `contracts/pulse-api.json` (`1.34.0` → `1.35.0`, `updated: 2026-11-27`): doprecyzowano opis `GET /api/herdr/questions` o wyłączny odczyt bufora i wykrywanie pytań w cyklu demona (`AGP-163`).

## Niewydane — 2026-11-27 (AGP-167, postęp startu zadania na żywo w oknie zadania; Core `0.28.0` → `0.29.0`, kontrakt `pulse-api` `1.35.0` → `1.36.0`)

### Dodano
- Rejestr postępu startu zadania oparty na wspólnym `SignoffProgressTracker` (`src/signoff_progress.py`): `LAUNCH_STEP_DEFINITIONS` (6 kroków: `clean_check`, `pre_check`, `slot`, `workspace`, `trust`, `terminal`), metoda `record_step(...)` w klasie i protokole `SignoffProgressTrackerPort` oraz osobny singleton `get_launch_progress_tracker()` / `reset_launch_progress_tracker()` z TTL 60 s (`AGP-167`).
- Endpoint REST `GET /api/tasks/{repo_id}/{ticket}/launch-progress` (`handle_get_launch_progress` w `src/api/server/task_routes.py`) zwracający bieżący stan kroków startu (200) lub 404 przy braku wpisu, wraz ze schematem `launch_progress_response` w `contracts/pulse-api.schema.json` i wpisem w `contracts/pulse-api.json` (`1.35.0` → `1.36.0`) (`AGP-167`).
- Moduł GUI `web/launch_progress.js` (`renderLaunchStepper`, `startLaunchProgressPolling`, `finishLaunchProgressRequest`, `stopLaunchProgressPolling`) oraz ramka `#launch-progress-box` w `web/index.html` wyświetlająca w oknie zadania kroki startu na żywo, czas całkowity i treść błędu kroku `failed` (rytm 400 ms podczas aktywnego startu / po „Realizuj”, 2 s w spoczynku, ukryta bez wywołania `res.json()` przy 404) (`AGP-167`).
- Zestaw testów `tests/test_launch_progress.py` pokrywający rejestr kroków, przebieg startu z atrapami Herdr (sukces, `clean_check_ms`, `TerminalUnavailableError`, blokada zależności, `already_running`, równoległy `launch_in_progress`), przekazywanie `origin="daemon"` i `clean_check_ms` z demona, endpoint HTTP 404/200 z walidacją JSON Schema, parzystość kontraktu i niezmienniki statyczne GUI (`AGP-167`).

### Zmieniono
- `src/launcher.py`, `src/daemon.py`, `src/__version__.py` (`0.28.0` → `0.29.0`): `launch_agent_cli` przyjmuje opcjonalne `origin` i `clean_check_ms`, rejestruje przebieg 6 kroków startu (z oznaczaniem kroku `failed` przy każdym wyjątku bez zmiany treści błędów i bez nadpisywania aktywnego wpisu przez `launch_in_progress`), a demon mierzy czas `git_clean_checker` w trybie sekwencyjnym i przekazuje go z `origin="daemon"` do `launcher_func` (`AGP-167`).
- `web/app_launch.js`, `web/app_task_modal.js`: uruchomienie odpytywania postępu startu przy kliknięciu „Realizuj” (z ostatnim odczytem po odpowiedzi `POST …/launch-agent`) oraz przy otwieraniu okna zadania (widoczny również start z demona w trakcie i do 60 s po nim), z zatrzymaniem i ukryciem ramki przy zamknięciu okna (`AGP-167`).

## Niewydane — 2026-11-28 (AGP-190, pliki GUI z `Cache-Control: no-cache`; Core bez zmiany wersji)

### Naprawiono
- Pliki GUI (strony i skrypty z `web/`) są wysyłane z nagłówkiem `Cache-Control: no-cache`: przeglądarka sprawdza je u serwera przy każdym wczytaniu (niezmienione skrypty dalej odpowiadają 304), więc po przeładowaniu serwera nie zostaje na starych skryptach i nie zapisuje ustawień ze starego kodu bez twardego odświeżania. Odpowiedzi REST i `HEAD` bez zmian (AGP-190).

## Niewydane — 2026-12-03 (AGP-202, pytanie workera z całego ekranu karty, okno `agy` z pustymi wierszami i prawdziwy powód odmowy; Core bez zmiany wersji)

### Naprawiono
- Pytanie, które worker `claude` zadaje w oknie `AskUserQuestion` na świeżej karcie, trafia do centrum decyzji, do konsultacji Planisty albo do skrzynki Zarządcy niezależnie od wysokości okna terminala w przeglądarce (do 200 wierszy). Dotąd przy wyższym oknie odczyt dolnych wierszy panelu obejmował puste wiersze pod oknem pytania i obcinał nagłówek oraz pierwszą opcję, więc karta stała w stanie `blocked` bez śladu w AgentPulse aż do zmiany rozmiaru terminala. Tę samą pełną wysokość ekranu czyta też ścieżka wysyłania odpowiedzi do workera (AGP-202).
- Okno narzędzia pytania `agy` jest rozpoznawane jako okno pytania również wtedy, gdy między nagłówkiem `Question 1/1:` a pierwszą opcją stoją puste wiersze (tak jak na żywym ekranie `agy`). Dzięki temu odpowiedź Właściciela wpisana tekstem w jednej linii trafia do `agy` przez opcję `Write-in...`, a odpowiedź Planisty (numer opcji albo jedna linia tekstu) dociera do workera zamiast trafiać za każdym razem do eskalacji jak przy oknie zgody na narzędzie (AGP-202).
- Gdy odpowiedź człowieka do workera zostanie odrzucona przed wpisaniem do terminala, komunikat zwrotny i powód widoczny przy pytaniu w grupie „Czeka na człowieka” podają rzeczywisty powód odmowy z kanału (np. że okno pytania `agy` przyjmuje numer opcji albo jedną linię tekstu) zamiast stałego napisu o oknie zgody na narzędzie; dotychczasowy napis o oknie zgody zostaje wyłącznie wtedy, gdy kanał nie podał szczegółowego powodu (AGP-202).

## Niewydane — 2026-12-15 (AGP-222, skrzynka Zarządcy: zdarzenie `QA_FAILED` po 2 rundach, diagnoza w Centrum Decyzji i opcja A jednym przyciskiem; Core bez zmiany wersji, `pulse-api` `1.47.0` → `1.48.0`)

### Dodano
- Eskalacja zadania po 2 rundach QA (`QA_FAILED` w stanie `escalated`, D-09) trafia do skrzynki Zarządcy jako zdarzenie `QA_FAILED` w nowej tabeli `supervisor_escalations` w `.apcfg/agentpulse.db` (na każdym poziomie Zarządcy; bez wywołań gita w kolejnych cyklach tej samej rundy), a zamyka się po rozpoczęciu nowej rundy (`IN_VERIFICATION`) albo po odbiorze Właściciela (retencja 30 dni) (AGP-222).
- Odczyt `ap-read escalation <repo> <TICKET>` (`GET /api/supervisor/escalations/{repo_id}/{ticket}`) zwraca otwarte zdarzenie, raporty FAIL wszystkich rund w kolejności commitów, commity ze stopkami i `numstat`, a polecenie `ap-answer diagnose <id> <A|B|C> '<przyczyna>' '<uzasadnienie>'` (`POST /api/supervisor/diagnoses`, tylko `Z2`) zapisuje diagnozę ze stałego katalogu opcji A/B/C (AGP-222).
- Nowa sekcja „⚠️ Eskalacje QA (po 2 rundach)” w Centrum Decyzji Web Terminala (`GET /api/supervisor/escalations`) wyświetla otwarte eskalacje z diagnozą Zarządcy i oznaczoną rekomendacją oraz przycisk opcji A (`POST /api/supervisor/escalations/{event_id}/fix`, wyłącznie z ważną sesją cookie GUI Właściciela) zlecający istniejącej karcie wykonawcy nową rundę z plikiem `.agentpulse/prompts/<T>-fix-r<N>-owner.md` (diagnoza + raport FAIL, z ochroną przed wyścigiem i nieaktualnym HEAD) (AGP-222).

### Zmieniono
- Skrzynka Zarządcy (`GET /api/supervisor/inbox`, `ap-read inbox`) oraz budzik „📥 N nowych zdarzeń” (`Z2`) łączą pytania workerów, zdarzenia `READY_FOR_REVIEW` i zdarzenia `QA_FAILED` jedną listą; prompt Zarządcy `Z2` opisuje obsługę `QA_FAILED` (kontrakt `pulse-api` `1.48.0`) (AGP-222).
