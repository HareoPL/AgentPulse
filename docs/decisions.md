# Rejestr decyzji — AgentPulse

Decyzje właściciela, które zmieniają sposób działania produktu, kontraktu lub procesu.
Numeracja ciągła (D-01, D-02, …), bez ponownego użycia. Decyzji nie usuwamy — zastąpioną oznaczamy „zastąpiona przez D-NN”.

| ID | Data | Kontekst (pytanie, fakty) | Decyzja | Skutki (co zmienia, czego nie robimy) | Status |
|---|---|---|---|---|---|
| D-01 | 2026-10-29 | Jaki stos technologiczny dla interfejsu webowego? | Zero zewnętrznych zależności frontendowych (Vanilla JS/CSS, serwowane z Pythona) | Brak bundlerów i zależności npm; statyczne pliki w `web/` walidowane testami kontraktowymi | obowiązuje |
| D-02 | 2026-10-29 | Jak zarządzać współbieżnością SQLite? | Wymuszony tryb WAL (`PRAGMA journal_mode=WAL;`) i `busy_timeout=5000;` wg wzorca z Second Brain | Bezpieczny równoległy odczyt/zapis skanera i serwera HTTP bez zewnętrznego silnika DB | obowiązuje |
| D-03 | 2026-10-29 | Jak zabezpieczyć granice API? | Maszynowy kontrakt JSON Schema `contracts/pulse-api.schema.json` walidowany w testach `pytest` | Każda zmiana endpointu lub pola wymaga najpierw aktualizacji kontraktu i testu parzystości | obowiązuje |
| D-04 | 2026-10-29 | Poziom rygoru bramek Git i Orkiestry Agentów? | Pełne uzbrojenie Standardu 1.8.5 (`FENCE_REQUIRED=1`, `REQUIRE_ORACLE=1`, `REQUIRE_BASE=1`, `REQUIRE_REFS=1`) oraz autoryzacja biblioteki skilli Second Brain | Każdy commit produkcyjny wymaga płotu w `docs/tasks/AGP-NNN.md` i stopki wyroczni | obowiązuje |
| D-05 | 2026-10-30 | Deterministyczny cykl odbioru technicznego w GUI | Zapis sekcji `## Odbiór`, commit ze stopkami, merge do `main` oraz aktualizacja `backlog.md` i Second Brain wykonywane w 100% kodem w Pythonie | Wyeliminowanie modeli LLM z procedury sign-off i operacji na repozytorium | obowiązuje |
| D-06 | 2026-10-30 | Architektura launchera terminala Planera CLI | Uruchomienie terminala (`wt.exe` / `powershell`) w katalogu `secound-brain` z wywołaniem agenta `agy` (lub `claude`) | Planowanie odbywa się w interaktywnej sesji CLI z człowiekiem, poza procesem serwera | obowiązuje |
| D-07 | 2026-11-02 | Wzorzec Hub-and-Spoke i Kontrakt Wywiadu Planera Second Brain (AGP-019) | Wstrzykiwanie pełnych ścieżek bezwzględnych do Centrali (`secound-brain`) i repozytorium docelowego, ustrukturyzowany wywiad (opcje wyboru + `(Zalecane)`), twarde kryteria `docs/decisions.md` oraz nakaz fizycznego zapisu plików na dysku | Planer CLI nigdy nie gubi ścieżki docelowego repozytorium, nie nadużywa rejestru decyzji i fizycznie tworzy pliki płotów i backlogu zamiast generować suchy podgląd na czacie | obowiązuje |
