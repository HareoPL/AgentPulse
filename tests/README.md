# tests/ — testy ponad granicami modułów

Testy modułów leżą w `tests/`, po jednym pliku na moduł: `tests/test_<moduł>.py`. Plik dłuższy niż 400 linii wolno
dzielić na `tests/test_<moduł>_<temat>.py` (atrapy, pomocniki i fixture'y zostają w pliku oryginalnym, a pliki tematyczne
importują je po nazwie) — wyjątek od reguły 1 `.claude/rules/tests.md`, decyzja Właściciela z 2026-11-27, do czasu
ticketu kanonu `SB-NNN`. Podkatalogi zbierają testy, które spinają kilka komponentów albo wymagają środowiska:

| Podkatalog | Zakres | Tryb |
|---|---|---|
| `contract/` | parzystość `contracts/` z kodem każdej strony granicy | `pr-safe` |
| `browser/` | GUI w przeglądarce (Chromium Headless Shell): obraz z profilem `gui-test` i obraz testowy; bez profilu pomijane z tokenem AGP-119 | `pr-safe` |
| `fixtures/` | dane wejściowe testów: `products/`, `question_screens/`, `receipts/` | `pr-safe` |
| `snapshots/` | zrzuty wzorcowe: `facade_names.json`, schemat API Herdr, `prompts/` | `pr-safe` |
| `external/` | brak w repozytorium (testy odbiorcze `live-*` jeszcze nie powstały) | `live-*` |

## Uruchamianie

- Komplet `pr-safe`: `sh docker/run-tests.sh` (kontener z przypiętymi wersjami — ten sam przebieg u autora,
  recenzenta i w CI; bez sieci, `--network none`).
- W kontenerze `agentpulse-appliance` jako `agent`: `python3 -m pytest -q` (cały zestaw) albo `python3 -m pytest -q tests/test_<moduł>*.py`.
- `TEST_NETWORK=1 sh docker/run-tests.sh …` — z siecią, wyłącznie dla trybów `live-*`, nigdy dla `pr-safe`.
- Testy `tests/browser/` wymagają profilu `gui-test` w `AGENTPULSE_PROFILES`
  (`AGENTPULSE_PROFILES="gui-test" python3 -m pytest -q tests/browser/`); bez niego są pomijane (`tests/browser/conftest.py`).
- Bramki zakresu commitów: `SELFTEST_NO_DOCKER=1 bash scripts/hooks/check-range.sh main HEAD` (do czasu `AGP-179`).

Zasady pisania testów: `.claude/rules/tests.md` (jeden plik na moduł, wyrocznia niezależna, zero pominięć bez
ticketu, kontrola mutacyjna, determinizm, dowód testu zewnętrznego).

## Strażnik terminala (`tests/conftest.py`, AGP-033)

- **Co blokuje:** fixture `autouse` `_no_real_terminal_spawn` działa w każdym teście. Podmienia `subprocess.Popen`
  widziane przez moduły z `GUARDED_MODULES` (`tests/conftest.py`): `src.launcher`, `src.terminal_bridge`, `src.herdr_ops`,
  `src.herdr_layout`, `src.herdr_supervisor`, `src.herdr_workers`, `src.herder_tui`, `src.model_catalog`,
  `src.planner_launch`, `src.pty_ws`, `src.tmux_ops`, i przechwytuje uruchomienia `wt`, `agy`, `claude`, `herdr`, `hc`
  oraz powłoki (`bash`, `sh`, `zsh`, `dash`, `$SHELL`), której polecenie uruchamia `agy`/`claude`.
  Zamiast procesu test dostaje atrapę, a polecenie trafia do listy zwracanej przez fixture.
- **Co przepuszcza:** git, `subprocess.run`, zwykłe sesje PTY powłoki i każde inne polecenie.
  Jeśli test sam zamockował `subprocess.Popen`, to jego mock dostaje wywołanie.
- **Jak wyłączyć:** `AGENTPULSE_ALLOW_REAL_TERMINAL=1 pytest ...`, tylko do świadomych testów ręcznych na stanowisku.
- **Dlaczego:** launcher przy `dry_run=False` naprawdę uruchamia proces powłoki z agentem. Bez strażnika pełny
  `pytest tests/` uruchamiałby procesy agentów w katalogach tymczasowych testów.

## Izolacja środowiska testów (`tests/conftest.py`, AGP-120)

- **Izolacja zmiennych i ścieżek (`_isolate_runtime_env`, `autouse=True`):** przed każdym testem tworzy dwa osobne,
  puste katalogi poza `tmp_path` testu (`home-iso` i `ws-iso` przez `tmp_path_factory.mktemp`) i ustawia przez
  `monkeypatch.setenv`:
  - `HOME` → `home-iso` (odcina `Path.home()`, `agy_trust`, `claude_trust` i konfigurację Herdr od żywego profilu),
  - `AGENTPULSE_WORKSPACE_ROOT` → `ws-iso` (odcina `.apcfg/ai_runtime.json`, `.apcfg/daemon_control.json` oraz
    nakładkę cross-repo przed skanowaniem żywego `/workspace`),
  - `HERDR_SOCKET_PATH` → `home-iso/.config/herdr/herdr.sock` (nieistniejąca ścieżka gniazda także przy
    `AGENTPULSE_FORCE_HERDR=1`).
- **Czyszczenie pamięci list repozytoriów (`_clear_workspace_repos_cache`, `autouse=True`):** wywołuje
  `src.workspace_repos.clear_cache()` przed i po każdym teście, usuwając wycieki 5-sekundowej pamięci
  `workspace_repos._cache` między testami współdzielącymi katalog bazowy `pytest-N`.
- **Nadpisywanie w teście:** pojedynczy test lub fixture (np. `control_ws`, `_browser_server_handle`) może nadpisać te
  zmienne własnym `monkeypatch.setenv` / `patch.dict(os.environ, …)` — `autouse` z `tests/conftest.py` uruchamia się
  przed nimi. Haki sesyjne `sb_guard` (`AGP-091`) działają przed fixture na pierwotnym środowisku procesu.
